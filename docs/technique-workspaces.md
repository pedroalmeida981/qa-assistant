# Workspaces and skills technique

> **Layer 2 — How a request finds its framework, its project and its skill**
> Version 1.0 · 2026-11-01 · Plan, phase 15.
>
> Project agnostic: the examples use the fictional **Demo Shop**. Subordinate to `methodology.md`. The engine is `scripts/workspace_select.py`, on top of the discovery of workspaces and of `scripts/validate_project.py`.

---

## 0. What this is

The framework is a **central library of skills**: each skill is one type of test or one QA function. A "cloud of skills" means this reusable organisation, not a hosted service: nothing migrates, and execution stays local unless a project configures a runner (methodology §12.4).

The user picks a project, asks for a task in natural language, and gets traceable work, grounded results and memory in the right workspace. The engine is never copied into a project: skills are central, configuration and data are per workspace. A client's exception stays in its workspace; a reusable capability enters the framework as configuration (methodology §1.4).

## 1. Layers

| Layer | Responsibility | Data allowed |
|---|---|---|
| Central framework | Methodology, skills, scripts, adapters, validation, tests | Generic content and fictional fixtures |
| Selection and routing | Which workspace, intent, skill and preconditions | Minimum metadata of the project selected |
| Workspace | Configuration, rules, cases, memory, results, evidence | That project's private data |
| Execution tools | Browser, APIs, device, Excel, trackers | Only what the authorised action needs |

```text
<framework>/qa-assistant/      .claude/skills/<skill>/SKILL.md, docs/, adapters/, scripts/, tests/
<workspace-root>/<company>/<project>/   or   <workspace-root>/<project>/
    CLAUDE.md, project.yaml, context.md, memory/, analysis/, batches/, runs/, evidence/, tracker/ or workbook/, history/, archive/
    e2e/ (Playwright specs of /playwright-tests), flows/ (Maestro flows of /maestro-tests; `mobile.flows` in project.yaml)
```

The root can have any name. Nothing here creates, renames or migrates a folder.

## 2. Finding the framework

A skill in `~/.claude/skills/` runs in a workspace that knows nothing about the framework's location, so each skill starts by finding `<qa>`, in this order:

1. `$QA_ASSISTANT_ROOT`: explicit, for one shell or one machine; a skill reads it with `printenv QA_ASSISTANT_ROOT` and writes the result out in every command, because a harness that checks commands before running them refuses a shell variable or `$(...)`;
2. `root` in `~/.claude/skills/.qa-assistant-source.json`: the checkout the skills were last synced from (§9);
3. `../../../qa-assistant` from the workspace (`../../qa-assistant` when the project is directly under the root): the historical layout, the last resort, never the only one.

Whatever the order gives is **checked, not trusted**: `python <qa>/scripts/workspace_select.py preflight` compares it with what the skill needs (§6). A missing folder or script means the skills are newer than that checkout: the skill stops and says so.

**Which Python.** `python3 <qa>/scripts/qa_python.py` (standard library only; `<qa>` is where the file lives) prints the interpreter to use where the docs say `python`: `$QA_PYTHON`, else `<qa>/.venv` (the main checkout's in a worktree), else the running one, else PATH, the first with Python >= 3.12 and PyYAML and openpyxl. None found: exit 3 and the commands that create a `.venv` for the checkout; nothing is installed and the system Python is not touched. The sync record's `commit` is the commit the skills were copied from, not necessarily the checkout's current HEAD: it moves only with `sync_skills.py --apply`, which is not run to make the two match when the skills' content is the same (the dry run says "in sync").

`python scripts/workspace_select.py where` shows the framework as it really runs: its root; the main checkout when this one is a worktree (read from `.git`, without running git); branch, commit and uncommitted files; the Python interpreter; the **real origin of each import** (`adapters`, `qa_audit`, `openpyxl`, `yaml`); the installed versions that differ from the pinned ones, as information; the skills' sync record.

An editable `qa-audit` points at the checkout it was installed from, which may not be this one: `where` and `preflight` report it. A different version than the CI's is not called incompatible: it is reported, and the isolated run of §11 is what decides.

## 3. The workspace root

In this order, each named in the output as the source of the value:

1. `--root PATH`;
2. `$QA_WORKSPACES_ROOT`;
3. `workspaces_root` in `~/.qa-assistant/config.json` (`python scripts/workspace_select.py set-root PATH`, which refuses a folder that does not exist or lies inside the framework);
4. `qa-workspaces/` next to the **main checkout** (the default only; a root set with `set-root`, e.g. `~/workspaces`, wins), so a worktree finds the same root as its main checkout.

**A root is never created.** One that does not exist is an error that names where the value came from and how to set it, because a wrongly resolved path must not leave an empty root in the wrong place. One that exists and cannot be read (permissions, macOS privacy) is an error too, never an empty list. A `~` at the start of any of these values is the home folder, also when no shell expanded it.

## 4. Discovery

`discover(root)` looks at three layouts, without following links (or junctions):

- `<root>/<project>/project.yaml`: a project whose id is `<project>`; its subfolders are not looked at;
- `<root>/<project>/repo/project.yaml` (the **project folder** layout, recommended): the workspace is the `repo/` folder, a git repository of its own, and its id is `<project>`. The siblings of `repo/` hold what must stay outside git: `_tools/` (integrations of the project), `_dados/` (data), `_arquivo/` (archive with an `INDICE.md`); they start with `_` and are ignored. The name `repo` is reserved for this layout: a `<company>/repo` project is read as the project folder of `<company>` when `repo/project.yaml` exists;
- `<root>/<company>/<project>/`: a project whose id is `<company>/<project>`, for each subfolder of a folder without its own `project.yaml` (and without `repo/project.yaml`);
- a folder with no `project.yaml` and no subfolder is a new project, id `<folder>`.

Any folder name is accepted, spaces and accents included; a folder starting with `.` or `_` (`.git`, `_scratch`) is ignored. Three things stay apart: the **id** (`<company>/<project>`, the relative path, compared with the list and never joined into a path), the **name shown** (`project:` of `project.yaml`) and the **real path**. A name once had to be letters, digits, `.`, `_`, `-` only because of how ids were built; the routes encode each part and a test goes through them with a space, an accent and a `#`. A command typed in a shell needs the path in quotes.

| Status | Meaning | Proposed |
|---|---|---|
| `valid` | `project.yaml` is readable and its base fields are right (`validate_project.base_problems`) | — |
| `incomplete` | `project.yaml` cannot be parsed or has problems, or the workspace predates plan 8.11 | `/project-context` |
| `not-configured` | No `project.yaml`: incomplete in the strongest sense, a new folder | `/project-context` |
| `inaccessible` | A link, or the system refused to read it | Check the folder |

An environment named `prod` or `production`, as a whole word (`prod-eu`, `ShopProd`), makes the configuration invalid; `preprod`, `pre-prod`, `non-prod` and `product-qa` do not. A URL belongs to the declared environment with the longest matching path. A value of the wrong type in `project.yaml` is a problem of that project, never an error that hides the others.

`valid` says the configuration is well formed, not that the tools are there: that is `preflight`.

**Listing reads only each `project.yaml`.** It never opens tickets, evidence, workbooks, `.env` or memory, and it shows the name, the id, the status and the path relative to the root. Listing does not authorise reading more.

### 4.2 The project folder layout

```text
<root>/<project>/
    repo/        the workspace, a private git repository: CLAUDE.md, project.yaml, context.md, memory/, analysis/, batches/,
                 runs/, evidence/, history/, archive/, tracker/ or workbook/, e2e/ (Playwright), flows/ (Maestro)
    _tools/      integrations of this project that must not be committed (MCP launchers, token helpers, guards)
    _dados/      real data of the project, when it has some (optional)
    _arquivo/    the one archive, with an INDICE.md saying what each item is and when it can go
```

`python scripts/workspace_init.py <project> [--yes]` creates it (a dry run without `--yes`; it never overwrites and never
creates the root), then `workspace_git.py <root>/<project>/repo init` and `/project-context`. Backups of a workbook are
not folders: the workbook is committed, and the previous result of an apply stays in `apply --keep-previous`.
Anything archived gets a line in `_arquivo/INDICE.md` (with a `Delete after` date); what has no line and is older than 30 days, or whose date has passed, is a candidate to delete. A line is for the name in its first cell, and only a date in its last cell counts. `python scripts/archive_check.py <workspace>` lists them and never deletes.

### 4.1 Identity of a workspace and the session's workspace

A workspace may declare who it is, in `project.yaml` (optional, since 15.11.2026):

```yaml
workspace:
  id: "shop"         # stable; lower-case letters, digits, '.', '_' or '-'; unique among one person's workspaces
  kind: "real"       # real | simulation
```

- **The name is only informative.** `project:` can be the same in the real workspace and in a copy made to simulate
  (both «SHOP»). The identity tells them apart; the real path tells apart two folders even when a copy kept the real
  identity (the list marks two folders with the same `id`: give the copy its own `id` and `kind: simulation`).
- **New simulations** are copies made under `~/qa-simulations/<name>/`, outside the root of workspaces, with their own
  `workspace.id` and `kind: simulation`. A copy already inside the root (e.g. `qa-workspaces/shop-sim-q1`) is not moved;
  give it its identity when it is next used.
- **Making a simulation** (the procedure): copy the workspace under `~/qa-simulations/<name>/`, and **before resuming
  any PBI there** change its `project.yaml` to its own `workspace.id` and `kind: simulation`. Its records copied from the
  real workspace are then refused (exit 6); its own new records keep the simulation's identity.
- **Limit: a copy that kept the real identity.** The identity is a declaration, not a fingerprint: a full copy with the
  same `id` and `kind` (and the real workspace's records) is, from inside itself, indistinguishable from the original.
  A session opened in the copy passes its preflight and can resume and change the copy's records (never the original's:
  the original is another real path, refused with exit 5/6). Selecting by that `id` from outside is refused as
  ambiguous and names both paths, and the list marks both folders. That is why the procedure above gives the copy its
  own identity first.
- **Without the block** (every workspace made before it): the workspace has no identity and works as before; both
  layouts of section 4 (`<project>/` and `<company>/<project>/`) are supported with or without it.
- **The session's workspace.** The folder a session was opened in, or its nearest parent with a `project.yaml`, is the
  session's workspace (`workspace_identity.session_workspace`). The preflight (section 6) compares it with the target,
  real paths normalised: the same workspace or any subfolder of it passes; another workspace stops with exit 5, even
  when both are called «SHOP» and even when the target was given by path. A session outside every workspace (a CLI or
  CI started elsewhere with an explicit target, or the framework's checkout) is not stopped. `pbi_state.py` applies the
  same rule in code (exit 6), so a record is never created or changed from the wrong session even if a skill skipped
  its preflight; the other scripts take the workspace as their first argument and do not check the session.
- **PBI records** (`memory/pbi/<pbi>.json`, skills-spec.md §5) created in a workspace with an identity keep it; a later
  command in a workspace with another identity, or with none, refuses the record and leaves it untouched. A record
  without it (made before, or in a workspace without identity) stays unbound: it is never bound by guessing, because a
  copied file does not say where it was made. `pbi_state.py <ws> bind <pbi> --as <id> --decided-by <QA>` binds it on
  the QA's decision, only to the current workspace's own id.
- `policy.approvals` (the approvals as configuration) is the next increment: the manual confirmations of each project
  (its CLAUDE.md and context.md) apply as before.

## 5. Selection

`python scripts/workspace_select.py resolve [<project>] [--workspace PATH] [--root PATH]`, in this order:

1. **An explicit path:** normalised with links resolved. It must exist and lie outside the framework (`examples/` is the exception: the demo).
2. **A name:** matched against the discovery by id, then folder, then the `project:` of `project.yaml`, then a part of the id or name; case and the Unicode form of an accent do not matter. One match is selected; several are ambiguous.
3. **The current directory**, or the nearest parent with a `project.yaml`; inside the framework this step is skipped. A new folder inside the root is selected too, as `not-configured`, so `/project-context` can start there.
4. **The root:** selected only when it holds exactly one project and that project is `valid`. Otherwise the list is shown and the user chooses.

**Nothing is chosen silently between candidates.** Ambiguity is a short question with the name, id and relative path of each one.

## 6. Preflight

`python <qa>/scripts/workspace_select.py preflight --skill <name> [<project>] [--workspace PATH] [--root PATH] [--json]` runs before a skill does anything. It writes nothing and calls no external service.

It checks, in order:

1. **The skill against the code:** the skill exists in `<qa>`, its `requires-modules` and `requires-scripts` exist there, the Python imports come from `<qa>`, and the global copy equals `<qa>`'s (not checked when the session runs inside `<qa>`, where the project's copy is the one in use). This must not need the modules it checks: it survives an old checkout with no `adapters/tickets/`.
2. **The project:** the selection of §5, and the status `requires-project` asks for.
3. **The configuration the skill needs** (`requires-config`).
4. **The tools** (`requires-tools`): the lines of `validate_project.environment()`, only those of this skill. A missing tool is shown, not fatal: a case that needs it is `Blocked` (environment), never Pass.

Then it presents the project, the task, the environment keys, the tools, the writes and the approvals. The skill goes on without asking, unless there is ambiguity or an authorisation is missing.

| Exit | Meaning | What the skill does |
|---|---|---|
| 0 | Ready; missing tools, if any, are listed | Shows the summary and goes on |
| 1 | Found, not usable: `incomplete`, `not-configured`, `inaccessible`, or a configuration the skill needs is missing | Shows why and proposes `/project-context` |
| 2 | Ambiguous: several candidates | Asks which one, with the list |
| 3 | The skill and the code do not match | Stops and shows the instruction, which names the checkout that has the code. Nothing is installed or changed |
| 4 | Nothing to select: the root or the path does not exist or cannot be read, or a usage error | Shows the expected configuration |

**Unattended runs skip this step.** The prompt of the runner (`docs/workspace/ci/agent-prompt.md`) already names the workspace and `<qa>`, and its tool list allows only the commands it needs.

## 7. Isolation

- **Writes** go through `common.workspace_path(workspace, ...)`: the path, with links resolved, must stay inside the workspace and outside `history/` (in any case: `History/` is the same folder on macOS and Windows). A whole file is written by `common.atomic_write`: an exclusive temporary file next to it (a link planted at `<file>.tmp` is never followed), flushed to the disk, then put in place; a stopped write removes its temporary file. Appended files (the context archive) are opened without following a link. A traversal, an absolute path elsewhere or a link pointing out is refused before anything is written. It guards the ticket memory, the tracker's records, `run_log.py`, the `--output` of `api_request.py`, `audit_a11y.py` and `run_mobile.py`, the evidence folder of `device.py` and the `--dest` of `workspace_build.py`.
- **Two explicit exceptions, both stated by configuration or by the runner:** the workbook lives where `excel.file` of `project.yaml` says, possibly a synced folder (`technique-excel.md` §2); on a runner, `run_mobile.py` may keep its report in `$RUNNER_TEMP`, a throwaway folder, as `docs/workspace/ci/mobile.yml` does.
- **Routes per module.** For a skill with `routes` (`/run-tests`), preflight prints one `Route:` line per active module, with its procedure and whether its tools and configuration are ready. In a project whose modules are only `mobile` and `exploratory`, the charters take the mobile route and the browser MCP is not listed as missing (§8).
- **One writer at a time.** The ticket memory (`record_check`, `record_analysis`), `run_log.py add` (with the check that the batch is not applied), the Excel apply, `adapters.tracker` (`apply` and `export-cases` with `--yes`, and the files `import-cases` writes) and the interface's run-log edits read, change and write under `common.workspace_lock`: a file `.qa-assistant.lock` in the workspace, linked into place already naming its holder (process, its start time, machine, a token), so it is never seen empty. A second writer waits up to 30 seconds (`QA_LOCK_WAIT`), then stops with exit 5 (tickets), 3 (`adapters.tracker`) or 1 (`run_log.py`), having written nothing. The file is in the workspace's `.gitignore`.

  | Situation | What happens |
  |---|---|
  | The holder is alive on this computer | The lock stays, however old: never removed by a timeout. A stuck process is said by id, for the user to stop |
  | The holder died | Taken over at once by the next writer |
  | The id now belongs to another process | Its start time (read in UTC, whatever the session's zone and language) differs: taken over. Where the start time cannot be read, the lock is respected while that process lives |
  | The holder is on another machine (a synced folder) | Its heartbeat touches the file every minute; 15 minutes without one and it is taken over. A file nobody can read is treated the same |
  | An operation inside another, in one thread | Keeps the same lock (the same workspace through a link or another case too); released by the outermost |
  | A lock file that names nobody (a writer stopped while creating it, before this was linked into place) | Respected for 10 seconds, then taken over |
  | Several waiters on an abandoned lock | One at a time removes it, through a small takeover file, so nobody removes the new lock of another; a holder only removes a lock with its own token. A takeover that does not go through still ends when the wait does |
  | The folder cannot be written | Said at once, as a permission problem and not as another writer |

- **Redaction by value.** A variable is **sensitive** when the caller names it (those `project.yaml` refers to, `--save-secret`, the variables of a mobile flow, a tracker's credentials) or its name says so (`SECRET_KEY` and `SENSITIVE_WORDS` in `scripts/common.py`: `APP_PIN`, `DB_PASS`): its value is hidden **whatever its length**, in text and in JSON numbers. Any other value is left alone under 4 characters (6 in tickets) or when it is a common word (`HEADLESS=1`, `DEBUG=true`). A value under 8 characters is matched as a whole word or number, so a PIN `4821` is hidden and `148210` stays. **Limits:** a short secret in a variable with a neutral name that the project does not refer to is not recognised, nor is one glued to letters or digits (`pin4821`); a legitimate number equal to a PIN is hidden too, on purpose. This is a safety net: evidence is still reviewed, and a secret should not be typed where it can be echoed.
- **`.env`.** One `KEY=value` per line, `export ` allowed, a line starting with `#` is a comment. A quoted value is what is between the quotes, `#` included, and a comment may follow the closing quote. In an unquoted value a `#` after a space starts a comment; a `#` inside a word or at the start of the value is part of it. An unbalanced quote is kept as it is. Before this rule ` #` was part of the value, so `validate_project.py` warns, by name only, about each variable cut this way; put the value in quotes if it was a password. The interface and the runner's `write-env` quote what needs it.
- **Credentials** are read from the selected workspace's `.env` only, and the sanitiser of `/analyze-ticket` knows only that file's values.
- **Memory and sessions** belong to one workspace. Two projects with the same name, ticket id or source never share anything: nothing global holds project data.
- **Claude's personal or global memory is not a source of truth for a project.** On resuming, the agent loads `context.md`, the relevant records and the configuration. Real results stay in the workspace; the framework receives only generalised improvements and fictional examples.

| Artefact | Role | Rule |
|---|---|---|
| `CLAUDE.md` | Permanent instructions | No temporary conclusion becomes a rule |
| `project.yaml` | Configuration | The project's values; credentials only by reference |
| `context.md` | Current summary and resume point; the project's main document when its `CLAUDE.md` imports it, then also its permanent rules, in headed sections that are never compacted (methodology §12.2) | Localised updates; independent content is kept |
| `analysis/` | Analyses of features, with date, sources and status | A new version is a new file; what is proposed is not a requirement |
| `memory/tickets/` | Ticket references | Identity made of service, organisation and project |
| `memory/checks/` | Checks and differences | Past reads are kept; analyses are linked and versioned |
| `runs/` | Results of execution | Observed apart from expected; an applied batch is never rewritten |
| `evidence/` | Proof of execution | Proportional to the project's policy |
| `history/` | Protected history | Never changed |

### 7.1 Sessions in a git worktree

A session may run in a worktree of the workspace (the Claude desktop app makes one per session). Two things do not follow
its branch (found in a real workspace on 17.12.2026: 55 files named by applied results were only in worktrees):

- **Evidence.** Captures and videos are git-ignored, so they stay in the worktree's `evidence/` and are deleted with it,
  without a warning. `python scripts/worktree_evidence.py <workspace>` lists them and `--yes` copies them to the main
  checkout (never overwrites; SHA-256 checked). `qa_report.py audit` says when a missing file is in another worktree
  (run from a worktree, a file that is in the main checkout is not missing), and
  `/checkpoint` runs the command (`procedures/checkpoint-detail.md`).
- **Evidence paths.** A run log names evidence relative to the workspace (`evidence/<batch>/<file>`). `run_log.py add` and
  `attach` turn an absolute path of the workspace, of its main checkout or of a worktree inside it into that form. Logs
  written before keep the absolute path (an applied batch is never rewritten): `qa_report.py audit` and the tracker
  adapters look for the same file in the workspace they run on, so a removed worktree does not make kept proof missing,
  and proof that is only in a live worktree is reported before it is lost. A worktree outside the main checkout is not
  recognised in an old absolute path: the file stays reported as missing.
- **The main checkout.** Work merged from worktrees through the remote leaves the main checkout behind. The preflight
  warns with the number of commits and `workspace_git.py status` prints `BEHIND`, both as of the last fetch: neither
  fetches or pulls.

The preflight also warns about a key written twice in `project.yaml`, which `validate_project.py` refuses: YAML keeps only
the last block.

## 8. The skill contract and routing

Each skill's frontmatter has a `metadata` map of plain strings, the **single source** of its contract. `python scripts/workspace_select.py skills` prints the catalogue from it, so there is no second list to keep in step:

| Key | Holds |
|---|---|
| `intent`, `inputs`, `config`, `tools`, `outputs`, `writes`, `approvals`, `failures`, `resume` | The contract, for people and for the agent |
| `requires-modules` | Python modules of the framework it needs (comma-separated) |
| `requires-scripts` | Scripts it runs, relative to `<qa>` |
| `requires-config` | What `project.yaml` must have: `tickets`, `excel`, or an active module (`api`, `accessibility`, `mobile` with their section; `functional-web`, which has none, only has to be in `modules:`) |
| `requires-tools` | Lines of `validate_project.environment()` it needs, plus `mcp` for a browser MCP named in `.mcp.json` |
| `requires-project` | `valid` (the default), or `any` for a skill that can start from an empty folder |
| `requires-docs` | Documents of `<qa>/docs/` it reads (e.g. `procedures/run-mobile.md`); a missing one stops the installation and the preflight |
| `routes` | `module: procedure; ...`: the procedure of each module (`/run-tests`); the preflight prints the route of each active module |
| `next-check` | `yes`: the preflight names the one check of the target to run first (`device.py check` for a mobile project) |

A skill existing does not prove its tools are available: that is what `requires-tools` answers.

**Routing is light.** Claude Code matches the request against the skills' descriptions and the skill runs its preflight, so the user need not know the commands. Methodology §3 has the table; `skills-spec.md` says what each skill owns and `skills-guide.md` how to ask for it, with the limits of matching by description. `/project-context` is the entry point for "continue", and each other skill runs one step; every skill still finds the framework and the project by itself. A second execution engine, a manual catalogue or a database would add nothing.

Analysis and execution stay apart. "Analyse these tickets" gives an analysis. "Test this feature" may go through planning and execution, respecting the batch planned for it and the project's rules (procedures/rules.md §5 and §8).

## 9. Syncing the skills

`python scripts/sync_skills.py --apply` copies each `SKILL.md` to `~/.claude/skills/` and writes `.qa-assistant-source.json` next to them: the root, branch, commit, whether the tree had uncommitted changes, the files under `.claude/skills/`, `docs/`, `scripts/` and `adapters/` not committed (and which skills they touch), the instant and each skill's hash. So the copy always says which code it belongs to, and the commit is never shown as the whole content when there are local changes.

- It copies only `SKILL.md`, so **a skill folder holds nothing else** (a test keeps it so). Detail lives in `docs/`, found through `<qa>`. No secret or foreign file can travel this way.
- It refuses to install a skill whose `requires-modules`, `requires-scripts` or `requires-docs` are missing from the same checkout.
- It keeps the global skills of other origins. A retired name of the framework (version 1 included) is removed only when its `SKILL.md` is the one the record says was installed (the same hash), and only that file: other files of the folder stay. An edited copy, a skill the user made later with that name, or a record without the hash is kept and said; remove that folder by hand if you do not want it.
- A skill that is a link is not touched, nor compared: the output says so, apart from the skills in sync.
- `--apply` from a worktree or a branch other than `main` is refused, because the installed skills would depend on a folder that goes away with the worktree. `--allow-worktree` allows it on purpose: the output says it, and workspaces then run that checkout's code until the next sync. It never merges anything.
- `sync_skills.py` without `--apply` also says when the record names another checkout.

## 10. Failure and recovery

| Situation | What happens |
|---|---|
| The recorded checkout was removed | `<qa>` falls to the next option of §2; preflight catches any mismatch |
| `<qa>` is older than the skill | Exit 3, or no script at all: stop, with the instruction |
| A broken `project.yaml` | `incomplete`, with the line and the column; a script given that workspace stops with the same message (exit 2; `validate_project.py` prints it as a problem, exit 1) |
| A folder without permission | `inaccessible`; the rest of the list still works. The root itself: exit 4, with what to check |
| Another session is writing the same workspace | The second writer waits, then stops with nothing written and the command to run again (§7) |

## 11. Validation

`tests/test_workspace_select.py` builds two fictional projects, an old checkout without the module, and a real git worktree. No test reads a real workspace or the real `~/.claude`.

The whole suite also runs in an isolated environment equal to the CI's (Python 3.12 and the pinned versions), in a throwaway folder, without touching the computer's installations. A difference from the CI only counts when a test shows it.
