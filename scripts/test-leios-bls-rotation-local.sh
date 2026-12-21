#!/usr/bin/env bash
set -Eeuo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TESTNET="$ROOT/testnets/cardano_node_governance"
WORKFLOW="$ROOT/.github/workflows/cardano-node-governance.yaml"
LOCAL_SECURITY_PARAM="${LOCAL_SECURITY_PARAM:-5}"
LOCAL_ROTATION_TIMEOUT="${LOCAL_ROTATION_TIMEOUT:-1800}"

[[ "$LOCAL_SECURITY_PARAM" =~ ^[1-9][0-9]*$ ]] || {
  echo "LOCAL_SECURITY_PARAM must be a positive integer" >&2
  exit 2
}
[[ "$LOCAL_ROTATION_TIMEOUT" =~ ^[1-9][0-9]*$ ]] || {
  echo "LOCAL_ROTATION_TIMEOUT must be a positive integer" >&2
  exit 2
}

if [[ -z ${NODE_IMAGE:-} ]]; then
  NODE_IMAGE=$(python3 - "$WORKFLOW" <<'PY'
import pathlib
import re
import sys

text = pathlib.Path(sys.argv[1]).read_text()
matches = re.findall(
    r"ghcr\.io/saratomaz/cardano-node-tests-antithesis/cardano-node-leios@sha256:[0-9a-f]{64}",
    text,
)
if len(matches) != 1:
    raise SystemExit("could not identify exactly one pinned Leios node image")
print(matches[0])
PY
)
fi

export NODE_IMAGE LOCAL_SECURITY_PARAM
export LOCAL_ROTATION_TIMEOUT
export LOCAL_NETWORK_NAME="cardano-node-tests-antithesis-local-${BASHPID}"
export NODE_EXTRA_ARGS="--shelley-bls-key /configs/keys/bls.skey"

COMPOSE_PROJECT_NAME="leios-bls-local-${BASHPID}"
COMPOSE=(
  docker compose
  --project-name "$COMPOSE_PROJECT_NAME"
  --file "$TESTNET/docker-compose.yaml"
  --file "$TESTNET/docker-compose.leios-bls-rotation.yaml"
  --file "$TESTNET/docker-compose.leios-bls-rotation-local.yaml"
)

cleanup() {
  local status=$?
  if [[ ${KEEP_LOCAL_TEST_DATA:-false} == true ]]; then
    echo "Keeping local test resources for project $COMPOSE_PROJECT_NAME" >&2
  else
    if ((status != 0)); then
      "${COMPOSE[@]}" logs --no-color --tail=100 p1 relay1 gov-cli || true
    fi
    "${COMPOSE[@]}" down --volumes --remove-orphans || true
  fi
  exit "$status"
}
trap cleanup EXIT

echo "Building local governance components..."
docker build --platform linux/amd64 --tag gov-configurator:local "$ROOT/components/gov-configurator"
docker build --platform linux/amd64 --tag gov-cli:local "$ROOT/components/gov-cli"
echo "Using Leios node image: $NODE_IMAGE"
docker pull "$NODE_IMAGE"

cd "$TESTNET"
"${COMPOSE[@]}" config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
assert services["gov-configurator"]["image"] == "gov-configurator:local"
assert services["gov-cli"]["image"] == "gov-cli:local"
assert services["gov-configurator"]["environment"]["SECURITY_PARAM"] == sys.argv[1]
assert services["gov-configurator"]["environment"]["LEIOS_BLS_ROTATION_CHECKS"] == "true"
assert services["gov-cli"]["environment"]["GOV_COMMAND_ERA"] == "dijkstra"
assert services["p1"]["entrypoint"] == ["/bin/sh", "/opt/restart-on-bls-key-change.sh"]
assert all(not service.get("container_name") for service in services.values())
print("Local images, Dijkstra mode, reduced k, and rotation overlay verified")
' "$LOCAL_SECURITY_PARAM"

echo "Generating fresh Leios genesis with security parameter $LOCAL_SECURITY_PARAM..."
"${COMPOSE[@]}" down --volumes --remove-orphans
"${COMPOSE[@]}" up gov-configurator

docker run --rm --entrypoint python3 \
  --env LOCAL_SECURITY_PARAM \
  --volume "${COMPOSE_PROJECT_NAME}_gov-state:/gs:ro" \
  --volume "${COMPOSE_PROJECT_NAME}_gov-data:/gd:ro" \
  --volume "${COMPOSE_PROJECT_NAME}_p1-configs:/p1:ro" \
  gov-configurator:local -c '
import json, pathlib
import subprocess
genesis = json.loads(pathlib.Path("/gs/shelley/genesis.json").read_text())
data = pathlib.Path("/gd/pools/node-pool1")
manifest = json.loads((data / "pool-params.json").read_text())
pools = genesis.get("extraConfig", {}).get("stakePools", {}).get("data")
if pools is None:
    pools = genesis.get("staking", {}).get("pools", {})
stake_delegations = genesis.get("extraConfig", {}).get("stakeCredentials", {}).get("data", {})
if not stake_delegations:
    stake_delegations = genesis.get("staking", {}).get("stake", {})
node_config = json.loads(pathlib.Path("/p1/configs/config.json").read_text())
assert genesis["securityParam"] == int(__import__("os").environ["LOCAL_SECURITY_PARAM"])
assert genesis["epochLength"] == 100 * genesis["securityParam"]
assert manifest["pool_id"] not in pools
assert manifest["pool_id"] not in stake_delegations.values()
assert len(pools) == 2
assert (data / "register.cert").is_file()
for hash_key, file_key in (
    ("ByronGenesisHash", "ByronGenesisFile"),
    ("ShelleyGenesisHash", "ShelleyGenesisFile"),
    ("AlonzoGenesisHash", "AlonzoGenesisFile"),
    ("ConwayGenesisHash", "ConwayGenesisFile"),
    ("DijkstraGenesisHash", "DijkstraGenesisFile"),
):
    filename = node_config.get(file_key)
    if filename is not None:
        genesis_path = str(pathlib.Path("/p1/configs") / filename)
        if hash_key == "ByronGenesisHash":
            command = [
                "/opt/leios-tools/bin/cardano-cli",
                "byron",
                "genesis",
                "print-genesis-hash",
                "--genesis-json",
                genesis_path,
            ]
        else:
            command = [
                "/opt/leios-tools/bin/cardano-cli",
                "hash",
                "genesis-file",
                "--genesis",
                genesis_path,
            ]
        expected = subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()
        assert node_config[hash_key] == expected, hash_key
print("Verified p1 is excluded from genesis and its on-chain registration is staged")
'

echo "Starting the local Leios stack..."
"${COMPOSE[@]}" up --detach
echo "Waiting for the relay node socket..."
node_ready=false
for ((attempt = 0; attempt < 120; attempt++)); do
  if "${COMPOSE[@]}" exec --no-TTY gov-cli test -S /state/node.socket >/dev/null 2>&1; then
    node_ready=true
    break
  fi
  sleep 1
done
if [[ "$node_ready" != true ]]; then
  "${COMPOSE[@]}" ps
  echo "relay1 did not create its node socket within 120 seconds" >&2
  exit 1
fi
"${COMPOSE[@]}" exec --no-TTY gov-cli \
  python3 /opt/antithesis/test/v1/governance/first_setup.py
if ! "${COMPOSE[@]}" exec --no-TTY gov-cli test -f /gov-data/state/setup_done; then
  echo "first_setup.py exited without completing governance setup" >&2
  exit 1
fi

echo "Driving transactions, endorser observation, and BLS rotation locally..."
timeout --signal=INT "$LOCAL_ROTATION_TIMEOUT" \
  "${COMPOSE[@]}" exec --no-TTY --env LOCAL_ROTATION_TIMEOUT="$LOCAL_ROTATION_TIMEOUT" gov-cli python3 - <<'PY'
import json
import os
import pathlib
import sys
import time

sys.path.insert(0, "/opt/antithesis/test/v1/governance")

import anytime_leios_endorser
import anytime_leios_transactions
import parallel_driver_leios_bls_rotation
import parallel_driver_leios_transactions

rotation_state = pathlib.Path(os.environ["GOV"]) / "leios_bls_rotation/tracking.json"
deadline = time.monotonic() + int(os.environ["LOCAL_ROTATION_TIMEOUT"])
while time.monotonic() < deadline:
    anytime_leios_endorser.main()
    parallel_driver_leios_transactions.main()
    anytime_leios_transactions.main()
    parallel_driver_leios_bls_rotation.main()
    state = json.loads(rotation_state.read_text())
    if state.get("rotation", {}).get("complete"):
        sdk_path = pathlib.Path("/tmp/sdk.jsonl")
        assertions = [
            json.loads(line).get("antithesis_assert", {})
            for line in sdk_path.read_text().splitlines()
        ]
        required = {
            "leios_bls_rotation_initial_committee_key_ready",
            "leios_bls_rotation_committee_key_matches",
            "leios_bls_rotation_voting_with_new_key",
            "leios_bls_rotation_p1_forged_after_key_reload",
            "leios_bls_rotation_complete",
        }
        missing = {
            assertion_id
            for assertion_id in required
            if not any(
                item.get("id") == assertion_id and item.get("condition") is True
                for item in assertions
            )
        }
        if missing:
            raise SystemExit(f"rotation state completed without SDK evidence: {sorted(missing)}")
        print("Local active-producer BLS rotation completed successfully")
        raise SystemExit(0)
    time.sleep(5)
raise SystemExit("local rotation loop exceeded its safety deadline")
PY

echo "Local Leios BLS rotation validation passed."
