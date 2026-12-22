"""Rotate the active p1 pool's Leios voting key and reload its signer."""

from __future__ import annotations

import collections.abc as cabc
import contextlib
import ctypes
import ctypes.util
import fcntl
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import time

import eventually_leios_transactions as timing
import helper_gov as g
import helper_leios_bls as bls
import helper_leios_transactions as leios
import helper_sdk as sdk
from cardano_clusterlib import clusterlib

ROOT = g.GOV / "leios_bls_rotation"
POOL = g.GOV / "pools" / "node-pool1"
P1_SIGNING_KEY = pathlib.Path("/p1-configs/keys/bls.skey")
P1_LOADED_KEY = pathlib.Path("/p1-bls-rotation/loaded-key.sha256")
COVERAGE = "leios_bls_rotation_complete"


def enabled() -> bool:
    return os.environ.get("LEIOS_BLS_ROTATION_CHECKS") == "true" and leios.enabled()


def save(state: dict) -> None:
    temporary = ROOT / "tracking.tmp"
    temporary.write_text(json.dumps(state))
    temporary.replace(ROOT / "tracking.json")


@contextlib.contextmanager
def locked() -> cabc.Iterator[dict | None]:
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / "tracking.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        try:
            path = ROOT / "tracking.json"
            state = json.loads(path.read_text()) if path.exists() else {}
            yield state
            save(state)
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def _key_hex(path: pathlib.Path) -> str:
    key = bytes.fromhex(json.loads(path.read_text())["cborHex"])
    if len(key) != 98 or key[:2] != b"\x58\x60":
        msg = f"unexpected BLS verification key encoding in {path}"
        raise ValueError(msg)
    return key[2:].hex()


def _pool_genesis_params(genesis: dict, pool_id: str) -> dict:
    pools = genesis.get("extraConfig", {}).get("stakePools", {}).get("data")
    if pools is None:
        pools = genesis.get("staking", {}).get("pools")
    if not isinstance(pools, dict):
        msg = "unknown Leios genesis pool layout"
        raise TypeError(msg)
    if pool_id not in pools:
        msg = f"pool {pool_id} missing from Leios genesis"
        raise ValueError(msg)
    params = pools[pool_id]
    if not isinstance(params, dict):
        msg = f"pool {pool_id} parameters have an unknown type"
        raise TypeError(msg)
    return params


def _pool_params(pool_id: str) -> dict:
    staged = POOL / "pool-params.json"
    if staged.exists():
        data = json.loads(staged.read_text())
        if data.get("pool_id") != pool_id or not isinstance(data.get("params"), dict):
            msg = f"staged pool parameters do not match pool {pool_id}"
            raise ValueError(msg)
        return data["params"]
    return _pool_genesis_params(
        json.loads((g.GOV_STATE_DIR / "shelley/genesis.json").read_text()), pool_id
    )


def _margin_arg(margin: object) -> str:
    if isinstance(margin, dict):
        return f"{margin['numerator']}/{margin['denominator']}"
    if isinstance(margin, list) and len(margin) == 2:
        return f"{margin[0]}/{margin[1]}"
    if isinstance(margin, (int, float, str)):
        return str(margin)
    msg = f"unknown pool margin encoding: {margin!r}"
    raise TypeError(msg)


def pool_id_hex(cluster: clusterlib.ClusterLib) -> str:
    return (
        cluster.cli(
            [
                "stake-pool",
                "id",
                "--cold-verification-key-file",
                str(POOL / "cold.vkey"),
                "--output-format",
                "hex",
            ]
        )
        .stdout.decode("utf-8")
        .strip()
    )


def fixtures(cluster: clusterlib.ClusterLib) -> dict:
    directory = ROOT / "keys"
    manifest_path = directory / "manifest.json"
    if manifest_path.exists():
        return json.loads(manifest_path.read_text())
    if directory.exists():
        shutil.rmtree(directory)
    stage = ROOT / "keys.pending"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    pool_id = pool_id_hex(cluster)
    pool_params = _pool_params(pool_id)
    cluster.cli(
        [
            "node",
            "key-gen-BLS",
            "--verification-key-file",
            str(stage / "bls.vkey"),
            "--signing-key-file",
            str(stage / "bls.skey"),
        ]
    )
    new_public_key = _key_hex(stage / "bls.vkey")
    old_public_key = _key_hex(POOL / "bls.vkey")
    if new_public_key == old_public_key:
        msg = "generated BLS rotation key matches the active producer key"
        raise ValueError(msg)

    address = cluster.g_address.gen_payment_addr_and_keys(
        name="bls_rotation", destination_dir=stage
    )
    certificate = stage / "pool-rotation.cert"
    cluster.cli(
        [
            "stake-pool",
            "registration-certificate",
            "--cold-verification-key-file",
            str(POOL / "cold.vkey"),
            "--vrf-verification-key-file",
            str(POOL / "vrf.vkey"),
            "--bls-signing-key-file",
            str(stage / "bls.skey"),
            "--pool-pledge",
            str(pool_params["pledge"]),
            "--pool-cost",
            str(pool_params["cost"]),
            "--pool-margin",
            _margin_arg(pool_params["margin"]),
            "--pool-reward-account-verification-key-file",
            str(POOL / "reward.vkey"),
            "--pool-owner-stake-verification-key-file",
            str(POOL / "owner-stake.vkey"),
            "--testnet-magic",
            os.environ.get("TESTNET_MAGIC", "42"),
            "--out-file",
            str(certificate),
        ]
    )
    manifest = {
        "address": address.address,
        "source_skey": str(directory / address.skey_file.name),
        "pool_id": pool_id,
        "pool_cost": int(pool_params["cost"]),
        "old_public_key": old_public_key,
        "new_public_key": new_public_key,
        "new_skey": str(directory / "bls.skey"),
        "certificate": str(directory / certificate.name),
    }
    (stage / "manifest.json").write_text(json.dumps(manifest))
    stage.rename(directory)
    return manifest


def _immutable_utxos(cluster: clusterlib.ClusterLib, address: str) -> list:
    immutable = json.loads(
        cluster.g_query.query_cli(
            ["utxo", "--address", address, "--output-json"],
            cli_sub_args=["--immutable-tip"],
        )
    )
    if not isinstance(immutable, dict):
        msg = "unknown immutable BLS rotation funding UTxO response"
        raise TypeError(msg)
    return [
        utxo
        for utxo in cluster.g_query.get_utxo(address=address)
        if f"{utxo.utxo_hash}#{utxo.utxo_ix}" in immutable and utxo.coin == "lovelace"
    ]


def prepare_step(cluster: clusterlib.ClusterLib, state: dict) -> bool:
    if state.get("rotation"):
        return True
    manifest = fixtures(cluster)
    tip = json.loads(cluster.g_query.query_cli(["tip"], cli_sub_args=["--immutable-tip"]))
    funds = _immutable_utxos(cluster, manifest["address"])
    funding_file = ROOT / "funding.signed"
    if not funds:
        if cluster.g_query.get_utxo(address=manifest["address"]):
            return False
        funding = state.get("funding")
        if funding and tip["slot"] < funding["expiry"]:
            cluster.g_transaction.submit_tx_bare(tx_file=funding_file)
        else:
            expiry = cluster.g_query.get_slot_no() + min(cluster.epoch_length, 1500)

            def remember(txid: str) -> None:
                state["funding"] = {"txid": txid, "expiry": expiry}
                save(state)

            g.build_sign_submit(
                cluster,
                "bls_rotation_fund_" + g.unique_token(),
                txouts=[clusterlib.TxOut(address=manifest["address"], amount=50_000_000)],
                invalid_hereafter=expiry,
                submission_file=funding_file,
                before_submit=remember,
                wait_for_confirmation=False,
            )
        return False

    pool_owner = POOL / "owner-stake.skey"
    pool_cold = POOL / "cold.skey"
    signing_keys = [pathlib.Path(manifest["source_skey"]), pool_owner, pool_cold]
    tx_files = clusterlib.TxFiles(
        certificate_files=[pathlib.Path(manifest["certificate"])],
        signing_key_files=signing_keys,
    )
    args = {
        "src_address": manifest["address"],
        "txins": funds,
        "tx_files": tx_files,
        "deposit": 0,
        "destination_dir": ROOT,
    }
    name = "bls_rotate_" + g.unique_token()
    fee = cluster.g_transaction.calculate_tx_fee(tx_name=name + "_fee", **args)
    body = cluster.g_transaction.build_raw_tx(tx_name=name, fee=fee, **args)
    signed = cluster.g_transaction.sign_tx(
        tx_body_file=body.out_file,
        signing_key_files=signing_keys,
        tx_name=name,
        destination_dir=ROOT,
    )
    state["rotation"] = {
        **manifest,
        "signed": str(signed),
        "txid": cluster.g_transaction.get_txid(tx_body_file=body.out_file),
        "signer_switched": False,
        "submitted": False,
    }
    state.pop("funding", None)
    return True


def prepare() -> bool:
    if not enabled():
        return True
    if not P1_SIGNING_KEY.is_file() or not P1_LOADED_KEY.parent.is_dir():
        sdk.unreachable("leios_bls_rotation_setup_failed")
        return False
    for attempt in range(timing.recovery_checks() + 1):
        if attempt:
            time.sleep(timing.POLL_SECONDS)
        try:
            with locked() as state:
                if state is not None and prepare_step(g.make_cluster(), state):
                    return True
        except Exception as exc:  # noqa: BLE001
            unavailable(exc, "setup")
    sdk.unreachable("leios_bls_rotation_setup_failed")
    return False


def _set_snapshot(state: dict) -> dict:
    ledger = state["stateBefore"]
    snapshot = ledger["esSnapshots"]["pstakeSet"]
    if not isinstance(snapshot, dict):
        msg = "unknown Leios set snapshot type"
        raise TypeError(msg)
    if "snapShot" not in snapshot:
        msg = "Leios set snapshot is missing pool state"
        raise ValueError(msg)
    if not isinstance(snapshot["snapShot"], dict):
        msg = "Leios set snapshot pool state has an unknown type"
        raise TypeError(msg)
    return snapshot


def _committee_key(seat: dict) -> str | None:
    key = seat.get("seatVKey")
    if key is None or key == "Nothing":
        return None
    if not isinstance(key, str):
        msg = f"unsupported Leios committee key type: {type(key).__name__}"
        raise TypeError(msg)
    if re.fullmatch(r"[0-9a-f]{192}", key):
        return key
    if re.fullmatch(r"[0-9a-f]{384}", key):
        return _compress_public_key(bytes.fromhex(key))
    match = re.fullmatch(r'Just \(VerKeyBLS12381 "([0-9a-f]+)"\)', key)
    if not match:
        msg = f"unsupported Leios committee key encoding: {key[:80]}"
        raise ValueError(msg)
    raw = bytes.fromhex(match[1])
    if len(raw) != 288:
        msg = f"unexpected Leios committee key size: {len(raw)}"
        raise ValueError(msg)
    return _compress_native_key(raw)


def _blst_library() -> ctypes.CDLL:
    library = ctypes.util.find_library("blst")
    if not library:
        cli = shutil.which("cardano-cli-leios")
        if not cli:
            msg = "cannot locate the Leios CLI to resolve committee key encoding"
            raise FileNotFoundError(msg)
        dependencies = subprocess.run(["ldd", cli], check=True, capture_output=True, text=True)
        result = re.search(r"(?m)^\s*libblst\.so\S*\s+=>\s+(/\S+)", dependencies.stdout)
        if not result:
            msg = "cannot locate libblst to resolve committee key encoding"
            raise FileNotFoundError(msg)
        library = result[1]
    return ctypes.CDLL(library)


def _compress_native_key(raw: bytes) -> str:
    blst = _blst_library()
    blst.blst_p2_in_g2.argtypes = [ctypes.c_void_p]
    blst.blst_p2_in_g2.restype = ctypes.c_bool
    blst.blst_p2_compress.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    blst.blst_p2_compress.restype = None
    point = (ctypes.c_uint64 * 36).from_buffer_copy(raw)
    if not blst.blst_p2_in_g2(point):
        msg = "Leios committee returned an invalid BLS key"
        raise ValueError(msg)
    compressed = ctypes.create_string_buffer(96)
    blst.blst_p2_compress(compressed, point)
    return compressed.raw.hex()


def _compress_public_key(raw: bytes) -> str:
    if len(raw) != 192:
        msg = f"unexpected uncompressed BLS key size: {len(raw)}"
        raise ValueError(msg)
    blst = _blst_library()
    blst.blst_p2_deserialize.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    blst.blst_p2_deserialize.restype = ctypes.c_int
    blst.blst_p2_compress.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    blst.blst_p2_compress.restype = None
    point = (ctypes.c_uint64 * 36)()
    encoded = ctypes.create_string_buffer(raw)
    if blst.blst_p2_deserialize(point, encoded) != 0:
        msg = "Leios committee returned an invalid uncompressed BLS key"
        raise ValueError(msg)
    compressed = ctypes.create_string_buffer(96)
    blst.blst_p2_compress(compressed, point)
    return compressed.raw.hex()


def _active_pool_key(state: dict, pool_id: str) -> str | None:
    pstate = state["stateBefore"]["esLState"]["delegationState"]["pstate"]
    pools = pstate["stakePools"]
    pool = pools.get(pool_id)
    if not isinstance(pool, dict):
        return None
    key = bls.public_key(pool)
    if isinstance(key, str) and len(key) == 384:
        return _compress_public_key(bytes.fromhex(key))
    return key


def _rotate_node_signer(rotation: dict) -> None:
    source = pathlib.Path(rotation["new_skey"])
    temporary = P1_SIGNING_KEY.with_name("bls.skey.rotation")
    shutil.copy2(source, temporary)
    temporary.replace(P1_SIGNING_KEY)


def _p1_forged_after_reload(switch_slot: int) -> bool:
    path = g.GOV / "leios_endorser" / "tracking.json"
    if not path.exists():
        return False
    state = json.loads(path.read_text())
    blocks = state.get("blocks")
    if not isinstance(blocks, dict):
        return False
    return any(
        block.get("forger") == "p1"
        and type(block.get("slot")) is int
        and block["slot"] > switch_slot
        for block in blocks.values()
        if isinstance(block, dict)
    )


def initial_pool_ready(cluster: clusterlib.ClusterLib) -> bool:
    pool_id = pool_id_hex(cluster)
    ledger_state = cluster.g_query.get_ledger_state()
    key = _key_hex(POOL / "bls.vkey")
    if _active_pool_key(ledger_state, pool_id) != key:
        sdk.sometimes(
            False,
            "leios_bls_rotation_initial_committee_key_ready",
            {"pool_id": pool_id, "key": key},
        )
        return False
    snapshot = _set_snapshot(ledger_state)
    pools = snapshot["snapShot"]["stakePoolsSnapShot"]
    ordered_pool_ids = sorted(pools, key=lambda item: (-pools[item]["stake"], item))
    seats = snapshot.get("leiosCommittee")
    if not isinstance(seats, list):
        msg = "Leios set snapshot has no committee list"
        raise TypeError(msg)
    seat = dict(zip(ordered_pool_ids, seats, strict=False)).get(pool_id)
    if seat is None:
        sdk.sometimes(
            False,
            "leios_bls_rotation_initial_committee_key_ready",
            {"pool_id": pool_id, "key": key},
        )
        return False
    expected_weight = pools[pool_id]["stakeRatio"]
    actual_weight = seat.get("seatWeightRational", seat.get("seatWeight"))
    ready = actual_weight == expected_weight and _committee_key(seat) == key
    sdk.sometimes(
        ready,
        "leios_bls_rotation_initial_committee_key_ready",
        {"pool_id": pool_id, "key": key},
    )
    return ready


def observe(cluster: clusterlib.ClusterLib, rotation: dict) -> bool:
    ledger_state = cluster.g_query.get_ledger_state()
    active_key = _active_pool_key(ledger_state, rotation["pool_id"])
    # A submission receipt is not chain evidence. Recompute on every observation
    # so a dropped transaction or rollback makes the saved update retryable.
    rotation["submitted"] = active_key == rotation["new_public_key"]
    if active_key not in (rotation["old_public_key"], rotation["new_public_key"]):
        sdk.always(
            False,
            "leios_bls_rotation_registered_key_matches",
            {"pool_id": rotation["pool_id"], "actual": active_key},
        )
        return False
    sdk.always(
        True,
        "leios_bls_rotation_registered_key_matches",
        {"pool_id": rotation["pool_id"], "active_key": active_key},
    )

    snapshot = _set_snapshot(ledger_state)
    pools = snapshot["snapShot"]["stakePoolsSnapShot"]
    ordered_pool_ids = sorted(pools, key=lambda pool_id: (-pools[pool_id]["stake"], pool_id))
    seats = snapshot.get("leiosCommittee")
    if not isinstance(seats, list):
        msg = "Leios set snapshot has no committee list"
        raise TypeError(msg)
    committee_by_pool = dict(zip(ordered_pool_ids, seats, strict=False))
    seat = committee_by_pool.get(rotation["pool_id"])
    if seat is None or active_key != rotation["new_public_key"]:
        return False
    expected_weight = pools[rotation["pool_id"]]["stakeRatio"]
    actual_weight = seat.get("seatWeightRational", seat.get("seatWeight"))
    if actual_weight != expected_weight:
        msg = f"Leios committee seat weight does not match pool {rotation['pool_id']}"
        raise ValueError(msg)

    seat_key = _committee_key(seat)
    if seat_key != rotation["new_public_key"]:
        sdk.always(
            False,
            "leios_bls_rotation_committee_key_matches",
            {"pool_id": rotation["pool_id"], "seat_key": seat_key},
        )
        return False
    sdk.always(
        True,
        "leios_bls_rotation_committee_key_matches",
        {"pool_id": rotation["pool_id"], "seat_key": seat_key},
    )
    if not rotation["signer_switched"]:
        _rotate_node_signer(rotation)
        rotation["signer_switched"] = True
        return False
    expected_hash = hashlib.sha256(pathlib.Path(rotation["new_skey"]).read_bytes()).hexdigest()
    if not P1_LOADED_KEY.exists() or P1_LOADED_KEY.read_text().strip() != expected_hash:
        return False
    if "switch_slot" not in rotation:
        rotation["switch_slot"] = cluster.g_query.get_slot_no()
        return False
    details = {"pool_id": rotation["pool_id"], "key": rotation["new_public_key"]}
    sdk.sometimes(True, "leios_bls_rotation_voting_with_new_key", details)
    if not _p1_forged_after_reload(rotation["switch_slot"]):
        return False

    sdk.sometimes(True, "leios_bls_rotation_p1_forged_after_key_reload", details)
    sdk.sometimes(True, COVERAGE, details)
    rotation["complete"] = True
    return True


def unavailable(exc: Exception, phase: str) -> None:
    sdk.sometimes(
        True,
        "leios_bls_rotation_unavailable",
        {"phase": phase, "error": str(exc)},
        must_hit=False,
    )


def tick(*, submit: bool) -> bool:
    sdk.sometimes(False, COVERAGE, {"reason": "awaiting_rotated_committee_key"})
    sdk.sometimes(False, "leios_bls_rotation_voting_with_new_key", {"reason": "awaiting_rotation"})
    sdk.sometimes(
        False,
        "leios_bls_rotation_p1_forged_after_key_reload",
        {"reason": "awaiting_rotation"},
    )
    if not g.SETUP_MARKER.exists():
        return False
    try:
        with locked() as state:
            if state is None or not state.get("rotation"):
                return False
            cluster = g.make_cluster()
            complete = observe(cluster, state["rotation"])
            if submit and not complete and not state["rotation"].get("submitted", False):
                minimum_cost = int(cluster.g_query.get_protocol_params()["minPoolCost"])
                if minimum_cost <= state["rotation"]["pool_cost"]:
                    cluster.g_transaction.submit_tx_bare(tx_file=state["rotation"]["signed"])
            return complete
    except Exception as exc:  # noqa: BLE001
        unavailable(exc, "submit" if submit else "observe")
        return False
