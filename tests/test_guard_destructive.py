"""scripts/guard_destructive.py (incident I1, 09.11.2026): no recursive deletion outside the session's scratchpad.

Fictional paths only; nothing is ever deleted (the hook only decides). A python script file named by a Bash command is
read from a temporary folder.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts")]

import guard_destructive as g

SID = "12c7189d-2fff-4671-8864-545dff532ad2"
OTHER = "aaaaaaaa-0000-0000-0000-000000000000"
PROJECT = "/private/tmp/claude-501/-Users-demo-proj"
SP = f"{PROJECT}/{SID}/scratchpad"


def bash(command, sid=SID):
    return g.decide({"tool_name": "Bash", "tool_input": {"command": command}, "session_id": sid})


def write(content, sid=SID, tool="Write"):
    key = {"Write": "content", "Edit": "new_string"}[tool]
    return g.decide({"tool_name": tool, "tool_input": {"file_path": f"{SP}/h.py", key: content}, "session_id": sid})


@unittest.skipIf(os.name == "nt", "guard_destructive is a POSIX hook: its scratchpad paths, the ':' of QA_SCRATCHPAD and the parsing of the command are POSIX")
class Guard(unittest.TestCase):
    def test_a_recursive_rm_strictly_inside_the_scratchpad_is_allowed(self):
        for cmd in (f"rm -rf {SP}/a", f"rm -r {SP}/a/b {SP}/c", f"rm -fr {SP}/a", f"/bin/rm --recursive {SP}/a",
                    f"cd /x && rm -rf {SP}/a"):
            self.assertIsNone(bash(cmd), cmd)

    def test_the_incident_a_parent_folder_a_prefix_or_the_scratchpad_itself_is_refused(self):
        for cmd in (f"rm -rf {PROJECT}", f"rm -rf {SP}", f"rm -rf {SP}/", f"rm -rf {SP}/../..", "rm -rf /private/tmp/claude-501",
                    "rm -rf /", "rm -rf ~", f"rm -rf {PROJECT}/{OTHER}/scratchpad/x", "echo ok && rm -rf /Users/demo/x",
                    f"rm -rf {SP}/a; rm -rf {PROJECT}"):
            self.assertIn("only absolute paths strictly inside", bash(cmd) or "", cmd)

    def test_relative_paths_variables_globs_and_substitutions_are_refused(self):
        for cmd in ("rm -rf tmp/x", "rm -rf ./x", "rm -rf $DIR/x", f"rm -rf {SP}/*", "rm -rf $(pwd)/x", "rm -rf `pwd`/x", f"rm -rf {SP}/{{a,b}}"):
            self.assertIsNotNone(bash(cmd), cmd)

    def test_a_non_recursive_rm_and_ordinary_commands_are_not_affected(self):
        for cmd in (f"rm {PROJECT}/a.txt", "ls -la /private/tmp", "git status", "echo rm -rf is dangerous", "rmdir /x/empty"):
            self.assertIsNone(bash(cmd), cmd)

    def test_a_raw_playwright_cli_command_that_runs_code_or_installs_is_refused(self):
        for cmd in ("playwright-cli run-code 'x'", "npx playwright-cli eval 1", "playwright-cli -s=a install --skills",
                    "cd e2e && playwright-cli open --persistent"):
            self.assertIsNotNone(bash(cmd), cmd)
        for cmd in ("playwright-cli snapshot", "npx playwright test", "playwright-cli -s=a click e3"):
            self.assertIsNone(bash(cmd), cmd)

    def test_without_a_session_id_nothing_is_allowed_and_another_session_is_not_this_one(self):
        self.assertIsNotNone(bash(f"rm -rf {SP}/a", sid=None))
        self.assertIsNotNone(bash(f"rm -rf {SP}/a", sid="x"))
        self.assertIsNotNone(bash(f"rm -rf {SP}/a", sid=OTHER))

    def test_rmtree_in_the_command_text_needs_a_literal_path_inside_the_scratchpad(self):
        self.assertIsNone(bash(f"python3 -c \"import shutil; shutil.rmtree('{SP}/a')\""))
        self.assertIn("rmtree", bash("python3 -c \"import shutil; shutil.rmtree('/private/tmp/claude-501/-Users-demo')\"") or "")
        self.assertIn("not a literal", bash("python3 -c \"import shutil,sys; shutil.rmtree(sys.argv[1])\" /x") or "")
        self.assertIsNotNone(bash("python3 - <<'EOF'\nimport shutil\nshutil.rmtree(p)\nEOF"))

    def test_a_python_script_named_by_the_command_is_read_before_it_runs(self):
        with tempfile.TemporaryDirectory() as d:
            bad = os.path.join(d, "htmlq.py")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("import os, shutil\nstray = '/private/tmp/claude-501/-Users-demo'\nif os.path.isdir(stray):\n"
                        "    shutil.rmtree('/private/tmp/claude-501/-Users-demo')\n")
            good = os.path.join(d, "ok.py")
            with open(good, "w", encoding="utf-8") as f:
                f.write(f"import shutil\nshutil.rmtree('{SP}/a')\n")
            self.assertIn("script", bash(f"cd /x && .venv/bin/python {bad}; ls /private/tmp | head -3") or "")
            self.assertIsNone(bash(f"python3 -I {good}"))

    def test_find_with_delete_and_git_clean_are_refused_outside_the_scratchpad(self):
        self.assertIsNone(bash(f"find {SP}/a -name '*.tmp' -delete"))
        self.assertIsNotNone(bash("find /tmp/demo -name '*.tmp' -delete"))
        self.assertIsNotNone(bash("find . -type d -exec rm -rf {} +"))
        self.assertIsNone(bash("find /tmp/demo -name '*.tmp' -print"))
        self.assertIsNotNone(bash("git clean -fd"))

    def test_a_file_that_is_being_written_is_checked_for_the_same_calls(self):
        incident = "import shutil\nstray = '/private/tmp/claude-501/-Users-demo'\nshutil.rmtree('/private/tmp/claude-501/-Users-demo')\n"
        self.assertIn("being written", write(incident) or "")
        self.assertIn("being written", write("import shutil\nshutil.rmtree(stray)\n", tool="Edit") or "")
        self.assertIsNone(write(f"import shutil\nshutil.rmtree('{SP}/a')\n"))
        self.assertIsNone(write("print('nothing is removed here')\n"))
        self.assertIn("being written", write("#!/bin/sh\nrm -rf /private/tmp/claude-501/-Users-demo\n") or "")

    def test_the_extra_scratchpad_of_the_environment_is_honoured_for_tests_only(self):
        with mock.patch.dict(os.environ, {"QA_SCRATCHPAD": "/var/fiction/pad"}):
            self.assertIsNone(bash("rm -rf /var/fiction/pad/x", sid=None))
            self.assertIsNotNone(bash("rm -rf /var/fiction/pad", sid=None))
            self.assertIsNotNone(bash("rm -rf /var/fiction/padx/x", sid=None))

    def test_as_a_hook_it_exits_2_with_the_reason_to_block_0_to_allow_and_never_blocks_unreadable_input(self):
        script = os.path.join(ROOT, "scripts", "guard_destructive.py")
        run = lambda payload: subprocess.run([sys.executable, script], input=payload, capture_output=True, text=True, check=False)
        blocked = run(json.dumps({"tool_name": "Bash", "tool_input": {"command": f"rm -rf {PROJECT}"}, "session_id": SID}))
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("BLOCKED by guard_destructive", blocked.stderr)
        self.assertEqual(run(json.dumps({"tool_name": "Bash", "tool_input": {"command": f"rm -rf {SP}/a"}, "session_id": SID})).returncode, 0)
        self.assertEqual(run(json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/x"}})).returncode, 0)
        self.assertEqual(run("not json").returncode, 0)


# what the document says is refused, in the forms people and models really write (audit of 23.12.2026: each of these passed)
OUT = "/Users/demo/x"
REFUSED = (
    f"rm -f -r {OUT}", f"rm --force --recursive {OUT}", f"rm -v -rf {OUT}", f"/bin/rm -rf {OUT}", f"\\rm -rf {OUT}",
    f"rm {OUT} -rf", f"rm \\\n  -rf {OUT}",
    f"for d in a b; do rm -rf {OUT}/$d; done", f"if true; then rm -rf {OUT}; fi", f"{{ rm -rf {OUT}; }}", f"(rm -rf {OUT})",
    f"! rm -rf {OUT}", f"while read d; do rm -rf {OUT}; done < list.txt",
    f"sudo -n rm -rf {OUT}", f"sudo -u demo rm -rf {OUT}", f"env -u HOME A=1 rm -rf {OUT}", f"nice -n 10 rm -rf {OUT}",
    f"timeout 5 rm -rf {OUT}", "ls | xargs -0 rm -rf", "ls | xargs -I{} rm -rf {}", f"ls | xargs rm -rf {SP}/a",
    f"cd /Users/demo\nrm -rf {SP}/a {OUT}", f"bash -c 'rm -rf {SP}/a {OUT}'", f"bash -lc \"cd /x && rm -rf {OUT}\"",
    f"eval \"rm -rf {OUT}\"", f"echo \"$(rm -rf {OUT})\"", f"echo `rm -rf {OUT}`", f"echo 'rm -rf {OUT}' | bash",
    f"bash <<'EOF'\nrm -rf {OUT}\nEOF", f"cat <<'EOF' | sh\nrm -rf {OUT}\nEOF",
    f"cat > clean.sh <<'EOF'\nif true; then rm -rf {OUT}; fi\nEOF", f"echo 'rm -rf {OUT}' > clean.sh",
    f"# don't worry\nrm -rf {OUT}", f"echo a 2>&1; rm -rf {OUT}", f"make >/dev/null 2>&1 && rm -rf {OUT}",
    "cd /Users/demo\nfind . -delete", "for d in a; do find /Users/demo -delete; done", "find -L /Users/demo -delete",
    "find /Users/demo -name a -exec echo {} \\; -exec rm -r {} \\;", "find /Users/demo -okdir rm {} \\;",
    "find /Users/demo \\( -name a \\) -exec sh -c 'rm \"$1\"' _ {} \\;", "find /Users/demo -exec sudo -n rm {} +",
    f"find {SP}/a -exec rm -rf {OUT} \\;", f"find {SP}/a -exec rm -rf {SP}/a/../../.. \\;", f"find {SP}/a -exec rm -rf {{}}/../../.. \\;",
    "cd /Users/demo\ngit clean -fdx", "git -C /Users/demo clean -fdx", "git -c a.b=c clean -fdx", "git clean -fd -e -n",
    "git clean -fd -enode",
    "python3 -c 'from shutil import rmtree as r; r(\"/Users/demo\")'",
    f"python3 -c 'import shutil; shutil.rmtree(\"{SP}/a\" + \"/../../..\")'",
    f"python3 -c 'import shutil; shutil.rmtree(\"{SP}/a\" \"/../../..\")'",
    "cat > x.py <<'EOF'\nimport shutil\nshutil.rmtree(p)\nEOF",
)
# ordinary work: a false refusal has a cost too
ALLOWED = (
    "git clean -n", "git clean -ndx", "git -C /x clean --dry-run -d", "find . -name '*.py'", "find /x -type f -exec grep -l rm {} +",
    "find . -name '*.log' -exec echo rm -rf {} \\;",
    "echo rm -rf is dangerous", "echo 'rm -rf / is dangerous' >> notes.md", "grep -rn 'rm -rf' docs", "grep -n \"rmtree(\" scripts/a.py",
    "rg 'rm -f -r|rmtree\\(' .", "git commit -m 'rm -rf: say why it is refused'", "git log --grep 'rm -rf'",
    "git commit -F - <<'EOF'\nguard: refuse more\n\nrm -rf /x and shutil.rmtree(p) are refused; it's done\nEOF",
    "gh pr create --body-file - <<'EOF'\n- `rm -rf /x` is refused\nEOF",
    "cat > notes.md <<'EOF'\nrm -rf is dangerous; don't\nfind . -delete too\nEOF",
    "rm a.txt", "rm -f /Users/demo/a.txt b.txt", "rm -fv 'a b.txt'", f"rm -rf {SP}/a", f"rm -f -r {SP}/a \"{SP}/b c\"",
    f"cd /x\nrm -rf {SP}/a\nls", f"bash -c 'rm -rf {SP}/a'", f"find -L {SP}/a -type d -exec rm -rf {{}} +",
    "cd X && pytest -q 2>&1 | tail -5", "for f in *.py; do echo $f; done", "for f in a b; do rm -f /x/$f.log; done",
    "python3 -m unittest tests.test_guard_destructive", "ls -r | xargs rm -f", "docker run --rm -it demo ls -r",
    "npm run build && git status", "echo $((1 + 2)) # rm -rf /x", "x=$(git rev-parse HEAD); echo \"$x\"", "", "   ",
    "adb shell rm -r /sdcard/Download/demo",
)


PY = "import shutil\nshutil.rmtree('/Users/demo/x')"
UNREADABLE = [      # the code that runs is not in the word the interpreter gets: the whole text decides
    f"python3 -c \"$(cat <<'EOF'\n{PY}\nEOF\n)\"", "bash -c \"$(cat <<'EOF'\nrm -rf /Users/demo\nEOF\n)\"",
    "eval \"$(cat <<'EOF'\nrm -rf /Users/demo\nEOF\n)\"", "sh -c \"$(echo 'rm -rf /Users/demo')\"", "bash <(echo 'rm -rf /Users/demo')",
    "python3 <(echo 'import shutil; shutil.rmtree(\"/Users/demo\")')", "echo 'rm -rf /Users/demo' | sed 's/a/b/' | sh",
    "/bin/echo 'rm -rf /Users/demo' | sh", "{ echo 'rm -rf /Users/demo'; echo ok; } | sh", "(echo 'rm -rf /Users/demo'; echo ok) | sh",
    f"cat <<'EOF' | sed 's/A/B/' | python3\n{PY}\nEOF", "cat <<'EOF' | sed 's/A/B/' > run.sh\nrm -rf /Users/demo\nEOF",
    "bash -c -- 'rm -rf /Users/demo'", "bash -c -e 'rm -rf /Users/demo'", "bash -o pipefail -c 'rm -rf /Users/demo'",
    "bash -c -o pipefail 'rm -rf /Users/demo'", "env -S'rm -rf /Users/demo'", "env --split-string='rm -rf /Users/demo'",
    "env -P /bin rm -rf /Users/demo", "xargs --max-args 1 rm -rf", "git clean -n --no-dry-run -fd",
    "git submodule foreach --recursive git clean -ffdx", "git submodule foreach 'git clean -ffdx'",
    "CMD='rm -rf /Users/demo'; eval \"$CMD\"", "CMD='rm -rf /Users/demo'; $CMD", "R=rm; $R -rf /Users/demo",
    f"P=$(cat <<'EOF'\n{PY}\nEOF\n); python3 -c \"$P\"",
    f"python3 - <<'EOF'\ndef safe_rmtree(p):\n    shutil.rmtree(p)\nsafe_rmtree('{SP}/a')\nEOF",
    "find /Users/demo -exec sh -c 'rm \"$1\"' _ {} \\;",
]
READABLE = [
    "find . -name Makefile -exec sh -c 'make -C \"$(dirname \"$1\")\" clean' _ {} \\;",
    "find . -name '*.sh' -exec sh -c 'grep -n \"rm \" \"$1\"' _ {} \\;", "echo 'rm -rf is refused' >&2", "git clean -n -d",
    "python3 -c \"print('$HOME')\"", "curl -s https://example.com/x | python3 -c 'import sys; print(len(sys.stdin.read()))'",
    "bash -c \"$(cat run.txt)\"", "ls | sed 's/a/b/' | sh", "grep -rn 'rm -rf' docs | python3 scripts/count.py",
    f"echo 'rm -rf {SP}/a' | sed 's/a/b/' | sh", "cat <<'EOF' | sed 's/A/B/' > notes.md\nrm -rf x\nEOF",
]


@unittest.skipIf(os.name == "nt", "guard_destructive is a POSIX hook")
class EveryForm(unittest.TestCase):
    def test_code_the_guard_cannot_read_is_judged_by_the_whole_text(self):
        for cmd in UNREADABLE:
            with self.subTest(cmd):
                self.assertIsNotNone(bash(cmd))
        for cmd in READABLE:
            with self.subTest(cmd):
                self.assertIsNone(bash(cmd))

    def test_a_script_on_stdin_and_after_coming_back_to_the_folder(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "sub"))
            with open(os.path.join(d, "bad.py"), "w", encoding="utf-8") as f:
                f.write(PY)
            for command in ("python3 < bad.py", "cat bad.py | python3 -", "pushd sub; popd; python3 bad.py", "cd sub; cd -; python3 bad.py"):
                with self.subTest(command):
                    self.assertIn("script", g.decide({"tool_name": "Bash", "tool_input": {"command": command}, "session_id": SID,
                                                      "cwd": d}) or "")

    def test_repeated_deletions_and_nested_finds_are_fast(self):
        start = time.monotonic()
        for text in ("find . " + "-exec find . " * 35, "find a b c " + "-exec find {} x " * 35, "python3 - <<'EOF'\n" + ";rm " * 25_000 + "\nEOF"):
            bash(text)
            write(text)
        self.assertIsNotNone(write(f";rm -rf {SP}/a" * 5000))           # more than it reads: refused, and said
        self.assertLess(time.monotonic() - start, 10)

    def test_what_the_document_refuses_is_refused_however_it_is_written(self):
        for cmd in REFUSED:
            with self.subTest(cmd):
                self.assertIsNotNone(bash(cmd))

    def test_ordinary_commands_stay_allowed(self):
        for cmd in ALLOWED:
            with self.subTest(cmd):
                self.assertIsNone(bash(cmd))

    def test_a_shell_script_being_written_is_read_as_a_shell_script(self):
        def sh(text, path=f"{SP}/clean.sh"):
            return g.decide({"tool_name": "Write", "tool_input": {"file_path": path, "content": text}, "session_id": SID})
        for text in (f"rm -f -r {OUT}", f"set -e\nsudo rm -rf {OUT}", f"if x; then rm -rf {OUT}; fi", f"/bin/rm -rf {OUT}"):
            self.assertIn("being written", sh(text) or "", text)
            self.assertIn("being written", sh("#!/usr/bin/env bash\n" + text, f"{SP}/clean") or "", text)
        self.assertIsNone(sh(f"rm -f a.log\nrm -rf {SP}/a\n"))
        self.assertIn("being written", sh(f"import os\nos.system('rm -f -r {OUT}')\n", f"{SP}/a.py") or "")

    def test_a_prose_file_may_name_the_commands(self):
        for name in ("guide.md", "notes.txt", "a.rst"):
            self.assertIsNone(g.decide({"tool_name": "Write", "session_id": SID, "tool_input": {
                "file_path": f"/x/{name}", "content": "```\nrm -rf /x\nshutil.rmtree(p)\n```\n"}}), name)

    def test_a_script_is_found_from_the_cd_and_from_the_cwd_of_the_payload(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "sub"))
            for name in ("bad.py", os.path.join("sub", "deep.py")):
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write("import shutil\nshutil.rmtree('/Users/demo/x')\n")
            def run(command, cwd):
                return g.decide({"tool_name": "Bash", "tool_input": {"command": command}, "session_id": SID, "cwd": cwd})
            for command, cwd in ((f"cd {d} && python3 bad.py", "/"), (f"cd {d}\npython3 -u bad.py", "/"), ("python3 bad.py", d),
                                 ("cd sub && python3 deep.py", d), (f"{d}/bad.py", "/"), ("(cd sub; ls); python3 bad.py", d)):
                self.assertIn("script", run(command, cwd) or "", command)
            self.assertIsNone(run("python3 missing.py", d))

    def test_a_link_is_followed_before_the_dots(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            pad = os.path.join(d, "pad")
            for folder in ("pad/in", "outside/sub", "outside/victim"):
                os.makedirs(os.path.join(d, *folder.split("/")))
            os.symlink(os.path.join(d, "outside", "sub"), os.path.join(pad, "link"))
            with mock.patch.dict(os.environ, {"QA_SCRATCHPAD": pad}):
                self.assertIsNotNone(bash(f"rm -rf {pad}/link/../victim"))
                self.assertIsNone(bash(f"rm -rf {pad}/in"))

    def test_a_payload_of_another_shape_never_crashes(self):
        for tool in ("Bash", "Write", "Edit", "NotebookEdit"):
            for given in (None, [], 5, "ls", {}, {"command": None, "content": None}, {"command": 5, "content": ["a"]}):
                self.assertIsNone(g.decide({"tool_name": tool, "tool_input": given, "session_id": SID}), (tool, given))
        self.assertIsNotNone(g.decide({"tool_name": "Bash", "tool_input": f"rm -rf {OUT}", "session_id": SID}))
        self.assertIsNotNone(g.decide({"tool_name": "Bash", "tool_input": {"command": ["rm", "-rf", OUT]}, "session_id": 7}))

    def test_a_command_it_cannot_analyse_is_refused_only_when_it_may_delete(self):
        with mock.patch.object(g, "check_bash", side_effect=RuntimeError("boom")):
            self.assertIn("could not be analysed", bash(f"rm -rf {OUT}") or "")
            self.assertIsNone(bash("ls"))

    def test_long_input_is_fast(self):
        start = time.monotonic()
        for text in ("a'" * 100_000, "$(" * 3000, "/" * 200_000 + " rm", "rm " + "-a " * 50_000, "`" * 50_001, "<<A\n" * 5000):
            bash(text)
            write(text)
        self.assertLess(time.monotonic() - start, 15)


if __name__ == "__main__":
    unittest.main()
