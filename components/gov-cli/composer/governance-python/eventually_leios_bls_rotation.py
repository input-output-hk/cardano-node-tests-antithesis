#!/usr/bin/env python3
"""Continue the p1 BLS rotation after fault scheduling stops."""

import time

import eventually_leios_transactions as timing
import helper_leios_bls_rotation as rotation
import helper_sdk as sdk


def main() -> int:
    if not rotation.enabled():
        return 0
    sdk.reachable("leios_bls_rotation_recovery entered")
    for attempt in range(timing.recovery_checks() + 1):
        if attempt:
            time.sleep(timing.POLL_SECONDS)
        if rotation.tick(submit=True):
            break
    return 0


if __name__ == "__main__":
    sdk.run_driver(
        main,
        "leios_bls_rotation_recovery_aborted",
        "leios_bls_rotation_recovery_exits_zero" if rotation.enabled() else None,
    )
