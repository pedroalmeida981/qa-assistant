"""Claude Code PreToolUse hook: no recursive deletion outside the session's scratchpad (incident I1, 09.11.2026).

On 09.11.2026 a helper script ran `shutil.rmtree(<parent folder>)` to remove one stray file and deleted a whole folder
of the temporary area. This hook refuses that class of command BEFORE it runs:

- Bash: `rm` with a recursive flag, `find ... -delete` / `-exec rm`, `git clean` (a dry run is allowed), and
  `rmtree`/`removedirs` in python code of the command (python -c, heredocs) or inside a python script file the command
  runs. Every line and every part of the command is read, inside loops, `sudo`/`xargs`, `bash -c` and `$(...)` too. A
  recursive deletion is allowed only when EVERY path is absolute, resolves (links, `..` and `~` included) to a place
  STRICTLY INSIDE the scratchpad of this session, and has no unexpanded variable, glob or substitution.
- Write / Edit / NotebookEdit: a file whose content calls `rmtree`/`removedirs`/`rm -r` with a path that is not a literal
  strictly inside the scratchpad is refused (the incident was a script written first and executed later). A prose file
  (.md, .txt, .rst) may name them.

The scratchpad is `/private/tmp/claude-<uid>/<project>/<session_id>/scratchpad` (also under `/tmp`), from the
`session_id` of the hook's input; `QA_SCRATCHPAD` (folders separated by `:`) adds to it for tests. Without a session
id nothing is allowed.

PLATFORM: POSIX only (macOS, Linux). It is not supported on Windows: see docs/technique-destructive-guard.md, "Platform".

LIMITS (honest): it reads the command line, python files that the command names and the text being written; it cannot
see a deletion built at run time (a path assembled from variables is refused, a path read from a file is not seen),
a script that is not a python file, or an interpreter/binary other than the ones it recognises. It is a safety net
for the mistake that happened, not a sandbox. It is NOT active until it is installed in a settings file (see
docs/technique-destructive-guard.md): installing it is a configuration change the user approves.

Exit 0 allows. Exit 2 blocks and writes the reason to stderr (Claude Code gives it to the model). Input that is not a
hook call (unreadable JSON, a field of another type) never crashes it: see the document, "Malformed input".
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pw_cli_rules

# what may stand before the command that really runs: shell keywords, and programs that run their arguments, each with
# its options that take a value
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "{", "!", "coproc"}
WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-T", "-U", "-D", "-R", "--user", "--group"}, "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-P", "--unset", "--chdir"}, "nice": {"-n"}, "ionice": {"-c", "-n"}, "stdbuf": {"-i", "-o", "-e"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"}, "gtimeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-I", "-J", "-n", "-P", "-L", "-s", "-d", "-a", "-E", "-R", "--max-args", "--max-procs", "--max-lines",
              "--max-chars", "--delimiter", "--arg-file", "--eof"}, "exec": {"-a"}, "caffeinate": {"-t", "-w"},
    "command": set(), "builtin": set(), "nohup": set(), "setsid": set(), "time": set(),
}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# programs that run a text: the option before that text, and the options with a value of their own
CODE_OPTIONS = {"shell": (r"-[a-zA-Z]*c[a-zA-Z]*", {"-o", "-O", "+o", "+O"}), "python": (r"-[a-zA-Z]*c", {"-W", "-X", "-m"}),
                "other": (r"-[a-zA-Z]*[eEp]|--eval|--print", {"-I", "-M", "-r"})}
OTHER_INTERPRETERS = {"node", "perl", "ruby", "osascript", "php", "deno", "bun"}
# their arguments and input are only text: `grep 'rm -rf' docs` and a commit message delete nothing
TEXT_COMMANDS = {"echo", "printf", "cat", "tee", "grep", "egrep", "fgrep", "rg", "ag", "sed", "head", "tail", "less", "wc",
                 "sort", "diff", "jq", "gh", "git"}
GIT_RUNS_CODE = {"submodule", "rebase", "filter-branch", "bisect"}      # git subcommands whose arguments are commands
GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
PROSE = {".md", ".markdown", ".rst", ".txt"}
SHELL_FILES = {".sh", ".bash", ".zsh", ".ksh", ".command"}
SHEBANG = re.compile(r"#![^\n]*\b(?:ba|z|da|k)?sh\b")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
RMTREE = re.compile(r"\b(?:shutil\s*\.\s*)?(?:rmtree|removedirs)\s*\(|\bshutil\.rmtree\b|\bos\.removedirs\b"
                    r"|\b(?:rmtree|removedirs)\s+as\s+\w")
# the literal is the whole argument: "<inside>" + "/../.." and "<inside>" "/.." are expressions
LITERAL = re.compile(r"""\b(?:rmtree|removedirs)\s*\(\s*(?:r|f)?(["'])([^"'\n]+)\1\s*[,)]""")
# `rm` where a command starts, in code of another language: at the start of a line or a string, after ; & | ( or a wrapper
RM_IN_CODE = re.compile(r"""(?m)(?P<before>^|[;&|(){}"'`!]|\b(?:do|then|else|sudo|command|nohup|exec|xargs|env)[ \t])"""
                        r"""[ \t]{0,40}(?=\\?(?:/[\w./-]{0,80}/)?rm[ \t])""")
MAY_DELETE = re.compile(r"\brm\b|\brmtree\b|\bremovedirs\b|-delete\b|\bclean\b")
UNSAFE_CHARS = re.compile(r"[\$`*?\[\]{}\\]")
RECURSIVE_FLAG = re.compile(r"\s-[a-zA-Z]*[rR]|\s--r")
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
MAX_DEPTH = 40
MAX_RM_READ = 500           # `rm` commands read in one text; more is not something to analyse in a hook


class NotAnalysed(Exception):
    """The command is nested deeper, or holds more deletions, than the guard follows."""


def _patterns(session_id: str | None) -> list[str]:
    """Regexes of the places STRICTLY INSIDE this session's scratchpad (at least one more path component)."""
    if isinstance(session_id, str) and re.fullmatch(r"[0-9A-Za-z-]{8,64}", session_id):
        return [rf"^(?:/private)?/tmp/claude-\d+/[^/]+/{re.escape(session_id)}/scratchpad/[^/].*$"]
    return []


def strictly_inside(path: str, session_id: str | None) -> bool:
    """True only for an absolute path with no variable/glob/substitution that resolves (`..`, `~` and symbolic links
    included) STRICTLY inside a scratchpad of this session. The scratchpad folder itself is not deletable."""
    if not path or UNSAFE_CHARS.search(path) or "\0" in path:
        return False
    path = os.path.expanduser(path) if path.startswith("~") else path
    if not os.path.isabs(path):
        return False
    fixed = [os.path.normpath(p) for p in os.environ.get("QA_SCRATCHPAD", "").split(":") if p.strip()]
    fixed += [os.path.realpath(p) for p in fixed]
    # both readings: the text, and the disk's, where a link is followed BEFORE the `..` after it
    for real in {os.path.normpath(path), os.path.realpath(path)}:
        inside = any(re.match(p, real) for p in _patterns(session_id)) or any(real.startswith(f + "/") for f in fixed)
        if not inside:
            return False
    return True


# --- reading a shell command ------------------------------------------------------------------------------------------
class Command:
    """One simple command: its words, the text it gets on stdin (heredoc, here-string), the files it reads and writes, and
    whether a pipe brings it the output of the command before it."""

    def __init__(self, words: list[str] | None = None, piped: bool = False):
        self.words = words or []
        self.stdin: list[str] = []
        self.inputs: list[str] = []
        self.outputs: list[str] = []
        self.piped = piped


class _Shell:
    """Splits a shell text into simple commands, in order: quotes, comments, line continuations, heredocs, redirections
    and substitutions as the shell reads them. `events` holds the commands, and "(" and ")" around a subshell. A
    substitution leaves `$()` in its word, and its own commands come before the command that uses it."""

    def __init__(self, text: str):
        self.text, self.i, self.depth, self.unclosed = text, 0, 0, False
        self.events: list[Command | str] = []
        self.heredocs: list[tuple[Command, str, bool, bool]] = []      # command, delimiter, <<-, delimiter quoted
        self._reset(False)

    def _reset(self, piped: bool) -> None:
        self.cmd, self.word, self.quoted, self.redirect = Command(piped=piped), None, False, ""

    def _add(self, piece: str) -> None:
        self.word = self.word if self.word is not None else []
        self.word.append(piece)

    def _end_word(self) -> None:
        if self.word is None:
            return
        value, redirect = "".join(self.word), self.redirect
        if redirect in ("<<", "<<-"):
            self.heredocs.append((self.cmd, value, redirect == "<<-", self.quoted))
        elif redirect == "<<<":
            self.cmd.stdin.append(value)
        elif redirect == ">":
            self.cmd.outputs.append(value)
        elif redirect == ">&":
            if not re.fullmatch(r"\d*-?", value):           # `>&2` is not a file
                self.cmd.outputs.append(value)
        elif redirect == "<":
            self.cmd.inputs.append(value)
        elif not redirect:
            self.cmd.words.append(value)
        self.word, self.quoted, self.redirect = None, False, ""

    def _end_command(self, piped: bool = False) -> None:
        self._end_word()
        if self.cmd.words or self.cmd.stdin or self.cmd.outputs:
            self.events.append(self.cmd)
        self._reset(piped)

    def _nested(self, closing: str, arithmetic: bool = False) -> None:
        """The commands up to `closing`, without touching the word being read."""
        saved = self.cmd, self.word, self.quoted, self.redirect
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise NotAnalysed
        self.events.append("(")
        self._reset(False)
        self.parse(closing, arithmetic)
        self.events.append(")")
        self.depth -= 1
        self.cmd, self.word, self.quoted, self.redirect = saved

    def _substitution(self) -> bool:
        """`$(...)`, `$((...))` or a backquote at the position: read, with its commands. False when there is none."""
        text, i = self.text, self.i
        if text.startswith("$(", i):
            self.i = i + 2
            self._nested(")", arithmetic=text.startswith("$((", i))
            self._add("$()")
            return True
        if text[i] == "`":
            m = re.compile(r"(?:[^`\\]|\\.)*", re.DOTALL).match(text, i + 1)
            inner = _Shell(re.sub(r"\\([`$\\])", r"\1", m.group()))
            inner.depth = self.depth + 1
            if inner.depth > MAX_DEPTH:
                raise NotAnalysed
            inner.parse()
            self.events += ["(", *inner.events, ")"]
            self.unclosed = self.unclosed or inner.unclosed or m.end() >= len(text)
            self.i = m.end() + 1
            self._add("$()")
            return True
        return False

    def _double_quoted(self, end: str = '"') -> None:
        """From inside a double quote to its end (`end` "" for the body of a heredoc: to the end of the text)."""
        text, n = self.text, len(self.text)
        self._add("")
        while self.i < n:
            c = text[self.i]
            if end and c == end:
                self.i += 1
                return
            if c == "\\" and self.i + 1 < n:
                following = text[self.i + 1]
                if following != "\n":
                    self._add(following if following in '$`"\\' else c + following)
                self.i += 2
            elif not self._substitution():
                self._add(c)
                self.i += 1
        self.unclosed = self.unclosed or bool(end)

    def _heredoc_bodies(self) -> None:
        """The bodies of the heredocs opened on the line that just ended."""
        for cmd, delimiter, strip_tabs, quoted in self.heredocs:
            lines = []
            while self.i < len(self.text):
                stop = self.text.find("\n", self.i)
                stop = len(self.text) if stop < 0 else stop
                line = self.text[self.i:stop]
                self.i = stop + 1
                line = line.lstrip("\t") if strip_tabs else line
                if line == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            cmd.stdin.append(body)
            if not quoted and ("$(" in body or "`" in body):        # the shell runs the substitutions of the body
                inner = _Shell(body)
                inner.depth = self.depth
                inner._double_quoted(end="")
                self.events += ["(", *inner.events, ")"]
        self.heredocs = []

    def _redirection(self) -> bool:
        """A redirection operator at the position. The next word is its target."""
        m = re.compile(r"&>>?|<<<|<<-?|<&|<>|<|>>|>\||>&|>").match(self.text, self.i)
        if not m:
            return False
        if self.word is not None and "".join(self.word).isdigit() and not self.quoted:
            self.word = None                                # the 2 of 2>
        self._end_word()
        self.i = m.end()
        op = m.group()
        self.redirect = op if op.startswith("<<") or op == ">&" else ">" if ">" in op and op != "<>" else "<"
        return True

    def parse(self, closing: str = "", arithmetic: bool = False) -> None:
        """Reads commands up to `closing` (the ")" of a substitution or subshell) or to the end of the text."""
        text, n = self.text, len(self.text)
        while self.i < n:
            c = text[self.i]
            if c == "\\":
                following = text[self.i + 1:self.i + 2]
                if following != "\n":
                    self._add(following)
                    self.quoted = True
                self.i += 2
            elif c == "'" or text.startswith("$'", self.i):
                ansi = c == "$"
                m = re.compile(r"(?:[^'\\]|\\.)*" if ansi else r"[^']*", re.DOTALL).match(text, self.i + 1 + ansi)
                self._add(m.group())
                self.quoted, self.unclosed = True, self.unclosed or m.end() >= n
                self.i = m.end() + 1
            elif c == '"' or text.startswith('$"', self.i):
                self.i += 1 if c == '"' else 2
                self._double_quoted()
                self.quoted = True
            elif self._substitution():
                pass
            elif c == "\n":
                self._end_command()
                self.i += 1
                self._heredoc_bodies()
            elif c in " \t\r":
                self._end_word()
                self.i += 1
            elif c == "#" and self.word is None and not arithmetic:
                stop = text.find("\n", self.i)
                self.i = n if stop < 0 else stop
            elif text.startswith(("<(", ">("), self.i) and not arithmetic:
                self.i += 2
                self._nested(")")
                self._add("$()")
            elif (c in "<>" or text.startswith("&>", self.i)) and not arithmetic and self._redirection():
                pass
            elif c in ";&|":
                m = re.compile(r"[;&|]+").match(text, self.i)
                self._end_command(piped=m.group() in ("|", "|&"))
                self.i = m.end()
            elif c == "(":
                self._end_command()
                self.i += 1
                self._nested(")", arithmetic or text.startswith("((", self.i - 1))
            elif c == ")":
                self._end_command()
                self.i += 1
                if closing:
                    return
            else:
                self._add(c)
                self.i += 1
        self._end_command()
        self.unclosed = self.unclosed or bool(closing)


def _commands(script: str) -> list[Command | str]:
    shell = _Shell(script)
    shell.parse()
    events = shell.events
    if shell.unclosed:          # the shell itself would stop here, or the guard read a quote differently: also line by line
        events += [Command(part.split()) for part in re.split(r"[\n;&|]+", script) if part.split()]
    return events


def _strip_wrappers(words: list[str]) -> tuple[list[str], bool]:
    """The words of the command that really runs, and whether xargs adds more arguments to it."""
    from_xargs = False
    while words:
        name = os.path.basename(words[0])
        if words[0] in KEYWORDS or ASSIGNMENT.match(words[0]):
            words = words[1:]
        elif words[0] == "function":
            words = words[2:]
        elif name in WRAPPERS:
            from_xargs = from_xargs or name == "xargs"
            words = words[1:]
            while words and words[0].startswith("-") and len(words[0]) > 1:
                split = re.match(r"-S(.*)|--split-string(?:=(.*))?$", words[0], re.DOTALL) if name == "env" else None
                if split:
                    text = split.group(1) or split.group(2)
                    words = [*text.split(), *words[1:]] if text else [*" ".join(words[1:2]).split(), *words[2:]]
                    break
                words = words[2:] if words[0] in WRAPPERS[name] else words[1:]
            if name.endswith("timeout"):
                words = words[1:]                           # the duration
        else:
            break
    return words, from_xargs


# --- what is refused --------------------------------------------------------------------------------------------------
def _check_rm(words: list[str], session_id: str | None, more_from_stdin: bool = False) -> str | None:
    recursive, paths = False, []
    end_opts = False
    for w in words[1:]:
        if not end_opts and w == "--":
            end_opts = True
        elif not end_opts and w.startswith("--"):
            recursive = recursive or (len(w) > 3 and "--recursive".startswith(w))
        elif not end_opts and w.startswith("-") and len(w) > 1:
            recursive = recursive or any(ch in "rR" for ch in w[1:])
        else:
            paths.append(w)
    if not recursive:
        return None
    if more_from_stdin:
        return "recursive rm of the paths xargs reads: they cannot be checked; name each path in full in the command"
    if not paths:
        return "recursive rm without a path"
    bad = [p for p in paths if not strictly_inside(p, session_id)]
    if bad:
        return (f"recursive rm of {bad[0]!r}: only absolute paths strictly inside this session's scratchpad are allowed "
                "(never a parent folder or a prefix; list the folder first and name each path in full)")
    return None


def _find_starts(words: list[str]) -> list[str]:
    starts, i = [], 1
    while i < len(words) and words[i] in ("-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x", "-D"):
        i += 2 if words[i] == "-D" else 1
    for w in words[i:]:
        if w.startswith("-") or w in ("(", "!"):
            break
        starts.append(w)
    return starts or ["."]


def _runs_rm(script: str) -> bool:
    return any(os.path.basename(run[0]) == "rm" for c in _commands(script) if isinstance(c, Command)
               for run in [_strip_wrappers(c.words)[0]] if run)


def _check_find(words: list[str], session_id: str | None, cwd: str, depth: int) -> str | None:
    starts, deletes = _find_starts(words), "-delete" in words
    # {} is a path under a start: the command must be safe there too, so it is read once, with the worst start
    start = next((s for s in starts if not strictly_inside(s, session_id)), starts[0])
    i = 0
    while i < len(words):
        i += 1
        if words[i - 1] not in FIND_EXEC:
            continue
        inner = []
        while i < len(words) and words[i] not in (";", "+"):
            inner.append(words[i])
            i += 1
        run, _ = _strip_wrappers(inner)
        name = os.path.basename(run[0]) if run else ""
        deletes = deletes or name == "rm" or (name in SHELLS and _runs_rm(_code_of("shell", run[1:])[1]))
        problem = _check_command(Command([a.replace("{}", start) for a in inner]), "", session_id, cwd, depth + 1)
        if problem and (name != "rm" or strictly_inside(start, session_id)):
            return problem              # an rm under a start outside is answered below, with the start
    bad = [p for p in starts if not strictly_inside(p, session_id)] if deletes else []
    if bad:
        return f"find with deletion starting at {bad[0]!r}: only absolute paths strictly inside this session's scratchpad"
    return None


def _check_git(words: list[str]) -> str | None:
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in GIT_VALUE_OPTIONS else 1
    if words[i:i + 1] != ["clean"]:
        return None
    skip = dry = False
    for w in words[i + 1:]:
        if skip:
            skip = False
        elif w == "--":
            break
        elif w in ("--dry-run", "--no-dry-run"):            # the last one wins
            dry = w == "--dry-run"
        elif re.match(r"-[a-zA-Z]", w):
            flags, exclude, value = w[1:].partition("e")    # -e takes a pattern: the n of -enode is not a dry run
            dry = dry or "n" in flags
            skip = bool(exclude) and not value
        elif w == "--exclude":
            skip = True
    if dry:
        return None
    return ("git clean deletes untracked files and folders: not allowed from the agent (`git clean -n` lists them; "
            "remove a file by its full path)")


def _check_python_text(text: str, session_id: str | None, where: str) -> str | None:
    """Text of a python command or file: every rmtree/removedirs needs a literal path strictly inside the scratchpad."""
    calls = len(RMTREE.findall(text))
    if not calls:
        return None
    literals = [m.group(2) for m in LITERAL.finditer(text)]
    if len(literals) < calls:
        return (f"{where}: rmtree/removedirs with a path that is not a literal (variable, expression): it cannot be "
                "checked; give the full literal path inside this session's scratchpad")
    bad = [p for p in literals if not strictly_inside(p, session_id)]
    if bad:
        return (f"{where}: rmtree/removedirs of {bad[0]!r}: only absolute literal paths strictly inside this session's "
                "scratchpad are allowed (the incident of 09.11.2026 removed a parent folder to delete one file: remove "
                "the file itself by its full path)")
    return None


def _check_code(text: str, session_id: str | None, where: str) -> str | None:
    """Code of any language: rmtree/removedirs, and each `rm` that starts a line, a string or a command in a string."""
    problem = _check_python_text(text, session_id, where)
    if problem:
        return problem
    read = 0
    for m in RM_IN_CODE.finditer(text):
        rest = text[m.end():m.end() + 2000].split("\n", 1)[0]
        if not RECURSIVE_FLAG.search(rest):
            continue
        read += 1
        if read > MAX_RM_READ:
            raise NotAnalysed
        if m.group("before") and m.group("before") in "'\"`":
            rest = rest.split(m.group("before"), 1)[0]
        for part in _commands(rest):
            if isinstance(part, Command) and part.words and os.path.basename(part.words[0]) == "rm":
                problem = _check_rm(part.words, session_id)
                if problem:
                    return f"{where}: {problem}"
    return None


def _check_python_files(words: list[str], session_id: str | None, cwd: str) -> str | None:
    for arg in words:
        path = os.path.join(cwd, os.path.expanduser(arg))
        if arg.endswith(".py") and os.path.isfile(path):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    problem = _check_python_text(f.read(), session_id, f"script {arg}")
            except OSError:
                continue
            if problem:
                return problem
    return None


def _code_of(kind: str, args: list[str]) -> tuple[str, str]:
    """Where an interpreter takes its program from: ("code", text), ("file", path), ("module", name) or ("stdin", "")."""
    option, with_value = CODE_OPTIONS[kind]
    code = stdin = False
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            return ("code" if code else "file", args[i]) if i < len(args) else ("stdin", "")
        if a == "-":
            return "stdin", ""
        if a.startswith(("-", "+")) and len(a) > 1:
            if kind == "python" and a == "-m":
                return "module", "".join(args[i:i + 1])
            if re.fullmatch(option, a):
                code = True
                if kind != "shell":                         # python and the others take the next word, whatever it is
                    return "code", "".join(args[i:i + 1])
            elif kind == "python" and a.startswith("-c"):
                return "code", a[2:]
            stdin = stdin or (kind == "shell" and re.fullmatch(r"-[a-zA-Z]*s[a-zA-Z]*", a) is not None)
            i += a in with_value or (kind == "shell" and re.fullmatch(r"-[a-zA-Z]+o", a) is not None)
            continue
        return ("code", a) if code else ("stdin", "") if stdin else ("file", a)
    return "stdin", ""


def _check_all_text(raw: str, session_id: str | None, cwd: str) -> str | None:
    """The code that will run cannot be read (a substitution, a variable, a filter): no part of the command may hold a
    deletion that is not allowed, whoever it is for."""
    problem = _check_code(raw, session_id, "text of a command that runs code the guard cannot read")
    return problem or _check_python_files(re.findall(r"[^\s'\"<>|;&()]+\.py\b", raw), session_id, cwd)


def _check_command(cmd: Command, fed: str, session_id: str | None, cwd: str, depth: int, raw: str = "",
                   opaque: bool = False) -> str | None:
    """`fed` is the text the command reads on stdin, as far as it is known; `opaque`: a pipe brings a text that is not
    known; `raw`: the whole text the command is part of."""
    if depth > MAX_DEPTH:
        raise NotAnalysed
    w, from_xargs = _strip_wrappers(cmd.words)
    if not w:
        return None
    base, args = os.path.basename(w[0]), w[1:]
    if base == "rm":
        return _check_rm(w, session_id, from_xargs)
    if base == "find":
        return _check_find(w, session_id, cwd, depth)
    if base == "eval":
        text = " ".join(args)
        return _check_script(text, session_id, cwd, depth + 1) or (_check_all_text(raw, session_id, cwd) if "$" in text else None)
    is_python = re.fullmatch(r"python[0-9.]*|qa_python(?:\.py)?", base) is not None
    kind = "shell" if base in SHELLS else "python" if is_python else "other" if base in OTHER_INTERPRETERS else ""
    if kind:
        source, code = _code_of(kind, args)
        if (source == "code" and "$" in code) or (source == "file" and "$()" in code) or (source == "stdin" and opaque):
            problem = _check_all_text(raw, session_id, cwd)
            if problem:
                return problem
        if kind == "shell":
            return _check_script(code if source == "code" else fed, session_id, cwd, depth + 1)
    if base == "playwright-cli" or (base == "npx" and "playwright-cli" in w[1:3]):
        return pw_cli_rules.refusal(args if base == "playwright-cli" else w[w.index("playwright-cli") + 1:])
    if base == "git":
        problem = _check_git(w)
        if problem or not GIT_RUNS_CODE & set(args):
            return problem
        for i, a in enumerate(args):        # `submodule foreach 'git clean'`, `submodule foreach git clean`, `rebase -x '...'`
            if re.search(r"\s", a):
                problem = _check_script(a, session_id, cwd, depth + 1)
            elif os.path.basename(a) in {"git", "rm", "find", *SHELLS}:
                problem = _check_command(Command(args[i:]), "", session_id, cwd, depth + 1, raw)
            if problem:
                return problem
    if base in ("echo", "printf", "cat", "tee"):            # text that goes to a file is a file being written
        text = " ".join(args).replace("\\n", "\n") if base in ("echo", "printf") else fed
        for target in [*cmd.outputs, *(a for a in args if base == "tee" and not a.startswith("-"))]:
            problem = None if target.startswith("/dev/") else check_write(text, session_id, target)
            if problem:
                return problem
    if base in TEXT_COMMANDS and base != "git":
        targets = [*cmd.outputs, *(args if base == "tee" else [])]
        if (opaque or fed) and any(os.path.splitext(t)[1].lower() in SHELL_FILES | {".py"} for t in targets):
            return _check_all_text(raw, session_id, cwd)    # a filtered text that becomes a script
        return None
    if is_python or base.endswith(".py"):
        problem = _check_python_files([*w, *cmd.inputs], session_id, cwd)
        if problem:
            return problem
    # any other program may run a text it is given (python -c, node -e, ssh, a heredoc)
    for text in [fed, *(a for a in args if re.search(r"\s|\(", a))]:
        problem = _check_code(text, session_id, "command text")
        if problem:
            return problem
    return None


def _check_script(script: str, session_id: str | None, cwd: str, depth: int = 0) -> str | None:
    if depth > MAX_DEPTH:
        raise NotAnalysed
    folders, pushed, last_cwd, variables = [], [], cwd, {}
    previous: str | None = None         # what the command before wrote, None when it is not known
    for item in _commands(script):
        if item == "(":
            folders.append(cwd)
            continue
        if item == ")":
            cwd, previous = folders.pop() if folders else cwd, None
            continue
        _expand_name(item, variables)
        opaque = item.piped and (previous is None or "$" in previous)
        fed = "\n".join([*item.stdin, *([previous] if item.piped and previous else [])])
        problem = _check_command(item, fed, session_id, cwd, depth, script, opaque)
        if problem:
            return problem
        words, _ = _strip_wrappers(item.words)
        name = os.path.basename(words[0]) if words else ""
        if name in ("cd", "pushd"):
            target = next((a for a in words[1:] if not a.startswith("-") or a == "-"), "")
            if name == "pushd":
                pushed.append(cwd)
            if target and "$" not in target:
                cwd, last_cwd = last_cwd if target == "-" else os.path.join(cwd, os.path.expanduser(target)), cwd
        elif name == "popd" and pushed:
            cwd, last_cwd = pushed.pop(), cwd
        if name in ("echo", "printf"):
            previous = " ".join(words[1:]).replace("\\n", "\n")
        else:                           # `cat file` gives a text that is not in the command
            known = name in ("cat", "tee") and not opaque and not (name == "cat" and (words[1:] or item.inputs))
            previous = fed if known else None
    return None


def _expand_name(cmd: Command, variables: dict[str, str]) -> None:
    """`X='rm -rf /a'; $X`: the name of the command is read through the variables set before it in the same text."""
    i = 0
    while i < len(cmd.words) and ASSIGNMENT.match(cmd.words[i]):
        name, value = cmd.words[i].split("=", 1)
        variables[name.rstrip("+")] = value
        i += 1
    m = VARIABLE.fullmatch(cmd.words[i]) if i < len(cmd.words) else None
    if m and variables.get(m.group(1) or m.group(2)):
        cmd.words[i:i + 1] = variables[m.group(1) or m.group(2)].split()


def check_bash(command: str, session_id: str | None, cwd: str = "") -> str | None:
    """Why the command must not run, or None. `cwd`: the session's folder, to find a script given by a relative path."""
    return _check_script(command, session_id, cwd or os.getcwd())


def check_write(content: str, session_id: str | None, path: str = "") -> str | None:
    where = f"the file being written {path}".strip()
    if not MAY_DELETE.search(content):
        return None
    suffix = os.path.splitext(path)[1].lower()
    if suffix in SHELL_FILES or SHEBANG.match(content):
        problem = _check_script(content, session_id, os.path.dirname(path) or os.getcwd())
        return f"{where}: {problem}" if problem else None
    if suffix in PROSE:
        return None
    return _check_code(content, session_id, where)


def _text(value) -> str:
    """A field of the hook's input as text. A list is a command given word by word; anything else has nothing to check."""
    if isinstance(value, list):
        return shlex.join(str(v) for v in value)
    return value if isinstance(value, str) else ""


def decide(payload: dict) -> str | None:
    tool, inp, sid = payload.get("tool_name"), payload.get("tool_input"), payload.get("session_id")
    if tool == "Bash":
        text = _text(inp.get("command") if isinstance(inp, dict) else inp)
    elif tool in ("Write", "Edit", "NotebookEdit"):
        inp = inp if isinstance(inp, dict) else {"content": inp}
        text = _text(inp.get("content") or inp.get("new_string") or inp.get("new_source"))
    else:
        return None
    try:
        if tool == "Bash":
            return check_bash(text, sid, _text(payload.get("cwd")))
        return check_write(text, sid, _text(inp.get("file_path") or inp.get("notebook_path")))
    except Exception as e:  # noqa: BLE001 -- a crash of the hook does not block: decide here, and never stop ordinary work
        if not MAY_DELETE.search(text):
            return None
        why = "nested too deep" if isinstance(e, NotAnalysed) else type(e).__name__
        return (f"the {'command' if tool == 'Bash' else 'file being written'} names a deletion and could not be analysed "
                f"({why}): run the deletion as a command of its own, with the full path of each item")


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError, RecursionError):
        return 0                                  # not a hook call: never block on unreadable input
    reason = decide(payload if isinstance(payload, dict) else {})
    if reason:
        print(f"BLOCKED by guard_destructive: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
