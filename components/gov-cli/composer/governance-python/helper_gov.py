#!/usr/bin/env python3
"""helper_gov.py — shared cardano governance helpers (Python).

`helper_`-prefixed: ignored by the Antithesis composer scheduler.
Wraps the standalone `cardano-clusterlib` library (which itself wraps
cardano-cli) — NOT the cardano-node-tests harness. The governance
assets are produced by the gov-configurator (cardonnay's local_fast
genesis + governance_data) and mounted at $GOV; the cluster's network
parameters come from the genesis state dir at $GOV_STATE_DIR.
"""

from __future__ import annotations

import collections.abc as cabc
import contextlib
import fcntl
import json
import os
import pathlib
import subprocess
import time
import typing as tp

from cardano_clusterlib import clusterlib

GOV = pathlib.Path(os.environ.get("GOV", "/gov-data"))
# State dir holding shelley/genesis.json so clusterlib can read the
# network magic / slot params. Populated by the gov-configurator.
GOV_STATE_DIR = pathlib.Path(os.environ.get("GOV_STATE_DIR", "/gov-state"))
SOCKET = os.environ.get("CARDANO_NODE_SOCKET_PATH", "/state/node.socket")
WORK = pathlib.Path(os.environ.get("WORK", "/work"))
NUM_DREPS = int(os.environ.get("NUM_DREPS", "5"))
NUM_CC = int(os.environ.get("NUM_CC", "5"))
NUM_POOLS = int(os.environ.get("NUM_POOLS", "2"))
# "conway" (default, Praos) or "dijkstra" (Leios) - cardano_clusterlib's
# consts.CommandEras defines both.
GOV_COMMAND_ERA = os.environ.get("GOV_COMMAND_ERA", "conway")

GD = GOV / "governance_data"
STATE_DIR = GOV / "state"
SETUP_MARKER = STATE_DIR / "setup_done"
SPECIAL_DREPS_MARKER = STATE_DIR / "special_dreps_setup_done"
SPECIAL_DREPS_DIR = GOV / "special_dreps"
TREASURY_RECV_MARKER = STATE_DIR / "treasury_recv_pool_registered"
TREASURY_RECV_DIR = GOV / "treasury_recv"
FAUCET_LOCK = STATE_DIR / "faucet.lock"
PAYMENT_POOL = GOV / "payment_pool"
NUM_PAYMENT_ADDRS = int(os.environ.get("NUM_PAYMENT_ADDRS", "20"))
PAYMENT_ADDR_FUND = int(os.environ.get("PAYMENT_ADDR_FUND", "10000000000"))  # 10k ADA

# Perturbation-witness state. The anytime_chain_progress probe writes a
# verdict here ("stalled <epoch>" / "producing <epoch>") each time it
# samples block production; the create/vote drivers read it to assert
# that a governance op landed while the chain was degraded.
CHAIN_VERDICT = STATE_DIR / "chain_verdict"

# One recv_{idx}.json per treasury_recv{idx} currently claimed as a
# treasury withdrawal's funds-receiving target - see claim_recv_slot.
PENDING_TREASURY_WITHDRAWALS_DIR = STATE_DIR / "pending_treasury_withdrawals"

# One {txid}_{ix}.json per ParameterChange action this workload has
# submitted and not yet resolved - see record_pending_pparam_update.
PENDING_PPARAM_UPDATES_DIR = STATE_DIR / "pending_pparam_updates"

ANCHOR_URL = "http://localhost:8080/governance.json"
ANCHOR_TEXT = '{"body":{"title":"antithesis governance workload"}}'

# ParameterChange targets: (protocol-params JSON key, cardano-cli flag,
# [value_a, value_b]). Confirmed safe to toggle repeatedly - neither
# affects fee/size math other drivers rely on, nor anything this
# testnet's own genesis/config hardcodes (epoch length, security param -
# those aren't governance-updatable pparams at all).
PPARAM_ALLOWLIST = [
    ("minPoolCost", "--min-pool-cost", [0, 340_000_000]),
    ("poolRetireMaxEpoch", "--pool-retirement-epoch-interval", [19, 30]),
]

# Special-DRep targets set up by first_setup.py's _setup_special_dreps and
# checked never to drift by anytime_govstate_invariant.py. Each entry is
# (name, vote-delegation-cert kwargs, expected ledger vote_delegation tag).
SPECIAL_DREP_TARGETS = [
    ("always_abstain", {"always_abstain": True}, "alwaysAbstain"),
    ("always_no_confidence", {"always_no_confidence": True}, "alwaysNoConfidence"),
]

# One entry of a vote driver's voter roster:
# (kind, clusterlib create_fn, that fn's vkey kwarg name, vkey_file, skey_file).
Voter = tuple[str, cabc.Callable[..., tp.Any], str, pathlib.Path, pathlib.Path]

# try_acquire_payment_addr's result: the address plus the open lock handle to
# release, or (None, None) when the address is already locked or missing.
PaymentAddrLock = tuple[clusterlib.AddressRecord | None, tp.IO[str] | None]


def ensure_dirs() -> None:
    for d in (WORK, STATE_DIR, PENDING_TREASURY_WITHDRAWALS_DIR, PENDING_PPARAM_UPDATES_DIR):
        d.mkdir(parents=True, exist_ok=True)


def make_cluster() -> clusterlib.ClusterLib:
    return clusterlib.ClusterLib(
        state_dir=str(GOV_STATE_DIR),
        socket_path=SOCKET,
        command_era=GOV_COMMAND_ERA,
    )


def faucet() -> clusterlib.AddressRecord:
    addr = (GOV / "faucet" / "genesis-utxo.addr").read_text().strip()
    return clusterlib.AddressRecord(
        address=addr,
        vkey_file=GOV / "faucet" / "genesis-utxo.vkey",
        skey_file=GOV / "faucet" / "genesis-utxo.skey",
    )


def wait_for_node(cluster: clusterlib.ClusterLib, tries: int = 150) -> bool:
    """Block until the node answers a tip query past slot 0."""
    for _ in range(tries):
        try:
            if cluster.g_query.get_slot_no() > 0:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


def current_epoch(cluster: clusterlib.ClusterLib) -> int:
    return cluster.g_query.get_epoch()


def wait_for_epoch(cluster: clusterlib.ClusterLib, target: int, max_seconds: int = 600) -> bool:
    waited = 0
    while waited < max_seconds:
        delay = 5
        try:
            if GOV_COMMAND_ERA == "dijkstra":
                tip = cluster.g_query.get_tip()
                if tip["epoch"] >= target:
                    return True
                # First setup runs alone. Avoid repeatedly starting a CLI
                # process when the next epoch is still many minutes away.
                seconds = int(tip["slotsToEpochEnd"] * cluster.slot_length)
                delay = min(max_seconds - waited, max(5, min(60, seconds)))
            elif cluster.g_query.get_epoch() >= target:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(delay)
        waited += delay
    return False


@contextlib.contextmanager
def faucet_lock(timeout: int = 120) -> cabc.Iterator[None]:
    """Serialize faucet spends — concurrent build_tx calls would
    otherwise select the same UTxO and conflict."""
    ensure_dirs()
    fh = FAUCET_LOCK.open("w")
    locked = False
    try:
        for _ in range(timeout):
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                time.sleep(1)
        if not locked:
            msg = "faucet lock timeout"
            raise TimeoutError(msg)
        yield
    finally:
        if locked:
            fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def try_acquire_payment_addr(idx: int) -> PaymentAddrLock:
    """Non-blocking lock on pool address idx.
    Returns (AddressRecord, lock_fh) on success, (None, None) if in use or missing."""
    addr_path = PAYMENT_POOL / f"addr_{idx}.addr"
    vkey_path = PAYMENT_POOL / f"addr_{idx}.vkey"
    skey_path = PAYMENT_POOL / f"addr_{idx}.skey"
    lock_path = PAYMENT_POOL / f"addr_{idx}.lock"

    if not addr_path.exists():
        return None, None

    fh = lock_path.open("w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None, None

    rec = clusterlib.AddressRecord(
        address=addr_path.read_text().strip(),
        vkey_file=vkey_path,
        skey_file=skey_path,
    )
    return rec, fh


def release_payment_addr(fh: tp.IO[str] | None) -> None:
    if fh is None:
        return
    try:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()
    except Exception:  # noqa: BLE001
        pass


# --- Funds-receiving slot coordination for treasury withdrawals ------
#
# A treasury withdrawal pays out to its funds-receiving stake credential's
# *reward account*, not a UTxO, so confirming a withdrawal actually paid
# out means comparing that address's reward balance before and after -
# across ticks, i.e. across separate processes. At most one pending
# withdrawal is ever attached to a given TREASURY_RECV_DIR/treasury_recv{i}
# address at a time (enforced by the O_EXCL claim below), so any balance
# change observed while a claim is outstanding can only be that one
# withdrawal - see anytime_treasury_withdrawal_enactment.py.
#
# This pool is deliberately separate from vote_stake_addr{i} (used
# elsewhere as a deposit-return target, by both parallel_driver_create_
# action.py and this workload's own deposit-return picks): a deposit
# refund lands on a stake credential's reward account exactly like a
# withdrawal payout does, so reusing a deposit-return address here would
# let an unrelated refund inflate an in-flight claim's observed delta and
# trip a false treasury_withdrawal_no_overpay failure. treasury_recv{i}
# addresses are registered once by first_setup.py and never referenced
# as anyone's deposit-return target, so nothing but a withdrawal this
# workload is tracking can ever move their balance.


def claim_recv_slot(idx: int, pre_balance: int, claimed_epoch: int) -> bool:
    """Atomically reserve treasury_recv{idx} as the funds-receiving
    target for one pending treasury withdrawal. O_EXCL makes the claim
    itself race-safe across concurrent driver ticks. False if idx is
    already claimed."""
    ensure_dirs()
    path = PENDING_TREASURY_WITHDRAWALS_DIR / f"recv_{idx}.json"
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps({"claimed_epoch": claimed_epoch, "pre_balance": pre_balance}))
    return True


def complete_recv_slot(idx: int, **fields: tp.Any) -> None:
    """Atomically update a claim while holding helper_treasury.receiver_lock(idx).

    In particular, persist txid/ix before broadcasting a signed transaction.
    """
    path = PENDING_TREASURY_WITHDRAWALS_DIR / f"recv_{idx}.json"
    try:
        record = json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        record = {}
    record.update(fields)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record))
    temporary.replace(path)


def release_recv_slot(idx: int) -> None:
    path = PENDING_TREASURY_WITHDRAWALS_DIR / f"recv_{idx}.json"
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def pending_recv_slots() -> list[tuple[int, dict]]:
    """[(idx, record)] for every currently-claimed funds-receiving slot."""
    out: list[tuple[int, dict]] = []
    if not PENDING_TREASURY_WITHDRAWALS_DIR.exists():
        return out
    for p in sorted(PENDING_TREASURY_WITHDRAWALS_DIR.glob("recv_*.json")):
        try:
            idx = int(p.stem.split("_", 1)[1])
            out.append((idx, json.loads(p.read_text())))
        except Exception:  # noqa: BLE001
            continue
    return out


# --- Pending ParameterChange tracking ---------------------------------
#
# Unlike a treasury withdrawal (which claims one of a small, shared pool
# of funds-receiving addresses), a ParameterChange action doesn't
# contend for any limited resource - each submitted action just needs
# its own tracking record so the enactment checker can later diff the
# specific protocol parameter it targeted. Keyed by txid#ix, so no
# claim/lock semantics are needed here (contrast claim_recv_slot above).


def record_pending_pparam_update(txid: str, ix: int, param_key: str, expected_value: int) -> None:
    ensure_dirs()
    path = PENDING_PPARAM_UPDATES_DIR / f"{txid}_{ix}.json"
    path.write_text(json.dumps({"param_key": param_key, "expected_value": expected_value}))


def pending_pparam_updates() -> list[tuple[str, int, dict]]:
    """[(txid, ix, record)] for every currently-tracked ParameterChange submission."""
    out: list[tuple[str, int, dict]] = []
    if not PENDING_PPARAM_UPDATES_DIR.exists():
        return out
    for p in sorted(PENDING_PPARAM_UPDATES_DIR.glob("*.json")):
        try:
            txid, ix_str = p.stem.rsplit("_", 1)
            out.append((txid, int(ix_str), json.loads(p.read_text())))
        except Exception:  # noqa: BLE001
            continue
    return out


def remove_pending_pparam_update(txid: str, ix: int) -> None:
    path = PENDING_PPARAM_UPDATES_DIR / f"{txid}_{ix}.json"
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def build_sign_submit(
    cluster: clusterlib.ClusterLib,
    name: str,
    *,
    certificate_files: cabc.Sequence[pathlib.Path] = (),
    proposal_files: cabc.Sequence[pathlib.Path] = (),
    vote_files: cabc.Sequence[pathlib.Path] = (),
    signing_key_files: cabc.Sequence[pathlib.Path] = (),
    txouts: cabc.Sequence[clusterlib.TxOut] = (),
    src_addr: clusterlib.AddressRecord | None = None,
    invalid_hereafter: int | None = None,
    before_submit: cabc.Callable[[str], None] | None = None,
    treasury_donation: int | None = None,
    deposit: int | None = None,
    submission_file: pathlib.Path | None = None,
    wait_for_confirmation: bool = True,
) -> str:
    """Build, sign, submit. Returns txid.

    If src_addr is provided it is used as the source/change address (caller
    holds the per-address lock). Otherwise the shared faucet is used and
    serialized on the faucet lock.
    before_submit can journal the signed transaction id before any broadcast;
    invalid_hereafter bounds how long an uncertain submission can still land.
    deposit can override the certificate-derived total when a caller needs to
    specify a protocol deposit explicitly.
    submission_file retains the exact signed bytes before journalling so setup
    can safely rebroadcast an interrupted submission, including after a restart.
    wait_for_confirmation=False returns after the node's submission response;
    the caller must establish inclusion separately. Existing callers retain
    clusterlib's confirmation wait by default.
    """
    fa = src_addr if src_addr is not None else faucet()
    lock_ctx = contextlib.nullcontext() if src_addr is not None else faucet_lock()
    all_signing = [*signing_key_files, fa.skey_file]
    tx_files = clusterlib.TxFiles(
        certificate_files=certificate_files,
        proposal_files=proposal_files,
        vote_files=vote_files,
        signing_key_files=all_signing,
    )
    with lock_ctx:
        out = cluster.g_transaction.build_tx(
            src_address=fa.address,
            tx_name=name,
            tx_files=tx_files,
            txouts=txouts,
            change_address=fa.address,
            witness_override=len(all_signing),
            destination_dir=str(WORK),
            **({"invalid_hereafter": invalid_hereafter} if invalid_hereafter is not None else {}),
            **({"treasury_donation": treasury_donation} if treasury_donation is not None else {}),
            **({"deposit": deposit} if deposit is not None else {}),
        )
        signed = cluster.g_transaction.sign_tx(
            tx_body_file=out.out_file,
            signing_key_files=all_signing,
            tx_name=name,
            destination_dir=str(WORK),
        )
        txid = cluster.g_transaction.get_txid(tx_body_file=out.out_file)
        if submission_file is not None:
            temporary = submission_file.with_suffix(".tmp")
            temporary.write_bytes(pathlib.Path(signed).read_bytes())
            temporary.replace(submission_file)
        # Treasury callers journal the exact action id before broadcasting. A
        # process killed during submission must not lose a possibly accepted tx.
        if before_submit is not None:
            before_submit(txid)
        if wait_for_confirmation:
            cluster.g_transaction.submit_tx(tx_file=signed, txins=out.txins)
        else:
            cluster.g_transaction.submit_tx_bare(tx_file=signed)
    return txid


def lookup_proposal(gov_state: dict, action_txid: str) -> dict | None:
    for prop in gov_state.get("proposals", []) or []:
        if prop.get("actionId", {}).get("txId") == action_txid:
            return prop
    return None


# Gov-state uses ledger constructor names. Only yes and no have a Vote prefix.
LEDGER_VOTES = {"yes": "VoteYes", "no": "VoteNo", "abstain": "Abstain"}


def vote_counts(prop: dict) -> tuple[int, int, int]:
    """(drep, spo, cc) vote counts recorded on a gov-state proposal dict."""
    return (
        len(prop.get("dRepVotes") or {}),
        len(prop.get("stakePoolVotes") or {}),
        len(prop.get("committeeVotes") or {}),
    )


def count_active_committee_members(cluster: clusterlib.ClusterLib) -> int:
    """Active (authorized) constitutional-committee member count, from
    committee-state. Raises on query failure - callers decide how to
    handle that (see first_setup.py / anytime_govstate_invariant.py, which
    each swallow it differently)."""
    cs = cluster.g_query.get_committee_state()
    members = (cs or {}).get("committee", {}) or {}
    return sum(1 for m in members.values() if (m or {}).get("status") == "Active")


def check_vote_delegation(
    cluster: clusterlib.ClusterLib, addr: str, expected: str
) -> tuple[bool, str | None]:
    """Query stake_addr_info for addr; return (matches_expected, actual)."""
    info = cluster.g_query.get_stake_addr_info(addr)
    return info.vote_delegation == expected, info.vote_delegation


def unique_token() -> str:
    """A unique-enough tx-name suffix: RNG value + pid."""
    return f"{antithesis_rng()}_{os.getpid()}"


# --- Action selection: the chain IS the queue (mirrors helper_gov.sh) -
#
# Rather than maintaining a local created/rejected ledger (which a
# transient fault could corrupt into permanently dropping a still-live
# action), the vote driver reads the live set of governance actions
# straight from the node via an N2C gov-state query. relay1 is
# fault-excluded and a LocalStateQuery returns the last settled ledger
# state, so this answers correctly even while block production is
# stalled. An action leaves the set only when the LEDGER expires or
# enacts it — there is no local "retire", so a transient submit/lock
# failure is self-healing (the action reappears next tick).


def live_info_actions(cluster: clusterlib.ClusterLib, *, strict: bool = False) -> list[dict]:
    """Return the current InfoAction proposals (each a full gov-state
    proposal). The legacy default absorbs unavailable queries. strict=True
    propagates unknown state and excludes proposals past their voting epoch.
    """
    try:
        state = cluster.g_query.get_gov_state()
        proposals = state.get("proposals") if isinstance(state, dict) else None
        if not isinstance(proposals, list):
            msg = "InfoAction query did not return a proposals list"
            raise TypeError(msg)
        epoch = cluster.g_query.get_tip()["epoch"] if strict else None
        if strict and type(epoch) is not int:
            msg = "InfoAction query did not return a current epoch"
            raise TypeError(msg)
        return [
            p
            for p in proposals
            if p.get("proposalProcedure", {}).get("govAction", {}).get("tag") == "InfoAction"
            and (epoch is None or p["expiresAfter"] >= epoch)
        ]
    except Exception:
        if strict:
            raise
        return []


def live_treasury_withdrawal_actions(cluster: clusterlib.ClusterLib) -> list[dict]:
    """Return the current TreasuryWithdrawals proposals (each a full
    gov-state proposal). Empty list if none or if the node can't be
    reached. Mirrors live_info_actions - unlike InfoActions, these
    actions leave the set once ratified+enacted, not just on expiry."""
    try:
        proposals = cluster.g_query.get_gov_state().get("proposals", []) or []
        return [
            p
            for p in proposals
            if p.get("proposalProcedure", {}).get("govAction", {}).get("tag")
            == "TreasuryWithdrawals"
        ]
    except Exception:  # noqa: BLE001
        return []


def live_pparam_update_actions(cluster: clusterlib.ClusterLib) -> list[dict]:
    """Return the current ParameterChange proposals (each a full gov-state
    proposal). Empty list if none or if the node can't be reached. Mirrors
    live_treasury_withdrawal_actions - these actions leave the set once
    ratified+enacted, not just on expiry."""
    try:
        proposals = cluster.g_query.get_gov_state().get("proposals", []) or []
        return [
            p
            for p in proposals
            if p.get("proposalProcedure", {}).get("govAction", {}).get("tag") == "ParameterChange"
        ]
    except Exception:  # noqa: BLE001
        return []


def get_prev_pparam_action(cluster: clusterlib.ClusterLib) -> tuple[str, int]:
    """(txid, ix) of the most recent ParameterChange action the ledger
    knows about - every new proposal must chain off this one via
    --prev-governance-action-tx-id/--prev-governance-action-index, or the
    ledger rejects it outright. ("", -1) if none yet (first ever
    ParameterChange action in this testnet's lifetime)."""
    gov_state = cluster.g_query.get_gov_state()
    prev = ((gov_state.get("nextRatifyState") or {}).get("nextEnactState") or {}).get(
        "prevGovActionIds", {}
    ).get("PParamUpdate") or {}
    txid = prev.get("txId") or ""
    ix = prev.get("govActionIx")
    return txid, -1 if ix is None else ix


# --- Antithesis RNG (mirrors antithesis_rng / rng_mod in bash) -------


def antithesis_rng() -> int:
    """A random non-negative integer, steered by the Antithesis
    hypervisor when `antithesis_random` is present, otherwise from
    /dev/urandom. Every random choice the vote driver makes flows
    through here so the test surface is handed to Antithesis."""
    try:
        out = subprocess.run(
            ["antithesis_random"],
            capture_output=True,
            timeout=2,
            check=False,
        ).stdout.decode("ascii", "ignore")
        digits = "".join(c for c in out if c.isdigit())
        if digits:
            return int(digits)
    except Exception:  # noqa: BLE001
        pass
    return int.from_bytes(os.urandom(4), "big")


def rng_mod(n: int) -> int:
    """An index in [0, n) from antithesis_rng."""
    if n <= 0:
        return 0
    return antithesis_rng() % n


# --- Perturbation witness (mirrors helper_gov.sh) --------------------


def set_chain_verdict(kind: str, slot: int = 0) -> None:
    """Publish the latest chain-progress verdict: "<kind> <slot>"."""
    ensure_dirs()
    with contextlib.suppress(Exception):
        CHAIN_VERDICT.write_text(f"{kind} {slot}\n", encoding="utf-8")


def recent_stall(cluster: clusterlib.ClusterLib | None = None, within_slots: int = 450) -> bool:
    """True if the most recent chain sample was a stall within within_slots slots.

    450 slots ≈ 90 seconds at 0.2 s/slot. Uses slot numbers (virtual time)
    rather than wall-clock time so behaviour is deterministic under Antithesis.
    """
    if not CHAIN_VERDICT.exists():
        return False
    try:
        parts = CHAIN_VERDICT.read_text(encoding="utf-8").split()
    except Exception:  # noqa: BLE001
        return False
    if len(parts) < 2 or parts[0] != "stalled":
        return False
    try:
        stall_slot = int(parts[1])
    except ValueError:
        return False
    if stall_slot == 0 or cluster is None:
        return True
    try:
        return (cluster.g_query.get_slot_no() - stall_slot) <= within_slots
    except Exception:  # noqa: BLE001
        return True
