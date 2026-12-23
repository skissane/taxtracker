# CI and workflows

This describes `ci.yml`'s jobs, the reports they post to PRs, the Claude workflows and `/autofix`.
Read it before you change a workflow, a recipe that CI runs, or one of the reports.

## CI jobs

CI (`.github/workflows/ci.yml`) delegates each step to the `justfile`; run `just ci` to run everything CI runs, or `just --list` to see individual recipes (`whitespace-check`, `sentence-per-line-check`, `screenshots-dir-check`, `blame-ignore-revs-check`, `lint`, `fmt-check`, `mypy`, `templates-lint`, `templates-fmt-check`, `templates-fmt`, `lint-workflows`, `check-pins`, `pins-fix`, `check-checkout-credentials`, `secrets-workflows-check`, `variables-workflows-check`, `just-fmt`, `just-fmt-check`, `doubled-spaces-check`, `doubled-spaces-fix`, `prose-check`, `check-justfile`, `check-workflows`, `check-dependabot`, `check-build-hooks`, `duplicate-code-check`, `check-agents-md`, `links-check`, `actions-lock-check`, `actions-lock`, `secrets-export-test`, `inspect-secrets`, `export-secrets`, `github-settings-check`, `github-settings-ensure`, `coverage`, `patch-coverage`, `diff-cover`, `patch-coverage-post`, `coverage-status-post`, `wait-for-base-coverage`, `screenshots`, `screenshots-post`, `exolot`, `exolot-post`, `long-files`, `added-strings`, `sync`, `lock-check`, `lock-platforms-check`, `requirements-check`, `requirements-fix`, `docker-build`, `docker-smoke`).
As in repoutils' standard `ci.yml`, the work is split into three jobs: `test` runs the tests (`just test`), `build` (named `check-and-build`) runs every check as one `just check` step, so CI and `just check` can't drift apart, then builds and smoke-tests the Docker image, and `coverage` runs the tests under coverage beside them.
`build` waits on `test`; `coverage` doesn't, so a PR gets its coverage report sooner.
`just ci` is maintained by hand, so when you change those jobs' other steps in `ci.yml`, change the `ci` recipe to match.
A top-level `concurrency` group per PR cancels a PR's earlier run when it gets a new push; every other run gets a group of its own, so each `master` commit's run finishes.
Every workflow sets `PYTHONUNBUFFERED: "1"` in a top-level `env`, as repoutils' standard requires, so Python steps' output appears in the log as they run.
Coverage is reported by repoutils (see [repoutils](repoutils.md#repoutils)), not Codecov: after `just coverage`, the `coverage` job runs `just diff-cover` against the PR's base branch (on `master`, against the commit's parent, `HEAD^`), writing `patch-coverage.md` and `patch-coverage.json`, and uploads `coverage.xml` and `patch-coverage.json` as the `coverage-status` artifact and, on PRs, `patch-coverage.md` as the `patch-coverage` artifact (each kept 14 days).
The `post-coverage-status` job posts the project and patch coverage as the `coverage/project` and `coverage/patch` commit statuses, always `success`, on `master`'s commits and on PRs from this repository other than Dependabot's (repoutils' `post-coverage-status` action, needing `statuses: write`), so `master`'s statuses keep a history of coverage.
On those PRs, `post-patch-coverage` also posts the patch coverage report as a PR comment, with the project's coverage and its change from the base commit's `coverage/project` status (see [Patch coverage](#patch-coverage)).
The base's CI may still be running when a PR's coverage is ready (e.g. a stacked PR rebased onto `master` as its parent merges), so the `coverage` job's last steps run `just wait-for-base-coverage`, which waits up to 10 minutes for the base's `coverage/project` status (giving up at once if the base's `post-coverage-status` job finished without posting one), then write the same report to the job summary, so fork and Dependabot PRs have it too.
It never fails the job, only warns when it gives up, as a broken `master` mustn't fail the required `coverage` check of the PR fixing it; the comment then just lacks the change from the base.

`ci.yml` has seventeen jobs, `test`, `build` and `coverage` (see above), `post-patch-coverage` (see [Patch coverage](#patch-coverage)), `post-coverage-status` (see above), `exolot` and `post-exolot` (see [Exolot](#exolot)), `long-files` (see [Long files report](#long-files-report)), `added-strings` (see [Added suppressions report](#added-suppressions-report)), `screenshots` and `post-screenshots` (see [Screenshots](#screenshots)), `dependabot-fix` and `dependabot-push` (see [Dependency minimums](repoutils.md#dependency-minimums)), `secrets-export` (see [repoutils](repoutils.md#repoutils)), `check-fly`, `publish` and `deploy` (see [Deployment](deployment.md)).

## Step summaries

GitHub's API doesn't serve step summaries, so every job that writes one also uploads it as an artifact, which `gh run download <run> --pattern 'step-summaries-*'` can fetch.
A step that writes to `$GITHUB_STEP_SUMMARY` (itself or through a command such as `just patch-coverage-post`) starts with a `trap` that copies that file to `$RUNNER_TEMP/step-summaries/<name>.md` when the step exits, even if it fails.
The job's last step (`Upload the step summaries`) uploads that directory as the artifact `step-summaries-${{ github.job }}`, with `if: always()` and `if-no-files-found: ignore`; copy both from an existing job, such as `long-files`.

## Jobs downstream of a skipped job

An `if:` with no status function (`always()`, `success()`, `failure()`, `cancelled()`) is treated as `success() && ...`, and `success()` checks *all* ancestor jobs, not just `needs`.
`dependabot-fix` is skipped on every non-Dependabot run, so any job depending (directly or via `test`) on it is silently skipped unless its `if:` overrides that with `always()` or `!cancelled()` and checks `needs.<job>.result` itself, as `test`, `build`, `coverage`, `publish` and `deploy` do.
PRs never run `publish`/`deploy`, so a regression only shows up after merging.

## Patch coverage

`just diff-cover [<base>] [<diff-cover option>...]` runs diff-cover over `coverage.xml` against `<base>` (default `origin/$GITHUB_BASE_REF`, else `origin/master`) with `--branch-coverage`, so a changed line with an untaken branch counts as missing, passing it any further arguments; `just patch-coverage [<base>]` runs `just coverage` first.
The `coverage` job runs `diff-cover` after the tests, as `just diff-cover "$BASE" --format markdown:patch-coverage.md,json:patch-coverage.json`, with the PR's base branch, or `HEAD^` on `master` (see [CI jobs](#ci-jobs)).
Then `post-patch-coverage` (once `coverage` has finished, whether it succeeded or failed, but only if it uploaded the `patch-coverage` artifact) runs repoutils' `post-patch-coverage` action (`repoutils post-patch-coverage`, which `just patch-coverage-post` runs locally), which posts the report as a `github-actions[bot]` PR comment, with the project's coverage from `coverage.xml` and its change from the base commit's `coverage/project` status.
It works like the screenshot comment: found by a hidden `<!-- lifetracker-patch-coverage -->` marker and edited in place, nothing posted unless `--commit` is still the PR's head, a per-PR `concurrency` group, and skipped for fork PRs and Dependabot.
It needs only `GITHUB_TOKEN` (`pull-requests: write`, and `statuses: read` for the base's status), no secret, reads the base commit's settings, and installs nothing.
The comment warns, without failing anything, when a PR drops total coverage by more than 2 points or leaves patch coverage more than 1 point below the base's total (`[tool.repoutils.coverage]` can change both).
repoutils parses diff-cover's Markdown report and fails if it's in a shape it doesn't know; as the `coverage` job writes the same comment to its summary on every run, a diff-cover upgrade that changes the format fails `coverage`, Dependabot's PR included.

## Screenshots

`screenshot_tests/` holds Playwright tests that drive a headless Chromium against pytest-django's `live_server` (empty test DB) and save full-page PNGs to the gitignored `screenshots/` directory (each screen as `<name>-light.png` and `<name>-dark.png`), for eyeballing UI changes.
`just screenshots` sets `LIFETRACKER_COMMIT_ID` to `SCREENSHOTS_COMMIT_ID`, or else keeps it if it's already set, or else sets it to `git rev-parse HEAD`, so the admin header shows the commit; in CI, repoutils' `take-screenshots` action sets `SCREENSHOTS_COMMIT_ID` to the PR's head commit (`github.event.pull_request.head.sha`, falling back to `github.sha` off PRs), since on a PR `actions/checkout` checks out a merge commit.
The tests are run by `just screenshots`, which needs Playwright's Chromium (`uv run --group screenshots playwright install chromium` downloads it once): they're outside `testpaths`, so `pytest`, `just coverage` and the `test` and `coverage` jobs never collect or measure them, and Playwright is in its own `screenshots` dependency group, which only the `screenshots` CI job and `just mypy` (to type-check `screenshot_tests/`) install; only the `screenshots` job installs Chromium.
That job runs repoutils' `take-screenshots` action, which installs uv, just and Chromium (without `--with-deps`, as the runner image already has Chromium's system libraries), runs `just screenshots` and uploads `screenshots/*.png` as a `screenshots` workflow artifact (kept 14 days), downloadable from the run's summary page.
Like `test`, it waits on `dependabot-fix`.
They assert nothing beyond the pages loading.
On a PR, once it succeeds, `post-screenshots` runs repoutils' `post-screenshots` action, which downloads that artifact and runs `repoutils post-screenshots` (`just screenshots-post` locally).
It uploads each PNG as a user attachment, then writes one `github-actions[bot]` PR comment embedding them, editing the previous one in place if there is one (found by a hidden `<!-- lifetracker-screenshots -->` marker and the `--author` login).
Given `--commit` (CI passes the PR's head commit), it first checks that commit is still the PR's head, and otherwise posts nothing and exits 0: the job's per-PR `concurrency` group only stops two posts running at once, not an older commit's slow run posting after a newer one's, which would overwrite newer screenshots with stale ones.
The upload uses the undocumented `POST https://uploads.github.com/user-attachments/assets` endpoint, sending the same request `gh ... --attach` does (cli/cli `internal/attachments/client.go`), which only accepts user tokens, not installation tokens such as `GITHUB_TOKEN`.
So uploads use the `SCREENSHOTS_TOKEN` Actions secret, a fine-grained PAT for this repo with only Pull requests: read and write (the job fails if it's unset), and the comment uses `GITHUB_TOKEN` with `pull-requests: write`.
Locally both tokens default to `gh auth token`.
It's skipped for fork PRs and Dependabot, which don't get the secret; it reads only the base commit's `pyproject.toml` and installs nothing, so nothing from the PR runs with the tokens.

## Exolot

CI's `exolot` job runs [exolot](https://github.com/skissane/exolot) (SonarQube for IDE's analysers, no account needed; a dev dependency) on this repo's code with exolot's `analyze` action (`skissane/exolot/.github/actions/analyze@v<version>`), as `exolot --exit-zero --diff-base origin/<base branch>` on PRs.
The action runs exolot from its own commit with the runner's `python3`, installing nothing (not even the project), and caches the language server.
`just check-pins` checks that `actions.lock` locks it at the commit `uv.lock`'s exolot was built from, as for repoutils' actions, so its `@v<version>` and `uv.lock`'s exolot move together, and `.github/dependabot.yml` tells Dependabot to ignore exolot in both ecosystems.
You can run the same analysis yourself with `just exolot --exit-zero`, adding `--diff-base origin/master --changed-only` to see just the findings on lines you changed (it downloads the language server, about 250 MB, on first run, so `just ci` leaves it out).
It shows the findings as annotations on the PR's diff (`--annotations`), lists them in its job summary and, on PRs from this repository other than Dependabot's, posts them as a PR comment (made with `--format github-comment`, which starts it with the policy in `pyproject.toml`'s `[tool.exolot]` `preamble`, and posted by the `post-exolot` job with `repoutils post-comment --hide-previous`), with the ones on lines the PR changes first.
`just exolot-post <PR> exolot.md` posts a `just exolot --format github-comment` report the same way from your machine, as `gh`'s logged-in user.
Each run posts a new comment and hides the previous run's as outdated (found by a hidden `<!-- lifetracker-exolot-findings -->` marker and by being authored by the token's user), unlike the patch coverage and screenshot comments, which are edited in place.
Like them it posts nothing unless `--commit` is still the PR's head, with `GITHUB_TOKEN` (`pull-requests: write`), installing nothing but repoutils.
The `exolot` job checks out the PR's head rather than its merge with the base, so the findings' line numbers and links match the PR's code.
The findings are for information only: `--exit-zero` means findings never fail the job, though a failed analysis still does.

## Long files report

`just long-files` (`repoutils long-files`) lists the files over their limit as Markdown: the files the working tree changes since its merge base with `--base` (default `origin/$GITHUB_BASE_REF`, else `origin/master`; empty for none) first, with their line counts there too (`1243 → 986`, `new → 612`, and ones the change brought under the limit marked `(now under)`), then the rest in a collapsed `<details>`.
Each section has one table per top-level directory: `src/`, `scripts/`, `tests/` and `screenshot_tests/`, then files at the top level, then any other directories.
Lines are counted as `wc -l` does, plus a last line without a newline.
`pyproject.toml`'s `[tool.repoutils.long-files]` picks the files and limits, and the policy the report starts with: tracked files matching an `include` glob and no `exclude` one (all `*.py` but migrations), `limit` (500), and `limits`, which maps globs to their own limit (none yet; e.g. `"tests/*" = 700`), the first match winning.
There's no list of accepted files: the policy in [AGENTS.md](../../AGENTS.md#long-files) means a long file that should stay long just stays in the list.
CI's `long-files` job, on every run, writes the report to the job summary with repoutils' `long-files` action and, on PRs from this repository other than Dependabot's, runs it with `--post`, which posts it as a `github-actions[bot]` PR comment, found by a hidden `<!-- lifetracker-long-files -->` marker and edited in place like the patch coverage comment.
It reports on the PR's head, like `exolot`, so counts and links match the PR's code, reading it only as data (see [repoutils](repoutils.md#repoutils)).
With no file over the limit, it only edits an earlier comment to say so, never posting a new one.
As the report needs only repoutils, which needs only the standard library, one job makes and posts it, with the same precautions as `post-exolot`: `GITHUB_TOKEN` only, nothing posted unless `--commit` is still the PR's head, and a per-PR `concurrency` group.
It never fails the job over long files, only if the report can't be made or posted.

## Added suppressions report

`just added-strings` (`repoutils added-strings`) lists the `NOSONAR`, `# noqa` and `# type: ignore` comments the working tree adds since its merge base with `--base` (default `origin/$GITHUB_BASE_REF`, else `origin/master`), making the rule against suppressing exolot's findings (see [AGENTS.md](../../AGENTS.md#exolot-findings)) easy to check.
`pyproject.toml`'s `[tool.repoutils.added-strings]` gives each as a regex that matches only a comment, not a string or test data naming one, which `tests/test_added_strings.py` checks.
Like `long-files` it's `[no-cd]`, reports on the working tree it's run in, and takes `--post <PR>` to post the report as a PR comment that later runs edit in place.
CI's `added-strings` job, on PRs, writes the report to the job summary and, on PRs from this repository other than Dependabot's, posts it as a `github-actions[bot]` PR comment, found by a hidden `<!-- lifetracker-added-strings -->` marker and edited in place, with the same precautions as `long-files`; it posts no first comment while the PR adds none.

## Claude workflows

`.github/workflows/claude.yml` runs claude-code-action when `@claude` is in a PR or issue comment, a review comment, a submitted review, or the body of a newly opened or assigned issue, and `claude-code-review.yml` reviews a PR when its owner, a member or a collaborator writes `@claude review` in a PR comment, a review comment or a submitted review (ported from exolot), which `claude.yml` then skips.
A review request on a plain issue, in a comment or a new issue's body, goes to `claude.yml` instead, as there's no PR to review.
Which one a comment goes to, if either, is decided by `repoutils claude-route`, which both workflows run in a `route` job first, through repoutils' `claude-route` action, as workflow expressions have no regex: a request must start the comment, with only whitespace before `@claude`, which must be followed by whitespace, `.,!?;:` or the end, ignoring case; it's a review request if `review` is the next word, followed likewise.
So `@claude` quoted mid-sentence, in backticks or in a blockquote starts nothing, and `@claude reviewing` goes to `claude.yml`; an issue's body follows the same rule, and its title never counts.
The action runs repoutils from the action's own commit with the runner's `python3`, installing nothing and needing no checkout; on a self-test the `route` jobs run it on empty text, so the self-test covers them too.
Both set `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`, which strips secrets from the environment of the commands Claude runs, as what it reads may hold a prompt injection; that isolates the commands with bubblewrap, so each job first installs `bubblewrap` and `socat` and allows unprivileged user namespaces, without which Claude has no Bash at all.
They allow only `git diff`, `git log` and `git show` beyond the action's defaults (`--allowedTools`), with the full history checked out, and deliberately not `just`: the action puts its write-capable token in `.git/config`, where the PR's own recipes and tests could read it, so CI runs them and Claude reads the results (`actions: read`).
Each self-tests: a PR from this repository that changes the workflow (not Dependabot's, as the action refuses bot actors and Dependabot's runs get no `CLAUDE_CODE_OAUTH_TOKEN`) runs the PR's copy with a prompt, from repoutils' `claude-self-test-prompt` action (so a repoutils upgrade brings its changes), asking Claude to check its tools, the allowed and a denied command, the sandbox and that `env` is denied (which shows only that the allowlist stops Claude listing environment variables, not that the scrub works), and posts the report as a `github-actions[bot]` comment with repoutils' `post-comment` action, hiding that workflow's earlier ones (found by a `<!-- lifetracker-self-test-<file> -->` marker and the author).
A self-test uses the job's own `GITHUB_TOKEN`, as the Claude app refuses a token to a workflow that differs from master's, and a new push cancels a running one (a per-PR `concurrency` group; other events get one each).
`claude.yml`'s job can't write to PRs, so its report is posted by a second job.

## PR Fixes

`/autofix` uses repoutils' design, as exolot does (issues #254, #261 and #352).
A PR comment from the repo owner (`author_association` `OWNER`, or `MEMBER` were the repository an organization's) that is only `/autofix`, give or take whitespace and an optional `---` footer, runs `.github/workflows/autofix-comment.yml`, whose `autofix-start` action (`repoutils autofix`) checks the whole body, dispatches `fix.yml` (PR Fixes) on the PR's branch with the PR's number, reacts to the comment, waits for the fix run, and dispatches `fix-push.yml` (PR Fixes Push) itself, as a run dispatched with a `GITHUB_TOKEN` starts no `workflow_run` workflow.
It runs only on newly created comments, not edits, and fails for a closed or fork PR.
`fix.yml` checks the run with the `autofix-check` action, merges the PR's base branch in with the `autofix-merge` action (failing on conflicts, except in the paths `repoutils autofix merge` resolves, such as `uv.lock` and `actions.lock`, which it re-locks), runs `just sync` and `just fix` with no secrets and a read-only `GITHUB_TOKEN` (enough for `gh actions-lock`, installed by the `install-gh-actions-lock` action), commits any changes to tracked files (`git add -u`) as `chore: apply automated fixes`, and uploads the new commits as a Git bundle.
It runs on the branch rather than `master` because code in a run can write to the Actions cache of the run's branch; it puts the PR's number in the run's name, as GitHub's API gives a run's name but not its inputs.
`fix-push.yml` always runs from `master` and runs nothing from the branch: its `resolve` job checks the fix run and finds its PR (`autofix-resolve`), its `push` job checks the bundle holds at most a merge of the base (clean, or with conflicts only in the paths `autofix merge` resolves, which `push-bundle`'s `allow-autofix-conflicts` allows) and one commit changing nothing under `.github/workflows` except `actions.lock`, and pushes it with a lease (`push-bundle`), and its `report` job posts the outcome as a new PR comment, hiding the earlier ones (`post-comment`).
A `workflow_run` trigger covers a fix run started by hand (Actions → PR Fixes → Run workflow, on the PR's branch), which then needs the branch to have exactly one open PR.
It pushes with `AUTOFIX_TOKEN`, not `GITHUB_TOKEN`, whose pushes wouldn't trigger CI: a fine-grained PAT with Contents and Workflows (for `actions.lock`) write, in the `autofix` environment, which only `master` can deploy to, so no other branch's workflow can read it.
If GitHub refuses to start the branch's `fix.yml` because its `actions.lock` doesn't list every action it uses, `autofix-comment.yml`'s `relock` job (`autofix-relock`) relocks the branch with no write-capable token, and its `retry` job has `fix-push.yml` push that one commit and starts PR Fixes again.
A branch that predates `fix.yml`'s bundle design has to merge `master` in before `/autofix` can run on it.
`templates-fmt` reruns djlint with `--check` if `--reformat` fails, as `--reformat` exits 1 whenever it changes a file.
