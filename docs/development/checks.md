# Repository checks

This describes the checks `just check` runs on the repository itself, beyond lint, formatting, type checking and tests.
Read it before you change a workflow's `uses:` or pins, the `justfile`, `.git-blame-ignore-revs` or `screenshots/`.
Read it too when one of these checks fails.
Unless a section says otherwise, each check here is part of `just check`, `just ci` and the `build` job.

## Whitespace

`just whitespace-check` (`repoutils check-whitespace`) checks every file `git ls-files` lists, except symlinks and binary files.
A file is binary if Git's own detection says so, which `git ls-files --eol` shows as `w/-text`.
No line may have trailing whitespace, and a file may not start with a blank line.
A non-empty file must end in exactly one newline, and an empty one in none.
It checks the working tree copy, so it also catches unstaged edits.
For a Markdown hard line break, end the line with a backslash rather than two trailing spaces.

## One sentence per line

`just sentence-per-line-check` (`repoutils check-sentence-per-line`) checks that `AGENTS.md`, `README.md` and the files under `docs/` keep one sentence per line.
It fails on a sentence boundary in the middle of a line.
That's a `.`, `!` or `?`, optionally followed by a closing `)`, `"`, `*` or `_`, then spaces or tabs and a likely sentence start.
It skips abbreviations such as `e.g.`, `i.e.` and `etc.`.
It ignores fenced code blocks, table rows, headings, HTML lines and inline code.

## Prose

`just prose-check` (`repoutils check-prose`) checks the prose of `AGENTS.md`, `README.md` and the files under `docs/`.
It fails a file whose sentences are too long or join too many clauses on average, or that has too many short ones.
It lists the worst sentences for each limit a file is over, and `--stats` prints every rate for every file.
Reword a flagged file into shorter, plainer sentences, keeping every condition and reason they give.
Splitting them into a run of very short ones fails the short-sentence limit instead.
`just doubled-spaces-check` (`repoutils check-doubled-spaces`) fails on doubled spaces between words in the same files' prose.
`just doubled-spaces-fix` (part of `just fix`) collapses them.

## Workflow lint

`just lint-workflows` runs `jactionlint` over the workflows, composite actions and Dependabot config.
It uses the rules that `.github/jactionlint.yaml` sets, which is repoutils' standard copy, as `just check-workflows` requires.
That's the `default` profile, which has actionlint's checks plus security and policy rules such as `missing-timeout` and `dangerous-triggers`.
It turns `unpinned-uses` off, as `actions.lock` pins the actions.
A deliberate finding is skipped with an inline `# jactionlint ignore=<rule>` comment that gives the reason.
The Claude workflows, `autofix-comment.yml`, `fix-push.yml` and the secrets workflows have such comments.
Every workflow has a top-level `permissions: {}`, which `check-workflows` also requires, so a job gets only the permissions it asks for.

## Action pins

`.github/workflows/actions.lock` pins every action the workflows use to a commit, with its repository's IDs.
That includes transitive actions, the ones composite actions use.
So a moved tag, or a renamed and re-created repository, can't change the code that runs.
GitHub's [`gh actions-lock`](https://github.com/github/gh-actions-lock) extension generates it, so never edit it by hand.
Install the extension with `gh extension install github/gh-actions-lock --pin v0.4.1`.

After changing any `uses:`, run `just actions-lock` (part of `just fix`) to update it.
That runs `repoutils actions-lock`, which runs `gh actions-lock` and verifies the result.
If that fails, it relocks with `--relock`, but refuses a relock that moves an already-locked action.
When it first pins a partial version such as `@v4`, it narrows it to the newest full tag such as `@v4.4.0`, so name full tags.
It needs GitHub's GraphQL API, which Claude Code sessions can't reach.

`just actions-lock-check` runs `gh actions-lock --verify`, in the `build` job with the job's read-only `GITHUB_TOKEN`.
It fails if the lockfile is missing an action, or a locked commit no longer verifies upstream.
So `publish`, which waits on `build`, never publishes with a lockfile that doesn't verify.
It needs `gh` too, so `just check` and `just ci` need a logged-in `gh` with the extension.
In Claude Code sessions, run the other recipes `check` lists instead.
There `just fix` likewise fails at its last step, `actions-lock`, after its other fixes have run.
After a `uses:` change, `/autofix` on the PR relocks it in Actions (see [PR Fixes](ci.md#pr-fixes)).

In Actions, the `build` job and `fix.yml` install the extension with repoutils' `install-gh-actions-lock` action.
That installs the release binary as a local extension after checking its SHA-256.
They don't use `gh extension install --pin`, which takes only a release tag for a precompiled extension.
A repoutils release moves its version, so keep the `--pin` version in the install command above in step with it.
Dependabot's `github-actions` entry bumps the actions weekly, with the same 7-day cooldown as uv.
`gh actions-lock` also warns when it pins a tag younger than that.
For workflows already in the lockfile, Dependabot regenerates their entries in the same PR as a bump.

## Pins and checkout credentials

`just check-pins` (`repoutils check-pins`) checks that the workflows pin uv and just to the versions the repo requires.
It looks at the workflows, and at any local composite actions under `.github/actions`.
Every `astral-sh/setup-uv` step must set `version` to `[tool.uv] required-version`'s minimum.
So must every repoutils `setup-uv-just` step's `uv-version`.
Every `extractions/setup-just` step must set `just-version` to the `justfile`'s `minimum-version`, as must every `setup-uv-just` step.
The `Dockerfile`'s `ghcr.io/astral-sh/uv` stage must have the same uv tag.
It also fails if it finds no such step or stage, as that more likely means it no longer recognises them.
It checks too that `actions.lock` locks every repoutils action the workflows use at one commit.
That must be the commit the locked repoutils package was built from.
So the actions' `@v<version>` and `uv.lock`'s repoutils move together (see [repoutils](repoutils.md#repoutils)).

`just check-checkout-credentials` (`repoutils check-checkout-credentials`) checks every `actions/checkout` step.
It fails on one that doesn't set `persist-credentials` to `false` or `true`.
Set `true` only in a job that pushes with the checkout's token, with a comment saying so.
The check can't tell whether a job pushes, so that part is left to review.
No job does yet, as `fix-push.yml` and `dependabot-push` push with their own tokens, so they check out with `false`.
Left unset, checkout keeps the token where every later step can read it, including the PR's own code in `test` and `screenshots`.
jactionlint's `artipacked` rule doesn't catch that, as it skips checkout v6 and later.

## Standard recipes

`just check-justfile` (`repoutils check-justfile`) checks the `justfile` against repoutils' standard, as exolot's does.
It fails unless the `justfile` has the standard recipes, and `check`, `fix`, `ci` and `patch-coverage` reach the standard ones.
`pyproject.toml`'s `[tool.repoutils.justfile]` lists what taxtracker leaves out on purpose.
That's only `pyright`, as mypy type-checks the code.
`just duplicate-code-check` (`repoutils check-duplicate-code`) runs pylint's duplicate-code check.
`pyproject.toml`'s `[tool.repoutils.duplicate-code]` has it check `src` and `tests` with `min-similarity-lines` of 8, the lowest value that passes.
That value is a ratchet: lower it when a change removes duplicates, and never raise it to let a new copy in.
If a copy fails the check and removing it would make the code worse, wrap it in `# pylint: disable=duplicate-code` and `# pylint: enable=duplicate-code` instead.
`[tool.pylint.main]` leaves out the migrations, as Django writes them and they spell out each model's fields.
`just check-agents-md` (`repoutils check-agents-md`) fails if `AGENTS.md` is over the 32 KiB that Codex reads.
`just check-repoutils-group` fails unless `pyproject.toml`'s `repoutils` dependency group holds only repoutils, and `dev` includes it.
`just check-labels` fails unless `pyproject.toml` defines the labels repoutils needs, such as `upgrade:repoutils`.

## justfile formatting

`just just-fmt-check` fails unless the `justfile` is as `just --fmt` would write it.
`just just-fmt` (part of `just fix`) rewrites it that way.

## Git config and `git blame`

The `justfile`'s top-level `_` assignment runs `repoutils git-config-setup` whenever `just` runs a recipe.
That includes plain `just`, as it runs `default`, but not `just --list`, which evaluates no assignments.
It sets the repo's local `blame.ignoreRevsFile` to `.git-blame-ignore-revs` if it isn't already.
Where Git supports it, the value is `:(optional).git-blame-ignore-revs`, so `git blame` still works on a checkout from before the file existed.
`.git-blame-ignore-revs` lists commits `git blame` should skip, such as bulk reformatting.
Add a commit's hash from `master` once it has merged, as a squash merge gives it a new one.
`set minimum-version` makes older `just` versions refuse the `justfile`.
The assignment is marked `eager` (casey/just#3759), so `just` evaluates it even under `set lazy`, although no recipe uses it.
Its `uv run` has `--frozen`, so it can't update a stale `uv.lock` before `just lock-check` checks it.

`just blame-ignore-revs-check` (`repoutils check-blame-ignore-revs`) fails if `.git-blame-ignore-revs` is missing.
It also checks every line in it that isn't empty or a comment.
Each must be a full 40-character lowercase hex hash, naming a commit that exists and is an ancestor of its target.
So the `build` job checks out the full history.
The target is the argument if given (`just blame-ignore-revs-check <rev>`), else `$BLAME_IGNORE_REVS_TARGET`.
Failing both, it's the PR's base branch (`origin/$GITHUB_BASE_REF`) when `$GITHUB_BASE_REF` is set, else `HEAD`.
So a commit from the PR itself fails the PR's check.
With squash merges, that commit is an ancestor of the PR's head but never lands on `master`.
Checked against `HEAD`, it would pass on the PR and fail only once merged.
Locally the target defaults to `HEAD`, so that mistake is caught only in CI, unless you pass the base branch.

## Screenshots directory

`just screenshots-dir-check` (`repoutils check-screenshots-dir`) checks that `screenshots/.gitignore` ignores everything else there.
It also fails unless that's the only file `git ls-files` lists under `screenshots/`.
Without it, `rm -rf screenshots` before a screenshot run, then `git add -A`, commits the PNGs and the `.gitignore`'s deletion.
That happened on PR #137.

## Lock platforms

Only Linux (x86_64 and aarch64) and macOS are supported (see [AGENTS.md](../../AGENTS.md#pitfalls)).
`just lock-platforms-check` (`repoutils check-lock-platforms`) checks the platforms of `uv.lock`'s wheels against `[tool.repoutils.lock-platforms]`.
It fails on a wheel for a platform outside both its `supported` and `tolerated` lists.
`supported` lists the platforms `environments` is meant to allow.
`tolerated` lists iOS and Emscripten, which aren't supported, but whose wheels uv keeps despite `environments`.
musl Linux (e.g. Alpine) isn't supported either, though `uv.lock` can't exclude it, as environment markers can't tell glibc from musl.
Some dev tools, such as jactionlint, ship only glibc (manylinux) and macOS wheels, so `uv sync` fails there.
Don't move such a tool to its own dependency group, or otherwise work around it, for musl's sake.
