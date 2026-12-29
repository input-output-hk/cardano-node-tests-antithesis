"""Verify the command inventory presented to Test Composer."""

import importlib
import itertools
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

DRIVERS = (
    pathlib.Path(__file__).resolve().parents[1] / "components/gov-cli/composer/governance-python"
)
sys.path.insert(0, str(DRIVERS))

helper_template = importlib.import_module("helper_template")

OPTIONAL = {
    "LEIOS_BLS_CHECKS": "leios_bls",
    "LEIOS_BLS_ROTATION_CHECKS": "leios_bls_rotation",
    "LEIOS_PLUTUS_CHECKS": "leios_plutus",
    "LEIOS_STORAGE_CHECKS": "leios_storage",
    "DIJKSTRA_CHECKS": "dijkstra",
}


class Template(unittest.TestCase):
    def test_inventory_and_restart(self) -> None:
        commands = {p.name for p in DRIVERS.glob("*.py") if not p.name.startswith("helper_")}
        assert {n for n in commands if n.startswith("first_")} == {"first_setup.py"}
        for flags in itertools.product((False, True), repeat=len(OPTIONAL)):
            enabled = dict(zip(OPTIONAL, flags, strict=True))
            env = {"GOV_COMMAND_ERA": "dijkstra", **{k: "true" for k, v in enabled.items() if v}}
            hidden = {
                name
                for key, suffix in OPTIONAL.items()
                if not enabled[key]
                for name in commands
                if name.endswith(f"_{suffix}.py")
            }
            if not any(flags):
                assert len(hidden) == 13
            self.check_inventory(commands, env, commands - hidden)
        self.check_inventory(commands, {"GOV_COMMAND_ERA": "conway"}, commands)

    def check_inventory(self, commands: set[str], env: dict[str, str], expected: set[str]) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env, clear=True):
            root = pathlib.Path(tmp)
            for name in commands:
                (root / name).touch()
            for _ in range(2):
                helper_template.configure(root)
                assert {
                    p.name for p in root.iterdir() if not p.name.startswith("helper_")
                } == expected
