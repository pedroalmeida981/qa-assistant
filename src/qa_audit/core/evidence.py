"""Run folder and evidence files (docs/qa-audit.md §7).

qa-output/
├── .gitignore        "*": a run inside any Git repository never stages evidence
└── <YYYY-MM-DD_HHMMSS>/
    ├── screenshots/ videos/ traces/ logs/
    └── results.json, results.csv, report.md, report.html
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil

GITIGNORE = "# written by qa-audit: evidence of audited sites is never committed\n*\n"


def _slug(text: str, limit: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return s[:limit] or "page"


def _write_gitignore(folder: str) -> None:
    with open(os.path.join(folder, ".gitignore"), "w", encoding="utf-8") as f:
        f.write(GITIGNORE)


class RunFolder:
    def __init__(self, root: str, now: dt.datetime | None = None, name: str | None = None):
        self.root = os.path.abspath(os.path.expanduser(root))
        stamp = name or (now or dt.datetime.now()).strftime("%Y-%m-%d_%H%M%S")   # name: one engine's sub-folder (§21)
        os.makedirs(self.root, exist_ok=True)
        protected = self._protect_root()
        path, n = os.path.join(self.root, stamp), 1
        while os.path.exists(path):          # two runs in the same second
            n += 1
            path = os.path.join(self.root, f"{stamp}_{n}")
        self.path = path
        os.makedirs(self.path)
        if not protected:
            _write_gitignore(self.path)
        self._counter = 0
        self.redact = lambda text: text        # set by the runner: a file name holds the page's address

    def _protect_root(self) -> bool:
        """The root ignores everything in it. False when the person's own .gitignore there lets files through: it is
        left as it is, and the run folder gets its own."""
        gi = os.path.join(self.root, ".gitignore")
        if not os.path.isfile(gi):
            _write_gitignore(self.root)
            return True
        with open(gi, encoding="utf-8", errors="replace") as f:
            lines = [x.strip() for x in f]
        return "*" in lines and not any(x.startswith("!") for x in lines)

    def sub(self, name: str) -> str:
        d = os.path.join(self.path, name)
        os.makedirs(d, exist_ok=True)
        return d

    def new_file(self, sub: str, label: str, ext: str) -> tuple[str, str]:
        """(absolute path, path relative to the run folder) for a new evidence file."""
        self._counter += 1
        name = f"{self._counter:04d}_{_slug(self.redact(label))}.{ext}"
        return os.path.join(self.sub(sub), name), f"{sub}/{name}"

    def rel(self, path: str) -> str:
        return os.path.relpath(path, self.path).replace(os.sep, "/")

    def cleanup(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)
