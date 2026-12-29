"""Regressions for Leios voting-key bootstrap prerequisites."""

from __future__ import annotations

import importlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(
    0,
    str(
        pathlib.Path(__file__).resolve().parents[1]
        / "components/gov-cli/composer/governance-python"
    ),
)
setup = importlib.import_module("first_setup")


class EpochWait(unittest.TestCase):
    def test_leios_backs_off_until_boundary_and_retries_failed_reads(self) -> None:
        cluster = mock.Mock(slot_length=0.2)
        cluster.g_query.get_tip.side_effect = [
            {"epoch": 0, "slotsToEpochEnd": 12000},
            OSError("relay offline"),
            {"epoch": 0, "slotsToEpochEnd": 40},
            {"epoch": 1},
        ]
        with (
            mock.patch.object(setup.g, "GOV_COMMAND_ERA", "dijkstra"),
            mock.patch.object(setup.g.time, "sleep") as sleep,
        ):
            assert setup.g.wait_for_epoch(cluster, 1)
            assert sleep.call_args_list == [mock.call(60), mock.call(5), mock.call(8)]

    def test_stalled_leios_tip_keeps_existing_timeout(self) -> None:
        cluster = mock.Mock(slot_length=0.2)
        cluster.g_query.get_tip.return_value = {"epoch": 0, "slotsToEpochEnd": 12000}
        with (
            mock.patch.object(setup.g, "GOV_COMMAND_ERA", "dijkstra"),
            mock.patch.object(setup.g.time, "sleep") as sleep,
        ):
            assert not setup.g.wait_for_epoch(cluster, 1, 70)
            assert sleep.call_args_list == [mock.call(60), mock.call(10)]

    def test_conway_retains_five_second_epoch_queries(self) -> None:
        cluster = mock.Mock()
        cluster.g_query.get_epoch.side_effect = [0, 1]
        with (
            mock.patch.object(setup.g, "GOV_COMMAND_ERA", "conway"),
            mock.patch.object(setup.g.time, "sleep") as sleep,
        ):
            assert setup.g.wait_for_epoch(cluster, 1)
            sleep.assert_called_once_with(5)
        cluster.g_query.get_tip.assert_not_called()


class LeiosBootstrap(unittest.TestCase):
    def test_newer_key_state_schema(self):
        self.assertEqual(
            setup._leios_public_key(
                {
                    "spsBlsKey": {"bksKey": {"blsPubKey": "01" * 96}, "bksRegEpoch": 1},
                }
            ),
            "01" * 96,
        )
        self.assertIsNone(setup._leios_public_key({"spsBlsKey": None}))
        self.assertEqual(
            setup._leios_public_key({"blsKey": {"bksKey": {"blsPubKey": "02" * 96}}}),
            "02" * 96,
        )

    def fixture(self, major=12):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = pathlib.Path(temporary.name)
        (root / "shelley").mkdir()
        (root / "shelley/genesis.json").write_text(
            json.dumps(
                {
                    "protocolParams": {"protocolVersion": {"major": major}},
                }
            )
        )
        pool = root / "pools/node-pool1"
        pool.mkdir(parents=True)
        (pool / "bls.vkey").write_text(json.dumps({"cborHex": "5860" + "01" * 96}))
        patches = mock.patch.multiple(setup.g, GOV=root, GOV_STATE_DIR=root, NUM_POOLS=1)
        patches.start()
        self.addCleanup(patches.stop)
        return mock.Mock()

    def test_conway_does_not_register_bls_properties(self):
        cluster = self.fixture(major=10)
        with mock.patch.object(setup, "sdk") as sdk:
            self.assertTrue(setup._leios_pool_keys(cluster))
        self.assertEqual(sdk.mock_calls, [])
        self.assertEqual(cluster.mock_calls, [])

    def test_rotation_registers_p1_in_the_first_setup_transaction(self):
        root = pathlib.Path(setup.g.GOV)
        with (
            mock.patch.object(setup.bls_rotation, "enabled", return_value=True),
            mock.patch.object(setup.g, "GOV", root),
        ):
            certificates, signing_keys = setup._rotation_pool_registration()
        pool = root / "pools/node-pool1"
        self.assertEqual(certificates, [pool / "register.cert"])
        self.assertEqual(signing_keys, [pool / "owner-stake.skey", pool / "cold.skey"])

    def test_rotation_registers_and_delegates_the_pool_owner_stake(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            pool = root / "pools/node-pool1"
            pool.mkdir(parents=True)
            with (
                mock.patch.object(setup.g, "GOV", root),
                mock.patch.object(setup.bls_rotation, "ROOT", root / "rotation"),
                mock.patch.object(setup.bls_rotation, "enabled", return_value=True),
                mock.patch.object(
                    setup.bls_rotation, "_pool_params", return_value={"pledge": 1_000}
                ),
                mock.patch.object(setup.g, "build_sign_submit") as submit,
            ):
                cluster = mock.Mock()
                cluster.cli.return_value.stdout = b"11" * 28
                cluster.g_stake_pool.get_stake_pool_id.return_value = "pool1owner"
                cluster.g_query.get_address_deposit.return_value = 400
                cluster.g_query.get_stake_addr_info.return_value = mock.Mock(
                    registration_deposit=-1,
                    delegation="",
                    delegation_hex="",
                )
                cluster.g_query.get_utxo.return_value = []
                cluster.g_address.gen_payment_addr_and_keys.return_value = mock.Mock(
                    address="addr_test_owner",
                    vkey_file=root / "rotation/owner-stake/owner-payment.vkey",
                    skey_file=root / "rotation/owner-stake/owner-payment.skey",
                )
                cluster.g_stake_address.gen_stake_addr_registration_cert.return_value = (
                    root / "rotation/owner-stake/owner.reg.cert"
                )
                cluster.g_stake_address.gen_stake_addr_delegation_cert.return_value = (
                    root / "rotation/owner-stake/owner.deleg.cert"
                )

                self.assertTrue(setup._rotation_owner_stake_setup(cluster))

            self.assertEqual(submit.call_count, 2)
            funding = submit.call_args_list[0].kwargs
            self.assertEqual(funding["txouts"][0].amount, 10_001_400)
            delegation = submit.call_args_list[1].kwargs
            self.assertEqual(len(delegation["certificate_files"]), 2)
            self.assertEqual(delegation["signing_key_files"], [pool / "owner-stake.skey"])
            self.assertEqual(delegation["src_addr"].address, "addr_test_owner")

            owner_dir = root / "rotation/owner-stake"
            (owner_dir / "owner-payment.vkey").touch()
            (owner_dir / "owner-payment.skey").touch()
            (owner_dir / "owner-stake-credential_stake.addr").write_text("stake_test_owner")
            cluster.g_query.get_stake_addr_info.return_value = mock.Mock(
                registration_deposit=400,
                delegation="pool1owner",
                delegation_hex="11" * 28,
            )
            cluster.g_query.get_utxo.return_value = [mock.Mock(coin="lovelace", amount=1_000)]
            submit.reset_mock()
            self.assertTrue(setup._rotation_owner_stake_setup(cluster))
            submit.assert_not_called()

    def test_rotation_does_not_require_p1_to_be_in_genesis(self):
        cluster = self.fixture()
        with (
            mock.patch.object(setup.bls_rotation, "enabled", return_value=True),
            mock.patch.object(setup, "sdk"),
        ):
            self.assertTrue(setup._leios_pool_keys(cluster))
        cluster.g_query.get_pool_state.assert_not_called()

    def test_genesis_key_is_verified_without_pool_update(self):
        cluster = self.fixture()
        cluster.g_query.get_pool_state.return_value = mock.Mock(
            pool_params={"spsLeiosKey": {"leiosPubKey": "01" * 96}},
            future_pool_params={},
        )
        with (
            mock.patch.object(setup, "sdk"),
            mock.patch.object(setup.g, "build_sign_submit") as submit,
        ):
            self.assertTrue(setup._leios_pool_keys(cluster))
        submit.assert_not_called()
        cluster.cli.assert_not_called()

    def test_missing_genesis_key_is_not_repaired_with_a_delayed_pool_update(self):
        cluster = self.fixture()
        cluster.g_query.get_pool_state.return_value = mock.Mock(
            pool_params={"spsLeiosKey": None},
            future_pool_params={},
        )
        with mock.patch.object(setup, "sdk") as sdk:
            self.assertFalse(setup._leios_pool_keys(cluster))
        sdk.unreachable.assert_called_once_with("leios_pool_keys_setup_failed")
        cluster.cli.assert_not_called()

    def test_direct_pool_state_is_checked_when_stable_parser_has_no_params(self):
        cluster = self.fixture()
        cluster.g_query.get_pool_state.return_value = mock.Mock(pool_params={})
        cluster.g_query.query_cli.return_value = json.dumps(
            {"pool": {"blsKey": {"bksKey": {"blsPubKey": "01" * 96}}}}
        )
        with mock.patch.object(setup, "sdk"):
            self.assertTrue(setup._leios_pool_keys(cluster))

    def test_future_direct_key_is_not_active_genesis_evidence(self):
        cluster = self.fixture()
        cluster.g_query.get_pool_state.return_value = mock.Mock(pool_params={})
        cluster.g_query.query_cli.return_value = json.dumps(
            {
                "pool": {
                    "blsKey": None,
                    "futureStakePoolParams": {"blsKey": {"bksKey": {"blsPubKey": "01" * 96}}},
                }
            }
        )
        with mock.patch.object(setup, "sdk"):
            self.assertFalse(setup._leios_pool_keys(cluster))

    def test_pending_key_does_not_pass_active_confirmation(self):
        cluster = self.fixture()
        cluster.g_query.get_pool_state.return_value = mock.Mock(
            pool_params={"spsLeiosKey": None},
            future_pool_params={"spsLeiosKey": {"leiosPubKey": "01" * 96}},
        )
        with mock.patch.object(setup, "sdk") as sdk:
            self.assertFalse(setup._leios_pool_keys(cluster, confirm=True))
        sdk.unreachable.assert_called_once_with("leios_pool_keys_setup_failed")


if __name__ == "__main__":
    unittest.main()
