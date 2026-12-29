#!/usr/bin/env python3
"""first_setup.py — one-shot governance setup phase (Python).

`first_` runs after setup_complete, before any driver, with NO fault
injection. Brings the committee + DReps on-chain so the create/vote
drivers have real voters. Submits cardonnay's pre-generated certs via
cardano-clusterlib: CC hot-key authorizations, DRep registrations, and
vote-stake registration + delegation (funding each vote-stake address),
then waits one epoch for the DRep stake distribution to go live.

Also delegates two freshly generated vote-stake addresses to the
Conway ledger's predefined always-abstain / always-no-confidence
targets (as opposed to a real registered DRep, which is all the main
registration tx delegates). That stake then auto-counts in
ratification tallies with no vote transaction ever cast on its behalf,
exercising a ledger code path the create/vote drivers never touch.
This used to be a separate first_setup_special_dreps.py script that
polled for this script's SETUP_MARKER with its own 30-minute timeout —
since it shares the same faucet and can't run before this script's own
registration tx, the two clocks raced under load and it was folded in
here instead.

Also registers a small dedicated pool of fresh stake addresses
(treasury_recv{i}) used only as treasury-withdrawal funds-receiving
targets by parallel_driver_create_treasury_withdrawal.py - kept separate
from vote_stake_addr{i} (already a deposit-return sink elsewhere) so a
withdrawal's reward-balance delta can be attributed unambiguously. The
same faucet-race reasoning as above is why this lives here instead of
its own first_ script.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import pathlib
import sys
import time

import helper_dijkstra as dijkstra
import helper_gov as g
import helper_leios_bls as bls
import helper_leios_bls_rotation as bls_rotation
import helper_leios_plutus as plutus
import helper_leios_storage_setup as storage_setup
import helper_sdk as sdk
import helper_treasury as treasury
import helper_treasury_recovery as treasury_recovery
import parallel_driver_create_treasury_withdrawal as treasury_creator
import parallel_driver_vote_treasury_withdrawal as treasury_voter
from cardano_clusterlib import clusterlib

DREP_DELEGATED = 500_000_000_000
SPECIAL_DELEGATED = DREP_DELEGATED
# A lagging Leios relay exhausted clusterlib's 20 attempts in about 10 minutes.
# Allow 15 minutes of polling even when slots stall, with a final read-only check.
PAYMENT_POLL_SECONDS = 5
PAYMENT_POLLS = 900 // PAYMENT_POLL_SECONDS
PAYMENT_RETRY_POLLS = 30 // PAYMENT_POLL_SECONDS


def _leios_public_key(params: dict) -> str | None:
    return bls.public_key(params)


def _rotation_pool_registration() -> tuple[list[pathlib.Path], list[pathlib.Path]]:
    if not bls_rotation.enabled():
        return [], []
    pool = g.GOV / "pools" / "node-pool1"
    return [pool / "register.cert"], [pool / "owner-stake.skey", pool / "cold.skey"]


def _rotation_pool_id(cluster: clusterlib.ClusterLib, pool: pathlib.Path) -> str:
    return (
        cluster.cli(
            [
                "stake-pool",
                "id",
                "--cold-verification-key-file",
                str(pool / "cold.vkey"),
                "--output-format",
                "hex",
            ]
        )
        .stdout.decode("utf-8")
        .strip()
    )


def _rotation_pool_is_registered(cluster: clusterlib.ClusterLib, pool: pathlib.Path) -> bool:
    pool_id = _rotation_pool_id(cluster, pool)
    active_key = bls_rotation._active_pool_key(cluster.g_query.get_ledger_state(), pool_id)
    return active_key == bls_rotation._key_hex(pool / "bls.vkey")


def _rotation_owner_stake_setup(cluster: clusterlib.ClusterLib) -> bool:
    if not bls_rotation.enabled():
        return True

    pool = g.GOV / "pools" / "node-pool1"
    directory = bls_rotation.ROOT / "owner-stake"
    directory.mkdir(parents=True, exist_ok=True)
    address_path = directory / "owner-payment.addr"
    vkey_path = directory / "owner-payment.vkey"
    skey_path = directory / "owner-payment.skey"
    key_files = (address_path, vkey_path, skey_path)
    present = [path.exists() for path in key_files]
    if all(present):
        owner_address = clusterlib.AddressRecord(
            address=address_path.read_text().strip(),
            vkey_file=vkey_path,
            skey_file=skey_path,
        )
    elif any(present):
        msg = "incomplete persisted p1 owner funding credentials"
        raise RuntimeError(msg)
    else:
        owner_address = cluster.g_address.gen_payment_addr_and_keys(
            name="owner-payment",
            stake_vkey_file=pool / "owner-stake.vkey",
            destination_dir=directory,
        )
        address_path.write_text(owner_address.address + "\n")

    stake_name = "owner-stake-credential"
    stake_address_path = directory / f"{stake_name}_stake.addr"
    if stake_address_path.exists():
        stake_address = stake_address_path.read_text().strip()
    else:
        stake_address = cluster.g_stake_address.gen_stake_addr(
            addr_name=stake_name,
            stake_vkey_file=pool / "owner-stake.vkey",
            destination_dir=directory,
        )
    stake_info = cluster.g_query.get_stake_addr_info(stake_address)
    address_deposit = cluster.g_query.get_address_deposit()
    pool_id = _rotation_pool_id(cluster, pool)
    pool_id_bech32 = cluster.g_stake_pool.get_stake_pool_id(cold_vkey_file=pool / "cold.vkey")
    parameters = bls_rotation._pool_params(pool_id)

    needs_registration = stake_info.registration_deposit < 0
    needs_delegation = (
        stake_info.delegation != pool_id_bech32 and stake_info.delegation_hex != pool_id
    )
    certificate_files: list[pathlib.Path] = []
    if needs_registration:
        certificate = directory / f"{stake_name}_stake_reg.cert"
        if not certificate.exists():
            certificate = cluster.g_stake_address.gen_stake_addr_registration_cert(
                addr_name=stake_name,
                deposit_amt=address_deposit,
                stake_vkey_file=pool / "owner-stake.vkey",
                destination_dir=directory,
            )
        certificate_files.append(certificate)
    if needs_delegation:
        certificate = directory / f"{stake_name}_stake_deleg.cert"
        if not certificate.exists():
            certificate = cluster.g_stake_address.gen_stake_addr_delegation_cert(
                addr_name=stake_name,
                stake_vkey_file=pool / "owner-stake.vkey",
                stake_pool_id=pool_id_bech32,
                destination_dir=directory,
            )
        certificate_files.append(certificate)

    target_balance = int(parameters["pledge"])
    if needs_registration:
        target_balance += address_deposit
    if certificate_files:
        target_balance += 10_000_000
    utxos = [
        utxo
        for utxo in cluster.g_query.get_utxo(address=owner_address.address)
        if utxo.coin == "lovelace"
    ]
    balance = sum(utxo.amount for utxo in utxos)
    if balance < target_balance:
        funding_file = directory / "funding.signed"
        if funding_file.exists() and not utxos:
            cluster.g_transaction.submit_tx_bare(tx_file=funding_file)
            for _ in range(60):
                time.sleep(2)
                utxos = [
                    utxo
                    for utxo in cluster.g_query.get_utxo(address=owner_address.address)
                    if utxo.coin == "lovelace"
                ]
                balance = sum(utxo.amount for utxo in utxos)
                if balance >= target_balance:
                    break
            else:
                msg = "timed out waiting for p1 owner pledge funding"
                raise TimeoutError(msg)
        else:
            g.build_sign_submit(
                cluster,
                "setup_fund_p1_owner_stake",
                txouts=[
                    clusterlib.TxOut(
                        address=owner_address.address,
                        amount=target_balance - balance,
                    )
                ],
                submission_file=funding_file,
            )

    owner_stake_key = pool / "owner-stake.skey"
    if certificate_files:
        g.build_sign_submit(
            cluster,
            "setup_register_p1_owner_stake",
            certificate_files=certificate_files,
            signing_key_files=[owner_stake_key],
            src_addr=owner_address,
            submission_file=directory / "owner-stake.signed",
        )
    return True


def _leios_pool_keys(cluster: clusterlib.ClusterLib, *, confirm: bool = False) -> bool:
    """Verify the producer voting keys before and after governance registration.

    The rotation scenario deliberately registers p1 on-chain before faults;
    every other Leios run continues to verify the genesis registrations.
    """
    genesis = json.loads((g.GOV_STATE_DIR / "shelley/genesis.json").read_text())
    if int(genesis["protocolParams"]["protocolVersion"]["major"]) < 12:
        return True
    try:
        for index in range(1, g.NUM_POOLS + 1):
            if index == 1 and bls_rotation.enabled():
                continue
            pool = g.GOV / "pools" / f"node-pool{index}"
            vkey = bytes.fromhex(json.loads((pool / "bls.vkey").read_text())["cborHex"])
            if len(vkey) != 98 or vkey[:2] != bytes.fromhex("5860"):
                msg = "unsupported BLS verification-key encoding"
                raise ValueError(msg)
            pool_id = cluster.g_stake_pool.get_stake_pool_id(cold_vkey_file=pool / "cold.vkey")
            info = cluster.g_query.get_pool_state(pool_id)
            params = info.pool_params
            if not params:
                # The stable clusterlib parser predates the new direct pool-state
                # layout. Conway keeps that library; query the Leios JSON explicitly.
                raw = json.loads(
                    cluster.g_query.query_cli(["pool-state", "--stake-pool-id", pool_id])
                )
                if not isinstance(raw, dict) or len(raw) != 1:
                    msg = "unexpected Leios pool-state response"
                    raise ValueError(msg)
                params = next(iter(raw.values()))
            if _leios_public_key(params) != vkey[2:].hex():
                msg = f"pool {index} voting key was not seeded in genesis"
                raise ValueError(msg)
        sdk.sometimes(True, "leios_pool_keys_active" if confirm else "leios_pool_keys_seeded")
    except Exception as exc:  # noqa: BLE001
        print(f"Leios voting-key setup failed: {exc}", file=sys.stderr)
        sdk.unreachable("leios_pool_keys_setup_failed")
        return False
    return True


def _setup_special_dreps(cluster: clusterlib.ClusterLib) -> dict[str, str]:
    """One-shot always-abstain / always-no-confidence vote-stake delegation.

    Returns the {name: address} map for later delegation confirmation, or
    {} if setup was already done or the registration tx failed.
    """
    sdk.reachable("special_dreps_setup entered")

    if g.SPECIAL_DREPS_MARKER.exists():
        sdk.sometimes(True, "special_dreps_setup_already_done")
        return {}

    g.SPECIAL_DREPS_DIR.mkdir(parents=True, exist_ok=True)

    try:
        deposit = cluster.g_query.get_address_deposit()

        cert_files: list = []
        signing: list = []
        txouts: list = []
        addrs: dict[str, str] = {}

        for name, deleg_kwargs, _expected in g.SPECIAL_DREP_TARGETS:
            stake_keys = cluster.g_stake_address.gen_stake_key_pair(
                key_name=f"special_{name}",
                destination_dir=str(g.SPECIAL_DREPS_DIR),
            )
            addr_rec = cluster.g_address.gen_payment_addr_and_keys(
                name=f"special_{name}",
                stake_vkey_file=stake_keys.vkey_file,
                destination_dir=str(g.SPECIAL_DREPS_DIR),
            )
            reg_cert = cluster.g_stake_address.gen_stake_addr_registration_cert(
                addr_name=f"special_{name}",
                deposit_amt=deposit,
                stake_vkey_file=stake_keys.vkey_file,
                destination_dir=str(g.SPECIAL_DREPS_DIR),
            )
            deleg_cert = cluster.g_stake_address.gen_vote_delegation_cert(
                addr_name=f"special_{name}",
                stake_vkey_file=stake_keys.vkey_file,
                destination_dir=str(g.SPECIAL_DREPS_DIR),
                **deleg_kwargs,
            )
            cert_files += [reg_cert, deleg_cert]
            signing += [addr_rec.skey_file, stake_keys.skey_file]
            txouts.append(clusterlib.TxOut(address=addr_rec.address, amount=SPECIAL_DELEGATED))
            addrs[name] = addr_rec.address

        g.build_sign_submit(
            cluster,
            "setup_special_dreps",
            certificate_files=cert_files,
            signing_key_files=signing,
            txouts=txouts,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"special-DRep registration tx failed: {exc}", file=sys.stderr)
        sdk.unreachable("special_dreps_registration_failed")
        return {}

    sdk.sometimes(True, "special_dreps_registration_submitted")
    return addrs


def _confirm_special_dreps(cluster: clusterlib.ClusterLib, addrs: dict[str, str]) -> None:
    """Check delegation landed and drop the completion marker. No-op if
    _setup_special_dreps was skipped or failed (addrs empty)."""
    if not addrs:
        return

    for name, _deleg_kwargs, expected in g.SPECIAL_DREP_TARGETS:
        addr = addrs.get(name)
        if addr is None:
            continue
        try:
            matches, actual = g.check_vote_delegation(cluster, addr, expected)
            sdk.sometimes(matches, f"special_drep_{name}_confirmed", {"vote_delegation": actual})
        except Exception:  # noqa: BLE001
            pass

    g.SPECIAL_DREPS_MARKER.touch()
    sdk.sometimes(True, "special_dreps_setup_complete")
    print(f"special-DRep setup complete ({', '.join(addrs)})", file=sys.stderr)


def _setup_treasury_recv_pool(cluster: clusterlib.ClusterLib) -> None:
    """One-shot: register NUM_DREPS fresh, dedicated stake addresses used
    ONLY as treasury-withdrawal funds-receiving targets - never as
    anyone's deposit-return target. parallel_driver_create_treasury_
    withdrawal.py claims one at a time and anytime_treasury_withdrawal_
    enactment.py diffs its reward balance across ticks to confirm a
    withdrawal paid out exactly once; that comparison only holds if
    nothing else can ever move these addresses' balances, which ruled
    out reusing vote_stake_addr{i} (see helper_gov.py). No epoch wait
    needed: a stake registration is valid for governance-action
    targeting as soon as it's on-chain, unlike DRep delegation.
    """
    sdk.reachable("treasury_recv_pool_setup entered")

    if g.TREASURY_RECV_MARKER.exists():
        sdk.sometimes(True, "treasury_recv_pool_already_done")
        return

    g.TREASURY_RECV_DIR.mkdir(parents=True, exist_ok=True)

    try:
        deposit = cluster.g_query.get_address_deposit()
        cert_files: list = []
        signing: list = []

        for i in range(1, g.NUM_DREPS + 1):
            name = f"treasury_recv{i}"
            stake_keys = cluster.g_stake_address.gen_stake_key_pair(
                key_name=name, destination_dir=str(g.TREASURY_RECV_DIR)
            )
            reg_cert = cluster.g_stake_address.gen_stake_addr_registration_cert(
                addr_name=name,
                deposit_amt=deposit,
                stake_vkey_file=stake_keys.vkey_file,
                destination_dir=str(g.TREASURY_RECV_DIR),
            )
            # Derive+persist the address once here so downstream ticks
            # never need another cardano-cli call just to read it back.
            cluster.g_stake_address.gen_stake_addr(
                addr_name=name,
                stake_vkey_file=stake_keys.vkey_file,
                destination_dir=str(g.TREASURY_RECV_DIR),
            )
            cert_files.append(reg_cert)
            signing.append(stake_keys.skey_file)

        g.build_sign_submit(
            cluster,
            "setup_treasury_recv_pool",
            certificate_files=cert_files,
            signing_key_files=signing,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"treasury-recv pool registration failed: {exc}", file=sys.stderr)
        sdk.unreachable("treasury_recv_pool_registration_failed")
        return

    g.TREASURY_RECV_MARKER.touch()
    sdk.sometimes(True, "treasury_recv_pool_registered")
    print(f"treasury-recv pool registered ({g.NUM_DREPS} addresses)", file=sys.stderr)


def _prepare_treasury_payout(cluster: clusterlib.ClusterLib) -> bool:
    """Seed the isolated payout lane before the delegation epoch wait.

    Genesis starts with an empty treasury; waiting for natural rewards adds
    another epoch before ratification is possible. Fund it with an explicit
    donation and prepare the proposal before the delegation epoch wait.
    Submission remains fault-tested by the parallel lanes; this lane starts
    with confirmed votes so faults can exercise ratification and settlement.
    """
    sdk.sometimes(False, "treasury_withdrawal_setup_ready")
    try:
        name = "guided_payment"
        address_file = g.TREASURY_RECV_DIR / f"{name}.addr"
        if not address_file.exists():
            keys = cluster.g_address.gen_payment_key_pair(
                key_name=name, destination_dir=str(g.TREASURY_RECV_DIR)
            )
            address = cluster.g_address.gen_payment_addr(
                addr_name=name,
                payment_vkey_file=keys.vkey_file,
                destination_dir=str(g.TREASURY_RECV_DIR),
            )
            address_file.write_text(address + "\n")
        source = clusterlib.AddressRecord(
            address=address_file.read_text().strip(),
            vkey_file=g.TREASURY_RECV_DIR / f"{name}.vkey",
            skey_file=g.TREASURY_RECV_DIR / f"{name}.skey",
        )
        if not cluster.g_query.get_utxo(address=source.address):
            g.build_sign_submit(
                cluster,
                "fund_guided_treasury",
                txouts=[clusterlib.TxOut(address=source.address, amount=g.PAYMENT_ADDR_FUND)],
                treasury_donation=treasury_creator.MAX_TRANSFER * g.NUM_DREPS,
            )
        # Keep the exact signed proposal for retries, including a setup restart.
        submission_file = g.TREASURY_RECV_DIR / "guided_proposal.signed"
        # The new recipient must reach the immutable tip before its baseline
        # can be taken. Retry transient snapshots and uncertain submissions.
        for _ in range(120):
            try:
                if treasury.guided_id() is None:
                    treasury_creator.create(cluster, source, submission_file=submission_file)
                action_id = treasury.guided_id()
                if action_id is not None:
                    prop = treasury.find_action(treasury.gov_state(cluster), *action_id)
                    if prop is None and submission_file.exists():
                        signed_id = cluster.g_transaction.get_txid(tx_file=submission_file)
                        if signed_id != action_id[0]:
                            msg = "saved treasury proposal does not match pending claim"
                            raise ValueError(msg)
                        cluster.g_transaction.submit_tx_bare(tx_file=submission_file)
                    if prop is not None:
                        voters = treasury_voter.build_voters(cluster)
                        treasury_voter.cast(cluster, source)
                        prop = treasury.find_action(treasury.gov_state(cluster), *action_id)
                        if (
                            prop is not None
                            and len(voters) == g.NUM_DREPS + g.NUM_CC
                            and all(
                                treasury_voter.recorded_vote(
                                    prop, voter[0], treasury_voter.voter_hash(cluster, voter)
                                )
                                == "VoteYes"
                                for voter in voters
                            )
                        ):
                            sdk.sometimes(
                                True,
                                "treasury_withdrawal_setup_ready",
                                {"txid": action_id[0], "epoch": g.current_epoch(cluster)},
                            )
                            return True
            except Exception as exc:  # noqa: BLE001
                print(f"guided treasury setup will retry: {exc}", file=sys.stderr)
            time.sleep(5)
    except Exception as exc:  # noqa: BLE001
        print(f"guided treasury setup failed: {exc}", file=sys.stderr)
    sdk.unreachable("treasury_withdrawal_setup_failed")
    return False


def _payment_addresses(cluster: clusterlib.ClusterLib, *, signed: bool) -> list[str]:
    addresses = []
    for i in range(g.NUM_PAYMENT_ADDRS):
        name = f"addr_{i}"
        addr = g.PAYMENT_POOL / f"{name}.addr"
        vkey = addr.with_suffix(".vkey")
        skey = addr.with_suffix(".skey")
        if not (vkey.is_file() and skey.is_file()):
            if signed or addr.exists() or vkey.exists() or skey.exists():
                msg = f"incomplete payment credentials for {name}"
                raise ValueError(msg)
            cluster.g_address.gen_payment_key_pair(key_name=name, destination_dir=g.PAYMENT_POOL)
        if not addr.exists():
            if signed:
                msg = f"missing address for signed payment to {name}"
                raise ValueError(msg)
            cluster.g_address.gen_payment_addr(
                addr_name=name, payment_vkey_file=vkey, destination_dir=g.PAYMENT_POOL
            )
        addresses.append(addr.read_text().strip())
    if not all(addresses) or len(set(addresses)) != len(addresses):
        msg = "empty or duplicate payment address"
        raise ValueError(msg)
    return addresses


def _fund_payment_pool(cluster: clusterlib.ClusterLib) -> bool:
    # One atomic fan-out. A lost submit response must never produce a second spend.
    signed = g.PAYMENT_POOL / "funding.signed"
    details = {"expected": g.NUM_PAYMENT_ADDRS, "funded": None, "stage": "credentials"}
    try:
        g.PAYMENT_POOL.mkdir(parents=True, exist_ok=True)
        with (g.PAYMENT_POOL / "funding.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            addresses = _payment_addresses(cluster, signed=signed.exists())
            outputs = [clusterlib.TxOut(address=a, amount=g.PAYMENT_ADDR_FUND) for a in addresses]
            for attempt in range(PAYMENT_POLLS + 1):
                if attempt:
                    time.sleep(PAYMENT_POLL_SECONDS)
                try:
                    details["stage"] = "query"
                    utxos = cluster.g_query.get_utxo(address=addresses) if addresses else []
                    funded = {
                        u.address
                        for u in utxos
                        if u.coin == "lovelace" and u.amount == g.PAYMENT_ADDR_FUND
                    }
                    details["funded"] = len(funded)
                    if funded == set(addresses):
                        sdk.sometimes(True, "payment_pool_funded", {"funded": len(funded)})
                        return True
                    # Never create a replacement for a partial or uncertain payment.
                    if utxos or attempt % PAYMENT_RETRY_POLLS or attempt == PAYMENT_POLLS:
                        continue
                    if signed.exists():
                        details["stage"] = "rebroadcast"
                        cluster.g_transaction.submit_tx_bare(tx_file=signed)
                    else:
                        details["stage"] = "build_and_submit"
                        g.build_sign_submit(
                            cluster,
                            "fund_payment_pool_" + g.unique_token(),
                            txouts=outputs,
                            submission_file=signed,
                            wait_for_confirmation=False,
                        )
                except Exception as exc:  # noqa: BLE001
                    details["last_error"] = f"{details['stage']}: {type(exc).__name__}: {exc}"[:600]
    except Exception as exc:  # noqa: BLE001
        details["last_error"] = f"{type(exc).__name__}: {exc}"[:600]
    details["signed"] = signed.exists()
    print(f"payment pool funding failed: {details}", file=sys.stderr)
    sdk.unreachable("payment_pool_funding_failed", details)
    return False


def main() -> int:
    sdk.reachable("first_setup entered")
    g.ensure_dirs()

    if g.SETUP_MARKER.exists():
        if not bls.prepare():
            return 1
        if not bls_rotation.prepare():
            return 1
        if not plutus.prepare():
            return 1
        if not dijkstra.prepare_external():
            return 1
        if not storage_setup.prepare():
            return 1
        sdk.sometimes(True, "governance_setup_already_done")
        sdk.setup_complete()
        return 0

    cluster = g.make_cluster()
    if not g.wait_for_node(cluster):
        sdk.unreachable("setup_node_not_ready")
        return 1

    if not _leios_pool_keys(cluster):
        return 1

    rotation_certs, rotation_signing = _rotation_pool_registration()
    if rotation_certs and not _rotation_pool_is_registered(cluster, g.GOV / "pools" / "node-pool1"):
        try:
            g.build_sign_submit(
                cluster,
                "setup_register_p1_pool",
                certificate_files=rotation_certs,
                signing_key_files=rotation_signing,
                deposit=cluster.g_query.get_pool_deposit(),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"p1 pool registration tx failed: {exc}", file=sys.stderr)
            sdk.unreachable("setup_registration_failed")
            return 1
    try:
        if not _rotation_owner_stake_setup(cluster):
            return 1
    except Exception as exc:  # noqa: BLE001
        print(f"p1 owner stake setup failed: {exc}", file=sys.stderr)
        sdk.unreachable("setup_registration_failed")
        return 1
    rotation_start_epoch = None
    if bls_rotation.enabled():
        with contextlib.suppress(Exception):
            rotation_start_epoch = g.current_epoch(cluster)

    cert_files: list = []
    signing: list = []
    txouts: list = []

    for i in range(1, g.NUM_DREPS + 1):
        addr = (g.GD / f"vote_stake_addr{i}.addr").read_text().strip()
        cert_files += [
            g.GD / f"default_drep_{i}_drep_reg.cert",
            g.GD / f"vote_stake_addr{i}_stake.reg.cert",
            g.GD / f"vote_stake_addr{i}_stake.vote_deleg.cert",
        ]
        signing += [
            g.GD / f"default_drep_{i}_drep.skey",
            g.GD / f"vote_stake_addr{i}.skey",
            g.GD / f"vote_stake_addr{i}_stake.skey",
        ]
        txouts.append(clusterlib.TxOut(address=addr, amount=DREP_DELEGATED))

    for i in range(1, g.NUM_CC + 1):
        auth = g.GD / f"cc_member{i}_committee_hot_auth.cert"
        if not auth.exists():
            continue
        cert_files.append(auth)
        signing.append(g.GD / f"cc_member{i}_committee_cold.skey")

    try:
        txid = g.build_sign_submit(
            cluster,
            "setup_register",
            certificate_files=cert_files,
            signing_key_files=signing,
            txouts=txouts,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"registration tx failed: {exc}", file=sys.stderr)
        sdk.unreachable("setup_registration_failed")
        return 1

    print(f"registration tx submitted: {txid}", file=sys.stderr)
    sdk.sometimes(True, "governance_registration_submitted")

    special_drep_addrs = _setup_special_dreps(cluster)
    _setup_treasury_recv_pool(cluster)

    if not _prepare_treasury_payout(cluster):
        return 1

    # DRep stake delegation takes effect at the next epoch boundary.
    # Capture the existing target before optional BLS funding waits for
    # immutability, so crossing a boundary cannot add another whole epoch.
    start_epoch = None
    with contextlib.suppress(Exception):
        start_epoch = g.current_epoch(cluster)
    if not bls.prepare():
        return 1
    if not bls_rotation.prepare():
        return 1
    if not plutus.prepare():
        return 1
    if not dijkstra.prepare_external():
        return 1
    try:
        # ~50 min/epoch at k=150 (epochLength is 100*k = 15000 slots x
        # 0.2s). The rotation scenario registers p1 on-chain and needs its
        # initial committee seat before releasing faults.
        target_epochs = []
        if start_epoch is not None:
            target_epochs.append(start_epoch + 1)
        if rotation_start_epoch is not None:
            target_epochs.append(rotation_start_epoch + 2)
        if target_epochs:
            wait_timeout = 10800 if bls_rotation.enabled() else 5400
            waited = g.wait_for_epoch(cluster, max(target_epochs), wait_timeout)
            if bls_rotation.enabled() and not waited:
                sdk.unreachable("leios_pool_keys_setup_failed")
                return 1
    except Exception:  # noqa: BLE001
        if bls_rotation.enabled():
            sdk.unreachable("leios_pool_keys_setup_failed")
            return 1

    _confirm_special_dreps(cluster, special_drep_addrs)

    if not _leios_pool_keys(cluster, confirm=True):
        return 1
    if bls_rotation.enabled() and not bls_rotation.initial_pool_ready(cluster):
        sdk.unreachable("leios_pool_keys_setup_failed")
        return 1

    cc_active = 0
    with contextlib.suppress(Exception):
        cc_active = g.count_active_committee_members(cluster)
    sdk.sometimes(cc_active >= 1, "committee_active_after_setup")

    dreps = 0
    with contextlib.suppress(Exception):
        dreps = len(cluster.g_query.get_drep_state() or [])
    sdk.sometimes(dreps >= 1, "dreps_registered_after_setup")

    if not _fund_payment_pool(cluster):
        return 1

    if not storage_setup.prepare():
        return 1
    if not treasury_recovery.prepare(cluster):
        return 1
    g.SETUP_MARKER.touch()
    sdk.sometimes(True, "governance_setup_complete")
    sdk.setup_complete()
    print(f"setup complete (cc_active={cc_active} dreps={dreps})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sdk.run_driver(main, "setup_aborted")
