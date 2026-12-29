"""Hide disabled Leios commands before Test Composer discovers the template."""

import os
import pathlib


def configure(template: pathlib.Path) -> None:
    if os.environ.get("GOV_COMMAND_ERA") != "dijkstra":
        return
    for workload in (
        "dijkstra",
        "leios_bls",
        "leios_bls_rotation",
        "leios_plutus",
        "leios_storage",
    ):
        if os.environ.get(f"{workload.upper()}_CHECKS") == "true":
            continue
        # Match exact names: BLS registration and rotation are independent.
        for prefix in ("parallel_driver", "anytime", "eventually"):
            command = template / f"{prefix}_{workload}.py"
            if command.exists():
                # Composer inventories executables. An executable helper can
                # invalidate the entire workload, so clear the bit first.
                command.chmod(0o644)
                command.rename(template / f"helper_disabled_{command.name}")


if __name__ == "__main__":
    configure(pathlib.Path(__file__).parent)
