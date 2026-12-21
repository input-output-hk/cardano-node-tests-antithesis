"""Exercise actual Compose merges and mode guards without a Docker daemon."""

import copy
import itertools
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TESTNET = ROOT / "testnets/cardano_node_governance"


@unittest.skipUnless(shutil.which("docker"), "requires Docker Compose CLI")
class BlsTopology(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = pathlib.Path(self.temporary.name)
        for name in [
            "docker-compose.yaml",
            "docker-compose.leios-bls.yaml",
            "docker-compose.leios-bls-rotation.yaml",
            "docker-compose.leios-plutus.yaml",
            "docker-compose.leios-storage.yaml",
            "docker-compose.leios-bls-rotation-local.yaml",
            "docker-compose.dijkstra.yaml",
            "restart-on-bls-key-change.sh",
            ".env",
        ]:
            shutil.copy(TESTNET / name, self.directory / name)
        self.compose = self.directory / "docker-compose.yaml"
        self.original = self.compose.read_text()

    def config(self, extra_files=(), environment=None):
        command = ["docker", "compose", "-f", str(self.compose)]
        for extra_file in extra_files:
            command.extend(["-f", str(self.directory / extra_file)])
        command.extend(["config", "--format", "json"])
        return json.loads(
            subprocess.check_output(
                command,
                text=True,
                env=environment,
            )
        )

    def enable(self, name="bls"):
        return subprocess.run(
            ["bash", str(ROOT / f"scripts/enable-leios-{name}.sh"), str(self.directory)],
            capture_output=True,
            text=True,
        )

    def leios(self, latest=False):
        workflow = (ROOT / ".github/workflows/cardano-node-governance.yaml").read_text()
        image = (
            "ghcr.io/input-output-hk/ouroboros-leios/cardano-node-leios:latest"
            if latest
            else re.search(
                r"ghcr.io/saratomaz/[^'\s]+/cardano-node-leios@sha256:[0-9a-f]+", workflow
            )[0]
        )
        text = re.sub(r"\$\{NODE_IMAGE:-[^}]*\}", "${NODE_IMAGE:-" + image + "}", self.original)
        self.compose.write_text(
            text.replace("${PROTOCOL_VERSION:-10}", "${PROTOCOL_VERSION:-12}").replace(
                "${GOV_COMMAND_ERA:-conway}", "${GOV_COMMAND_ERA:-dijkstra}"
            )
        )

    def test_conway_and_latest_rejected_without_mutation(self):
        for latest in [False, True]:
            if latest:
                self.leios(latest=True)
            before = self.compose.read_text()
            self.assertNotEqual(self.enable().returncode, 0)
            self.assertEqual(self.compose.read_text(), before)

    def test_sidecar_uses_genesis_security_parameter_in_every_mode(self):
        for mode in ["conway", "leios", "leios-latest"]:
            if mode == "conway":
                self.compose.write_text(self.original)
            else:
                self.leios(latest=mode == "leios-latest")
            services = self.config()["services"]
            self.assertEqual(
                services["tracer-sidecar"]["environment"]["SECURITY_PARAM"],
                services["gov-configurator"]["environment"]["SECURITY_PARAM"],
                mode,
            )

    def test_single_security_parameter_change_reaches_both_services(self):
        text, count = re.subn(
            r'(SECURITY_PARAM:\s*(?:&\S+\s*)?")150(")',
            r"\g<1>73\2",
            self.original,
        )
        self.assertEqual(count, 1, "k must have exactly one literal declaration")
        self.compose.write_text(text)
        services = self.config()["services"]
        for name in ["gov-configurator", "tracer-sidecar"]:
            self.assertEqual(services[name]["environment"]["SECURITY_PARAM"], "73")

    def test_only_checker_environment_changes(self):
        self.leios()
        before = self.config()
        result = self.enable()
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.config()
        self.assertEqual(
            after["services"]["gov-cli"]["environment"].pop("LEIOS_BLS_CHECKS"), "true"
        )
        self.assertEqual(before, after)

    def test_bls_rotation_updates_only_its_opt_in_services(self):
        self.leios()
        before = self.config()["services"]
        result = self.enable("bls-rotation")
        self.assertEqual(result.returncode, 0, result.stderr)
        services = self.config()["services"]
        self.assertEqual(
            services["gov-cli"]["environment"].pop("LEIOS_BLS_ROTATION_CHECKS"), "true"
        )
        self.assertEqual(
            services["gov-configurator"]["environment"].pop("LEIOS_BLS_ROTATION_CHECKS"), "true"
        )
        self.assertEqual(services["p1"]["command"], before["p1"]["command"])
        self.assertEqual(
            services["p1"]["entrypoint"], ["/bin/sh", "/opt/restart-on-bls-key-change.sh"]
        )
        p1_mounts = {(volume["source"], volume["target"]) for volume in services["p1"]["volumes"]}
        cli_mounts = {
            (volume["source"], volume["target"]) for volume in services["gov-cli"]["volumes"]
        }
        self.assertIn(("p1-bls-rotation-state", "/p1-bls-rotation"), p1_mounts)
        self.assertIn(("p1-configs", "/p1-configs"), cli_mounts)
        self.assertEqual(services["p2"], before["p2"])
        self.assertEqual(services["p3"], before["p3"])

    def test_bls_rotation_conway_and_latest_rejected_without_mutation(self):
        for latest in (False, True):
            if latest:
                self.leios(latest=True)
            before = self.compose.read_bytes()
            result = self.enable("bls-rotation")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.compose.read_bytes(), before)

    def test_bls_rotation_composes_with_registration_in_either_order(self):
        for order in [("bls", "bls-rotation"), ("bls-rotation", "bls")]:
            self.leios()
            for name in order:
                result = self.enable(name)
                self.assertEqual(result.returncode, 0, result.stderr)
            services = self.config()["services"]
            self.assertEqual(services["gov-cli"]["environment"]["LEIOS_BLS_CHECKS"], "true")
            self.assertEqual(
                services["gov-cli"]["environment"]["LEIOS_BLS_ROTATION_CHECKS"], "true"
            )

    def test_local_bls_rotation_overlay_uses_isolated_fast_epoch_stack(self):
        self.leios()
        result = self.enable("bls-rotation")
        self.assertEqual(result.returncode, 0, result.stderr)
        workflow = (ROOT / ".github/workflows/cardano-node-governance.yaml").read_text()
        node_image = re.search(
            r"ghcr\.io/saratomaz/[^'\s]+/cardano-node-leios@sha256:[0-9a-f]+", workflow
        )[0]
        environment = os.environ | {
            "NODE_IMAGE": node_image,
            "NODE_EXTRA_ARGS": "--shelley-bls-key /configs/keys/bls.skey",
            "LOCAL_NETWORK_NAME": "local-bls-rotation-test",
            "LOCAL_SECURITY_PARAM": "5",
        }
        config = self.config(
            extra_files=[
                "docker-compose.leios-bls-rotation.yaml",
                "docker-compose.leios-bls-rotation-local.yaml",
            ],
            environment=environment,
        )
        services = config["services"]
        self.assertEqual(services["gov-configurator"]["image"], "gov-configurator:local")
        self.assertEqual(services["gov-configurator"]["environment"]["SECURITY_PARAM"], "5")
        self.assertEqual(services["tracer-sidecar"]["environment"]["SECURITY_PARAM"], "5")
        self.assertEqual(services["p1"]["image"], node_image)
        self.assertEqual(
            services["p1"]["entrypoint"], ["/bin/sh", "/opt/restart-on-bls-key-change.sh"]
        )
        self.assertEqual(services["gov-cli"]["environment"]["GOV_COMMAND_ERA"], "dijkstra")
        self.assertEqual(config["networks"]["default"]["name"], "local-bls-rotation-test")
        self.assertFalse(
            {
                name: service["container_name"]
                for name, service in services.items()
                if service.get("container_name")
            }
        )

    def test_dijkstra_changes_only_its_checker_flag(self):
        self.leios()
        before = self.config()
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/enable-dijkstra.sh"), str(self.directory)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.config()
        self.assertEqual(after["services"]["gov-cli"]["environment"].pop("DIJKSTRA_CHECKS"), "true")
        self.assertEqual(before, after)

    def test_dijkstra_conway_and_latest_rejected_without_mutation(self):
        for latest in (False, True):
            if latest:
                self.leios(latest=True)
            before = self.compose.read_bytes()
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/enable-dijkstra.sh"), str(self.directory)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.compose.read_bytes(), before)

    def test_storage_and_bls_options_compose_in_either_order(self):
        for order in [("storage", "bls"), ("bls", "storage")]:
            self.leios()
            original = copy.deepcopy(self.config()["services"]["p1"])
            for name in order:
                result = self.enable(name)
                self.assertEqual(result.returncode, 0, result.stderr)
            services = self.config()["services"]
            self.assertEqual(services["p1"], original)
            self.assertIn("storage-node", services)
            for flag in ["LEIOS_STORAGE_CHECKS", "LEIOS_BLS_CHECKS"]:
                self.assertEqual(services["gov-cli"]["environment"][flag], "true")

    def test_plutus_changes_only_private_checker_flag(self):
        self.leios()
        before = self.config()
        result = self.enable("plutus")
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.config()
        self.assertEqual(
            after["services"]["gov-cli"]["environment"].pop("LEIOS_PLUTUS_CHECKS"), "true"
        )
        self.assertEqual(before, after)

    def test_plutus_conway_and_latest_rejected_without_mutation(self):
        for latest in [False, True]:
            if latest:
                self.leios(latest=True)
            before = self.compose.read_text()
            self.assertNotEqual(self.enable("plutus").returncode, 0)
            self.assertEqual(self.compose.read_text(), before)

    def test_all_private_options_compose_in_every_order(self):
        for order in itertools.permutations(["storage", "bls", "plutus"]):
            self.leios()
            original = copy.deepcopy(self.config()["services"]["p1"])
            for name in order:
                result = self.enable(name)
                self.assertEqual(result.returncode, 0, result.stderr)
            services = self.config()["services"]
            self.assertEqual(services["p1"], original)
            for flag in ["LEIOS_STORAGE_CHECKS", "LEIOS_BLS_CHECKS", "LEIOS_PLUTUS_CHECKS"]:
                self.assertEqual(services["gov-cli"]["environment"][flag], "true")


if __name__ == "__main__":
    unittest.main()
