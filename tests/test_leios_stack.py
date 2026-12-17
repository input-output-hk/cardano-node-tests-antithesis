"""Reject partially published stacks before dispatching a paid test."""

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class LeiosStack(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        for component in ("gov-cli", "gov-configurator", "tx-firehose"):
            target = self.root / "components" / component
            target.mkdir(parents=True)
            shutil.copy(ROOT / "components" / component / "Dockerfile", target)
        (self.root / "scripts").mkdir()
        shutil.copy(ROOT / "scripts/check-leios-stack.sh", self.root / "scripts")
        self.rev = next(
            line.split("=", 1)[1]
            for line in (self.root / "components/gov-cli/Dockerfile").read_text().splitlines()
            if line.startswith("ARG LEIOS_NODE_REV=")
        )
        self.config = self.root / "compose.json"
        self.config.write_text(
            json.dumps(
                {
                    "services": {
                        s: {"image": f"registry/{s}@sha256:" + "1" * 64}
                        for s in ("p1", "gov-cli", "gov-configurator", "tx-firehose")
                    }
                }
            )
        )
        self.calls = self.root / "calls.jsonl"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        docker = self.bin / "docker"
        docker.write_text("""#!/usr/bin/env python3
import json, os, pathlib, sys
with open(os.environ['CALLS'], 'a') as log: log.write(json.dumps(sys.argv[1:])+'\\n')
if sys.argv[1] == 'compose': print(pathlib.Path(os.environ['CONFIG']).read_text())
elif sys.argv[1:3] == ['image','inspect']: print(os.environ['REVISION'])
""")
        docker.chmod(0o755)

    def run_check(self, revision=None):
        return subprocess.run(
            ["bash", str(self.root / "scripts/check-leios-stack.sh"), str(self.root)],
            env={
                **os.environ,
                "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                "CONFIG": str(self.config),
                "CALLS": str(self.calls),
                "REVISION": self.rev if revision is None else revision,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def test_all_four_images_must_match(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(sum(call[0] == "pull" for call in calls), 4)

    def test_old_node_or_missing_metadata_blocks_dispatch(self):
        for revision in ("6a540bd43a83e697fd662b973f7e99cee02a59fb", "<no value>"):
            result = self.run_check(revision)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Finish publishing", result.stderr)

    def test_mutable_image_cannot_pass_even_with_matching_metadata(self):
        data = json.loads(self.config.read_text())
        data["services"]["p1"]["image"] = "registry/node:latest"
        self.config.write_text(json.dumps(data))
        self.assertNotEqual(self.run_check().returncode, 0)

    def test_source_disagreement_is_rejected_without_fetching_images(self):
        path = self.root / "components/tx-firehose/Dockerfile"
        path.write_text(path.read_text().replace(self.rev, "0" * 40))
        self.assertNotEqual(self.run_check().returncode, 0)
        self.assertFalse(self.calls.exists())
