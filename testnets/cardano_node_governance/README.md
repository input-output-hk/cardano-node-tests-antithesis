# cardano_node_governance

Conway **governance** workload under Antithesis fault injection.

## Topology

| Service | Role | Faults | Notes |
|---|---|---|---|
| `p1`, `p2`, `p3` | block producers | **injected** | cardano-node 11.0.1 |
| `relay1` | relay | excluded | stable query/submit endpoint |
| `gov-cli` | cardano-cli driver host | excluded | sleeps; Antithesis execs the governance drivers |
| `gov-configurator` | one-shot init | n/a | cardonnay genesis + governance assets |
| `tx-firehose` | Leios load generator | excluded | own image; idles unless `protocolVersion >= 12` |
| `tracer`, `tracer-sidecar`, `log-tailer`, `sidecar` | support | excluded | reused from master |

Three block producers run under fault injection, so a network
partition leaves a 2-vs-1 majority to anchor the canonical chain; the
single relay is kept out of faults so the governance drivers always
have a reachable node.

## Optional Leios SQLite recovery

The Antithesis workflow has a `leios_storage` checkbox, default **off**. It is
accepted only with pinned `leios`; Conway and `leios-latest` reject it before
test submission. Existing default runs retain their topology and properties.

This adds one non-producing fault target, `storage-node`, with a separate
`leios-storage-state` volume. The checker receives read-only database/socket
access. It fingerprints a complete, nonempty immutable certified EB, checks
that its body and transaction closure survive a restart, and requires further
immutable certification after the node reopens. A separate driver provides
bounded payments using its own funds, keys and journal, including during final
recovery, so another workload completing cannot leave this check without traffic.
The checker also follows its own certified payment into the recovered node's
immutable UTxO set and verifies the output's address and amount. This checks
ledger recovery as well as retained SQLite bytes, using the same node, private
funds and journal. The regular relay's ledger is not used as recovery evidence.
For this opt-in scenario, `first_setup` prepares and verifies the baseline before
returning and allowing fault injection or terminal recovery commands to start.
Failure to prepare it stops setup; recovery never relies on a first baseline
being captured after faults have already stopped.
It changes no producer databases, BLS keys, governance parameters or existing
payment journals. The payment builder is reused with a separate account and
persistence interface; the existing payment scenario keeps its default behavior.
The assertion definitions and limitations are in [PROPERTIES.md](PROPERTIES.md#opt-in-pinned-leios-sqlite-recovery).

`docker-compose.leios-storage.yaml` is an optional overlay. The workflow first
selects pinned Leios using the existing substitutions, then runs
`scripts/enable-leios-storage.sh` to flatten the overlay into the run branch's
compose file, because moog reads only that committed file. The base compose
source and its load-bearing substitutions remain unchanged. For a local run,
select the pinned Leios image/protocol/CLI first, then merge this overlay; use
fresh volumes and the [local validation skill](../../.agents/skills/validate-testnet/SKILL.md).

Selecting this scenario requires a post-baseline restart and subsequent recovery
to be observed; a run that never exercises them fails coverage. The updated pin
uses split volatile/immutable SQLite databases. Both are checked for integrity;
the immutable partition supplies the certified transaction bytes and hashes.

## Optional valid BLS pool registration

The workflow's `leios_bls` checkbox defaults **off** and accepts only pinned
`leios` mode. Conway (including scheduled runs), `leios-latest`, and default
Leios runs do not enable it. It can be combined with `leios_storage`.

Before faults, setup creates private payment, stake-owner, cold, VRF and BLS
credentials and funds a signed registration transaction. During faults the
drivers rebroadcast those exact bytes without an expiry tied to campaign
duration; recovery also submits if the parallel
driver never ran. An immutable ledger query must eventually show the expected
BLS public key. Every successful registered-pool observation checks that key.

This adds one zero-pledge pool with no delegation, relays or running node. It
does not replace any producer or change protocol parameters. Its credentials,
funds and locked journal live under `/gov-data/leios_bls/`, independently of
the other workloads. Pool cost covers both values in the existing parameter
workload's allowlist. No CLI, clusterlib or node dependency is changed.

This covers valid registration under faults and checks the key whenever that
registration is observed; it does
not claim committee activation, key rotation, or invalid proof rejection.
Earlier capability testing found that the original prototype accepted a mismatched
proof, so that unsupported rejection assertion is deliberately not included.
`scripts/enable-leios-bls.sh` flattens the optional overlay into the run's
single Compose file after pinned Leios mode selection.

## Optional active-producer BLS key rotation

The workflow's `leios_bls_rotation` checkbox defaults **off** and accepts only
pinned `leios`. It rotates the BLS voting key for producer `p1`, not the separate
zero-stake registration pool. Because a pool whose parameters come from genesis
cannot be re-registered, this opt-in removes p1's pool from genesis and registers
it on-chain in `first_setup.py`. Setup waits two epochs for p1's original key to
become committee-eligible before faults are released. It also registers p1's
owner stake credential on-chain, funds its pledge, and delegates that stake to
p1 so the producer can enter the committee. It then prepares a
re-registration transaction that preserves p1's pool parameters. The driver
submits the same signed update during faults and waits for the new key to reach
the Leios committee snapshot.

The initial registration keeps p1's pledge, cost, margin, owners, reward account,
and voting key, but omits its optional metadata anchor. The generated anchor uses
a localhost URL that is not served in the testnet, so including it makes the
ledger reject the registration transaction.

When the committee carries the new key, the driver replaces only `p1`'s mounted
BLS signer file. A small opt-in supervisor restarts that node process to load
the replacement. Coverage requires the committee to recognize the new key, the
supervisor to report it loaded, and `p1` to forge a transaction-carrying
endorser block afterward. The existing endorser trace observer supplies the
producer-specific block evidence. This scenario checks key rotation and
continued producer operation; it does not test BLS key expiry.

The separate `p1-bls-rotation-state` volume holds the supervisor's loaded-key
marker. Rotation credentials and the signed update transaction have their own
journal. `scripts/enable-leios-bls-rotation.sh` materializes the overlay only
after verifying pinned Leios and the Dijkstra CLI.

For a local end-to-end check without a paid Antithesis run, use:

```bash
scripts/test-leios-bls-rotation-local.sh
```

The runner builds the local governance images, uses the pinned Leios node image,
and creates an isolated Compose project with `SECURITY_PARAM=5` so epoch-based
rotation takes minutes rather than the paid-run default. It generates fresh
genesis, runs setup and drives transactions until rotation coverage succeeds.
Docker with permission to pull the pinned image is required. The stack and its
volumes are removed on exit; set `KEEP_LOCAL_TEST_DATA=true` to retain them for
debugging, or `LOCAL_ROTATION_TIMEOUT=3600` to extend the default 30-minute cap.

## Optional certified Plutus spends

The workflow's `leios_plutus` checkbox defaults **off** and accepts only pinned
`leios`. Conway, scheduled runs, `leios-latest`, and ordinary Leios runs do not
enable it. Start validation with this option alone; it can also be composed with
the storage and BLS options without changing producer configuration.

This workload adds valid Plutus V3 spends to the transactions competing for
certified EBs. It checks that an immutable certified transaction consumes its
script input, creates exactly the expected recipient output, and leaves its
collateral untouched. An ordinary RB payment or mempool acceptance cannot satisfy
its required coverage. This extends existing key-payment tracking to the script
validation and collateral path under faults.

Setup prepares private immutable inputs and collateral before releasing faults.
The submitter journals batches of independently spendable transactions before
broadcast; final recovery continues both submission and observation even if the
parallel driver never ran. Script inputs, collateral, recipient, funds, and the
locked journal under `/gov-data/leios_plutus/` belong only to this workload.
Collateral has a separate address and is never used as an ordinary funding source.

The basic always-succeed script uses the existing V3 cost model. The pinned
configuration has no V2 cost model, so this deliberately uses V3 without changing
genesis, protocol parameters, dependencies, or existing workloads. It does not
test new Plutus builtins, reference scripts, invalid-script rejection, or budget
limits. `scripts/enable-leios-plutus.sh` materializes only the optional checker
flag into the run's single Compose file.

## Optional Dijkstra batches

`dijkstra_checks` defaults **off** and accepts only pinned `leios`. It tests
two isolated cases under faults: a later invalid child cannot partially apply
a batch, and a shared native timelock uses the spending child's validity bounds.
Each has separate negative and positive inputs. Success requires exact immutable
outputs, consumed control inputs and preserved reference scripts, together with
the specific negative rejection; a query failure never counts as rejection.
Private inputs and signed candidates are prepared before faults. Submission and
observation continue in final recovery. Conway emits no Dijkstra properties.

The newer node, CLI and firehose share source revision
`b9c1dbea7dd2affa4fe06403720c09ffcdcc2c13`. Dijkstra generation uses a separate
cardonnay environment, and these drivers use a separate clusterlib environment.
Conway retains its stable binaries, system clusterlib and generation path.
Leios's announcement/voting/diffusion periods follow the fast slot length:
200/800/1400 ms at 0.2-second slots, preserving the upstream 1/4/7-slot periods
and 14-slot minimum certification gap. Security parameter, epoch length, quorum
and run duration are unchanged; these timing adjustments never apply to Conway.

For a source upgrade, `bash scripts/build-leios-node-image.sh` builds locally;
`--push` explicitly publishes the validated node and updates its workflow digest.
Publish that node before pushing the coherent component changes, then wait for
the automatic governance/firehose image re-pin. A pre-paid workflow check rejects
any incomplete stack upgrade, comparing all four image revision labels against
the committed source pin. No governance image digests are edited manually.
The image workflow imports and exports a registry build cache for each component,
including intermediate Nix stages. This preserves a validated pinned toolchain
when its upstream binary-cache entry expires; the published image digest and
source-revision checks still apply.

## Leios load (`tx-firehose`)

Leios's endorser blocks only certify transactions that are already in
the mempool, and the governance drivers submit roughly one transaction
per composer tick. Without sustained load a Leios run only proves the
Dijkstra node boots and survives faults, not that Leios's throughput
mechanism does - upstream's `test_leios_blocks.py` skips itself outright
when no generator is enabled, for the same reason.

The `tx-firehose` service has **its own image**
(`components/tx-firehose/`), built from `LEIOS_NODE_REV` so the
generator, the cli it queries with and the node it submits to all come
from one commit.

It deliberately does not reuse the `gov-cli` image, even though that one
already has the same nix stage. Antithesis discovers test commands per
container by the presence of `/opt/antithesis/test/v1`, so a second
container running the `gov-cli` image became a second place the
governance drivers were scheduled - against this service's read-only
`/gov-data`, where they aborted. That failed run `37252534099`. An image
that hosts the drivers cannot be reused for a container that must not
run them.

It follows the generated genesis rather than a switch of its own:
its `/entrypoint.sh` reads `protocolVersion.major` out of
`gov-state/shelley/genesis.json` and submits only when it is `>= 12`,
idling in Conway. That is deliberate - a second env switch flipped
alongside `PROTOCOL_VERSION` could disagree with it, silently either
losing the Leios coverage or putting load on the Conway baseline.

Automatic Leios load starts around epoch 1. The entrypoint estimates the
remaining seconds once from the first relay slot and genesis, without waiting
for a governance marker. This skips load during initial registrations while
leaving almost another epoch for warm-up before normal fault injection.
Restarting after epoch 0 or explicitly setting `TX_FIREHOSE=true` skips the delay.

| Knob | Default | Effect |
|---|---|---|
| `TX_FIREHOSE` | unset | `true`/`false` forces the gate, overriding the genesis. Passed through from the environment, so `TX_FIREHOSE=false docker compose up` works locally |
| `TX_TPS` | `15` | submission rate ceiling (upstream's Leios rate) |
| `TX_INPUTS_PER_TX`, `TX_OUTPUTS_PER_TX` | `1` | tx shape |
| `TX_FEE` | `200000` | flat fee; `TxFirehose.Build.Fail` in the log means it is too low |
| `TX_MAX_CONSECUTIVE_ERRORS` | `50` | rejects tolerated before it exits and is restarted |
| `TX_FIREHOSE_LOG_SUBMITS` | unset | `true` keeps the per-tx success trace lines, which are dropped by default |

The per-tx success lines are filtered out on purpose. tx-firehose emits
one JSON trace per submitted transaction, and Antithesis explores many
timelines: run `37796283946` produced 19,319,280
`TxFirehose.Submit.Success` events and came back `Incomplete` with no
findings verdict - the same output-volume problem `generate.sh`'s
`TraceOptions` map exists to prevent. Rejects, errors and startup lines
are kept. Nothing depends on the dropped lines, since
`anytime_leios_load` proves the load ran from UTxO churn on chain rather
than from logs.

`anytime_leios_endorser` separately witnesses Leios propagation during
Antithesis exploration: after setup, a producer must acquire a nonempty
endorser block forged by another producer, matching its hash and slot.
It reads bounded tails of the tracer's JSON files through a read-only
mount and requires a fresh acquisition during a 20-second sample. This
is a Sometimes coverage property, so partitions can interrupt individual
samples; it does not assert sustained TPS, a recovery deadline or EB
certification. Both `leios` and `leios-latest` enable it through their
v12 genesis. Conway emits no SDK properties from this probe.

The isolated Leios payment drivers go further: they follow a specific signed
transaction through an EB and its certifying ranking block to an immutable
payment output. They use private payment credentials and funds, without changing
governance state or pool configuration. The Leios workflow enables an additional
human trace stream because the pinned node omits EB transaction references from
its machine format. See `PROPERTIES.md` for the evidence required and fault
handling; an ordinary-block payment does not count as certified-EB coverage.
After fault scheduling stops, a Leios-only eventual driver continues submitting
and observing these private payments for a bounded polling window derived from
the genesis immutability parameters. It uses
the same certificate and immutable-output checks, without extending global setup.
The workload checkpoints setup logs before its first broadcast so the bounded
reader follows its own payments rather than processing the entire setup history.

The Leios configurator seeds the producers' generated BLS keys and CLI-generated
proofs of possession in genesis, so initial stake snapshots already contain
voting keys. Setup verifies them before faults. This avoids several epochs of
pool-update warmup without extending global setup. Conway generation is unchanged.

Only `TX_FIREHOSE` is wired as a passthrough; the rest are read from the
environment by `/entrypoint.sh` but not listed in the service, so
changing one means editing the `tx-firehose` service's `environment:`
block. A run dispatched through moog gets the committed values either
way - moog passes no environment of its own.

Its funding key is cardonnay's second genesis UTxO key
(`genesis-utxo2`), staged by `gov-configurator` into
`/gov-data/tx-firehose/` only in Leios mode. It is pre-funded from slot
0, so no funding transaction is needed, and it keeps the generator off
the shared faucet, whose spends are serialized on a lock. Enabling
cardonnay's own `tx-generator` or `tx-centrifuge` would race it for that
same key.

Expect restarts: the generator caches its fund set at startup, so every
reorg invalidates it and it exits once `--max-consecutive-errors` is
hit. `/entrypoint.sh` restarts it with a fresh fund set and never gives
up, so that cycle is normal here.

In Conway the container still starts and idles - compose has no
conditional services, and `profiles:` is not usable because moog selects
none, so a profiled service would never start in either mode. It submits
nothing there, but it is not invisible to Conway runs: it is a container
in the topology, which is precisely how the driver-scheduling problem
above reached Conway.

## Genesis + assets (cardonnay)

`gov-configurator` runs cardonnay's `local_fast` generator in a
generation-only mode (no nodes started) to produce:

- Byron/Shelley/Alonzo/**Conway genesis with the constitutional
  committee seeded** (`committee.members`, `threshold 0.6`,
  `committeeMinSize 2`);
- the full `governance_data/` asset set — DRep keys + registration
  certs, vote-stake keys + reg + **vote-delegation** certs, CC cold/hot
  keys + **hot-key authorization** certs;
- the faucet (`genesis-utxo`) and pool cold keys.

These are distributed to the per-node config volumes and to the gov-cli
volumes (`gov-data`, `gov-state`).

## Governance operations (gov-cli drivers)

On Leios, the gov-cli entrypoint removes execute permissions from disabled
optional commands before renaming them with the `helper_disabled_` prefix. This keeps
inactive recovery commands from ending timelines. BLS registration, BLS
rotation, storage, Plutus and Dijkstra each use their own opt-in flag.
The Conway template is unchanged.

Each logical cardano-cli operation is a separate composer driver
(`components/gov-cli/composer/governance-python/`):

1. `first_setup` — submits the CC hot-key authorizations, DRep
   registrations and vote-stake delegations, waits one epoch, and also
   delegates two freshly generated vote-stake addresses to the
   always-abstain / always-no-confidence targets (auto-counted by the
   ledger, no vote tx needed). Also registers a small dedicated pool of
   fresh stake addresses used only as treasury-withdrawal
   funds-receiving targets (never anyone's deposit-return target, so
   their reward balance is unambiguously attributable — see below).
2. `parallel_driver_create_action` — submits an InfoAction.
3. `parallel_driver_vote` — casts DRep + SPO + CC votes on a pending
   action.
4. `parallel_driver_create_treasury_withdrawal` — submits a
   TreasuryWithdrawals action (small, bounded transfer amount).
5. `parallel_driver_vote_treasury_withdrawal` — casts DRep + CC votes
   (SPOs can't vote on this action type) on a pending withdrawal.
6. `anytime_treasury_withdrawal_enactment` — confirms a resolved
   withdrawal's funds-receiving reward account actually settled
   correctly (and never paid out twice - see PROPERTIES.md).
7. `parallel_driver_create_pparam_update` — submits a ParameterChange
   action, chained off the ledger's own previous-action reference, only
   ever targeting a small allowlist of parameters confirmed safe to
   toggle repeatedly.
8. `parallel_driver_vote_pparam_update` — casts DRep + CC votes (SPO
   eligibility on ParameterChange depends on whether the targeted
   parameters fall in Conway's security-relevant group; the allowlist
   here deliberately doesn't, and a real ledger rejection confirmed SPO
   votes are unconditionally disallowed for it) on a pending pparam
   update.
9. `anytime_pparam_update_enactment` — confirms whether a resolved
   pparam update actually changed the targeted protocol parameter.
10. Remaining `anytime_` / `eventually_` / `finally_` validators.

InfoActions never enact, so the create/vote workload is unbounded and
chain state never drifts — ideal under continuous fault injection.
Treasury withdrawals are the opposite on purpose: they DO ratify and
enact once approved, exercising the enactment/treasury-debit path the
InfoAction workload skips, kept safe by a small (1-5 ADA) transfer
amount per action. ParameterChange actions similarly enact, exercising
the protocol-parameter-update path instead - a genuinely different
enactment mechanism (the ledger's live parameter set, not a one-off
balance transfer), kept safe by a small allowlist of parameters
confirmed not to affect fee/size math or this testnet's own hardcoded
genesis assumptions.

The drivers use the standalone `cardano-clusterlib` library.

See [`PROPERTIES.md`](PROPERTIES.md) for every assertion these drivers
emit and what it means - the reference for "what's actually tested" and
which failures represent real invariant violations versus coverage gaps.

## Validation status

Syntax-checked only in this environment (no cardano-cli / cardonnay /
node runtime available). Before a paid Antithesis run, validate in
order:

1. `docker compose build` (builds gov-configurator + gov-cli).
2. `docker compose up gov-configurator` — confirm genesis +
   `governance_data` land in the volumes.
3. `docker compose up p1 p2 p3 relay1` — **confirm pool-only liveness**
   (the chain produces blocks with no BFT node; `cardano-cli query tip`
   advances). This is the #1 assumption to verify. Fallback if it
   stalls: add a genesis-delegate (BFT) producer.
4. `docker compose exec gov-cli python3 /opt/antithesis/test/v1/governance/first_setup.py`
   then the create/vote drivers; check `cardano-cli conway query
   gov-state` shows proposals with DRep/SPO/CC votes.
5. Wire the published image digests and run a 1h Antithesis validation.
