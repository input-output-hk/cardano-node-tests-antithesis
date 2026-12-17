# cardano-node-tests-antithesis

Antithesis fault-injection testnets for cardano-node. `README.md` and
`testnets/cardano_node_governance/README.md` cover architecture and the drivers;
`testnets/cardano_node_governance/PROPERTIES.md` is the reference for what is actually tested.

## Drivers (`components/gov-cli/composer/governance-python/`)

- Keep workloads as isolated as possible: own funds and credentials, minimal shared state,
  and no dependency on another workload's execution order. Global parameter changes need a
  dedicated scenario rather than being mixed into independent workloads.
- Filename prefixes are load-bearing. `first_`, `parallel_driver_`, `anytime_`, `eventually_`,
  `finally_` are scheduled; `helper_` is ignored. A wrong prefix drops the entire workload.
- Keep exactly one `first_` command per template: composer selects one, not all of them.
  Invoke optional preparation through unscheduled helpers from `first_setup.py`.
- End every driver with `sdk.run_driver(...)`. Never hand-roll try/except/exit.
- Failure is signalled by assertions, not exit codes. Only `first_setup.py` returns 1.
- No `time.time()` — it isn't virtualised. Use loop counters and slot numbers.
- Randomness goes through `helper_gov.rng_mod()`, never `random.*`.
- Parallel drivers share the `gov-data` volume; new shared state needs an `fcntl` lock or a claim
  slot (see `faucet_lock`, `claim_recv_slot`).
- Broad `except Exception:  # noqa: BLE001` is intentional — a node failing mid-fault is absorbed.
- New or renamed assertion ids go in `PROPERTIES.md`.

## Images and config

- A change under `components/gov-cli/**` or `components/gov-configurator/**` rebuilds and re-pins
  the image automatically, but only when pushed to `main`. Don't hand-edit the digests.
- `docker-compose.yaml`'s literal `${VAR:-default}` text is load-bearing — the Leios workflow
  `sed`s it. Reflowing that file breaks mode selection silently.
- `SECURITY_PARAM` (k) is written only in `docker-compose.yaml`; `generate.sh` requires it and
  derives `epochLength` as 100·k. Changing k still cascades by hand to `first_setup.py`'s
  `wait_for_epoch` timeout, `DURATION`, and the job's `timeout-minutes`.
- Other constants (network magic, pool count) are still duplicated across `generate.sh`, the
  Dockerfile `ENV` blocks, `helper_gov.py` and `docker-compose.yaml` (which wins). Grep for all
  sites before changing one.

## Working here

- Nothing runs on `pull_request`. Run the `code-reviewer` agent on a diff before pushing.
- `cluster fork depth < k` comes from the prebuilt tracer-sidecar image, not this repo.

## Codex

- Project instructions live here; the reviewer is in `.codex/agents/code-reviewer.toml` and
  local validation is available as `$validate-testnet` in `.agents/skills/validate-testnet/`.
- `.codex/hooks.json` formats governance Python drivers after `apply_patch` edits, using
  installed Ruff or `nix shell nixpkgs#ruff`. Review and trust the hook in Codex when prompted.
- After editing drivers through shell commands, run `ruff format` (or the Nix equivalent)
  on the changed files yourself; the edit hook only receives `apply_patch` changes.
