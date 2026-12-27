# repoutils and repository settings

This describes how taxtracker uses repoutils, and its workflows for secrets, uv and Dependabot.
It also covers the GitHub settings the repo declares, and how Dependabot's PRs are fixed up.
Read it before you upgrade repoutils, change a setting in `[tool.repoutils]`, or change how dependencies are updated.

## repoutils

The repository checks and CI helpers come from [repoutils](https://github.com/sjktools/repoutils), formerly repotools.
It's a dev dependency in its own `repoutils` dependency group, configured in `pyproject.toml`'s `[tool.repoutils]`.
See its README for each command.
Most recipes run it through the justfile's `repoutils` variable, `uv run --project <the justfile's directory> --only-group repoutils repoutils`.
That installs only repoutils, hash-checked against `uv.lock`, and not the project or its other dependencies.
So it's safe in the recipes that run with a write-capable token or on a Dependabot branch.
Those post PR comments and commit statuses, run `requirements-fix`, or manage the GitHub settings and secrets with an admin or Actions-write token.
The exceptions are `lint` and `duplicate-code-check`, which run `uv run --group dev repoutils`, as they need ruff and pylint.

The workflows use repoutils' composite actions as `uses: sjktools/repoutils/.github/actions/<action>@v<version>`.
They are:

- `setup-uv-just` in the jobs that run recipes, which sets up uv and just at the versions the steps pass as `uv-version` and `just-version`, with uv using `.python-version`;
- `coverage-report`, `post-patch-coverage`, `post-coverage-status`, `long-files`, `added-strings`, `dependabot-fix`, `push-bundle`, `export-secrets-test` and `ghcr-push` in `ci.yml`;
- `take-screenshots` and `post-screenshots` in `ci.yml`;
- `claude-code`, `claude-route`, `claude-self-test-prompt`, `claude-self-test-report` and `post-comment` in the Claude workflows;
- `secrets-environments`, with `inspect-secrets` and `export-secrets`, in Inspect Secrets and Export Secrets;
- `uv-bump` and `uv-bump-push` in Bump uv, and `just-bump` in Bump just;
- `dependabot-merge` in Dependabot merge;
- the `/autofix` ones (see [PR Fixes](ci.md#pr-fixes)).

Each runs one repoutils command from the action's own commit with the runner's `python3`, installing nothing.
There are a few exceptions.
`install-gh-actions-lock` installs gh-actions-lock, and `setup-uv-just` installs uv and just.
`take-screenshots` installs uv, just and Chromium, and runs `just screenshots`.
The secrets export ones install a pinned age.

`just check-workflows` (part of `just check`, `just ci` and the `build` job) runs `repoutils check-workflows`.
It fails unless the workflows are repoutils' standard ones, with their names and the actions they use.
A `[tool.repoutils.workflows]` table could list ones left out on purpose, but taxtracker has none.
`just links-check` (likewise) runs `repoutils check-links`.
It fails on a relative link in `AGENTS.md`, `README.md` or `docs/**/*.md` to a file or heading that doesn't exist.
`just check-pins` checks that `actions.lock` locks every repoutils action at the commit the locked repoutils package was built from.
So the actions' `@v<version>` and `uv.lock`'s repoutils must move together.
That's why `.github/dependabot.yml` tells Dependabot to ignore repoutils in both ecosystems.

On PRs, the jobs that post comments and commit statuses run nothing from the PR beside their write-capable tokens.
`post-exolot` checks out the PR's base commit and runs its justfile.
So a PR's changes to the justfile, `pyproject.toml` or `uv.lock` take effect only once it merges.
`post-screenshots`, `post-patch-coverage` and `post-coverage-status` check out the base for its settings, and run their actions.
The workflow file itself still comes from the PR, as in any `pull_request` run.
`long-files` and `added-strings` report on the PR's head, so their actions check that out into `head/`, as data only.
They read its `pyproject.toml` as data, so a PR's changes to `[tool.repoutils.long-files]` or `[tool.repoutils.added-strings]` do apply to its own report.
`comment-prefix = "lifetracker"` keeps the PR comments' hidden markers as they were before repoutils, such as `<!-- lifetracker-patch-coverage -->`.

## Secrets

`[tool.repoutils.secrets]` lists the secrets the workflows use.
`just secrets-workflows-check` (part of `just check`, `just ci` and the `build` job) fails if a workflow starts or stops using one without that list being updated.
`just variables-workflows-check` does the same for Actions variables, listed in `[tool.repoutils.variables]`.

The Inspect Secrets workflow (`inspect-secrets.yml`) is run by hand from `master`.
It runs repoutils' `inspect-secrets` action on the secrets `[tool.repoutils.secrets]` lists.
Its job summary reports each GitHub token's type, owner and expiry, but never its value.
It fails when a token expires within 14 days, or GitHub rejects it.
`just inspect-secrets` starts it from your machine and prints its summary.
That needs a token with Actions write access, such as `gh auth login`'s.
Dependabot secrets can't be inspected, as only Dependabot's runs get them.

The Export Secrets workflow (`export-secrets.yml`) is also run by hand from `master`.
It backs up the values of those secrets as TOML, encrypted with age to a GitHub SSH key.
The `SECRETS_EXPORT_KEY` Actions variable names the key, as `USER/SHA256:FINGERPRINT`.
Each job uploads its file as an artifact that's kept for a day.
`repoutils secrets export-remote` runs the workflow, decrypts the result with your SSH key and deletes the artifacts.
CI's `secrets-export` job round-trips made-up secrets through the same export, with `export-secrets-test`.
It needs `SECRETS_EXPORT_KEY` on `master` and on this repository's own PRs.
So a broken export shows up there, rather than in a backup run.

## uv and Dependabot workflows

The Bump uv workflow (`bump-uv.yml`) runs on Mondays at 06:23 UTC, four hours after Dependabot's weekly uv run.
It can also be run by hand from `master`.
It opens a PR, with `repoutils dependabot-uv bump --pr`, that bumps uv to the version Dependabot's run used.
That bumps `[tool.uv] required-version`, every uv pin in the workflows, the `Dockerfile`'s uv image and `uv.lock`.
Its `bump` job re-locks with the new uv, holding only a read-only `GITHUB_TOKEN`.
Its `push` job opens the PR with `UV_BUMP_TOKEN`, a fine-grained PAT with Contents, Pull requests and Workflows write.
That job runs in the `uv-bump` environment, which only `master` can deploy to.

The Bump just workflow (`bump-just.yml`) runs on Mondays at 06:41 UTC, and can also be run by hand from `master`.
It opens a PR, with `repoutils just-version bump --pr`, that bumps the justfile's minimum version and every just pin to just's newest release with a newer minor or major version.
It counts only a release published at least seven days before.
It uses `JUST_BUMP_TOKEN`, a fine-grained PAT with Contents, Pull requests and Workflows write, in the `just-bump` environment, which only `master` can deploy to.

The Dependabot merge workflow (`dependabot-merge.yml`) is run by hand from `master`.
It syncs the open Dependabot PRs with `master`, and squash-merges them one at a time, with repoutils' `dependabot-merge` action.
It merges only a PR with no conflicts, unresolved review threads or failed checks.
It uses `DEPENDABOT_MERGE_TOKEN`, a fine-grained PAT with Contents, Pull requests, Workflows and Actions write.
It runs in the `dependabot-merge` environment, which only `master` can deploy to.
When a change here needs something repoutils lacks, fix it in repoutils, release it and bump it here.
Don't add a script to `scripts/` instead.

## GitHub settings

`pyproject.toml`'s `[tool.repoutils]` declares the repository's settings, as exolot's does.
It declares the labels, and the repository, Actions and security settings.
It declares `master`'s ruleset, `main`, which allows squash merges only, and lets admins bypass it for a PR.
The ruleset requires the `check-and-build`, `coverage`, `screenshots` and `post-screenshots` checks on an up-to-date head.
It requires the PR reports `long-files`, `added-strings` and `post-patch-coverage` too, which fail only if the report can't be made or posted.
`check-and-build` fails when `test` does, so the ruleset doesn't name `test`.
It also declares the `autofix`, `uv-bump`, `just-bump` and `dependabot-merge` environments, which only `master` can deploy to.
`just github-settings-check` (`repoutils github-settings check`) checks that the repository matches them.
It checks the secrets `[tool.repoutils.secrets]` lists too.
`just github-settings-ensure` applies the settings, creating what's missing.
It never sets secret values, so add a new environment's secrets by hand.
Both need a token with administration access, which neither CI nor Claude Code sessions have, so the owner runs them.
When you change a setting on GitHub, change `pyproject.toml` to match, and the other way round.

## Recreate PR

`uv run repoutils recreate-pr <PR URL>` closes an open same-repo PR, and opens a draft PR from the same branch.
The new PR gets the old one's title, body, labels and milestone.
Then it comments "Superseded by #N" on the original.
See repoutils' README for how it handles failures.

## Dependency minimums

`repoutils requirements-min-versions` keeps `pyproject.toml`'s dependency lower bounds (`>=`) equal to the versions uv resolved.
`just requirements-check` (part of `just check`, `just ci` and the `build` job) fails if any differ from the versions in `uv.lock`.
It checks `[project].dependencies`, every optional extra and every dependency group.
`just requirements-fix` (part of `just fix`) rewrites them and re-locks, as `uv.lock` records each minimum.

Dependabot only edits `pyproject.toml` when the new version falls outside the existing constraint.
A `>=` minimum never excludes it, so Dependabot's PRs usually bump only `uv.lock`, even with `versioning-strategy: "increase"`.
They would then fail that check (see <https://github.com/dependabot/dependabot-core/issues/12788#issuecomment-3606306953>).
The `dependabot-fix` job runs only on PRs whose `github.actor` is `dependabot[bot]`.
It runs repoutils' `dependabot-fix` action, which runs `repoutils dependabot-relock` and `requirements-min-versions fix` on the PR's head.
It commits any change as `chore: re-lock with pinned uv and sync dependency minimum versions`, and the `dependabot-push` job pushes it.

Dependabot runs its own uv, which can write `uv.lock` in a newer format than ours.
That has a higher `revision` and simplified markers, and changes lines that have nothing to do with the bump.
`uv lock` alone never rewrites a lock that's already satisfied.
So `repoutils dependabot-relock origin/<base>` puts back the `uv.lock` the branch started from, and re-locks it with our uv.
It takes that lock at the branch's merge base with the base branch, so the base branch's own later lock changes aren't undone.
It passes `--upgrade-package <name>==<version>` for each package whose locked versions Dependabot changed.
It fails if `uv lock` fails, or unless the result locks exactly Dependabot's versions.
When it fails, it restores Dependabot's lock.
The job checks out with `fetch-depth: 0`, so the base branch and the merge base are there.

No job that runs the branch's code holds a token that can push.
`dependabot-fix` checks out with `persist-credentials: false` and a read-only `GITHUB_TOKEN`, and uploads its commit as a Git bundle artifact.
That matters because its `uv lock` runs can build a dependency's sdist to read its metadata, which runs that package's build backend.
`dependabot-push` runs on a fresh runner that runs nothing from the branch.
It checks out the PR's head from the event, and runs repoutils' `push-bundle` action.
That checks the bundle is one commit on that head that changes only `pyproject.toml` and `uv.lock`.
Then it pushes it with a lease, which fails if Dependabot has moved the branch.
The run its push triggers then redoes the fix.

It pushes with the `DEPENDABOT_FIX_TOKEN` secret, not `GITHUB_TOKEN`, as pushes made with `GITHUB_TOKEN` don't trigger new workflow runs.
That's a token with `contents: write` on the repo, but without workflows write.
It must be a Dependabot secret, as Dependabot runs don't get Actions secrets, and the action fails if it's unset.
`test` and `coverage` wait on `dependabot-fix`, and run only if it was skipped or committed nothing.
If it committed a fix, that run's `test`, `build` and `coverage` are skipped.
Then the run that `dependabot-push`'s push triggers tests the fixed commit.
