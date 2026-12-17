#!/usr/bin/env dijkstra-python
"""Submit and observe independent opt-in Dijkstra scenarios during faults."""

import helper_dijkstra as d
import helper_sdk as sdk


def main() -> int:
    if d.enabled():
        sdk.reachable("dijkstra_driver entered")
        for case in d.CASES:
            try:
                d.tick(case)
            except d.BudgetExhaustedError:
                # This invocation's bounded attempt is over; future scheduling
                # or terminal recovery continues the same signed candidates.
                continue
    return 0


if __name__ == "__main__":
    sdk.run_driver(
        main, "dijkstra_driver_aborted", "dijkstra_driver_exits_zero" if d.enabled() else None
    )
