"""scripts/compact_context.py (methodology 12.2; technique-workspaces.md section 7): context.md kept short by moving the
older dated entries, word for word, to archive/context/; everything else stays; a recoverable copy first. Fictional
workspace, no network.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")]

import compact_context as cc
import workspace_kit as kit

CONTEXT = """# Session context — Demo Shop
Updated: 2026-11-02 10:20 (L46)

## Current state
**02.11.2026, 10:20 — L46 applied (build 34).** Three cases Passou.
- Redmi: signed in.

**29.10.2026, 19:45 — nothing new.** Waiting for the team.

**29.10.2026, 19:25 — L43 applied.** One rule: never reuse a magic link.
- Detail line of L43.

**26.10.2026, 15:10 — L31 tested.** Not applied.

**20.10.2026 — L26 applied.** Old.

## Execution point (last batch, last case)
**L46 (02.11.2026, build 34): last batch applied** — TC-SHOP-001, 018, 020.

**L43 (29.10.2026, build 33)** — TC-SHOP-045.

**How to resume (any computer)** — `docs/resume.md`:
- `.env` from `.env.example`.
- Build comes from the release.

**L30 (26.10.2026, build 28)** — TC-SHOP-100.

## Work done
- 02.11.2026: L46 on the Redmi.
- 29.10.2026: L43, nested:
  - detail one
  - detail two
- 20.10.2026: L26.

## Decisions made (and who made them)
- 29.10.2026 (user): never change tickets' states.

## Pending work
- (02.11.2026) Decide the retest of TC-SHOP-055.
"""


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = self._tmp.name
        self.write(CONTEXT)

    def write(self, text, newline="\n"):
        with open(os.path.join(self.ws, "context.md"), "w", encoding="utf-8", newline="") as f:
            f.write(text.replace("\n", newline))

    def read(self, *parts):
        with open(os.path.join(self.ws, *parts), encoding="utf-8", newline="") as f:
            return f.read()

    def files(self):
        out = []
        for root, _d, names in os.walk(self.ws):
            out += [os.path.relpath(os.path.join(root, n), self.ws).replace(os.sep, "/") for n in names]
        return sorted(out)


class Dry(Base):
    def test_a_dry_run_says_what_would_move_and_changes_nothing(self):
        before = self.read("context.md")
        done = cc.plan(before, 2)
        names = {r["section"]: r for r in done["report"]}
        self.assertEqual((names["Current state"]["entries"], names["Current state"]["kept"], len(names["Current state"]["moved"])),
                         (5, 2, 3))
        self.assertEqual(len(names["Execution point (last batch, last case)"]["moved"]), 1)       # 4 blocks, 3 dated, keep 2
        self.assertEqual(len(names["Work done"]["moved"]), 1)
        self.assertEqual(self.files(), ["context.md"])
        self.assertEqual(self.read("context.md"), before)

    def test_a_project_can_name_its_own_words_for_a_rule(self):
        text = CONTEXT.replace("One rule: never reuse a magic link.", "A guideline: a link works only once.")
        flagged = lambda words: [m["line"][:19] for r in cc.plan(text, 2, words)["report"] for m in r["moved"]
                                 if m["may_hold_a_rule"]]
        self.assertNotIn("**29.10.2026, 19:25", flagged(()))
        self.assertIn("**29.10.2026, 19:25", flagged(("guideline",)))

    def test_the_rule_in_an_entry_is_flagged_before_the_move(self):
        moved = {m["line"][:19]: m for r in cc.plan(CONTEXT, 2)["report"] for m in r["moved"]}
        self.assertTrue(moved["**29.10.2026, 19:25"]["may_hold_a_rule"])
        self.assertFalse(moved["**26.10.2026, 15:10"]["may_hold_a_rule"])


class EmptySections(unittest.TestCase):
    def test_a_section_with_no_dated_entry_or_no_heading_at_all_is_left_alone(self):
        # found by the skills' flow test (06.11.2026): an empty "## Current state" made plan() raise
        text = "# Session context\n\n## Current state\n\n## Work done\n\n## Pending work\n\n1. ask for a new time\n"
        self.assertEqual(cc.plan(text, 5)["new_text"], text)
        self.assertEqual(cc.plan("just a line\n", 5)["new_text"], "just a line\n")


class Apply(Base):
    def run_apply(self, keep=2, now=datetime(2026, 11, 2, 11, 0, 0)):
        return cc.apply(self.ws, keep, now)

    def test_the_old_entries_move_word_for_word_and_the_rest_stays_byte_for_byte(self):
        original = self.read("context.md")
        done = self.run_apply()
        new = self.read("context.md")
        archive = self.read("archive", "context", "context_archive_20261102.md")
        for entry in ("**29.10.2026, 19:25 — L43 applied.** One rule: never reuse a magic link.\n- Detail line of L43.",
                      "**26.10.2026, 15:10 — L31 tested.** Not applied.", "**20.10.2026 — L26 applied.** Old.",
                      "**L30 (26.10.2026, build 28)** — TC-SHOP-100.", "- 20.10.2026: L26."):
            self.assertIn(entry, archive)
            self.assertNotIn(entry, new)
        self.assertEqual(done["moved"], 5)
        for kept in ("**02.11.2026, 10:20 — L46 applied (build 34).**", "- Redmi: signed in.", "**29.10.2026, 19:45 — nothing new.**",
                     "**L46 (02.11.2026, build 34)", "**L43 (29.10.2026, build 33)** — TC-SHOP-045.",
                     "- 02.11.2026: L46 on the Redmi.", "- 29.10.2026: L43, nested:\n  - detail one\n  - detail two"):
            self.assertIn(kept, new)
        # an entry with no date is a how-to-resume block: it stays, with its lines
        self.assertIn("**How to resume (any computer)** — `docs/resume.md`:\n- `.env` from `.env.example`.\n- Build comes from the release.", new)
        # the other sections and the head are the very same text
        for part in ("# Session context — Demo Shop\nUpdated: 2026-11-02 10:20 (L46)\n", "## Decisions made (and who made them)\n- 29.10.2026 (user): never change tickets' states.\n",
                     "## Pending work\n- (02.11.2026) Decide the retest of TC-SHOP-055.\n"):
            self.assertIn(part, new)
        self.assertLess(len(new), len(original))

    def test_a_recoverable_copy_is_made_first_and_is_the_whole_file(self):
        original = self.read("context.md")
        done = self.run_apply()
        before = [f for f in self.files() if f.endswith("_before.md")]
        self.assertEqual(before, ["archive/context/context_20261102_110000_before.md"])
        self.assertEqual(self.read(*before[0].split("/")), original)
        self.assertEqual(sorted(os.path.relpath(f, self.ws).replace(os.sep, "/") for f in done["files"]),
                         sorted(f for f in self.files() if f.startswith("archive/")))
        self.assertEqual(sorted(f for f in self.files() if not f.startswith("archive/")), ["context.md"])

    def test_a_pointer_closes_each_section_once_and_a_second_run_changes_nothing(self):
        self.run_apply()
        new = self.read("context.md")
        self.assertEqual(new.count(cc.POINTER), 3)                       # the three sections that moved something
        files = self.files()
        again = self.run_apply(now=datetime(2026, 11, 3, 9, 0, 0))
        self.assertEqual(again["moved"], 0)
        self.assertEqual(self.read("context.md"), new)
        self.assertEqual(self.files(), files)                            # no copy, no archive for a run that did nothing

    def test_a_later_run_adds_to_the_archive_and_keeps_one_pointer(self):
        self.run_apply()
        self.write(self.read("context.md").replace("## Current state\n", "## Current state\n**03.11.2026 — new.** Later.\n\n"))
        done = self.run_apply(now=datetime(2026, 11, 3, 9, 0, 0))
        self.assertEqual(done["moved"], 1)
        self.assertEqual(self.read("context.md").count(cc.POINTER), 3)
        self.assertIn("**29.10.2026, 19:45 — nothing new.**", self.read("archive", "context", "context_archive_20261103.md"))

    def test_line_endings_are_kept(self):
        self.write(CONTEXT, "\r\n")
        self.run_apply()
        new = self.read("context.md")
        self.assertNotIn("\n", new.replace("\r\n", ""))
        self.assertIn("\r\n", new)

    def test_each_line_keeps_its_own_ending(self):
        self.write(CONTEXT.replace("## Pending work\n", "## Pending work\r\n").replace("tickets' states.\n", "tickets' states.\r\n"))
        self.run_apply()
        new = self.read("context.md")
        self.assertEqual(new.count("\r\n"), 2)
        self.assertIn("## Pending work\r\n- (02.11.2026)", new)

    def test_an_entry_with_a_blank_line_under_its_title_moves_whole(self):
        entries = "".join(f"**0{n}.11.2026 - session {n}**\n\n- result {n}a\n- result {n}b\n\n" for n in range(7, 0, -1))
        self.write(f"# Context\n\n## Current state\n{entries}## Pending work\n- x\n")
        self.run_apply(keep=2)
        new, moved = self.read("context.md"), self.read("archive", "context", "context_archive_20261102.md")
        for n in range(1, 8):
            for text in (f"session {n}", f"result {n}a", f"result {n}b"):
                self.assertEqual((text in new, text in moved), (n > 5, n <= 5), text)

    def test_undated_text_after_an_old_entry_stays(self):
        resume = "### How to resume\n1. Open the shop.\n"
        bullets = "- The build comes from the release.\n- Sign in first.\n"
        block = "**How to resume the work** — see `docs/resume.md`.\n"
        self.write("# Context\n\n## Current state\n**02.11.2026 — new.**\n\n**20.10.2026 — old A.**\n- detail of A\n\n"
                   f"{bullets}\n**19.10.2026 — old B.**\n\n{resume}\n## Work done\n- 02.11.2026: new.\n"
                   f"- 20.10.2026: old C.\n\n{block}\n## Pending work\n- x\n")
        self.run_apply(keep=1)
        new, moved = self.read("context.md"), self.read("archive", "context", "context_archive_20261102.md")
        for text in (resume, bullets, block):
            self.assertIn(text, new)
        for text in ("old A", "detail of A", "old B", "old C"):
            self.assertNotIn(text, new)
            self.assertIn(text, moved)

    def test_a_fenced_block_is_never_split(self):
        fence = "```\n## Not a heading\n**01.10.2026 not an entry**\n- neither\n```\n"
        self.write("# Context\n\n## Current state\n**02.11.2026 — new.**\n\n**20.10.2026 — old.**\n\n" + fence
                   + "\n## Pending work\n- x\n")
        self.assertEqual(self.run_apply(keep=1)["moved"], 1)
        self.assertNotIn("```", self.read("context.md"))
        self.assertIn(fence.rstrip("\n"), self.read("archive", "context", "context_archive_20261102.md"))
        self.assertIn("## Pending work\n- x\n", self.read("context.md"))
        # one that is never closed hides nothing: what follows is read as before
        self.write("# Context\n\n## Current state\n```\n**02.11.2026 — new.**\n\n**20.10.2026 — old.**\n")
        self.assertEqual(cc.plan(self.read("context.md"), 1)["moved"], 1)

    def test_nothing_older_than_the_newest_n_means_nothing_to_do(self):
        before = self.read("context.md")
        self.assertEqual(self.run_apply(keep=50)["moved"], 0)
        self.assertEqual((self.read("context.md"), self.files()), (before, ["context.md"]))

    def test_the_tickets_block_and_the_generated_markers_are_untouched(self):
        block = "<!-- analyze-tickets:start (generated) -->\n## Tickets (/analyze-tickets)\n**29.10.2026 — a line inside**\n<!-- analyze-tickets:end -->\n"
        self.write(CONTEXT + "\n" + block)
        self.run_apply()
        self.assertIn(block, self.read("context.md"))


class Preservation(Base):
    """What the move must keep: every line of the original is in the new context or in the archive, the sections it does
    not touch are the very same text, and the references stay reachable."""

    def sections(self, text):
        parts = __import__("re").split(r"(?m)^(## .*)$", text)
        return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}

    def test_nothing_is_lost_and_the_other_sections_are_identical(self):
        original = self.read("context.md")
        cc.apply(self.ws, 2, datetime(2026, 11, 2, 11, 0, 0))
        new, archive = self.read("context.md"), self.read("archive", "context", "context_archive_20261102.md")
        lost = [ln for ln in original.split("\n") if ln.strip() and ln not in new and ln not in archive]
        self.assertEqual(lost, [])
        before, after = self.sections(original), self.sections(new)
        for name in ("## Decisions made (and who made them)", "## Pending work"):
            self.assertEqual(before[name], after[name], name)
        references = lambda x: set(__import__("re").findall(r"TC-[A-Z]+-\d+|L\d+", x))
        self.assertLessEqual(references(original), references(new) | references(archive))

    def test_the_original_can_be_rebuilt_from_the_copy_alone(self):
        original = self.read("context.md")
        cc.apply(self.ws, 2, datetime(2026, 11, 2, 11, 0, 0))
        self.assertEqual(self.read("archive", "context", "context_20261102_110000_before.md"), original)


IMPORTED = """# Demo — main context
Updated: 2026-11-08

## 1. Decision for the new phase
- 08.11.2026: build 1.0.0 (37) is the reference.

## 5. Permanent rules of the project
- 05.11.2026: never change a ticket's state.
- 06.11.2026: every workbook change after a dry run and its approval.
- 07.11.2026: one bug per problem; device and OS observed, never a default.
- 01.11.2026: an older rule, still in force.

## Permanent rules (kept by the project, imported by CLAUDE.md)
**02.11.2026 - rule:** commit and push only inside the scope authorised in the session.
**01.11.2026 - rule:** history/ is immutable.

## Work done
- 08.11.2026: verified the build.
- 07.11.2026: ran the batch.
- 06.11.2026: planned it.
- 05.11.2026: read the ticket.
- 04.11.2026: onboarding.
- 03.11.2026: a decision about the evidence policy.
- 02.11.2026: setup.

## Pending work
- (08.11.2026) choose the next PBI.
"""


class PermanentRulesOfAnImportedContext(Base):
    """The project's CLAUDE.md may import context.md as its main document, with the permanent rules in identified
    sections of it (plan F18; methodology 12.2). Compaction only reaches the dated entries of the three history
    sections: those rules stay where they are, byte for byte, whatever their section is called or how old their date is."""

    RULE_SECTIONS = ("## 5. Permanent rules of the project", "## Permanent rules (kept by the project, imported by CLAUDE.md)",
                     "## 1. Decision for the new phase")

    def sections(self, text):
        parts = __import__("re").split(r"(?m)^(## .*)$", text)
        return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}

    def test_dated_rules_outside_the_history_sections_are_never_moved(self):
        self.write(IMPORTED)
        before = self.sections(self.read("context.md"))
        cc.apply(self.ws, 2, datetime(2026, 11, 8, 11, 0, 0))
        after = self.sections(self.read("context.md"))
        archive = self.read("archive", "context", "context_archive_20261108.md")
        for name in self.RULE_SECTIONS:
            with self.subTest(section=name):
                self.assertEqual(before[name], after[name])
        self.assertNotIn("never change a ticket", archive)
        self.assertNotIn("history/ is immutable", archive)
        self.assertIn("05.11.2026: read the ticket", archive)               # the history did move, word for word
        self.assertNotIn("05.11.2026: read the ticket", self.read("context.md"))

    def test_a_context_with_only_rule_sections_has_nothing_to_move(self):
        text = IMPORTED.split("## Work done")[0] + "## Pending work\n- (08.11.2026) choose the next PBI.\n"
        self.write(text)
        plan = cc.plan(text, 2)
        self.assertEqual(plan["moved"], 0)
        self.assertEqual(plan["new_text"], text)

    def test_a_rule_written_in_an_old_history_entry_is_flagged_before_the_move(self):
        self.write(IMPORTED)
        flagged = [m["line"] for r in cc.plan(IMPORTED, 2)["report"] for m in r["moved"] if m["may_hold_a_rule"]]
        self.assertEqual(flagged, ["- 03.11.2026: a decision about the evidence policy."])


class Command(Base):
    def run_main(self, *args):
        with mock.patch("sys.stdout", new_callable=__import__("io").StringIO) as out, \
                mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            code = cc.main([self.ws, *args])
        return code, out.getvalue(), err.getvalue()

    def test_dry_run_by_default_apply_on_request(self):
        code, out, _ = self.run_main("--keep", "2")
        self.assertEqual(code, 0)
        self.assertIn("Dry run: 5 entries would move", out)
        self.assertIn("[check the rule]", out)
        self.assertEqual(self.files(), ["context.md"])
        code, out, _ = self.run_main("--keep", "2", "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Whole file before:", out)
        self.assertEqual(len(self.files()), 3)
        self.assertIn("already short", self.run_main("--keep", "2", "--apply")[1])

    def test_no_context_and_a_bad_keep_are_usage_errors(self):
        os.remove(os.path.join(self.ws, "context.md"))
        self.assertEqual(self.run_main()[0], 2)
        self.write(CONTEXT)
        self.assertEqual(self.run_main("--keep", "0")[0], 2)

    def test_files_that_cannot_be_read_are_usage_errors(self):
        path = os.path.join(self.ws, "context.md")
        with open(path, "wb") as f:
            f.write("## Current state\n**20.10.2026 — caf\u00e9**\n".encode("cp1252"))
        for args in ((), ("--apply",)):
            code, _, err = self.run_main(*args)
            self.assertEqual(code, 2, err)
            self.assertIn("context.md", err)
        self.write(CONTEXT)
        for text in ("a: [b\nc: d", "- a\n"):
            with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
                f.write(text)
            code, _, err = self.run_main()
            self.assertEqual(code, 2, err)
            self.assertIn("project.yaml", err)

    def test_a_rule_word_given_as_a_text_is_one_word(self):
        for value, words in (("regra", ["regra"]), ("[regra, nunca]", ["regra", "nunca"]), ("{a: b}", None)):
            with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
                f.write(f"context: {{rule_words: {value}}}\n")
            if words is None:
                self.assertEqual(self.run_main()[0], 2)
            else:
                self.assertEqual(cc._words(self.ws, ""), words)

    def test_a_workspace_held_by_another_writer_is_exit_1_and_nothing_is_written(self):
        before = self.read("context.md")
        with mock.patch.dict(os.environ, {"QA_LOCK_WAIT": "0.2"}), kit.held_by_another_writer(self.ws):
            code, _, err = self.run_main("--keep", "2", "--apply")
        self.assertEqual(code, 1)
        self.assertIn("another process", err)
        self.assertEqual((self.read("context.md"), self.files()), (before, ["context.md"]))

    def test_a_link_pointing_out_of_the_workspace_is_refused(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        os.makedirs(os.path.join(self.ws, "archive"))
        try:
            os.symlink(outside, os.path.join(self.ws, "archive", "context"), target_is_directory=True)
        except (OSError, NotImplementedError):
            if os.name != "nt":
                self.skipTest("links cannot be created here")
            import _winapi
            _winapi.CreateJunction(outside, os.path.join(self.ws, "archive", "context"))
        before = self.read("context.md")
        self.assertEqual(self.run_main("--keep", "2", "--apply")[0], 2)
        self.assertEqual((self.read("context.md"), os.listdir(outside)), (before, []))


if __name__ == "__main__":
    unittest.main()
