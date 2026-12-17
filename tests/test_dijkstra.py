"""Exercise the immutable batch oracle without a node or a paid campaign."""

from __future__ import annotations

import contextlib
import copy
import importlib
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(
    0,
    str(
        pathlib.Path(__file__).resolve().parents[1]
        / "components/gov-cli/composer/governance-python"
    ),
)
d = importlib.import_module("helper_dijkstra")
driver = importlib.import_module("parallel_driver_dijkstra")
recovery = importlib.import_module("eventually_dijkstra")


class DijkstraOracle(unittest.TestCase):
    def setUp(self):
        self.sdk = self.enterContext(mock.patch.object(d, "sdk"))
        self.state = {
            "rejection_observed": True,
            "batches": {
                "invalid": {
                    "inputs": ["negative#0"],
                    "references": [],
                    "before": {"negative#0": {"address": "private", "value": {"lovelace": 20}}},
                    "outputs": {"bad#0": {}},
                    "txid": "bad",
                },
                "valid": {
                    "inputs": ["positive#0"],
                    "references": ["reference#0"],
                    "before": {
                        "reference#0": {"address": "reference", "referenceScript": {"hash": "h"}}
                    },
                    "outputs": {"good#0": {"address": "recipient", "value": {"lovelace": 10}}},
                    "txid": "good",
                },
            },
        }
        self.found = {
            **copy.deepcopy(self.state["batches"]["invalid"]["before"]),
            **copy.deepcopy(self.state["batches"]["valid"]["before"]),
            **copy.deepcopy(self.state["batches"]["valid"]["outputs"]),
        }

    def observe(self):
        with mock.patch.object(d, "stable_utxos", return_value=({"hash": "immutable"}, self.found)):
            return d.observe(mock.Mock(), "atomicity", self.state)

    def invariant(self, name):
        return next(c.args[0] for c in self.sdk.always.call_args_list if c.args[1] == name)

    def test_exact_control_and_unchanged_negative_complete(self):
        self.assertTrue(self.observe())
        self.assertTrue(self.invariant("dijkstra_atomicity_invalid_has_no_effects"))

    def test_first_child_partial_commit_is_a_failure(self):
        self.found["bad#0"] = {"address": "unwanted"}
        self.assertFalse(self.observe())
        self.assertFalse(self.invariant("dijkstra_atomicity_invalid_has_no_effects"))

    def test_negative_input_consumption_is_a_failure(self):
        del self.found["negative#0"]
        self.assertFalse(self.observe())
        self.assertFalse(self.invariant("dijkstra_atomicity_invalid_has_no_effects"))

    def test_wrong_recipient_or_extra_asset_is_not_exact(self):
        self.found["good#0"]["value"]["unexpected_asset"] = 1
        self.assertFalse(self.observe())
        self.assertFalse(self.invariant("dijkstra_atomicity_valid_effects_exact"))

    def test_reference_script_must_be_preserved(self):
        self.found["reference#0"]["referenceScript"]["hash"] = "different"
        self.assertFalse(self.observe())
        self.assertFalse(self.invariant("dijkstra_atomicity_valid_effects_exact"))

    def test_unconfirmed_control_is_not_a_safety_failure(self):
        del self.found["good#0"]
        self.found["positive#0"] = {}
        self.assertFalse(self.observe())
        self.assertEqual(len(self.sdk.always.call_args_list), 1)

    def test_transport_failure_is_not_rejection_evidence(self):
        self.state["rejection_observed"] = False
        self.assertFalse(self.observe())

    def test_moving_immutable_view_is_unknown(self):
        c = mock.Mock()
        c.g_query.query_cli.side_effect = [
            json.dumps({"hash": "a", "slot": 3}),
            "{}",
            json.dumps({"hash": "b", "slot": 4}),
        ]
        with self.assertRaisesRegex(ValueError, "moving"):
            d.stable_utxos(c, ["tx#0"])

    def test_malformed_utxo_response_is_unknown(self):
        c = mock.Mock()
        c.g_query.query_cli.side_effect = [
            json.dumps({"hash": "a", "slot": 3}),
            "[]",
            json.dumps({"hash": "a", "slot": 3}),
        ]
        with self.assertRaises(ValueError):
            d.stable_utxos(c, ["tx#0"])

    def test_conway_or_disabled_mode_has_no_sdk_or_workload_effects(self):
        for flag, leios in (("false", True), ("true", False)):
            with (
                mock.patch.dict(d.os.environ, {"DIJKSTRA_CHECKS": flag}),
                mock.patch.object(d.leios, "enabled", return_value=leios),
                mock.patch.object(d, "tick") as tick,
            ):
                self.assertEqual(driver.main(), 0)
                self.assertEqual(recovery.main(), 0)
                tick.assert_not_called()
        self.assertEqual(self.sdk.mock_calls, [])

    def test_recovery_keeps_both_scenarios_progressing(self):
        with (
            mock.patch.object(d, "enabled", return_value=True),
            mock.patch.object(d, "recovery_seconds", return_value=30),
            mock.patch.object(d, "confirmation_seconds", return_value=10),
            mock.patch.object(d.time, "sleep"),
            mock.patch.object(d, "tick", side_effect=[False, True, True]) as tick,
        ):
            recovery.main()
        self.assertEqual(
            [call.args[0] for call in tick.call_args_list], ["atomicity", "timelock", "atomicity"]
        )

    def test_only_one_first_command_is_shipped(self):
        directory = pathlib.Path(d.__file__).parent
        self.assertEqual(sorted(p.name for p in directory.glob("first_*.py")), ["first_setup.py"])

    def test_conway_preparation_never_starts_dijkstra_python(self):
        with (
            mock.patch.object(d, "enabled", return_value=False),
            mock.patch.object(d.subprocess, "run") as run,
        ):
            self.assertTrue(d.prepare_external())
            run.assert_not_called()

    def test_cli_worst_case_is_charged_before_launch(self):
        budget = d.Budget(4)
        with (
            mock.patch.object(d.g, "make_cluster", return_value=mock.Mock(command_era="dijkstra")),
            mock.patch.object(d.subprocess, "run") as run,
        ):
            c = d.cluster(budget)
            with self.assertRaises(d.BudgetExhaustedError):
                c.cli(["query", "tip"])
            run.assert_not_called()
        self.assertEqual(budget.remaining, 0)

    def test_production_funding_can_mature_without_spending_budget_on_fast_polls(self):
        elapsed = [0]
        first = [True]

        def prepare(c, _case, _state):
            if first[0]:
                # Conservative allowance for keys, faucet lock, build and confirmation.
                c.dijkstra_allowance.reserve(355)
                first[0] = False
            c.dijkstra_allowance.reserve(15)  # Three immutable queries.
            if elapsed[0] >= 450:  # 1.5 production confirmation windows.
                c.dijkstra_allowance.reserve(150)  # Assemble both independent lanes.
                return True
            return False

        with (
            mock.patch.object(d, "confirmation_seconds", return_value=300),
            mock.patch.object(d, "locked", return_value=contextlib.nullcontext({})),
            mock.patch.object(d.g, "make_cluster", return_value=mock.Mock(command_era="dijkstra")),
            mock.patch.object(d, "prepare", side_effect=prepare),
            mock.patch.object(
                d.time, "sleep", side_effect=lambda n: elapsed.__setitem__(0, elapsed[0] + n)
            ),
        ):
            self.assertTrue(d.setup_case("atomicity"))
        self.assertEqual(elapsed[0], 450)

    def test_exhausted_atomicity_does_not_consume_timelock_budget(self):
        seen = []

        def tick(case, budget):
            seen.append((case, budget.remaining))
            if case == "atomicity":
                budget.reserve(31)
            return True

        with (
            mock.patch.object(d, "enabled", return_value=True),
            mock.patch.object(d, "recovery_seconds", return_value=30),
            mock.patch.object(d, "confirmation_seconds", return_value=10),
            mock.patch.object(d, "tick", side_effect=tick),
        ):
            recovery.main()
        self.assertEqual(seen, [("atomicity", 30), ("timelock", 30)])

    def test_stalled_funding_confirmation_consumes_its_sleep_and_query_budget(self):
        instance = mock.Mock(command_era="dijkstra")
        instance.g_query.get_utxo.return_value = [mock.Mock()]
        budget = d.Budget(10)
        with (
            mock.patch.object(d.g, "make_cluster", return_value=instance),
            mock.patch.object(d.time, "sleep"),
        ):
            c = d.cluster(budget)
            with self.assertRaises(d.BudgetExhaustedError):
                c.g_transaction.submit_tx(tx_file=pathlib.Path("funding.signed"), txins=[])
        self.assertEqual(instance.g_transaction.submit_tx_bare.call_count, 3)


if __name__ == "__main__":
    unittest.main()
