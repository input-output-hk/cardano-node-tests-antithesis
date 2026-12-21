"""Seed voting keys before consensus builds its initial stake snapshots."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
from decimal import Decimal

import cbor2

CLI = "cardano-cli-leios"


def scale_periods(shelley_spec: pathlib.Path, dijkstra_spec: pathlib.Path) -> None:
    """Keep the upstream 1/4/7-slot periods when using sub-second testnet slots."""
    slot_ms = Decimal(str(json.loads(shelley_spec.read_text())["slotLength"])) * 1000
    if slot_ms <= 0 or slot_ms != int(slot_ms):
        msg = "Leios timing requires positive whole-millisecond slots"
        raise ValueError(msg)
    data = json.loads(dijkstra_spec.read_text())
    periods = {
        "leiosAnnouncementPeriodLength": 1,
        "leiosVotePeriodLength": 4,
        "leiosDiffusionPeriodLength": 7,
    }
    for field, slots in periods.items():
        if data.get(field) != slots * 1000:
            msg = f"unreviewed upstream Leios period: {field}"
            raise ValueError(msg)
        data[field] = slots * int(slot_ms)
    temporary = dijkstra_spec.with_suffix(".tmp")
    temporary.write_text(json.dumps(data))
    temporary.replace(dijkstra_spec)


def verify_seeded(genesis_path: pathlib.Path, nodes: pathlib.Path, pool_count: int) -> None:
    """Verify cardonnay's complete genesis pool registrations without rewriting them."""
    genesis = json.loads(genesis_path.read_text())
    pools = pool_data(genesis)
    if len(pools) != pool_count:
        msg = "genesis pool count differs from the producer count"
        raise ValueError(msg)
    for index in range(1, pool_count + 1):
        pool = nodes / f"node-pool{index}"
        pool_id = pool_id_for_node(pool)
        expected = certificate_key(pool / "register.cert", pool / "bls.vkey", pool_id)
        actual = pools[pool_id].get("blsKey") or {}
        if (
            actual.get("blsPubKey") != expected["leiosPubKey"]
            or actual.get("blsPossessionProof") != expected["leiosPossessionProof"]
        ):
            msg = "genesis voting key/proof differs from the producer registration"
            raise ValueError(msg)


def pool_id_for_node(pool: pathlib.Path) -> str:
    return subprocess.check_output(
        [
            CLI,
            "dijkstra",
            "stake-pool",
            "id",
            "--cold-verification-key-file",
            str(pool / "cold.vkey"),
            "--output-format",
            "hex",
        ],
        text=True,
    ).strip()


def pool_data(genesis: dict) -> dict:
    modern = genesis.get("extraConfig", {}).get("stakePools", {}).get("data")
    legacy = genesis.get("staking", {}).get("pools", {})
    if modern is not None and legacy:
        msg = "conflicting genesis pool injection sources"
        raise ValueError(msg)
    pools = modern if modern is not None else legacy
    if not isinstance(pools, dict):
        msg = "genesis stake pools are missing"
        raise TypeError(msg)
    return pools


def extract_pool_params(
    genesis_path: pathlib.Path, pool: pathlib.Path, output_path: pathlib.Path
) -> None:
    genesis = json.loads(genesis_path.read_text())
    pool_id = pool_id_for_node(pool)
    params = pool_data(genesis).get(pool_id)
    if params is None:
        msg = f"pool {pool_id} is missing from Leios genesis"
        raise ValueError(msg)
    if not isinstance(params, dict):
        msg = f"pool {pool_id} parameters have an unknown type"
        raise TypeError(msg)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_suffix(output_path.suffix + ".tmp")
    temporary.write_text(json.dumps({"pool_id": pool_id, "params": params}))
    temporary.replace(output_path)


def _margin_arg(margin: object) -> str:
    if isinstance(margin, dict):
        return f"{margin['numerator']}/{margin['denominator']}"
    if isinstance(margin, list) and len(margin) == 2:
        return f"{margin[0]}/{margin[1]}"
    if isinstance(margin, (int, float, str)):
        return str(margin)
    msg = f"unknown pool margin encoding: {margin!r}"
    raise TypeError(msg)


def create_rotation_registration_cert(
    params_path: pathlib.Path, pool: pathlib.Path, output_path: pathlib.Path, magic: int
) -> None:
    params = json.loads(params_path.read_text())["params"]
    subprocess.run(
        [
            CLI,
            "dijkstra",
            "stake-pool",
            "registration-certificate",
            "--cold-verification-key-file",
            str(pool / "cold.vkey"),
            "--vrf-verification-key-file",
            str(pool / "vrf.vkey"),
            "--bls-signing-key-file",
            str(pool / "bls.skey"),
            "--pool-pledge",
            str(params["pledge"]),
            "--pool-cost",
            str(params["cost"]),
            "--pool-margin",
            _margin_arg(params["margin"]),
            "--pool-reward-account-verification-key-file",
            str(pool / "reward.vkey"),
            "--pool-owner-stake-verification-key-file",
            str(pool / "owner-stake.vkey"),
            "--testnet-magic",
            str(magic),
            "--out-file",
            str(output_path),
        ],
        check=True,
    )


def omit_pool_from_genesis(genesis_path: pathlib.Path, pool: pathlib.Path) -> None:
    genesis = json.loads(genesis_path.read_text())
    pool_id = pool_id_for_node(pool)
    pools = pool_data(genesis)
    if pool_id not in pools:
        msg = f"pool {pool_id} is missing from Leios genesis"
        raise ValueError(msg)
    del pools[pool_id]

    def remove_delegations(delegations: object) -> dict[str, object]:
        if not isinstance(delegations, dict):
            msg = "genesis stake delegations have an unknown type"
            raise TypeError(msg)
        return {
            credential: delegated_pool
            for credential, delegated_pool in delegations.items()
            if delegated_pool != pool_id
        }

    staking = genesis.get("staking")
    if isinstance(staking, dict):
        delegations = staking.get("stake")
        if delegations is not None:
            staking["stake"] = remove_delegations(delegations)

    extra_config = genesis.get("extraConfig")
    if extra_config is not None:
        if not isinstance(extra_config, dict):
            msg = "Leios extraConfig has an unknown type"
            raise TypeError(msg)
        stake_credentials = extra_config.get("stakeCredentials")
        if stake_credentials is not None:
            if not isinstance(stake_credentials, dict):
                msg = "Leios stake credentials have an unknown type"
                raise TypeError(msg)
            delegations = stake_credentials.get("data")
            if delegations is not None:
                stake_credentials["data"] = remove_delegations(delegations)

    temporary = genesis_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(genesis))
    temporary.replace(genesis_path)


def certificate_key(
    certificate: pathlib.Path, verification_key: pathlib.Path, pool_id: str
) -> dict:
    cert = cbor2.loads(bytes.fromhex(json.loads(certificate.read_text())["cborHex"]))
    expected = cbor2.loads(bytes.fromhex(json.loads(verification_key.read_text())["cborHex"]))
    # Pinned Dijkstra pool-registration certificate: kind, cold hash, VRF
    # hash, [BLS public key, proof], then the ordinary pool parameters.
    if (
        not isinstance(cert, list)
        or len(cert) != 11
        or cert[0] != 3
        or cert[1] != bytes.fromhex(pool_id)
    ):
        msg = "unexpected pool registration certificate"
        raise ValueError(msg)
    pair = cert[3]
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or pair[0] != expected
        or not isinstance(expected, bytes)
        or len(expected) != 96
        or not isinstance(pair[1], bytes)
        or len(pair[1]) != 48
    ):
        msg = "registration proof does not match the producer voting key"
        raise ValueError(msg)
    return {"leiosPubKey": expected.hex(), "leiosPossessionProof": pair[1].hex()}


def seed(genesis_path: pathlib.Path, nodes: pathlib.Path, pool_count: int, magic: int) -> None:
    genesis = json.loads(genesis_path.read_text())
    if int(genesis["protocolParams"]["protocolVersion"]["major"]) < 12:
        return
    pools = genesis["staking"]["pools"]
    if len(pools) != pool_count:
        msg = "genesis pool count differs from the producer count"
        raise ValueError(msg)
    for index in range(1, pool_count + 1):
        pool = nodes / f"node-pool{index}"
        pool_id = subprocess.check_output(
            [
                CLI,
                "dijkstra",
                "stake-pool",
                "id",
                "--cold-verification-key-file",
                str(pool / "cold.vkey"),
                "--output-format",
                "hex",
            ],
            text=True,
        ).strip()
        params = pools[pool_id]
        if params["relays"] or params["metadata"]:
            msg = "genesis voting-key setup expects pools without relays or metadata"
            raise ValueError(msg)
        certificate = pool / "leios-genesis.cert"
        subprocess.run(
            [
                CLI,
                "dijkstra",
                "stake-pool",
                "registration-certificate",
                "--cold-verification-key-file",
                str(pool / "cold.vkey"),
                "--vrf-verification-key-file",
                str(pool / "vrf.vkey"),
                "--bls-signing-key-file",
                str(pool / "bls.skey"),
                "--pool-pledge",
                str(params["pledge"]),
                "--pool-cost",
                str(params["cost"]),
                "--pool-margin",
                str(params["margin"]),
                "--pool-reward-account-verification-key-file",
                str(pool / "reward.vkey"),
                "--pool-owner-stake-verification-key-file",
                str(pool / "owner-stake.vkey"),
                "--testnet-magic",
                str(magic),
                "--out-file",
                str(certificate),
            ],
            check=True,
        )
        params["leiosKey"] = certificate_key(certificate, pool / "bls.vkey", pool_id)
        # Pinned ledger uses leiosKey; newer Leios ledgers call it blsKey.
        # Each decoder ignores the other spelling. Both carry the same
        # CLI-generated key and proof, not two independently generated keys.
        params["blsKey"] = {
            "blsPubKey": params["leiosKey"]["leiosPubKey"],
            "blsPossessionProof": params["leiosKey"]["leiosPossessionProof"],
        }
    temporary = genesis_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(genesis))
    temporary.replace(genesis_path)


if __name__ == "__main__":
    if sys.argv[1] == "--scale-periods":
        scale_periods(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
    elif sys.argv[1] == "--verify":
        verify_seeded(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), int(sys.argv[4]))
    elif sys.argv[1] == "--extract-pool-params":
        extract_pool_params(
            pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4])
        )
    elif sys.argv[1] == "--omit-pool":
        omit_pool_from_genesis(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
    elif sys.argv[1] == "--rotation-registration-cert":
        create_rotation_registration_cert(
            pathlib.Path(sys.argv[2]),
            pathlib.Path(sys.argv[3]),
            pathlib.Path(sys.argv[4]),
            int(sys.argv[5]),
        )
    else:
        seed(
            pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
        )
