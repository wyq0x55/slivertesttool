"""Offline contract tests; no database, admin account, Silver or engine required."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deployment.runtime import configure, engine_environment


class EngineBindingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = self.root / "engines"
        self.commit = "a" * 40
        self.slot = f"{self.commit}-{'b' * 32}"
        self.engine = self.store / self.slot
        self.engine.mkdir(parents=True)
        python, extractor, ready = (self.engine / x for x in ("python", "extractor", "ready.json"))
        for p in (python, extractor, ready):
            p.write_bytes(b"test")
        self.data = dict(root=str(self.engine), commit=self.commit, python=str(python),
                         extractor=str(extractor), extractor_sha256=hashlib.sha256(b"test").hexdigest(),
                         smoke_unit_ready=str(ready))
        self.receipt = self.store / f"{self.slot}.json"

    def bind(self):
        raw = json.dumps(self.data).encode("utf-8-sig")
        self.receipt.write_bytes(raw)
        return f"{self.slot}.{hashlib.sha256(raw).hexdigest()}"

    def test_binding_and_old_release_configuration(self):
        config = self.root / "config"
        config.mkdir()
        (config / ".env").write_text("DATABASE_URL=local\nSECRET_KEY=" + "x" * 40 +
                                    "\nUT_AGENT_ROOT=legacy-checkout\n")
        old_cwd, old_path = Path.cwd(), sys.path.copy()
        try:
            with patch.dict(os.environ):
                configure(self.root, self.bind())
                self.assertEqual(os.environ["UT_AGENT_ROOT"], str(self.engine))
                self.assertEqual(os.environ["UT_AGENT_PYTHON"], self.data["python"])
                self.assertEqual(os.environ["UT_AGENT_EXTRACTOR"], self.data["extractor"])
                configure(self.root)
                self.assertEqual(os.environ["UT_AGENT_ROOT"], "legacy-checkout")
        finally:
            os.chdir(old_cwd)
            sys.path[:] = old_path

    def test_receipt_tampering_is_rejected(self):
        seal = self.bind()
        self.receipt.write_text("{}")
        with self.assertRaisesRegex(ValueError, "receipt digest"):
            engine_environment(self.root, seal)

    def test_commit_and_extractor_tampering_are_rejected(self):
        self.data["commit"] = "c" * 40
        with self.assertRaisesRegex(ValueError, "slot mismatch"):
            engine_environment(self.root, self.bind())
        self.data["commit"] = self.commit
        Path(self.data["extractor"]).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "extractor digest"):
            engine_environment(self.root, self.bind())

    def test_non_slot_and_relative_paths_are_rejected(self):
        outside = self.root / "outside"
        outside.touch()
        for key in ("root", "python", "extractor", "smoke_unit_ready"):
            value = self.data[key]
            for replacement in (str(outside), "relative"):
                with self.subTest(key=key, replacement=replacement):
                    self.data[key] = replacement
                    with self.assertRaises(ValueError):
                        engine_environment(self.root, self.bind())
            self.data[key] = value


if __name__ == "__main__":
    unittest.main()
