"""scripts/update_axe.py: only a package that npm's hash confirms, of the version asked for, replaces the bundled axe-core.

No network and no change to the repository: the registry is a function and the target a temporary folder.
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts")]

import update_axe

VERSION = "9.9.9"


def package(text: str) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, content in (("package/axe.min.js", text.encode()), ("package/LICENSE", b"fictional licence")):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


class UpdateAxe(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vendor = os.path.join(tmp.name, "vendor")

    def run_it(self, *args, text=f"/*! axe v{VERSION} */", digest=None, algorithm="sha512"):
        data = package(text)
        digest = digest or base64.b64encode(hashlib.sha512(data).digest()).decode()
        meta = {"license": "MPL-2.0", "dist": {"tarball": "https://registry.example.com/axe.tgz", "integrity": f"{algorithm}-{digest}"}}
        answers = {update_axe.REGISTRY + VERSION: json.dumps(meta).encode(), meta["dist"]["tarball"]: data}
        out = io.StringIO()
        with mock.patch.object(update_axe, "fetch", answers.__getitem__), mock.patch.object(update_axe, "VENDOR", self.vendor), \
                contextlib.redirect_stdout(out):
            return update_axe.main(list(args)), out.getvalue()

    def test_a_verified_package_is_written_with_its_hashes(self):
        code, out = self.run_it(VERSION)
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.vendor, "axe.min.js"), "rb") as f:
            script = f.read()
        with open(os.path.join(self.vendor, "axe.yaml"), encoding="utf-8") as f:
            manifest = yaml.safe_load(f)
        self.assertEqual((manifest["version"], manifest["sha256"]), (VERSION, hashlib.sha256(script).hexdigest()))
        self.assertTrue(os.path.isfile(os.path.join(self.vendor, "LICENSE-axe-core.txt")))

    def test_anything_that_does_not_check_writes_nothing(self):
        for name, options in (("another content", {"digest": "AAAA"}), ("another algorithm", {"algorithm": "sha1"}),
                              ("another version", {"text": "/*! axe v1.0.0 */"})):
            with self.subTest(name):
                self.assertEqual(self.run_it(VERSION, **options)[0], 1)
                self.assertFalse(os.path.exists(self.vendor))

    def test_usage(self):
        for args, code in (((), 2), (("latest",), 2), (("9.9",), 2), (("--help",), 0)):
            self.assertEqual(self.run_it(*args)[0], code, args)
        self.assertFalse(os.path.exists(self.vendor))


if __name__ == "__main__":
    unittest.main()
