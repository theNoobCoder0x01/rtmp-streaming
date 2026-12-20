"""Check credential-free startup without starting nginx or Docker."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PublicSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="public-setup-")
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.services = self.work / "services.log"
        binaries = self.work / "bin"
        binaries.mkdir()
        for name in ("nginx", "python3", "tail"):
            stub = binaries / name
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "' + name + ' $*" >> "$TEST_SERVICE_LOG"\n')
            stub.chmod(0o755)
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith("VIEWER_") and key != "STREAM_KEY"}
        self.env["PATH"] = str(binaries) + os.pathsep + self.env["PATH"]
        self.env["TEST_SERVICE_LOG"] = str(self.services)

    def test_startup_requires_no_password_or_secrets(self):
        result = subprocess.run(["bash", str(ROOT / "start.sh")],
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.services.read_text()
        self.assertIn("nginx -t", commands)
        self.assertIn("python3 /usr/local/server.py", commands)

    def test_legacy_credentials_are_ignored(self):
        result = subprocess.run(["bash", str(ROOT / "start.sh")],
                                env={**self.env, "VIEWER_PASSWORD": "legacy", "STREAM_KEY": "legacy"},
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nginx -t", self.services.read_text())

    def test_compose_does_not_require_an_env_file(self):
        self.assertNotIn("env_file:", (ROOT / "docker-compose.yaml").read_text())


if __name__ == "__main__":
    unittest.main()
