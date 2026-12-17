#!/usr/bin/env dijkstra-python
"""Continue each private scenario through final fault-free recovery."""

import helper_dijkstra as d
import helper_sdk as sdk


def main() -> int:
    if not d.enabled():
        return 0
    sdk.reachable("dijkstra_recovery entered")
    completed = set()
    budgets = {case: d.Budget(d.recovery_seconds()) for case in d.CASES}
    interval = max(5, d.confirmation_seconds() / 2)
    while any(b.remaining for case, b in budgets.items() if case not in completed):
        for case in d.CASES:
            budget = budgets[case]
            if case in completed or not budget.remaining:
                continue
            try:
                if d.tick(case, budget):
                    completed.add(case)
            except d.BudgetExhaustedError:
                continue
        if len(completed) == len(d.CASES):
            break
        waiting = []
        for case, budget in budgets.items():
            if case in completed or not budget.remaining:
                continue
            try:
                budget.reserve(interval)
                waiting.append(budget)
            except d.BudgetExhaustedError:
                continue
        if waiting:
            # The same real delay is charged separately to every active case.
            d.time.sleep(interval)
    return 0


if __name__ == "__main__":
    sdk.run_driver(
        main, "dijkstra_recovery_aborted", "dijkstra_recovery_exits_zero" if d.enabled() else None
    )
