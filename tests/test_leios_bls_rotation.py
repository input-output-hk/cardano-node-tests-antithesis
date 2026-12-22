"""BLS rotation helpers, without a live Leios testnet."""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

DRIVERS = (
    pathlib.Path(__file__).resolve().parents[1] / "components/gov-cli/composer/governance-python"
)
sys.path.insert(0, str(DRIVERS))
import helper_leios_bls_rotation as rotation  # noqa: E402


class BlsRotation(unittest.TestCase):
    def setUp(self):
        self.sdk = mock.patch.object(rotation, "sdk").start()
        self.addCleanup(mock.patch.stopall)

    def test_pool_genesis_params_support_both_layouts(self):
        params = {"pledge": 10, "cost": 20, "margin": 0}
        for genesis in [
            {"staking": {"pools": {"pool-id": params}}},
            {"extraConfig": {"stakePools": {"data": {"pool-id": params}}}},
        ]:
            self.assertEqual(rotation._pool_genesis_params(genesis, "pool-id"), params)

    def test_pool_parameters_can_be_staged_when_p1_is_removed_from_genesis(self):
        params = {"pledge": 10, "cost": 20, "margin": 0}
        with tempfile.TemporaryDirectory() as directory:
            pool = pathlib.Path(directory)
            (pool / "pool-params.json").write_text(
                json.dumps({"pool_id": "pool-id", "params": params})
            )
            with mock.patch.object(rotation, "POOL", pool):
                self.assertEqual(rotation._pool_params("pool-id"), params)
                with self.assertRaisesRegex(ValueError, "do not match"):
                    rotation._pool_params("other-pool")

    def test_missing_pool_params_are_not_silently_ignored(self):
        with self.assertRaisesRegex(ValueError, "missing from Leios genesis"):
            rotation._pool_genesis_params({"staking": {"pools": {}}}, "pool-id")

    def test_margin_formats(self):
        self.assertEqual(rotation._margin_arg(0.25), "0.25")
        self.assertEqual(rotation._margin_arg({"numerator": 1, "denominator": 4}), "1/4")
        self.assertEqual(rotation._margin_arg([1, 4]), "1/4")
        with self.assertRaises(TypeError):
            rotation._margin_arg(None)

    def test_committee_key_requires_supported_shape(self):
        self.assertEqual(rotation._committee_key({"seatVKey": None}), None)
        key = "ab" * 96
        self.assertEqual(rotation._committee_key({"seatVKey": key}), key)
        with self.assertRaisesRegex(ValueError, "unsupported Leios committee key"):
            rotation._committee_key({"seatVKey": "not-a-key"})

    def test_p1_forging_requires_a_post_reload_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            trace = root / "leios_endorser" / "tracking.json"
            trace.parent.mkdir()
            trace.write_text(
                '{"blocks":{"old":{"forger":"p1","slot":10},"other":{"forger":"p2","slot":12}}}'
            )
            with mock.patch.object(rotation.g, "GOV", root):
                self.assertFalse(rotation._p1_forged_after_reload(10))
                trace.write_text(
                    '{"blocks":{"new":{"forger":"p1","slot":11},"other":{"forger":"p2","slot":12}}}'
                )
                self.assertTrue(rotation._p1_forged_after_reload(10))

    def test_completion_waits_for_signer_reload_and_a_p1_block(self):
        key = "ab" * 96
        pool_id = "11" * 28
        ledger = {"stateBefore": {}}
        snapshot = {
            "snapShot": {
                "stakePoolsSnapShot": {
                    pool_id: {"stake": 1, "stakeRatio": "1/1"},
                }
            },
            "leiosCommittee": [{"seatWeight": "1/1", "seatVKey": key}],
        }
        cluster = mock.Mock()
        cluster.g_query.get_ledger_state.return_value = ledger
        cluster.g_query.get_slot_no.return_value = 100
        rotation_state = {
            "pool_id": pool_id,
            "old_public_key": "cd" * 96,
            "new_public_key": key,
            "new_skey": "/tmp/new-bls.skey",
            "signer_switched": False,
        }
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(rotation, "_active_pool_key", return_value=key),
            mock.patch.object(rotation, "_set_snapshot", return_value=snapshot),
            mock.patch.object(rotation, "_rotate_node_signer") as replace_signer,
            mock.patch.object(rotation, "_p1_forged_after_reload", return_value=True),
        ):
            new_key = pathlib.Path(directory) / "new.skey"
            new_key.write_bytes(b"new signing key")
            rotation_state["new_skey"] = str(new_key)
            marker = pathlib.Path(directory) / "loaded-key.sha256"
            with mock.patch.object(rotation, "P1_LOADED_KEY", marker):
                self.assertFalse(rotation.observe(cluster, rotation_state))
                replace_signer.assert_called_once_with(rotation_state)
                self.assertTrue(rotation_state["signer_switched"])
                self.assertTrue(rotation_state["submitted"])

                marker.write_text(hashlib.sha256(new_key.read_bytes()).hexdigest())
                self.assertFalse(rotation.observe(cluster, rotation_state))
                self.assertEqual(rotation_state["switch_slot"], 100)
                self.assertTrue(rotation.observe(cluster, rotation_state))
                self.sdk.sometimes.assert_any_call(
                    True,
                    "leios_bls_rotation_p1_forged_after_key_reload",
                    {"pool_id": pool_id, "key": key},
                )
                self.sdk.sometimes.assert_any_call(
                    True,
                    "leios_bls_rotation_complete",
                    {"pool_id": pool_id, "key": key},
                )
                self.assertTrue(rotation_state["complete"])

    def test_disabled_rotation_does_not_prepare(self):
        with (
            mock.patch.object(rotation, "enabled", return_value=False),
            mock.patch.object(rotation, "locked") as locked,
        ):
            self.assertTrue(rotation.prepare())
        locked.assert_not_called()

    def test_pending_funding_utxo_is_not_rebroadcast(self):
        cluster = mock.Mock()
        cluster.g_query.get_utxo.return_value = [mock.Mock(coin="lovelace", amount=50_000_000)]
        cluster.g_query.query_cli.return_value = json.dumps({"slot": 100})
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(rotation, "ROOT", pathlib.Path(directory)),
            mock.patch.object(rotation, "fixtures", return_value={"address": "addr"}),
            mock.patch.object(rotation, "_immutable_utxos", return_value=[]),
            mock.patch.object(rotation.g, "build_sign_submit") as submit,
        ):
            self.assertFalse(rotation.prepare_step(cluster, {}))
        cluster.g_transaction.submit_tx_bare.assert_not_called()
        submit.assert_not_called()

    def test_expired_funding_transaction_is_replaced_with_a_bounded_one(self):
        cluster = mock.Mock()
        cluster.g_query.query_cli.return_value = json.dumps({"slot": 1_000})
        cluster.g_query.get_slot_no.return_value = 2_000
        cluster.g_query.get_utxo.return_value = []
        cluster.epoch_length = 500
        state = {"funding": {"txid": "expired", "expiry": 900}}
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(rotation, "ROOT", pathlib.Path(directory)),
            mock.patch.object(rotation, "fixtures", return_value={"address": "addr"}),
            mock.patch.object(rotation, "_immutable_utxos", return_value=[]),
            mock.patch.object(rotation.g, "build_sign_submit") as submit,
            mock.patch.object(rotation, "save") as save,
        ):
            self.assertFalse(rotation.prepare_step(cluster, state))
            kwargs = submit.call_args.kwargs
            self.assertEqual(kwargs["invalid_hereafter"], 2_500)
            kwargs["before_submit"]("replacement")
            self.assertEqual(state["funding"], {"txid": "replacement", "expiry": 2_500})
            save.assert_called_once_with(state)
        cluster.g_transaction.submit_tx_bare.assert_not_called()

    def test_rotation_retries_after_dropped_submission_and_rollback(self):
        old_key, new_key = "ab" * 96, "cd" * 96
        pool_id = "11" * 28
        signed = "/journal/rotation.signed"
        state = {
            "rotation": {
                "pool_id": pool_id,
                "old_public_key": old_key,
                "new_public_key": new_key,
                "pool_cost": 600,
                "signed": signed,
                # Journals from before the fix may contain a submission receipt.
                "submitted": True,
            }
        }
        cluster = mock.Mock()
        cluster.g_query.get_protocol_params.return_value = {"minPoolCost": 600}
        ledger_states = []
        for key in (old_key, old_key, new_key, old_key):
            ledger_states.append(
                {
                    "stateBefore": {
                        "esLState": {
                            "delegationState": {
                                "pstate": {
                                    "stakePools": {
                                        pool_id: {"blsKey": {"bksKey": {"blsPubKey": key}}}
                                    }
                                }
                            }
                        },
                        "esSnapshots": {
                            "pstakeSet": {
                                "snapShot": {"stakePoolsSnapShot": {}},
                                "leiosCommittee": [],
                            }
                        },
                    }
                }
            )
        cluster.g_query.get_ledger_state.side_effect = ledger_states
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(rotation, "ROOT", pathlib.Path(directory)),
            mock.patch.object(
                rotation.g, "SETUP_MARKER", mock.Mock(exists=mock.Mock(return_value=True))
            ),
            mock.patch.object(rotation.g, "make_cluster", return_value=cluster),
        ):
            rotation.save(state)
            # Each tick reloads the actual journal, as a fresh driver process does.
            # Retry a lost receipt, retry a dropped tx, pause while present on-chain,
            # then resume after rollback to the original key.
            for expected_submissions, on_chain in ((1, False), (2, False), (2, True), (3, False)):
                assert not rotation.tick(submit=True)
                assert cluster.g_transaction.submit_tx_bare.call_count == expected_submissions
                saved = json.loads((rotation.ROOT / "tracking.json").read_text())
                assert saved["rotation"]["submitted"] is on_chain
        assert (
            cluster.g_transaction.submit_tx_bare.call_args_list == [mock.call(tx_file=signed)] * 3
        )

    def test_initial_onchain_pool_must_be_in_set_snapshot_before_faults(self):
        key = "ab" * 96
        pool_id = "11" * 28
        ledger = {
            "stateBefore": {
                "esLState": {
                    "delegationState": {
                        "pstate": {
                            "stakePools": {pool_id: {"blsKey": {"bksKey": {"blsPubKey": key}}}}
                        }
                    }
                }
            }
        }
        snapshot = {
            "snapShot": {
                "stakePoolsSnapShot": {
                    pool_id: {"stake": 1, "stakeRatio": "1/1"},
                }
            },
            "leiosCommittee": [{"seatWeight": "1/1", "seatVKey": key}],
        }
        cluster = mock.Mock()
        cluster.cli.return_value.stdout = pool_id.encode()
        cluster.g_query.get_ledger_state.return_value = ledger
        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(rotation, "POOL", pathlib.Path(directory)),
            mock.patch.object(rotation, "_set_snapshot", return_value=snapshot),
        ):
            (pathlib.Path(directory) / "cold.vkey").touch()
            (pathlib.Path(directory) / "bls.vkey").write_text(json.dumps({"cborHex": "5860" + key}))
            self.assertTrue(rotation.initial_pool_ready(cluster))
            self.sdk.sometimes.assert_any_call(
                True,
                "leios_bls_rotation_initial_committee_key_ready",
                {"pool_id": pool_id, "key": key},
            )
            snapshot["leiosCommittee"][0]["seatVKey"] = "cd" * 96
            self.assertFalse(rotation.initial_pool_ready(cluster))
            self.sdk.sometimes.assert_any_call(
                False,
                "leios_bls_rotation_initial_committee_key_ready",
                {"pool_id": pool_id, "key": key},
            )


if __name__ == "__main__":
    unittest.main()
