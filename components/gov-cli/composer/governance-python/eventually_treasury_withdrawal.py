#!/usr/bin/env python3
"""Verify the isolated guided withdrawal settles after faults stop.

Antithesis stops scheduling anytime commands during terminal recovery. Keep
observing here through the epoch boundary instead of relying on another
anytime tick after ratification. No transactions or votes are submitted.
"""

from __future__ import annotations

import math
import sys
import time

import anytime_treasury_withdrawal_enactment as checker
import helper_gov as g
import helper_sdk as sdk
import helper_treasury as treasury
import helper_treasury_queries as queries
import helper_treasury_recovery as recovery

POLL_SECONDS = 5
RECOVERY_EPOCHS = 3


def main() -> int:
    sdk.reachable("treasury_withdrawal_recovery entered")
    if not g.SETUP_MARKER.exists():
        return 0
    sdk.sometimes(False, "treasury_withdrawal_ratified")
    sdk.sometimes(
        False,
        "treasury_withdrawal_enacted_correctly",
        {"stage": "recovery", "waiting_reason": "awaiting_snapshot"},
    )
    # A counter bounds elapsed sleep even if the node stops advancing slots.
    # Derive the budget from genesis; no change to k or production epoch timing.
    window = recovery.leios_window()
    budget = queries.QueryBudget(window[1]) if window else None
    cluster = treasury.observer_cluster(budget=budget)
    remaining_seconds = (
        window[1] if window else RECOVERY_EPOCHS * cluster.epoch_length * cluster.slot_length
    )
    checks = 4 if window else math.ceil(remaining_seconds / POLL_SECONDS)
    last_error = None
    boundary_poll_used = False
    for attempt in range(checks + 1):
        observation: dict = {}
        try:
            with (
                treasury.lock() as observer_locked,
                treasury.receiver_lock(treasury.GUIDED_RECEIVER) as receiver_locked,
            ):
                if observer_locked and receiver_locked:
                    record = dict(g.pending_recv_slots()).get(treasury.GUIDED_RECEIVER)
                    if record is None:
                        last_error = "guided recipient claim is missing"
                    elif checker.observe(
                        cluster,
                        treasury.GUIDED_RECEIVER,
                        record,
                        treasury.gov_state(cluster),
                        observation=observation,
                        stage="recovery",
                    ):
                        sdk.always(True, "treasury_withdrawal_recovered")
                        return 0
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            observation.clear()
            print(f"treasury recovery snapshot unavailable: {exc}", file=sys.stderr)
            sdk.sometimes(True, "treasury_withdrawal_query_unavailable")
        if (
            attempt == checks
            or remaining_seconds <= 0
            or (budget is not None and budget.remaining < budget.query_seconds + 3)
        ):
            break
        poll = recovery.poll_seconds(cluster, observation)
        if window:
            # Allow one earlier snapshot at the expected immutable boundary.
            # A stalled tip or failed query must not trigger rapid polling.
            # Spread the remaining time over the remaining intervals so
            # the last snapshot still covers the full wait with five reads.
            intervals_left = checks - attempt
            interval = remaining_seconds / intervals_left
            poll = max(poll, interval)
            if (
                not boundary_poll_used
                and intervals_left > 1
                and observation.get("ratified_epoch") is not None
                and observation["ratified_epoch"] == observation["immutable_epoch"]
            ):
                slots = cluster.epoch_length - observation["immutable_slot"] % cluster.epoch_length
                if slots * cluster.slot_length < interval:
                    poll = max(POLL_SECONDS, slots * cluster.slot_length)
                    boundary_poll_used = True
        delay = min(remaining_seconds, poll)
        time.sleep(delay)
        remaining_seconds -= delay
    sdk.always(
        False,
        "treasury_withdrawal_recovered",
        {"checks": attempt + 1, "last_error": last_error},
    )
    return 0


if __name__ == "__main__":
    sdk.run_driver(
        main, "treasury_withdrawal_recovery_aborted", "treasury_withdrawal_recovery_exits_zero"
    )
