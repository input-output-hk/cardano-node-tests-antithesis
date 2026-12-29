"""Recovery must drive fresh payments, without leaking Leios checks into Conway."""

from __future__ import annotations

import contextlib
import importlib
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
recovery = importlib.import_module("eventually_leios_transactions")


class RecoveryBudget(unittest.TestCase):
    def test_production_budget_covers_fresh_payments_and_immutability(self):
        cluster = mock.Mock(
            genesis={"securityParam": 150, "activeSlotsCoeff": 0.1}, slot_length=0.2
        )
        with mock.patch.object(recovery.g, "make_cluster", return_value=cluster):
            self.assertEqual(recovery.recovery_checks(), 240)

    def test_short_network_keeps_minimum_bounded_window(self):
        cluster = mock.Mock(genesis={"securityParam": 8, "activeSlotsCoeff": 0.1}, slot_length=0.2)
        with mock.patch.object(recovery.g, "make_cluster", return_value=cluster):
            self.assertEqual(recovery.recovery_checks(), 24)


class LeiosRecovery(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(contextlib.ExitStack())
        self.state = {"payments": [{"expiry": 1}]}

        def patch(target, **kwargs):
            return stack.enter_context(mock.patch(target, **kwargs))

        self.enabled = patch("eventually_leios_transactions.t.enabled", return_value=True)
        self.marker = stack.enter_context(
            mock.patch.object(recovery.g.SETUP_MARKER.__class__, "exists", return_value=True)
        )
        self.make_cluster = patch("eventually_leios_transactions.g.make_cluster")
        patch("eventually_leios_transactions.recovery_checks", return_value=2)
        self.observe = patch("eventually_leios_transactions.observer.main")
        self.submit = patch("eventually_leios_transactions.submitter.main")
        patch(
            "eventually_leios_transactions.t.locked",
            return_value=contextlib.nullcontext(self.state),
        )
        self.sleep = patch("eventually_leios_transactions.time.sleep")
        self.sdk = patch("eventually_leios_transactions.sdk")

    def test_conway_has_no_sdk_or_cluster_calls(self):
        self.enabled.return_value = False
        self.assertEqual(recovery.main(), 0)
        self.assertEqual(self.sdk.mock_calls, [])
        recovery.g.make_cluster.assert_not_called()
        self.observe.assert_not_called()
        self.submit.assert_not_called()

    def test_missing_setup_still_registers_mandatory_coverage(self):
        self.marker.return_value = False
        self.assertEqual(recovery.main(), 0)
        self.sdk.sometimes.assert_called_once_with(
            False, "leios_tx_certified_and_immutable", mock.ANY
        )
        self.observe.assert_not_called()
        self.submit.assert_not_called()

    def test_expired_pre_warmup_payments_are_replaced_before_success(self):
        def observe():
            if self.observe.call_count == 1:
                self.state["payments"] = []
            else:
                self.assertEqual(self.state["payments"], [{"expiry": 301}])
                self.state["complete"] = True

        def submit(*, recovery: bool):
            assert recovery
            self.assertEqual(self.state["payments"], [])
            self.state["payments"] = [{"expiry": 301}]

        self.observe.side_effect, self.submit.side_effect = observe, submit
        self.assertEqual(recovery.main(), 0)
        self.assertEqual(self.observe.call_count, 2)
        self.submit.assert_called_once()
        self.sleep.assert_called_once_with(recovery.POLL_SECONDS)

    def test_completed_payment_is_rechecked_without_new_submission(self):
        self.state["complete"] = True
        self.assertEqual(recovery.main(), 0)
        self.observe.assert_called_once()
        self.submit.assert_not_called()
        self.sleep.assert_not_called()

    def test_unavailable_evidence_does_not_satisfy_coverage_or_loop_forever(self):
        self.assertEqual(recovery.main(), 0)
        self.assertEqual(self.observe.call_count, 3)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertFalse(self.state.get("complete", False))
        self.sdk.sometimes.assert_any_call(False, "leios_tx_certified_and_immutable", mock.ANY)
        self.sdk.sometimes.assert_called_with(
            True, "leios_tx_recovery_summary", mock.ANY, must_hit=False
        )
        summary = self.sdk.sometimes.call_args.args[2]
        assert not summary["complete"]
        assert summary["attempts"] == 3
        assert summary["peak_counts"]["payments"] == 1
        self.sdk.always.assert_not_called()
        self.make_cluster.assert_not_called()

    def test_summary_retains_evidence_after_batch_retirement(self) -> None:
        self.state["payments"] = [{"ebs": {"eb": 1}, "included": True}]

        def observe() -> None:
            if self.observe.call_count == 2:
                self.state["payments"] = []

        self.observe.side_effect = observe
        assert recovery.main() == 0
        summary = self.sdk.sometimes.call_args.args[2]
        assert summary["last"]["payments"] == 0
        assert summary["peak_counts"]["payments_in_eb"] == 1
        assert summary["peak_counts"]["immutable_payments"] == 1


if __name__ == "__main__":
    unittest.main()
