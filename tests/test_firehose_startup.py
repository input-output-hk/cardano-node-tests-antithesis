"""Exercise the firehose's real gate with a simulated relay and no spending."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ENTRYPOINT = pathlib.Path(__file__).resolve().parents[1] / "components/tx-firehose/entrypoint.sh"


@unittest.skipUnless(shutil.which("jq"), "entrypoint needs jq")
class FirehoseStartup(unittest.TestCase):
    def startup(self, major: int, slot: int, override: str = "") -> str:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "shelley").mkdir()
            genesis = {
                "protocolParams": {"protocolVersion": {"major": major}},
                "epochLength": 15000,
                "slotLength": 0.2,
            }
            (root / "shelley/genesis.json").write_text(json.dumps(genesis))
            keys = root / "tx-firehose"
            keys.mkdir()
            (keys / "genesis-utxo2.skey").touch()
            (keys / "genesis-utxo2.addr").write_text("test")
            # Stop at the first sleep so the supervisor cannot loop.
            shell = """
                cardano-cli() {
                    if [[ $3 == tip ]]; then printf '{"slot":%s}' "$TEST_SLOT"
                    else echo '{"fund":1}'; fi
                }
                tx-firehose() { echo SUBMITTED; }
                sleep() { echo "SLEEP $1"; exit 0; }
                source "$1"
            """
            return subprocess.run(
                ["bash", "-c", shell, "test", str(ENTRYPOINT)],
                env={
                    "PATH": os.environ["PATH"],
                    "GOV": tmp,
                    "GOV_STATE_DIR": tmp,
                    "TEST_SLOT": str(slot),
                    "TX_FIREHOSE": override,
                },
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout

    def test_leios_waits_only_the_remaining_slots(self) -> None:
        output = self.startup(12, 1000)
        assert "SLEEP 2800" in output
        assert "SUBMITTED" not in output

    def test_restart_and_explicit_load_start_immediately(self) -> None:
        assert "SUBMITTED" in self.startup(12, 15000)
        assert "SUBMITTED" in self.startup(12, 25000)
        assert "SUBMITTED" in self.startup(12, 1, "true")

    def test_conway_and_disabled_load_stay_idle(self) -> None:
        assert "disabled" in self.startup(10, 1)
        assert "disabled" in self.startup(12, 1, "false")
