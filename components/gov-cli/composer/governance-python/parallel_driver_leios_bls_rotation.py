#!/usr/bin/env python3
"""Submit the p1 BLS key update and observe committee activation."""

import helper_leios_bls_rotation as rotation
import helper_sdk as sdk


def main() -> int:
    if rotation.enabled():
        sdk.reachable("leios_bls_rotation_submit entered")
        rotation.tick(submit=True)
    return 0


if __name__ == "__main__":
    sdk.run_driver(
        main,
        "leios_bls_rotation_submit_aborted",
        "leios_bls_rotation_submit_exits_zero" if rotation.enabled() else None,
    )
