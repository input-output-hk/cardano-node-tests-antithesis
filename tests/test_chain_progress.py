"""Keep a full stall window while shortening successful Leios probes."""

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
import anytime_chain_progress as probe


class ChainProgress(unittest.TestCase):
    def setUp(self) -> None:
        self.gov = self.enterContext(mock.patch.object(probe, "g"))
        self.gov.GOV_COMMAND_ERA = "dijkstra"
        self.slot = self.gov.make_cluster.return_value.g_query.get_slot_no
        self.sdk = self.enterContext(mock.patch.object(probe, "sdk"))
        self.sleep = self.enterContext(mock.patch.object(probe.time, "sleep"))
        self.enterContext(mock.patch.object(probe, "WINDOW", 20))

    def test_leios_advancing_tip_finishes_early(self) -> None:
        self.slot.side_effect = [100, 103]
        assert probe.main() == 0
        self.sleep.assert_called_once_with(5)
        self.gov.set_chain_verdict.assert_called_once_with("producing", 103)
        self.sdk.sometimes.assert_called_once_with(
            True, "chain_producing", {"blocks": 3, "window_s": 5}
        )
        self.sdk.always.assert_called_once_with(True, "relay_reachable_under_fault")

    def test_flat_tip_needs_full_window(self) -> None:
        self.slot.side_effect = [100, 100, 100]
        assert probe.main() == 0
        assert self.sleep.call_args_list == [mock.call(5), mock.call(15)]
        self.gov.set_chain_verdict.assert_called_once_with("stalled", 100)
        self.sdk.sometimes.assert_called_once_with(
            True, "chain_stalled_under_fault", {"window_s": 20, "slot": 100}
        )

    def test_rollback_then_progress_is_measured_from_original_tip(self) -> None:
        self.slot.side_effect = [100, 90, 101]
        assert probe.main() == 0
        assert self.sleep.call_args_list == [mock.call(5), mock.call(15)]
        self.sdk.sometimes.assert_called_once_with(
            True, "chain_producing", {"blocks": 1, "window_s": 20}
        )

    def test_missing_final_sample_never_counts_as_a_stall(self) -> None:
        self.slot.side_effect = [100, 100, OSError("relay offline")]
        assert probe.main() == 0
        self.sdk.unreachable.assert_called_once_with("chain_progress_relay_unreachable")
        self.gov.set_chain_verdict.assert_not_called()
        self.sdk.sometimes.assert_not_called()

    def test_conway_retains_two_samples_over_full_window(self) -> None:
        self.gov.GOV_COMMAND_ERA = "conway"
        self.slot.side_effect = [100, 105]
        assert probe.main() == 0
        self.sleep.assert_called_once_with(20)
        assert self.slot.call_count == 2
        self.gov.set_chain_verdict.assert_called_once_with("producing", 105)

    def test_short_custom_window_is_respected(self) -> None:
        self.slot.side_effect = [100, 100]
        with mock.patch.object(probe, "WINDOW", 3):
            assert probe.main() == 0
        self.sleep.assert_called_once_with(3)
        self.gov.set_chain_verdict.assert_called_once_with("stalled", 100)
