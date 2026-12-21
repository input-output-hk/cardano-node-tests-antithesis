#!/usr/bin/env bash
# generate.sh — cardonnay-driven genesis + governance-asset generation
# for the cardano_node_governance Antithesis testnet.
#
# Strategy: cardonnay's `local_fast` welds genesis/asset generation to
# node startup inside common-start-fast's main(). We materialize its
# scripts with `cardonnay create --generate-only` (template substitution
# only, no nodes), then run a generation-only main() — the prefix of the
# real main up to create_dreps_files, dropping every node-start /
# on-chain step. Those on-chain steps (register_entities_in_conway) are
# performed later by the gov-cli composer drivers against relay1.
#
# Output volumes (see docker-compose.yaml):
#   /configs/<i>        per-pool node config volume  (p<i>-configs)
#   /gov-data           gov-cli assets (governance_data, faucet, pools)
#   /gov-state          shelley genesis for cardano-clusterlib
#
# NOTE: end-to-end validation requires a real cardano-cli + cardonnay
# toolchain and a node boot; this environment can only check syntax.

set -Eeuo pipefail
trap 'echo "generate.sh failed at line $LINENO" >&2' ERR

NUM_POOLS="${NUM_POOLS:-3}"
# securityParam (k) and epochLength (slots). cardonnay's local_fast
# defaults to k=10 / epochLength=1000 (k = 10·k/f with f=0.1), which is
# far too small for an Antithesis testnet: under fault injection a
# producer minority (or one recovering from a restart) can build/miss
# more than k blocks before reconciling, so the chain reorgs deeper
# than k ("cluster fork depth < k" in the Antithesis report). Observed
# producer restart cadence is ~60-150s; at this genesis's
# activeSlotsCoeff=0.1 (slotLength 0.2s => ~0.5 blocks/s network-wide),
# a 150s outage alone produces ~75 blocks elsewhere, so k=50 had
# essentially no margin. Raise k with real headroom over that (3
# producers give a 2-vs-1 majority so only the minority reorgs) and
# keep cardonnay's epochLength = 10·k/f ratio for nonce stability.
#
# k has no default on purpose: docker-compose.yaml is the single place it
# is written, so a run that somehow loses it fails here instead of
# silently generating genesis with cardonnay's k=10.
SECURITY_PARAM="${SECURITY_PARAM:?must be set (see docker-compose.yaml)}"
# Derived, never configured: epochLength = 10·k/f with f=0.1, i.e. 100·k.
# Deliberately not overridable - an override that broke the ratio would
# put the nonce-stability window (3k/f) outside the epoch, silently.
EPOCH_LENGTH=$((SECURITY_PARAM * 100))
GEN_ROOT=/work/cdny

# Conway retains its stable system toolchain.
if (( PROTOCOL_VERSION >= 12 )); then
    export PATH="/opt/leios-tools/bin:$PATH"
fi

# Generate once per volume lifetime. Every `docker compose up` starts
# this one-shot service again; without this guard it would regenerate a
# fresh genesis on each `up` and desync from already-running nodes.
# `docker compose down -v` wipes the volume and the marker, forcing a
# fresh genesis for the next run.
MARKER=/gov-data/.generated
if [ -f "$MARKER" ]; then
    echo "gov-configurator: assets already generated; skipping"
    exit 0
fi
# cardonnay derives STATE_CLUSTER as the directory containing the
# socket, so the socket must sit directly in state-cluster0 (not a
# sockets/ subdir) for STATE below to match.
SOCK="${GEN_ROOT}/state-cluster0/node.socket"
export CARDANO_NODE_SOCKET_PATH="$SOCK"

# Clean slate so a container restart re-generates idempotently.
rm -rf "$GEN_ROOT"
mkdir -p "$GEN_ROOT" "$(dirname "$SOCK")"
cd /tmp   # cardonnay refuses to run from inside the state dir

# ---------------------------------------------------------------------
# 1. Materialize the local_fast scripts (generate-only = no nodes).
#    -s must match NUM_POOLS: cardonnay bakes one config-pool<i>.json
#    template per -s at materialization time, so passing a smaller
#    fixed value here (leaving the later NUM_POOLS sed patch to raise
#    it) starves the per-node config loop below of templates for the
#    extra pools. -s has its own floor of 3.
#
#    cardonnay's CLI calls os.getlogin() to build its default workdir,
#    which throws in a container with no controlling terminal. Invoke
#    it through a shim that patches getlogin; everything else uses the
#    stable public CLI.
# ---------------------------------------------------------------------
export GEN_ROOT
CARDONNAY_NUM_POOLS="$((NUM_POOLS < 3 ? 3 : NUM_POOLS))"
CARDONNAY_NUM_POOLS="$CARDONNAY_NUM_POOLS" GEN_ROOT="$GEN_ROOT" python3 - <<'PY'
import os, sys
os.getlogin = lambda: os.environ.get("USER") or "root"
from cardonnay.main import main
sys.argv = ["cardonnay", "create", "-t", "local_fast",
            "-g", "-i", "0", "-s", os.environ["CARDONNAY_NUM_POOLS"],
            "--work-dir", os.environ["GEN_ROOT"]]
try:
    main()
except SystemExit as exc:
    sys.exit(exc.code or 0)
PY
SCRIPT_DIR="${GEN_ROOT}/cluster0_local_fast"
START="${SCRIPT_DIR}/common-start-fast"
[ -f "$START" ] || { echo "expected $START from cardonnay" >&2; exit 1; }

# Raise securityParam (k) + epochLength in the shelley genesis spec that
# create_genesis reads (also feeds the byron --k). See the SECURITY_PARAM
# note above. Keep epochLength = 10·k/f so the nonce-stability window
# (3k/f) fits inside an epoch.
SPEC="${SCRIPT_DIR}/genesis.spec.json"
if [ -f "$SPEC" ]; then
    # The 100·k derivation above is 10·k/f with f=0.1, but activeSlotsCoeff
    # belongs to cardonnay's spec, not to us. Check it rather than assume
    # it: a cardonnay bump that moves f would otherwise leave us silently
    # generating a genesis whose nonce-stability window doesn't fit.
    F=$(jq -r '.activeSlotsCoeff' "$SPEC")
    if [ "$F" != "0.1" ]; then
        echo "genesis spec has activeSlotsCoeff=${F}, expected 0.1;" \
            "the epochLength=100*k derivation assumes f=0.1" >&2
        exit 1
    fi

    jq --argjson k "$SECURITY_PARAM" --argjson el "$EPOCH_LENGTH" \
        '.securityParam = $k | .epochLength = $el' "$SPEC" > "${SPEC}.tmp" \
        && mv "${SPEC}.tmp" "$SPEC"
    echo "genesis spec: securityParam=${SECURITY_PARAM} epochLength=${EPOCH_LENGTH}"
fi

# The new ledger enforces 3*announcement + vote + diffusion before an RB can
# certify its parent's EB. Its one-second-slot defaults total 14 seconds: 70
# of our 0.2s slots, versus an expected RB every 10 slots. Preserve the upstream
# period lengths in slots (1/4/7), rather than making certification vanishingly
# rare on this fast testnet. Conway never reads or changes these parameters.
if [ "$PROTOCOL_VERSION" -ge 12 ]; then
    python3 /seed_leios_genesis.py --scale-periods "$SPEC" \
        "${SCRIPT_DIR}/genesis.dijkstra.spec.json"
fi

# ---------------------------------------------------------------------
# 2. Patch the materialized start script:
#    a) force NUM_POOLS,
#    b) drop the ">= 3 pools" guard,
#    c) replace main() with a generation-only sequence.
# ---------------------------------------------------------------------
sed -i "s/^readonly NUM_POOLS=.*/readonly NUM_POOLS=${NUM_POOLS}/" "$START"

# Drop the guard block: `if [ "$NUM_POOLS" -lt 3 ]; then ... fi`
sed -i '/if \[ "\$NUM_POOLS" -lt 3 \]; then/,/^  fi$/d' "$START"

# Replace the body of main() with the generation-only prefix (mirrors
# the real main up to create_dreps_files; drops bft, supervisor, the
# cluster scripts, node start, on-chain registration and tx-generator).
awk -v leios="$((PROTOCOL_VERSION >= 12))" '
/^main\(\) \{/ {
    print "main() {"
    print "  initialize_globals"
    if (leios) {
        print "  setup_state_cluster \"$TESTNET_DATA_DIR\""
    } else {
        print "  setup_state_cluster \"${STATE_CLUSTER}/create_staked\""
    }
    print "  create_genesis"
    print "  create_committee_keys_in_genesis"
    print "  create_genesis_utxos"
    print "  get_genesis_data"
    if (leios) {
        print "  create_pools_files"
        print "  inject_pools_into_genesis"
        print "  get_genesis_hashes"
        print "  edit_node_configs"
    } else {
        print "  edit_node_configs"
        print "  create_pools_files"
    }
    print "  create_dreps_files"
    print "  : > \"$START_CLUSTER_STATUS\""
    print "  echo \"Genesis + governance assets generated (generation-only)\""
    print "}"
    skip = 1
    next
}
skip && /^\}/ { skip = 0; next }
skip { next }
{ print }
' "$START" > "${START}.gen"
mv "${START}.gen" "$START"
chmod 0755 "$START"

# ---------------------------------------------------------------------
# 3. Run generation. Produces genesis + governance_data under STATE.
# ---------------------------------------------------------------------
STATE="${GEN_ROOT}/state-cluster0"
"$START"

[ -d "${STATE}/governance_data" ] || { echo "governance_data not generated" >&2; exit 1; }
[ -f "${STATE}/shelley/genesis.json" ] || { echo "shelley genesis missing" >&2; exit 1; }

# The modern Leios generator injects the complete pool registrations before
# snapshots exist. Verify the staged keys/proofs; do not overwrite its keys or
# discard metadata, relay or stake parameters when adapting genesis layouts.
if [ "$PROTOCOL_VERSION" -ge 12 ]; then
    python3 /seed_leios_genesis.py --verify "${STATE}/shelley/genesis.json" \
        "${STATE}/nodes" "$NUM_POOLS"
    if [ "${LEIOS_BLS_ROTATION_CHECKS:-false}" = "true" ]; then
        ROTATION_POOL="${STATE}/nodes/node-pool1"
        ROTATION_DATA="/gov-data/pools/node-pool1"
        python3 /seed_leios_genesis.py --extract-pool-params \
            "${STATE}/shelley/genesis.json" "$ROTATION_POOL" \
            "${ROTATION_DATA}/pool-params.json"
        python3 /seed_leios_genesis.py --omit-pool \
            "${STATE}/shelley/genesis.json" "$ROTATION_POOL"
        echo "BLS rotation enabled: p1 pool will register on-chain before faults"
    fi
fi

# ---------------------------------------------------------------------
# 4. Distribute gov-cli assets.
# ---------------------------------------------------------------------
mkdir -p /gov-data/governance_data /gov-data/faucet /gov-data/pools /gov-data/state
cp -r "${STATE}/governance_data/." /gov-data/governance_data/
cp "${STATE}/shelley/genesis-utxo."* /gov-data/faucet/

# tx-firehose funding key (Leios only). cardonnay's `create-staked
# --gen-utxo-keys 2` emits a second genesis UTxO key that nothing else
# claims - the glob above is anchored on the literal dot, so it takes
# genesis-utxo.* and never genesis-utxo2.*. Hand that second key to the
# load generator: it is funded from slot 0, so no funding tx is needed
# (this script runs with no node at all), and it keeps the generator off
# the faucet, whose spends are serialized on helper_gov's faucet_lock.
#
# cardonnay reserves this same key for its own tx-generator and
# tx-centrifuge setups, which are mutually exclusive precisely because
# they share it. Enabling either against this testnet would race the
# load generator for the same UTxO.
#
# Deliberately a warning, not a hard failure. Everything else waits on
# this container via service_completed_successfully, so exiting here
# would block the producers, relay1 and gov-cli, leave first_setup.py
# unrun and SETUP_MARKER unwritten - every driver then returns 0 on its
# cold-start guard, and a never-firing Sometimes is a coverage gap
# rather than a failure. That is a silently green run in which nothing
# was exercised, which is far worse than a missing load generator.
# The tx-firehose entrypoint does its own check and says so loudly.
if [ "$PROTOCOL_VERSION" -ge 12 ]; then
    if [ -f "${STATE}/shelley/genesis-utxo2.skey" ]; then
        mkdir -p /gov-data/tx-firehose
        cp "${STATE}/shelley/genesis-utxo2."* /gov-data/tx-firehose/
        echo "PROTOCOL_VERSION >= 12: staged genesis-utxo2 for tx-firehose"
    else
        echo "WARNING: genesis-utxo2.skey missing - cardonnay no longer emits a" \
            "second genesis UTxO key. tx-firehose will have no funding source;" \
            "the governance workload is unaffected." >&2
    fi
fi

for ((i = 1; i <= NUM_POOLS; i++)); do
    mkdir -p "/gov-data/pools/node-pool${i}"
    cp "${STATE}/nodes/node-pool${i}/cold.vkey" "/gov-data/pools/node-pool${i}/"
    cp "${STATE}/nodes/node-pool${i}/cold.skey" "/gov-data/pools/node-pool${i}/"
    # first_setup verifies the producer key against the genesis registration.
    if [ "$PROTOCOL_VERSION" -ge 12 ]; then
        cp "${STATE}/nodes/node-pool${i}/bls.vkey" "/gov-data/pools/node-pool${i}/"
    fi
done

if [ "${LEIOS_BLS_ROTATION_CHECKS:-false}" = "true" ]; then
    ROTATION_POOL="${STATE}/nodes/node-pool1"
    ROTATION_DATA="/gov-data/pools/node-pool1"
    for key in bls.skey owner-stake.skey owner-stake.vkey reward.vkey vrf.vkey; do
        cp "${ROTATION_POOL}/${key}" "${ROTATION_DATA}/"
    done
    python3 /seed_leios_genesis.py --rotation-registration-cert \
        "${ROTATION_DATA}/pool-params.json" "${ROTATION_DATA}" \
        "${ROTATION_DATA}/register.cert" "$NETWORK_MAGIC"
fi

# clusterlib (python drivers) reads network params from shelley genesis.
mkdir -p /gov-state/shelley
cp "${STATE}/shelley/"genesis*.json /gov-state/shelley/

# ---------------------------------------------------------------------
# 5. Per-node config volumes for p1..pN (and relay reuses p1's).
#    Genesis files are copied next to the node config; genesis hashes
#    are deleted so the node recomputes them (matches the master
#    configurator). Topology + tracer wiring target the docker network.
# ---------------------------------------------------------------------
make_topology() {
    # $1 = this pool index; peers = the other pools + relay1
    local self="$1" peers=() j
    for ((j = 1; j <= NUM_POOLS; j++)); do
        [ "$j" -eq "$self" ] && continue
        peers+=("{\"address\":\"p${j}.example\",\"port\":3001}")
    done
    peers+=('{"address":"relay1.example","port":3001}')
    local joined; joined="$(IFS=,; echo "${peers[*]}")"
    cat <<EOF
{
  "localRoots": [
    { "accessPoints": [${joined}], "advertise": true, "trustable": true, "valency": ${#peers[@]} }
  ],
  "publicRoots": [],
  "useLedgerAfterSlot": 0
}
EOF
}

for ((i = 1; i <= NUM_POOLS; i++)); do
    POOL="/configs/${i}"
    mkdir -p "${POOL}/configs" "${POOL}/keys"

    cp "${STATE}/shelley/genesis.json"        "${POOL}/configs/shelley-genesis.json"
    cp "${STATE}/shelley/genesis.alonzo.json" "${POOL}/configs/alonzo-genesis.json"
    cp "${STATE}/shelley/genesis.conway.json" "${POOL}/configs/conway-genesis.json"
    cp "${STATE}/byron/genesis.json"          "${POOL}/configs/byron-genesis.json"
    # cardonnay always generates this file (like the other era genesis
    # files, regardless of which era is actually targeted), but only
    # wires DijkstraGenesisFile into config-pool*.json below when
    # PROTOCOL_VERSION>=12 triggers the Dijkstra hard-fork (opt-in Leios
    # mode, see NODE_IMAGE/GOV_COMMAND_ERA) - harmless/unused otherwise.
    [ -f "${STATE}/shelley/genesis.dijkstra.json" ] &&
        cp "${STATE}/shelley/genesis.dijkstra.json" "${POOL}/configs/dijkstra-genesis.json"

    # Node config: repoint genesis files to the in-container names, enable
    # the trace forwarder so --tracer-socket-path-connect works against the
    # cardano-tracer. The Leios node requires hashes; stable Conway recomputes them.
    # cardonnay's config leaves TraceOptions empty, so the new
    # UseTraceDispatcher tracer emits everything at Info severity — a
    # firehose (~43M events) that Antithesis cannot materialize (trips
    # the "very high output" property and starves the sidecar's
    # log-presence assertions). Apply the master testnet's per-namespace
    # severity discipline (Silence/throttle the high-frequency
    # namespaces, keep forge/fork/peer events visible), plus silence
    # ChainDB.ImmDbEvent chunk-validation replay spam.
    #
    # Consensus.LeiosKernel is raised to Info so endorser-block activity
    # is visible at all. It is a real registered namespace on the Leios
    # node - its runtime tracer list carries Consensus.LeiosKernel and
    # Consensus.LeiosPeer, plus the already-silent LeiosFetch.Remote and
    # LeiosNotify.Remote - but it had no entry here, so it inherited the
    # root Notice and every EB event, all of which are Info, was dropped.
    #
    # Its .Msg child is silenced: that is 62% of the volume and is
    # protocol chatter ("leiosFetchLogic: wait for leios ready"), while
    # the semantic events are the ones that answer whether Leios is doing
    # anything - BlockForged carries ebSize and numTxs, alongside
    # BlockAnnounced, BlockAcquired, VoteScheduled and NotVoted.
    #
    # Measured on a local Leios cluster under 15 tps: 106 events in 90s
    # across 4 nodes including .Msg, so ~0.5/s cluster-wide without it -
    # far below the per-tx stream that made run 37796283946 Incomplete,
    # though not measured under fault injection, which would make the
    # error paths (FetchDecision, BlockPointMissing) chattier. If it ever
    # does bite, those two take a maxFrequency cap like the ChainDB
    # entries above.
    #
    # The volume is load-proportional, which bounds that risk: the same
    # cluster with no tx source emits zero LeiosKernel events in 150s
    # while still producing 86 blocks. That control is also why these
    # events are worth having - endorser blocks are forged only when
    # transactions actually flow (BlockForged carried numTxs=180 under
    # load), so they report something the chain itself does not.
    # A no-op in Conway, where the namespace never fires.
    jq '
        .ByronGenesisFile   = "byron-genesis.json"
      | .ShelleyGenesisFile = "shelley-genesis.json"
      | .AlonzoGenesisFile  = "alonzo-genesis.json"
      | .ConwayGenesisFile  = "conway-genesis.json"
      | del(.ByronGenesisHash, .ShelleyGenesisHash, .AlonzoGenesisHash, .ConwayGenesisHash)
      | (if has("DijkstraGenesisFile")
         then .DijkstraGenesisFile = "dijkstra-genesis.json" | del(.DijkstraGenesisHash)
         else . end)
      | .UseTraceDispatcher = true
      | .TurnOnLogging = true
      | .TraceOptions = {
          "": {"backends": ["EKGBackend", "Forwarder"], "detail": "DNormal", "severity": "Notice"},
          "BlockFetch.Client.CompletedBlockFetch": {"maxFrequency": 2},
          "BlockFetch.Decision": {"severity": "Silence"},
          "ChainDB": {"severity": "Info"},
          "ChainDB.AddBlockEvent.AddBlockValidation": {"severity": "Silence"},
          "ChainDB.AddBlockEvent.AddBlockValidation.ValidCandidate": {"maxFrequency": 2},
          "ChainDB.AddBlockEvent.AddedBlockToQueue": {"maxFrequency": 2},
          "ChainDB.AddBlockEvent.AddedBlockToVolatileDB": {"maxFrequency": 2},
          "ChainDB.CopyToImmutableDBEvent.CopiedBlockToImmutableDB": {"maxFrequency": 2},
          "ChainDB.ImmDbEvent": {"severity": "Silence"},
          "ChainSync.Client": {"severity": "Warning"},
          "Consensus.LeiosKernel": {"severity": "Info"},
          "Consensus.LeiosKernel.Msg": {"severity": "Silence"},
          "Forge.Loop": {"severity": "Info"},
          "Forge.StateInfo": {"severity": "Info"},
          "Mempool": {"severity": "Silence"},
          "Net.ConnectionManager.Remote": {"severity": "Info"},
          "Net.ConnectionManager.Remote.ConnectionManagerCounters": {"severity": "Silence"},
          "Net.ErrorPolicy": {"severity": "Info"},
          "Net.ErrorPolicy.Local": {"severity": "Info"},
          "Net.InboundGovernor": {"severity": "Warning"},
          "Net.InboundGovernor.Remote": {"severity": "Info"},
          "Net.Mux.Remote": {"severity": "Info"},
          "Net.PeerSelection": {"severity": "Silence"},
          "Net.PeerSelection.Actions": {"severity": "Info"},
          "Net.Subscription.DNS": {"severity": "Info"},
          "Net.Subscription.IP": {"severity": "Info"},
          "Resources": {"severity": "Silence"},
          "Startup.DiffusionInit": {"severity": "Info"}
        }
    ' "${STATE}/config-pool${i}.json" > "${POOL}/configs/config.json"

    # The pinned Leios node requires explicit hashes. Recompute after genesis
    # edits using cardano-cli's era-aware hash commands.
    if [ "$PROTOCOL_VERSION" -ge 12 ]; then
        python3 - "${POOL}/configs" <<'PY'
import json
import pathlib
import subprocess
import sys

configs = pathlib.Path(sys.argv[1])
config_path = configs / "config.json"
config = json.loads(config_path.read_text())
for hash_key, file_key in (
    ("ByronGenesisHash", "ByronGenesisFile"),
    ("ShelleyGenesisHash", "ShelleyGenesisFile"),
    ("AlonzoGenesisHash", "AlonzoGenesisFile"),
    ("ConwayGenesisHash", "ConwayGenesisFile"),
    ("DijkstraGenesisHash", "DijkstraGenesisFile"),
):
    filename = config.get(file_key)
    if filename is not None:
        genesis = configs / filename
        if hash_key == "ByronGenesisHash":
            command = [
                "cardano-cli",
                "byron",
                "genesis",
                "print-genesis-hash",
                "--genesis-json",
                str(genesis),
            ]
        else:
            command = [
                "cardano-cli",
                "hash",
                "genesis-file",
                "--genesis",
                str(genesis),
            ]
        config[hash_key] = subprocess.run(
            command, check=True, capture_output=True, text=True
        ).stdout.strip()
config_path.write_text(json.dumps(config, indent=2) + "\n")
PY
    fi

    make_topology "$i" > "${POOL}/configs/topology.json"

    # Block-producer credentials referenced by the node command.
    cp "${STATE}/nodes/node-pool${i}/op.cert"  "${POOL}/keys/opcert.cert"
    cp "${STATE}/nodes/node-pool${i}/kes.skey" "${POOL}/keys/kes.skey"
    cp "${STATE}/nodes/node-pool${i}/vrf.skey" "${POOL}/keys/vrf.skey"
    # Only present in Leios mode (see the BLS key-gen step above).
    [ -f "${STATE}/nodes/node-pool${i}/bls.skey" ] &&
        cp "${STATE}/nodes/node-pool${i}/bls.skey" "${POOL}/keys/bls.skey"
done

touch "$MARKER"
echo "gov-configurator: genesis + governance assets distributed"
