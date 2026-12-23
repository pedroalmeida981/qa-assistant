"""Safe recalculation (adapters/excel/recalc.py; technique-excel.md section 2): the
timeout must be effective even when the process starts children (soffice ->
soffice.bin), and a failure leaves the original untouched.

python -m unittest discover -s tests   (from the root of qa-assistant)
Does not need LibreOffice.
"""

import os
import re
import sys
import tempfile
import time
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from adapters.excel import recalc
from adapters.excel.package import restore_links

# a parent that starts a grandchild with the same pipes, and both hang
PARENT_WITH_CHILD = ("import subprocess, sys, time; "
                     "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)")


class Recalc(unittest.TestCase):
    def test_timeout_kills_the_process_tree(self):
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):
            recalc._run_with_timeout([sys.executable, "-c", PARENT_WITH_CHILD], timeout=2)
        # without killing the grandchild, communicate() waited for it (60 s)
        self.assertLess(time.monotonic() - t0, 30)

    def test_unknown_mechanism_does_not_touch_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.xlsx")
            with open(path, "wb") as f:
                f.write(b"original")
            r = recalc.recalc_safe(path, mechanism="magic-calc")
            self.assertFalse(r["ok"])
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"original")

    def test_a_failing_mechanism_leaves_the_original_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.xlsx")
            with open(path, "wb") as f:
                f.write(b"original")
            original = recalc._recalc_libreoffice

            def broken(p, timeout):
                with open(p, "wb") as f:
                    f.write(b"half written")
                raise RuntimeError("LibreOffice failed")

            recalc._recalc_libreoffice = broken
            try:
                r = recalc.recalc_safe(path)
            finally:
                recalc._recalc_libreoffice = original
            self.assertFalse(r["ok"])
            self.assertIn("failed", r["error"])
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"original")


class ExternalLinks(unittest.TestCase):
    """LibreOffice writes a relative link as a path to the temporary folder of the recalculation, which is gone after it."""

    PART = "xl/externalLinks/_rels/externalLink1.xml.rels"

    def package(self, path, target):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(self.PART, f'<Relationships><Relationship Id="rId1" Target="{target}"/></Relationships>')
            z.writestr("xl/workbook.xml", "<workbook/>")

    def restored(self, original, converted):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = os.path.join(tmp, "a.xlsx"), os.path.join(tmp, "b.xlsx")
            self.package(a, original)
            self.package(b, converted.replace("<tmp>", os.path.realpath(tmp).lstrip("/")).replace("<raw>", tmp.lstrip("/")))
            restore_links(a, b)
            with zipfile.ZipFile(b) as z:
                self.assertEqual(z.namelist(), [self.PART, "xl/workbook.xml"])
                return re.search('Target="([^"]*)"', z.read(self.PART).decode()).group(1)

    def test_the_link_is_as_it_was(self):
        for original in ("other.xlsx", "../shared/my%20plan.xlsx"):
            folder, name = os.path.split(original)
            for place in ("<tmp>", "<raw>"):
                got = self.restored(original, "../../../../../" + os.path.join(place, folder, name))
                self.assertEqual(got, original)

    def test_a_link_to_another_file_is_left_alone(self):
        self.assertEqual(self.restored("other.xlsx", "../../else/where.xlsx"), "../../else/where.xlsx")
        self.assertEqual(self.restored("https://example.com/a.xlsx", "https://example.com/a.xlsx"), "https://example.com/a.xlsx")


if __name__ == "__main__":
    unittest.main()
