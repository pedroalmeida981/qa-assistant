# Destructive-command guard (`scripts/guard_destructive.py`)

> Version 2 · 2026-12-23 (version 1: 2026-11-10) · Incident I1 of 09.11.2026: a helper script ran `shutil.rmtree` on a
> parent folder of the temporary area to remove one stray file. Rule: `procedures/rules.md` §12.

## What it does
A Claude Code **PreToolUse** hook. It reads the hook input (JSON on stdin) and, for `Bash`, `Write`, `Edit` and `NotebookEdit`,
refuses (exit 2, reason on stderr) a recursive deletion that is not **strictly inside the scratchpad of the current session**
(`/private/tmp/claude-<uid>/<project>/<session_id>/scratchpad`, also under `/tmp`):
`rm` with a recursive flag (`-rf`, `-f -r`, `--recursive`, before or after the path), `find ... -delete` or `-exec rm`,
`git clean`, and `rmtree`/`removedirs` in python code of the command, in a python file that the command runs, or in a file being
written. Each path must be absolute, without `$`, glob, backquote or substitution, and resolve (links, then `..`, and `~`) to a
place under the scratchpad; the scratchpad folder itself is not deletable. Without a `session_id` nothing is allowed. A
non-recursive `rm`, `rmdir`, `git clean -n` (a dry run) and every other tool are not affected.
`QA_SCRATCHPAD` (folders separated by `:`) adds scratchpads, for tests.

**Where it looks.** Every command of the text, not only the first: each line, after `;`, `&&` and `|`, inside loops, `if`,
`{ }`, `( )` and `$(...)`, behind `sudo`, `env`, `xargs`, `timeout` and the like, in `bash -c '…'`, in `eval`, in a text piped or
given as a heredoc to a shell or python, and in a file that `echo`, `cat` or `tee` writes. `rm -rf` fed by `xargs` is always
refused: its paths are not in the command. A python file is looked for from the folder of the session (`cwd` of the hook's
input) and from a `cd`, `pushd` or `popd` earlier in the command.

**Code it cannot read.** When a shell, python or another interpreter gets its program from a substitution (`bash -c "$(…)"`,
`<(…)`), a variable (`eval "$CMD"`) or a filter (`… | sed … | sh`), the whole command is read instead: a deletion outside the
scratchpad anywhere in it, also in a text for another program, is refused. Run the two things as separate commands.

**What only mentions a deletion is allowed.** The arguments and the input of `echo`, `grep`, `sed`, `git commit`, `gh` and similar
text commands are not commands; a prose file (`.md`, `.txt`, `.rst`) may name `rm -rf` or `rmtree`. A shell file (`.sh`, or a
shell `#!` line) is read as a shell script; any other file, and the text given to any other program (`ssh`, `node -e`), is
checked for `rmtree`/`removedirs` and for an `rm` that starts a line, a string or a command.

## What it does NOT do (limits)
It reads the command line, python files the command names and the text being written. It cannot see a deletion built at run time
(a path read from a file or a network call, `["rm", "-rf", path]` in a program), a non-python
script, a git alias, or another interpreter it does not recognise. It is a safety net for the mistake that happened, not a
sandbox, and it is **not active until installed**.

## Malformed input
The hook never stops a session because of its own input, and never lets a deletion pass because of a crash:
- Input that is not JSON is not a hook call: exit 0. **This is a limit**: Claude Code always sends JSON, and refusing here would
  block every command of a session if the format changed.
- `tool_input` or `command` of another type: a string is read as the command, a list as its words; anything else has nothing to
  check (exit 0).
- A command it cannot analyse (nested too deep, more than 500 recursive `rm` in one text, or an error of the guard): refused only when the text names a deletion (`rm`,
  `-delete`, `clean`, `rmtree`, `removedirs`), with a message that says how to go on; allowed otherwise.
- An unbalanced quote: the text is also read line by line.

## Platform: POSIX only (macOS, Linux)
The scratchpad it protects is a POSIX path (`/private/tmp/claude-<uid>/…`, also under `/tmp`), `QA_SCRATCHPAD` is split on `:` and
the command is parsed as a POSIX shell line. It is **not supported on Windows**, and its tests are skipped there (reason:
"guard_destructive is a POSIX hook"). Observed on `windows-latest` (11.11.2026, Python 3.12.10): after `os.path.normpath` the paths
use a backslash and never match the scratchpad pattern, so every recursive deletion is refused (it fails closed: safe, and of no
use); the exception is a python script named in the command with a backslash path, which the POSIX parsing mangles
(`C:Users…`), so the script is not read and is not checked. Do not install it on Windows expecting protection.

## Installing it (a configuration change: the user approves it)
In the workspace's `.claude/settings.json` (or the user's `~/.claude/settings.json`), with `<qa>` the QA Assistant checkout:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|Write|Edit|NotebookEdit",
        "hooks": [{ "type": "command", "command": "python3 <qa>/scripts/guard_destructive.py" }]
      }
    ]
  }
}
```
Check it with a harmless command such as `rm -rf /private/tmp/claude-0/none` (it must be blocked) before relying on it.

## Tests
`python -m unittest tests.test_guard_destructive` (fictional paths; nothing is ever deleted). Skipped on Windows (POSIX only, above).
