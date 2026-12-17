"""Preserve intermediate toolchain caches and digest-based automated pinning."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ImageCache(unittest.TestCase):
    def test_each_component_exports_its_intermediate_cache_and_pins_push_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "scripts").mkdir()
            shutil.copy(ROOT / "scripts/push-gov-images.sh", root / "scripts")
            compose = root / "testnets/cardano_node_governance/docker-compose.yaml"
            compose.parent.mkdir(parents=True)
            names = ("gov-cli", "gov-configurator", "tx-firehose")
            compose.write_text("\n".join(f"{name}@sha256:" + "0" * 64 for name in names))
            binary = root / "bin"
            binary.mkdir()
            calls = root / "calls.jsonl"
            docker = binary / "docker"
            docker.write_text("""#!/usr/bin/env python3
import json, os, sys
with open(os.environ['CALLS'], 'a') as log:
    log.write(json.dumps(sys.argv[1:])+'\\n')
if sys.argv[1] == 'push':
    print('latest: digest: sha256:' + '1' * 64 + ' size: 1234')
""")
            docker.chmod(0o755)
            result = subprocess.run(
                ["bash", str(root / "scripts/push-gov-images.sh")],
                env={
                    **os.environ,
                    "PATH": str(binary) + os.pathsep + os.environ["PATH"],
                    "CALLS": str(calls),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            commands = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual(len(commands), 6)
            for index, name in enumerate(names):
                build, push = commands[2 * index : 2 * index + 2]
                self.assertEqual(build[:3], ["buildx", "build", "--load"])
                reference = f"ghcr.io/saratomaz/cardano-node-tests-antithesis/{name}"
                self.assertIn(f"type=registry,ref={reference}:buildcache", build)
                self.assertIn(f"type=registry,ref={reference}:buildcache,mode=max", build)
                self.assertEqual(push, ["push", reference + ":latest"])
                self.assertIn(name + "@sha256:" + "1" * 64, compose.read_text())
