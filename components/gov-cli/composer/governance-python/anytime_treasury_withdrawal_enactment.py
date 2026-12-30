#!/usr/bin/env python3
"""Observe ledger ratification and settled treasury payouts under faults.

Only a consistent immutable snapshot can resolve a claim. The guided receiver
stays reserved after payout, allowing later ticks to detect a delayed duplicate
payment. Unavailable queries leave claims untouched for another tick.
"""

from __future__ import annotations

import sys

import helper_gov as g
import helper_sdk as sdk
import helper_treasury as treasury
from cardano_clusterlib import clusterlib

STALE_CLAIM_EPOCHS = 2


def observe(
    cluster: clusterlib.ClusterLib,
    idx: int,
    record: dict,
    live: dict,
    *,
    observation: dict | None = None,
    stage: str = "setup",
) -> bool:
    """Check one claim and return whether an exact terminal payout was witnessed."""
    if "txid" not in record:
        # No broadcast occurred: the action id is journalled before submission.
        tip = treasury.query(cluster, ["tip"], immutable=True)
        if tip["epoch"] - record["claimed_epoch"] >= STALE_CLAIM_EPOCHS:
            g.release_recv_slot(idx)
            sdk.sometimes(True, "treasury_withdrawal_slot_reclaimed_after_abandonment")
        return False

    txid, ix = record["txid"], record["ix"]
    tip, state, balance = treasury.immutable_snapshot(cluster, record["recv_addr"])
    delta = balance - record["pre_balance"]
    expected = record["transfer_amt"]
    ratified = state["nextRatifyState"]["enactedGovActions"]
    is_ratified = any(treasury.action_id(p) == (txid, ix) for p in ratified)
    ratified_epoch = tip["epoch"] if is_ratified else record.get("ratified_epoch")
    immutable_action = treasury.find_action(state, txid, ix)
    volatile_action = treasury.find_action(live, txid, ix)
    if immutable_action:
        waiting_reason = "immutable_proposal_live"
    elif volatile_action:
        waiting_reason = "volatile_proposal_live"
    elif tip["slot"] < record["valid_until"]:
        waiting_reason = "submission_validity_not_immutable"
    elif ratified_epoch is not None and tip["epoch"] <= ratified_epoch:
        waiting_reason = "next_immutable_epoch"
    else:
        waiting_reason = None
    details = {
        "stage": stage,
        "txid": txid,
        "ix": ix,
        "receiver": idx,
        "delta": delta,
        "expected": expected,
        "immutable_slot": tip["slot"],
        "immutable_epoch": tip["epoch"],
        "ratified_epoch": ratified_epoch,
        "valid_until": record["valid_until"],
        "immutable_proposal_live": bool(immutable_action),
        "volatile_proposal_live": bool(volatile_action),
        "waiting_reason": waiting_reason,
    }
    if observation is not None:
        observation.update(details)
    sdk.always(0 <= delta <= expected, "treasury_withdrawal_no_overpay", details)
    if (
        waiting_reason
        and idx == treasury.GUIDED_RECEIVER
        and stage != "setup"
        and g.GOV_COMMAND_ERA == "dijkstra"
    ):
        sdk.sometimes(False, "treasury_withdrawal_enacted_correctly", details)

    if is_ratified:
        # This is the ledger's stake-weighted DRep + CC decision, not a
        # headcount approximation. Immutable evidence survives rollbacks.
        g.complete_recv_slot(idx, ratified_epoch=tip["epoch"])
        record["ratified_epoch"] = tip["epoch"]
        sdk.sometimes(True, "treasury_withdrawal_ratified", details)

    if immutable_action is not None:
        # Persist inclusion evidence; absence alone could be a failed submit.
        expires_after = immutable_action["expiresAfter"]
        if record.get("expires_after") != expires_after:
            g.complete_recv_slot(idx, expires_after=expires_after)
            record["expires_after"] = expires_after
    if immutable_action or volatile_action:
        return False
    # An uncertain submission is terminal only once a delayed inclusion is
    # impossible at the immutable tip.
    if tip["slot"] < record["valid_until"]:
        return False
    if "ratified_epoch" in record:
        if tip["epoch"] <= record["ratified_epoch"]:
            return False
        sdk.always(delta == expected, "treasury_withdrawal_payout_matches_ratification", details)

    paid = delta == expected
    sdk.sometimes(paid, "treasury_withdrawal_enacted_correctly", details)
    expired = (
        "expires_after" in record
        and tip["epoch"] > record["expires_after"]
        and "ratified_epoch" not in record
    )
    if expired:
        sdk.sometimes(
            delta == 0, "treasury_withdrawal_resolved_without_payout", details, must_hit=False
        )
        if idx == treasury.EXPIRY_RECEIVER:
            sdk.always(delta == 0, "treasury_withdrawal_expired_no_payout", details)
            # Keep the isolated receiver to detect a delayed erroneous payment.
            return False
    if idx == treasury.GUIDED_RECEIVER and paid:
        # Keep checking this recipient for the rest of the run. Reusing it
        # would hide a late duplicate in the next claim's baseline.
        return paid
    g.release_recv_slot(idx)
    return paid


def main() -> int:
    sdk.reachable("treasury_withdrawal_enactment entered")
    if not g.SETUP_MARKER.exists():
        return 0
    # Register even if no proposal ever reaches the corresponding phase.
    sdk.sometimes(False, "treasury_withdrawal_ratified")
    sdk.sometimes(
        False,
        "treasury_withdrawal_enacted_correctly",
        {"stage": "anytime", "waiting_reason": "awaiting_snapshot"},
    )
    # Natural expiry can outlive the production three-hour budget. Keep the
    # observation visible without requiring an impossible coverage hit.
    sdk.sometimes(False, "treasury_withdrawal_resolved_without_payout", must_hit=False)
    cluster = treasury.observer_cluster()
    with treasury.lock() as locked:
        if not locked:
            return 0
        try:
            live = treasury.gov_state(cluster)
        except Exception as exc:  # noqa: BLE001
            print(f"treasury governance query unavailable: {exc}", file=sys.stderr)
            sdk.sometimes(True, "treasury_withdrawal_query_unavailable")
            return 0
        for prop in treasury.actions(live):
            treasury.participation(prop)
        for idx, _record in g.pending_recv_slots():
            with treasury.receiver_lock(idx) as receiver_locked:
                if not receiver_locked:
                    continue
                # A creator may have replaced a claim since the first scan.
                record = dict(g.pending_recv_slots()).get(idx)
                if record is None:
                    continue
                try:
                    observe(cluster, idx, record, live, stage="anytime")
                except Exception as exc:  # noqa: BLE001
                    print(f"treasury claim {idx} snapshot unavailable: {exc}", file=sys.stderr)
                    sdk.sometimes(True, "treasury_withdrawal_query_unavailable")
    return 0


if __name__ == "__main__":
    sdk.run_driver(
        main, "treasury_withdrawal_enactment_aborted", "treasury_withdrawal_enactment_exits_zero"
    )
