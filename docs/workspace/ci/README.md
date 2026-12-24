# Remote execution — the workspace's CI

Templates for running a project's mobile batches on a GitHub Actions runner started from the **workspace's own
private repository** (methodology §12.4, `technique-mobile.md` §11; plan phase 11). They hold nothing of a project:
every value comes from the workspace's `project.yaml` (`ci:` and `mobile:`). The examples use the fictional Demo Shop
(`demo-shop/demo-shop-qa`, app `com.demoshop.app`).

| Template | Copied to (by `scripts/workspace_ci.py install`) | What it is |
|---|---|---|
| `mobile.yml` | `.github/workflows/qa-mobile.yml` | runs a batch on an emulator, opens a pull request |
| `apply.yml` | `.github/workflows/qa-apply.yml` | applies ONE run log, only when you ask (manual), after a dry run you reviewed; the result goes to a review branch, never to `main` |
| `agent-prompt.md` | `.github/qa/agent-prompt.md` | the prompt of Claude Code headless (conversational mode) |
| `pr-body.md` | `.github/qa/pr-body.md` | the pull request's body, filled by `workspace_ci.py pr-body` |

## Cost: nothing beyond what the user already has

- **GitHub Actions**: GitHub-hosted **standard** runners only (`ubuntu-24.04`); a larger runner is refused by
  `validate_project.py` and by the workflow (larger runners are always paid). A private repository on the Free plan has
  2 000 Linux minutes a month, shared by all the user's private repositories, and each job is rounded up to the
  minute. The minutes are shared with any other private repository's CI too. `qa-assistant` is public since 24.12.2026,
  so its own CI does not spend them. A run of a batch takes about 15 minutes without the login
  wait (the emulator's first boot, the SDK, the agent) plus the time the issue waits for the link. Set the **spending limit to 0** (account Settings → Billing and licensing → Budgets and alerts: a budget of
  0 for Actions with "stop usage when the budget limit is reached"), so a job stops instead of being billed.
  `workspace_ci.py check` warns when it can read a non-zero limit (organisations) and shows the minutes used this
  month when the billing API answers.
- **Claude**: the user's **subscription** (Pro, Max, Team or Enterprise), through a long-lived OAuth token — never a
  paid API key. Its usage limits apply; nothing is billed extra.
- **Storage**: releases (the builds), issues (the login), pull requests and the Actions cache are free.

## Repository settings (once per workspace)

1. **The repository is private** (`workspace_ci.py install` refuses otherwise).
2. **Actions permissions** (Settings → Actions → General): allow GitHub Actions; "Workflow permissions": read and
   write, and allow GitHub Actions to create pull requests. The workflows ask only for `contents: write`,
   `pull-requests: write` and `issues: write`.
3. **Secrets** (Settings → Secrets and variables → Actions → Secrets), created by the user — never on a command line
   of a script, never in a file, a chat or a log. `workspace_ci.py install --yes` runs `gh secret set NAME` for each
   one missing, and `gh` asks for the value in the terminal — only when the script runs in **your own interactive
   terminal** (on Windows a real console: not the NUL device nor a pipe, which Python's `isatty()` takes for a
   terminal there). Run it yourself, never from an agent session (Claude Code, a CI step): there it sets no secret
   and only prints the `gh secret set NAME --repo <owner>/<repo>` commands for you to run in your own terminal. A
   secret set with a wrong or empty value is fixed by running `gh secret set NAME --repo <owner>/<repo>` again (it
   overwrites the value):
   - `CLAUDE_CODE_OAUTH_TOKEN`: run `claude setup-token` on your own computer (it opens the browser, then prints a
     token valid for one year; it is not saved anywhere) and paste it when `gh secret set` asks for it;
   - `QA_ASSISTANT_TOKEN`: a fine-grained personal access token with **read-only** access to the contents of the
     `qa-assistant` repository and nothing else (expiry as short as you are comfortable with). It is what the
     checkout of `qa-assistant` in `mobile.yml` and `apply.yml` uses. The repository is public, but `mobile.yml` still
     needs the secret (it has no other token to fall back to) and `workspace_ci.py install` lists it; `apply.yml` uses
     the workflow's own token when the secret does not exist;
   - every name in `ci.secrets` of `project.yaml`: the `.env` variables the runner needs (e.g. the test account's
     e-mail for the login helper flow; with Jira / Azure DevOps, the tracker's credentials for `qa-apply.yml`).
     One line each: a value of several lines is refused.
4. **Variables** (same page, tab Variables): `QA_ASSISTANT_REPOSITORY` = `<owner>/qa-assistant` and, optionally,
   `QA_ASSISTANT_REF` (default `main`).
5. **Spending limit at 0** (above).
6. **Nothing to allow on `main`**: `qa-apply.yml` never pushes to `main`; it pushes a new branch `qa-apply/<batch>-<run id>` and you open and merge the pull request (a branch rule on `main` needs no exception for Actions).

## Running a batch

1. Publish the build: `python scripts/workspace_build.py <ws> publish <path.apk>` (dry run), then with `--yes` after
   you approve it: a release `build-<versionName>-<versionCode>` with the APK, and `mobile.build` updated.
2. Plan the batch with `/plan-tests`; the confirmed plan is saved as `batches/<name>.yaml` and pushed.
3. On GitHub: Actions → "QA mobile" → Run workflow: `batch` (the planned batch's name, or case IDs separated by
   spaces), `build` (empty = `mobile.build`), `mode`, `login` (`issue`; `skip` for a check of the pipeline without you: no login, the
   agent marks every case Blocked — never merge that pull request). A planned batch is checked first («Resolve the
   batch»): a quarantine decision of the QA missing or out of date for the run's build, or two own plans with
   decisions, stop the run there, before the emulator, the flows and the agent (`procedures/quarantine.md` §4).
4. When the login issue appears (you are mentioned), copy the link from the e-mail **as text** and paste it as a
   comment — nothing else in the comment. Do not open it in your own browser first (that spends it). The runner opens
   it on the emulator, deletes your comment and closes the issue. If the issue says that the comment could not be
   deleted, delete it by hand.
5. Review the pull request: the run log, the evidence, the proposed bugs and the questions. Edit the run log in the
   pull request (drop or change a proposed bug, remove `"proposed"` to approve it, answer each `Question` with the
   final status), then merge. Applying it is a separate, manual step: see "Applying a run log" below.

The runner tests on its emulator (`emulator-5554`) through `adb`, whatever `mobile.serial` and `mobile.input` say:
`qa-mobile.yml` sets `QA_MOBILE_SERIAL` and `QA_MOBILE_INPUT`, which the device scripts read before `project.yaml`
(`technique-mobile.md` §1.2). A project tested locally on a physical phone with the companion driver needs no change
for the runner, and a flow that only that phone can run (e.g. a vendor build's behaviour) is Blocked there.

What the runner cannot do (a camera, a microphone, biometrics, a login nobody pasted in time) is **Blocked**, never
Fail. The time each run took and the agent's turns are in the pull request.

Every run uploads a **diagnostics** artifact (7 days): the emulator's output, Maestro's logs and screenshots, the
agent's result and the checks. Maestro's logs go in as a copy without the values of `.env`; the screenshots show what
was on the screen. A run that stops before any case opens no pull request: the artifact and the job's log say why.

A **red job with a pull request** means that the agent ended with an error (the last step, "The agent ended normally"):
review what was recorded, the batch may be incomplete. Reaching the limit of time or turns is not an error. "Re-run
jobs" uses a new branch and a new artifact, both ending in the attempt's number.

## Applying a run log

`qa-apply.yml` no longer runs on a push to `main`: it used to apply without a dry run, commit and push to `main` by itself ("the merge is the approval"). Now it starts only when you ask (Actions > QA apply > Run workflow, or `gh workflow run qa-apply.yml -f batch=<batch> -f mode=dry-run`), and only the owner of the repository can start the dry run.

1. **Dry run** (`mode: dry-run`, the default): refuses a run log with a `proposed` bug or a `Question`, writes nothing, and puts the review in the job summary: for Excel the cells and a preview token `v2-...`.
2. **Review** it. If it is not what you approved, stop.
3. **Apply** (`mode: apply`) with `approval` = `APPLY <batch>` and, for Excel, `expect` = the token you reviewed. The adapter refuses, writing nothing, when the batch, `project.yaml` or a workbook changed since (a stale token). Jira / Azure DevOps have no preview token: the typed approval is the guard and the workflow sends with `--yes` only in this mode.
4. The result is pushed to a **new branch** `qa-apply/<batch>-<run id>` with only the project's workbook(s) or `tracker/`; the summary prints the compare link. Open the pull request, review the diff and merge it yourself. Any other changed file stops the push.

The framework is the public `qa-assistant` by default (`QA_ASSISTANT_REPOSITORY` and `QA_ASSISTANT_REF` variables override it; a private fork also sets the `QA_ASSISTANT_TOKEN` secret). Permissions: read-only, and `contents: write` only in the apply job, to push the branch. Excel needs LibreOffice, which the workflow installs. Validated with the fictional demo and a local fake remote (`tests/test_apply_template.py`); the first real run on GitHub is a dry run of a batch you already applied.
