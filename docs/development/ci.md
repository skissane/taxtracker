# CI and workflows

This describes `ci.yml`'s jobs, the reports they post to PRs, the Claude workflows and `/autofix`.
Read it before you change a workflow, a recipe that CI runs, or one of the reports.

## CI jobs

CI (`.github/workflows/ci.yml`) delegates each step to the `justfile`.
Run `just ci` to run everything CI runs, or `just --list` to see each recipe.
As in repoutils' standard `ci.yml`, the work is split into three jobs.
`test` runs the tests (`just test`).
`build` (named `check-and-build`) runs every check as one `just check` step, so CI and `just check` can't drift apart.
Then it builds and smoke-tests the Docker image.
`coverage` runs the tests under coverage beside them.
`build` waits on `test`, but `coverage` doesn't, so a PR gets its coverage report sooner.
`build` still runs when `test` fails, and then fails at once, so `master`'s ruleset needs to require only `check-and-build`.
`just ci` is maintained by hand, so when you change those jobs' other steps in `ci.yml`, change the `ci` recipe to match.
A top-level `concurrency` group per PR cancels a PR's earlier run when it gets a new push.
Every other run gets a group of its own, so each `master` commit's run finishes.
Every workflow sets `PYTHONUNBUFFERED: "1"` in a top-level `env`, as repoutils' standard requires.
So Python steps' output appears in the log as they run.

Coverage is reported by repoutils (see [repoutils](repoutils.md#repoutils)), not Codecov.
After `just coverage`, the `coverage` job runs `just diff-cover` against the PR's base branch.
On `master` it runs it against the commit's parent, `HEAD^`.
That writes `patch-coverage.md` and `patch-coverage.json`.
The job uploads `coverage.xml` and `patch-coverage.json` as the `coverage-status` artifact.
On PRs it also uploads `patch-coverage.md` as the `patch-coverage` artifact, and both are kept 14 days.
The `post-coverage-status` job posts the project and patch coverage as commit statuses, always `success`.
They're the `coverage/project` and `coverage/patch` statuses.
It posts them on `master`'s commits, and on PRs from this repository other than Dependabot's.
It uses repoutils' `post-coverage-status` action, which needs `statuses: write`.
So `master`'s statuses keep a history of coverage.
On those PRs, `post-patch-coverage` also posts the patch coverage report as a PR comment (see [Patch coverage](#patch-coverage)).
The comment has the project's coverage, and its change from the base commit's `coverage/project` status.

The base's CI may still be running when a PR's coverage is ready.
That happens with a stacked PR rebased onto `master` as its parent merges, for example.
So the `coverage` job's `coverage-report` action, from repoutils, runs `repoutils wait-for-base-coverage`.
It waits up to 10 minutes for the base's `coverage/project` status.
It gives up at once if the base's `post-coverage-status` job finished without posting one.
Then the job writes the same report to its summary, so fork and Dependabot PRs have it too.
It never fails the job, and only warns when it gives up.
A broken `master` mustn't fail the required `coverage` check of the PR fixing it.
The comment then just lacks the change from the base.

`ci.yml` has seventeen jobs:

- `test`, `build` and `coverage` (see above);
- `post-patch-coverage` (see [Patch coverage](#patch-coverage));
- `post-coverage-status` (see above);
- `exolot` and `post-exolot` (see [Exolot](#exolot));
- `long-files` (see [Long files report](#long-files-report));
- `added-strings` (see [Added suppressions report](#added-suppressions-report));
- `screenshots` and `post-screenshots` (see [Screenshots](#screenshots));
- `dependabot-fix` and `dependabot-push` (see [Dependency minimums](repoutils.md#dependency-minimums));
- `secrets-export` (see [repoutils](repoutils.md#repoutils));
- `check-fly`, `publish` and `deploy` (see [Deployment](deployment.md)).

## Step summaries

GitHub's API doesn't serve step summaries, so every job that writes one also uploads it as an artifact.
`gh run download <run> --pattern 'step-summaries-*'` can fetch them.
A step that writes to `$GITHUB_STEP_SUMMARY` starts with a `trap`.
That's true whether it writes itself, or through a command such as `just patch-coverage-post`.
The `trap` copies that file to `$RUNNER_TEMP/step-summaries/<name>.md` when the step exits, even if it fails.
The job's last step (`Upload the step summaries`) uploads that directory as the artifact `step-summaries-${{ github.job }}`.
It has `if: always()` and `if-no-files-found: ignore`.
Copy both the `trap` and the step from an existing job, such as `long-files`.

## Jobs downstream of a skipped job

An `if:` with no status function (`always()`, `success()`, `failure()`, `cancelled()`) is treated as `success() && ...`.
And `success()` checks *all* ancestor jobs, not just `needs`.
`dependabot-fix` is skipped on every non-Dependabot run.
So any job that depends on it, directly or through `test`, is silently skipped too.
That's unless its `if:` overrides it with `always()` or `!cancelled()`, and checks `needs.<job>.result` itself.
`test`, `build`, `coverage`, `publish` and `deploy` do that.
PRs never run `publish` or `deploy`, so a regression there only shows up after merging.

## Patch coverage

`just diff-cover [<base>] [<diff-cover option>...]` runs diff-cover over `coverage.xml` against `<base>`, with `--branch-coverage`.
`<base>` defaults to `origin/$GITHUB_BASE_REF`, else `origin/master`.
`--branch-coverage` makes a changed line with an untaken branch count as missing.
The recipe passes diff-cover any further arguments.
`just patch-coverage [<base>]` runs `just coverage` first.
The `coverage` job runs `diff-cover` after the tests, as `just diff-cover "$BASE" --format markdown:patch-coverage.md,json:patch-coverage.json`.
`$BASE` is the PR's base branch, or `HEAD^` on `master` (see [CI jobs](#ci-jobs)).

Then `post-patch-coverage` runs repoutils' `post-patch-coverage` action, once `coverage` has finished.
It runs whether `coverage` succeeded or failed, but only if it uploaded the `patch-coverage` artifact.
The action runs `repoutils post-patch-coverage`, which `just patch-coverage-post` runs locally.
That posts the report as a `github-actions[bot]` PR comment.
The comment has the project's coverage from `coverage.xml`, and its change from the base commit's `coverage/project` status.
It works like the screenshot comment.
It's found by a hidden `<!-- lifetracker-patch-coverage -->` marker and edited in place.
Nothing is posted unless `--commit` is still the PR's head.
It has a per-PR `concurrency` group, and is skipped for fork PRs and Dependabot.
It needs only `GITHUB_TOKEN`, with `pull-requests: write` and `statuses: read` for the base's status, and no secret.
It reads the base commit's settings, and installs nothing.

The comment warns when a PR drops total coverage by more than 2 points, without failing anything.
It also warns when patch coverage is more than 1 point below the base's total.
`[tool.repoutils.coverage]` can change both thresholds.
repoutils parses diff-cover's Markdown report, and fails if it's in a shape it doesn't know.
The `coverage` job writes the same comment to its summary on every run.
So a diff-cover upgrade that changes the format fails `coverage`, Dependabot's PR included.

## Screenshots

`screenshot_tests/` holds Playwright tests that drive a headless Chromium against pytest-django's `live_server`, with an empty test DB.
They save full-page PNGs to the gitignored `screenshots/` directory, for eyeballing UI changes.
Each screen is saved as `<name>-light.png` and `<name>-dark.png`.
They assert nothing beyond the pages loading.
`just screenshots` sets `LIFETRACKER_COMMIT_ID`, so the admin header shows the commit.
It sets it to `SCREENSHOTS_COMMIT_ID`, or keeps it if it's already set, or else sets it to `git rev-parse HEAD`.
In CI, repoutils' `take-screenshots` action sets `SCREENSHOTS_COMMIT_ID` to the PR's head commit, `github.event.pull_request.head.sha`.
Off PRs it falls back to `github.sha`.
That's needed because on a PR, `actions/checkout` checks out a merge commit.

`just screenshots` runs the tests, and needs Playwright's Chromium.
`uv run --group screenshots playwright install chromium` downloads it once.
The tests are outside `testpaths`, so `pytest`, `just coverage`, and the `test` and `coverage` jobs never collect or measure them.
Playwright is in its own `screenshots` dependency group.
Only the `screenshots` CI job and `just mypy` install it, the latter to type-check `screenshot_tests/`.
Only the `screenshots` job installs Chromium.
That job runs repoutils' `take-screenshots` action, which installs uv, just and Chromium.
It installs Chromium without `--with-deps`, as the runner image already has Chromium's system libraries.
Then it runs `just screenshots`, and uploads `screenshots/*.png` as a `screenshots` workflow artifact, kept 14 days.
It's downloadable from the run's summary page.
Like `test`, the job waits on `dependabot-fix`.

On a PR, once that job succeeds, `post-screenshots` runs repoutils' `post-screenshots` action.
It downloads the artifact, and runs `repoutils post-screenshots`, which is `just screenshots-post` locally.
That uploads each PNG as a user attachment, then writes one `github-actions[bot]` PR comment embedding them.
It edits the previous comment in place, if there is one.
It finds that comment by a hidden `<!-- lifetracker-screenshots -->` marker and the `--author` login.
Given `--commit`, it first checks that commit is still the PR's head, and CI passes the PR's head commit.
If it isn't, it posts nothing and exits 0.
The job's per-PR `concurrency` group only stops two posts running at once.
It doesn't stop an older commit's slow run posting after a newer one's, which would overwrite newer screenshots with stale ones.

The upload uses the undocumented `POST https://uploads.github.com/user-attachments/assets` endpoint.
It sends the same request as `gh ... --attach` (cli/cli `internal/attachments/client.go`).
That endpoint only accepts user tokens, not installation tokens such as `GITHUB_TOKEN`.
So uploads use the `SCREENSHOTS_TOKEN` Actions secret, and the job fails if it's unset.
That's a fine-grained PAT for this repo with only Pull requests: read and write.
The comment uses `GITHUB_TOKEN`, with `pull-requests: write`.
Locally both tokens default to `gh auth token`.
It's skipped for fork PRs and Dependabot, which don't get the secret.
It reads only the base commit's `pyproject.toml` and installs nothing, so nothing from the PR runs with the tokens.

## Exolot

CI's `exolot` job runs [exolot](https://github.com/skissane/exolot) on this repo's code.
exolot runs SonarQube for IDE's analysers, needs no account, and is a dev dependency.
The job uses exolot's `analyze` action (`skissane/exolot/.github/actions/analyze@v<version>`).
On PRs it runs `exolot --exit-zero --diff-base origin/<base branch>`.
The action runs exolot from its own commit with the runner's `python3`.
It installs nothing, not even the project, and caches the language server.
`just check-pins` checks that `actions.lock` locks it at the commit `uv.lock`'s exolot was built from, as for repoutils' actions.
So its `@v<version>` and `uv.lock`'s exolot move together.
`.github/dependabot.yml` tells Dependabot to ignore exolot in both ecosystems.
You can run the same analysis yourself with `just exolot --exit-zero`.
Add `--diff-base origin/master --changed-only` to see just the findings on lines you changed.
It downloads the language server, about 250 MB, on first run, so `just ci` leaves it out.

The job shows the findings as annotations on the PR's diff (`--annotations`), and lists them in its job summary.
On PRs from this repository other than Dependabot's, it also posts them as a PR comment, with the ones on lines the PR changes first.
The comment is made with `--format github-comment`, which starts it with the policy in `pyproject.toml`'s `[tool.exolot]` `preamble`.
The `post-exolot` job posts it with `repoutils post-comment --hide-previous`.
`just exolot-post <PR> exolot.md` posts a `just exolot --format github-comment` report the same way, from your machine, as `gh`'s logged-in user.
Each run posts a new comment, and hides the previous run's as outdated.
It finds that by a hidden `<!-- lifetracker-exolot-findings -->` marker, and by its being authored by the token's user.
That's unlike the patch coverage and screenshot comments, which are edited in place.
Like them it posts nothing unless `--commit` is still the PR's head.
It uses `GITHUB_TOKEN` (`pull-requests: write`), and installs nothing but repoutils.
The `exolot` job checks out the PR's head rather than its merge with the base, so the findings' line numbers and links match the PR's code.
The findings are for information only.
`--exit-zero` means findings never fail the job, though a failed analysis still does.

## Long files report

`just long-files` (`repoutils long-files`) lists the files over their limit as Markdown.
First it lists the files the working tree changes since its merge base with `--base`, with their line counts there too.
`--base` defaults to `origin/$GITHUB_BASE_REF`, else `origin/master`, and an empty one means none.
Counts show as `1243 → 986` or `new → 612`, and files the change brought under the limit are marked `(now under)`.
Then it lists the rest, in a collapsed `<details>`.
Each section has one table per top-level directory.
They're `src/`, `scripts/`, `tests/` and `screenshot_tests/`, then files at the top level, then any other directories.
Lines are counted as `wc -l` does, plus a last line without a newline.

`pyproject.toml`'s `[tool.repoutils.long-files]` picks the files and limits, and the policy the report starts with.
It takes tracked files that match an `include` glob and no `exclude` one, which is all `*.py` but migrations.
`limit` is 500.
`limits` maps globs to their own limit, with the first match winning, such as `"tests/*" = 700`, though there are none yet.
There's no list of accepted files.
Under the policy in [AGENTS.md](../../AGENTS.md#long-files), a long file that should stay long just stays in the list.

CI's `long-files` job writes the report to the job summary on every run, with repoutils' `long-files` action.
On PRs from this repository other than Dependabot's, it runs it with `--post`, which posts it as a `github-actions[bot]` PR comment.
It finds the comment by a hidden `<!-- lifetracker-long-files -->` marker, and edits it in place like the patch coverage comment.
It reports on the PR's head, like `exolot`, so counts and links match the PR's code.
It reads the head only as data (see [repoutils](repoutils.md#repoutils)).
With no file over the limit, it only edits an earlier comment to say so, and never posts a new one.
The report needs only repoutils, which needs only the standard library, so one job makes it and posts it.
It takes the same precautions as `post-exolot`.
It uses only `GITHUB_TOKEN`, posts nothing unless `--commit` is still the PR's head, and has a per-PR `concurrency` group.
It never fails the job over long files, only if the report can't be made or posted.

## Added suppressions report

`just added-strings` (`repoutils added-strings`) lists the `NOSONAR`, `# noqa`, `# type: ignore`, `# pragma: no cover`, `# pragma: no branch` and file-level `# mypy:` comments the working tree adds.
It lists `if TYPE_CHECKING:` blocks too.
It compares with its merge base with `--base`, which defaults to `origin/$GITHUB_BASE_REF`, else `origin/master`.
That makes the rule against suppressing exolot's findings (see [AGENTS.md](../../AGENTS.md#exolot-findings)) easy to check.
`pyproject.toml`'s `[tool.repoutils.added-strings]` gives each as a regex.
The regex matches only a comment, not a string or test data that names one, which `tests/test_added_strings.py` checks.
Like `long-files` the recipe is `[no-cd]`, and reports on the working tree it's run in.
It takes `--post <PR>` to post the report as a PR comment, which later runs edit in place.
On PRs, CI's `added-strings` job writes the report to the job summary.
On PRs from this repository other than Dependabot's, it also posts it as a `github-actions[bot]` PR comment.
It finds the comment by a hidden `<!-- lifetracker-added-strings -->` marker, edits it in place, and takes the same precautions as `long-files`.
It posts no first comment while the PR adds none.

## Claude workflows

`.github/workflows/claude.yml` runs claude-code-action when `@claude` is in certain places.
Those are a PR or issue comment, a review comment, a submitted review, or the body of a newly opened issue.
It doesn't run when an issue is assigned, as `claude-code-action` checks the body for `@claude` only when the issue is opened.
`claude-code-review.yml` reviews a PR when someone writes `@claude review` in a PR comment, a review comment or a submitted review.
That someone must be the PR's owner, a member or a collaborator.
It was ported from exolot, and `claude.yml` then skips such a request.
A review request on a plain issue, in a comment or a new issue's body, goes to `claude.yml` instead, as there's no PR to review.

`repoutils claude-route` decides which workflow a comment goes to, if either, as workflow expressions have no regex.
Both workflows run it first, in a `route` job, through repoutils' `claude-route` action.
A request must start the comment, with only whitespace before `@claude`.
`@claude` must be followed by whitespace, one of `.,!?;:`, or the end, ignoring case.
It's a review request if `review` is the next word, followed likewise.
So `@claude` quoted mid-sentence, in backticks or in a blockquote starts nothing.
And `@claude reviewing` goes to `claude.yml`.
An issue's body follows the same rule, and its title never counts.
The action runs repoutils from the action's own commit with the runner's `python3`.
It installs nothing, and needs no checkout.
On a self-test, the `route` jobs run it on empty text, so the self-test covers them too.

Both workflows run claude-code-action through repoutils' `claude-code` action, which holds the options below.
It sets `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`.
That strips secrets from the environment of the commands Claude runs, as what it reads may hold a prompt injection.
It isolates the commands with bubblewrap.
So it first installs `bubblewrap` and `socat`, and allows unprivileged user namespaces, without which Claude has no Bash at all.
It allows only `git diff`, `git log` and `git show` beyond the action's defaults (`--allowedTools`), with the full history checked out.
It deliberately doesn't allow `just`.
The action puts its write-capable token in `.git/config`, where the PR's own recipes and tests could read it.
So CI runs them, and Claude reads the results (`actions: read`).

Each workflow self-tests on a PR from this repository that changes it.
Dependabot's PRs are left out, as the action refuses bot actors, and Dependabot's runs get no `CLAUDE_CODE_OAUTH_TOKEN`.
The self-test runs the PR's copy of the workflow with a prompt from repoutils' `claude-self-test-prompt` action.
So a repoutils upgrade brings the prompt's changes.
The prompt asks Claude to check its tools, an allowed and a denied command, the sandbox, and that `env` is denied.
The `env` check shows only that the allowlist stops Claude listing environment variables, not that the scrub works.
Its `claude-self-test-report` action reads Claude's report, which is posted as a `github-actions[bot]` comment, with repoutils' `post-comment` action.
That hides the workflow's earlier ones, found by a `<!-- lifetracker-self-test-<file> -->` marker and the author.
A self-test uses the job's own `GITHUB_TOKEN`, as the Claude app refuses a token to a workflow that differs from master's.
A new push cancels a running self-test, through a per-PR `concurrency` group, and other events get one each.
`claude.yml`'s job can't write to PRs, so a second job posts its report.

## PR Fixes

`/autofix` uses repoutils' design, as exolot does (issues #254, #261 and #352).
It's started by a PR comment from the repo owner, with `author_association` `OWNER`, or `MEMBER` were the repository an organization's.
The comment must be only `/autofix`, give or take whitespace and an optional `---` footer.
It runs `.github/workflows/autofix-comment.yml`, whose `autofix-start` action (`repoutils autofix`) checks the whole body.
Then it dispatches `fix.yml` (PR Fixes) on the PR's branch, with the PR's number, and reacts to the comment.
It waits for the fix run, and dispatches `fix-push.yml` (PR Fixes Push) itself.
That's because a run dispatched with a `GITHUB_TOKEN` starts no `workflow_run` workflow.
It runs only on newly created comments, not edits, and fails for a closed or fork PR.

`fix.yml` checks the run with the `autofix-check` action.
It merges the PR's base branch in with the `autofix-merge` action, failing on conflicts.
The exceptions are the paths `repoutils autofix merge` resolves, such as `uv.lock` and `actions.lock`, which it re-locks.
Then it runs `just sync` and `just fix`, with no secrets and a read-only `GITHUB_TOKEN`.
That token is enough for `gh actions-lock`, which the `install-gh-actions-lock` action installs.
The `autofix-bundle` action commits any changes to tracked files (`git add -u`) as `chore: apply automated fixes`, and uploads the new commits as a Git bundle.
It runs on the branch rather than `master`, because code in a run can write to the Actions cache of the run's branch.
It puts the PR's number in the run's name, as GitHub's API gives a run's name but not its inputs.

`fix-push.yml` always runs from `master`, and runs nothing from the branch.
Its `resolve` job checks the fix run and finds its PR (`autofix-resolve`).
Its `push` job checks the bundle, and pushes it with a lease (`push-bundle`).
The bundle may hold at most a merge of the base, and one commit that changes nothing under `.github/workflows` except `actions.lock`.
The merge must be clean, or have conflicts only in the paths `autofix merge` resolves, which `push-bundle`'s `allow-autofix-conflicts` allows.
Its `report` job writes the outcome (`autofix-report`), posts it as a new PR comment, and hides the earlier ones (`post-comment`).
A `workflow_run` trigger covers a fix run started by hand, from Actions → PR Fixes → Run workflow on the PR's branch.
That needs the branch to have exactly one open PR.

It pushes with `AUTOFIX_TOKEN`, not `GITHUB_TOKEN`, whose pushes wouldn't trigger CI.
That's a fine-grained PAT with Contents and Workflows write, the latter for `actions.lock`.
It's in the `autofix` environment, which only `master` can deploy to, so no other branch's workflow can read it.
GitHub may refuse to start the branch's `fix.yml`, because its `actions.lock` doesn't list every action it uses.
Then `autofix-comment.yml`'s `relock` job (`autofix-relock`) relocks the branch, with no write-capable token.
Its `retry` job has `fix-push.yml` push that one commit, and starts PR Fixes again.
A branch that predates `fix.yml`'s bundle design has to merge `master` in before `/autofix` can run on it.
`templates-fmt` reruns djlint with `--check` if `--reformat` fails, as `--reformat` exits 1 whenever it changes a file.
