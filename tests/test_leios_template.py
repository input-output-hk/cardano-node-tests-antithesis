"""Reproduce Test Composer executing driver paths discovered before startup."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

CLI = pathlib.Path(__file__).resolve().parents[1] / "components/gov-cli"
OPTIONAL = ("_dijkstra", "_leios_bls", "_leios_bls_rotation", "_leios_plutus", "_leios_storage")


class Template(unittest.TestCase):
    def test_discovered_commands_remain_executable_after_start_and_restart(self) -> None:
        for era in ("dijkstra", "conway"):
            with self.subTest(era=era), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                template = root / "governance"
                shutil.copytree(CLI / "composer/governance-python", template)
                # Mirror the Dockerfile and record the paths before running sleep.sh.
                commands = []
                for path in template.glob("*.py"):
                    if path.name.startswith("helper_"):
                        path.chmod(0o644)
                    else:
                        path.chmod(0o755)
                        commands.append(path)
                assert [p.name for p in commands if p.name.startswith("first_")] == [
                    "first_setup.py"
                ]
                optional = [p for p in commands if p.stem.endswith(OPTIONAL)]
                assert len(optional) == 13

                # Relocate the image paths. Only stub the HTTP listener and idle loop.
                script = (
                    (CLI / "sleep.sh")
                    .read_text()
                    .replace("/opt/antithesis/test/v1/governance", str(template))
                    .replace("/tmp/anchor", str(root / "anchor"))
                )
                shell = """
                    python3() {
                        if [[ $1 == -m && $2 == http.server ]]; then return 0; fi
                        command python3 "$@"
                    }
                    sleep() { exit 0; }
                """
                env = {
                    "PATH": os.environ["PATH"],
                    "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
                    "GOV_COMMAND_ERA": era,
                    "ANTITHESIS_OUTPUT_DIR": tmp,
                    "GOV": tmp,
                    "GOV_STATE_DIR": tmp,
                    "WORK": tmp,
                }
                for _ in range(2):
                    subprocess.run(["bash", "-c", shell + script], env=env, check=True, timeout=10)
                    assert {p for p in template.glob("*.py") if p.stat().st_mode & 0o111} == set(
                        commands
                    )
                # Exercise the flag guards after setup, not the cold-start shortcut.
                (root / "state").mkdir()
                (root / "state/setup_done").touch()
                for path in optional:
                    subprocess.run([sys.executable, str(path)], env=env, check=True, timeout=10)
                # sdk.run_driver converts exceptions to assertions and exits zero.
                assert not (root / "sdk.jsonl").exists()
