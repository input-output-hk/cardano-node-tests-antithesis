"""Genesis voting keys must match producer credentials before snapshots exist."""

from __future__ import annotations

import copy
import importlib.util
import json
import pathlib
import re
import tempfile
import unittest
from unittest import mock

import cbor2

PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "components/gov-configurator/seed_leios_genesis.py"
)
SPEC = importlib.util.spec_from_file_location("seed_leios_genesis", PATH)
genesis = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(genesis)


class LeiosGenesis(unittest.TestCase):
    def test_fast_periods_preserve_slot_counts_and_other_parameters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            shelley, dijkstra = root / "shelley.json", root / "dijkstra.json"
            shelley.write_text('{"slotLength":0.2}')
            original = {
                "leiosAnnouncementPeriodLength": 1000,
                "leiosVotePeriodLength": 4000,
                "leiosDiffusionPeriodLength": 7000,
                "leiosQuorumStakeThreshold": 0.75,
                "perasCertBoost": 0,
            }
            dijkstra.write_text(json.dumps(original))
            genesis.scale_periods(shelley, dijkstra)
            result = json.loads(dijkstra.read_text())
            self.assertEqual(
                [
                    result.pop(k)
                    for k in (
                        "leiosAnnouncementPeriodLength",
                        "leiosVotePeriodLength",
                        "leiosDiffusionPeriodLength",
                    )
                ],
                [200, 800, 1400],
            )
            self.assertEqual(result, {"leiosQuorumStakeThreshold": 0.75, "perasCertBoost": 0})
            self.assertEqual((3 * 200 + 800 + 1400) // 200, 14)

    def test_changed_upstream_period_does_not_get_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            shelley, dijkstra = root / "shelley.json", root / "dijkstra.json"
            shelley.write_text('{"slotLength":0.2}')
            dijkstra.write_text('{"leiosAnnouncementPeriodLength":900}')
            before = dijkstra.read_bytes()
            with self.assertRaisesRegex(ValueError, "unreviewed"):
                genesis.scale_periods(shelley, dijkstra)
            self.assertEqual(dijkstra.read_bytes(), before)

    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pool = self.root / "nodes/node-pool1"
        self.pool.mkdir(parents=True)
        self.pool_id = "11" * 28
        self.key, self.proof = bytes.fromhex("22" * 96), bytes.fromhex("33" * 48)
        self.cert = [
            3,
            bytes.fromhex(self.pool_id),
            b"v" * 32,
            [self.key, self.proof],
            123,
            456,
            [0, 1],
            b"account",
            [],
            [],
            None,
        ]
        self.vkey = self.pool / "bls.vkey"
        self.vkey.write_text(json.dumps({"cborHex": cbor2.dumps(self.key).hex()}))
        self.path = self.root / "genesis.json"
        self.original = {
            "protocolParams": {"protocolVersion": {"major": 12}},
            "staking": {
                "pools": {
                    self.pool_id: {
                        "pledge": 123,
                        "cost": 456,
                        "margin": 0,
                        "relays": [],
                        "metadata": None,
                    }
                },
                "stake": {"credential": self.pool_id},
            },
            "initialFunds": {"address": 1000000},
        }
        self.path.write_text(json.dumps(self.original))

    def seed(self):
        def certificate(command, **_kwargs):
            pathlib.Path(command[-1]).write_text(
                json.dumps({"cborHex": cbor2.dumps(self.cert).hex()})
            )

        with (
            mock.patch.object(genesis.subprocess, "check_output", return_value=self.pool_id + "\n"),
            mock.patch.object(genesis.subprocess, "run", side_effect=certificate),
        ):
            genesis.seed(self.path, self.root / "nodes", 1, 42)

    def test_only_voting_keys_change_and_both_ledger_schemas_agree(self):
        self.seed()
        result = json.loads(self.path.read_text())
        pool = result["staking"]["pools"][self.pool_id]
        self.assertEqual(
            pool.pop("leiosKey"),
            {
                "leiosPubKey": self.key.hex(),
                "leiosPossessionProof": self.proof.hex(),
            },
        )
        self.assertEqual(
            pool.pop("blsKey"),
            {
                "blsPubKey": self.key.hex(),
                "blsPossessionProof": self.proof.hex(),
            },
        )
        self.assertEqual(result, self.original)

    def test_wrong_producer_key_does_not_publish_genesis(self):
        self.cert[3][0] = b"x" * 96
        with self.assertRaisesRegex(ValueError, "producer voting key"):
            self.seed()
        self.assertEqual(json.loads(self.path.read_text()), self.original)

    def test_wrong_certificate_pool_does_not_publish_genesis(self):
        self.cert[1] = b"x" * 28
        with self.assertRaisesRegex(ValueError, "unexpected pool"):
            self.seed()
        self.assertEqual(json.loads(self.path.read_text()), self.original)

    def test_malformed_proof_does_not_publish_genesis(self):
        self.cert[3][1] = b"x" * 47
        with self.assertRaisesRegex(ValueError, "producer voting key"):
            self.seed()
        self.assertEqual(json.loads(self.path.read_text()), self.original)

    def test_conway_is_byte_identical_and_never_invokes_leios_cli(self):
        data = copy.deepcopy(self.original)
        data["protocolParams"]["protocolVersion"]["major"] = 10
        self.path.write_text(json.dumps(data, indent=2))
        before = self.path.read_bytes()
        with mock.patch.object(genesis, "subprocess") as commands:
            genesis.seed(self.path, self.root / "nodes", 1, 42)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(commands.mock_calls, [])

    def test_missing_genesis_pool_is_not_silently_skipped(self):
        with self.assertRaisesRegex(ValueError, "pool count"):
            genesis.seed(self.path, self.root / "nodes", 3, 42)

    def test_configurator_and_driver_build_the_same_pinned_cli(self):
        components = PATH.parents[1]
        revisions = []
        for component in ["gov-cli", "gov-configurator"]:
            dockerfile = (components / component / "Dockerfile").read_text()
            revisions.append(re.search(r"^ARG LEIOS_NODE_REV=([a-f0-9]{40})$", dockerfile, re.M)[1])
        self.assertEqual(revisions[0], revisions[1])

    def modern(self):
        data = copy.deepcopy(self.original)
        pool = data["staking"]["pools"].pop(self.pool_id)
        pool["metadata"] = {"url": "https://example.com/pool.json", "hash": "00" * 32}
        pool["blsKey"] = {"blsPubKey": self.key.hex(), "blsPossessionProof": self.proof.hex()}
        data["extraConfig"] = {
            "stakePools": {"data": {self.pool_id: pool}},
            "stakeCredentials": {
                "data": {"credential": self.pool_id, "other-credential": "22" * 28}
            },
        }
        self.path.write_text(json.dumps(data))
        (self.pool / "register.cert").write_text(
            json.dumps({"cborHex": cbor2.dumps(self.cert).hex()})
        )
        return data

    def verify(self):
        with mock.patch.object(
            genesis.subprocess, "check_output", return_value=self.pool_id + "\n"
        ):
            genesis.verify_seeded(self.path, self.root / "nodes", 1)

    def test_modern_registration_is_verified_without_rewriting_metadata_or_keys(self):
        self.modern()
        before = self.path.read_bytes()
        self.verify()
        self.assertEqual(self.path.read_bytes(), before)

    def test_extract_and_omit_rotation_pool_only_when_requested(self):
        original = self.modern()
        output = self.root / "gov-data/pools/node-pool1/pool-params.json"
        with mock.patch.object(
            genesis.subprocess, "check_output", return_value=self.pool_id + "\n"
        ):
            genesis.extract_pool_params(self.path, self.pool, output)
            genesis.omit_pool_from_genesis(self.path, self.pool)
        staged = json.loads(output.read_text())
        self.assertEqual(
            staged,
            {
                "pool_id": self.pool_id,
                "params": original["extraConfig"]["stakePools"]["data"][self.pool_id],
            },
        )
        result = json.loads(self.path.read_text())
        self.assertNotIn(self.pool_id, result["extraConfig"]["stakePools"]["data"])
        self.assertEqual(
            result["extraConfig"]["stakeCredentials"]["data"],
            {"other-credential": "22" * 28},
        )
        self.assertEqual(result["staking"]["pools"], original["staking"]["pools"])
        self.assertNotIn(self.pool_id, result["staking"]["stake"].values())

    def test_rotation_registration_certificate_skips_unavailable_metadata_anchor(self):
        params = {
            "params": {
                "pledge": 1000,
                "cost": 500,
                "margin": {"numerator": 1, "denominator": 4},
                "metadata": {"url": "http://localhost:23099/pool1.json", "hash": "00" * 32},
            }
        }
        params_path = self.root / "pool-params.json"
        output_path = self.root / "register.cert"
        params_path.write_text(json.dumps(params))
        with mock.patch.object(genesis.subprocess, "run") as run:
            genesis.create_rotation_registration_cert(params_path, self.pool, output_path, magic=42)
        command = run.call_args.args[0]
        self.assertIn("--pool-pledge", command)
        self.assertIn("--pool-cost", command)
        self.assertIn("1/4", command)
        self.assertNotIn("--pool-metadata-url", command)
        self.assertNotIn("localhost:23099", command)
        run.assert_called_once_with(command, check=True)

    def test_omit_pool_rejects_missing_entry_without_mutating_genesis(self):
        data = self.modern()
        del data["extraConfig"]["stakePools"]["data"][self.pool_id]
        self.path.write_text(json.dumps(data))
        before = self.path.read_bytes()
        with (
            mock.patch.object(genesis.subprocess, "check_output", return_value=self.pool_id + "\n"),
            self.assertRaisesRegex(ValueError, "missing from Leios genesis"),
        ):
            genesis.omit_pool_from_genesis(self.path, self.pool)
        self.assertEqual(self.path.read_bytes(), before)

    def test_modern_genesis_wrong_proof_is_rejected(self):
        data = self.modern()
        data["extraConfig"]["stakePools"]["data"][self.pool_id]["blsKey"]["blsPossessionProof"] = (
            "00" * 48
        )
        self.path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "key/proof"):
            self.verify()

    def test_conflicting_pool_injections_are_rejected(self):
        data = self.modern()
        data["staking"]["pools"] = self.original["staking"]["pools"]
        self.path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
