# AGENTS.md

This file provides guidance to AI coding assistants working with code in this repository.

**`CLAUDE.md` and `.github/copilot-instructions.md` are symlinks to this file**, not separate files.
Always edit `AGENTS.md` directly.
If you only see one of the symlink paths, resolve it back to `AGENTS.md` first — don't write through the symlink, and don't treat the symlinked path as a distinct file that also needs updating.

This file, `README.md` and the files in `docs/` are written one sentence per line, not wrapped at a fixed width, and `just sentence-per-line-check` enforces it.
Git merges line by line, so two changes to the same paragraph then only conflict if they touch the same or adjacent sentences.
Keep to this when editing them: put each new sentence on its own line, don't rewrap neighbouring lines, and indent a list item's later lines to line up with its text.

## What this is

Life Tracker is a single-user personal app, started as Tax Tracker (hence the repository's name), on Django 6.x, Python 3.14 and SQLite, with `uv` for package management.
The entire UI is the Django admin — there are no custom non-admin views (except file serving, the `/healthz/` health check, and the web app manifest and app icon), and `/` redirects to `/admin/`.
No frontend framework.
Production runs on Fly.io, behind an authenticating Envoy proxy in the same container, and CI deploys every commit to `master`.

## Layout

- `src/lifetracker/` is the Django project (settings, urls), with three apps.
- `src/lifetracker/core/` (label `core`) is generic infrastructure any module can reuse, such as file storage, backups, auth and the REST API's tokens.
- `src/lifetracker/taxtracker/` (label `taxtracker`) is the tax-tracking module.
- `src/lifetracker/tasktracker/` (label `tasktracker`) is the task-tracking module.
- `src/lifetracker/api/` is not an app: it holds the REST API's `NinjaAPI` and model registry.
- `src/lifetracker/cli/` holds `lifetracker-cli`, standalone `click` utilities unrelated to the Django app.
- `taxtracker` and `tasktracker` depend on `core`; `core` depends on neither, and they don't depend on each other.
- `tests/` mirrors the package layout, with one `test_<module>.py` per source module as a guideline; `screenshot_tests/` holds Playwright screenshot tests.

## Topic documents

Read the document for a topic before you change what it describes.

- [Architecture](docs/development/architecture.md) describes every module, the models, file storage, configuration and logging.
  Read it before you add a module or model, or to find where something lives.
- [Admin pages, exports and imports](docs/development/admin.md) describes the admin site's custom pages, the ZIP exports and the archive imports.
- [Auth front layer](docs/development/auth.md) describes the Envoy proxy and the JWT cookie it checks.
  Read it before you change login, sessions, the auth whitelist or `envoy/envoy.yaml`.
- [Client IPs](docs/development/client-ips.md) describes the record of where requests come from.
- [REST API](docs/development/rest-api.md) describes `/api/v1/`, its tokens and its model registry.
  Read it before you add a model or a model field, as each needs an API decision in the same PR.
- [Deployment](docs/development/deployment.md) describes Fly.io, the container, the idle watchdog, uptime log and automatic backups, and CI's deploy.
- [Tests and type checking](docs/development/testing.md) describes where tests go, how they run, mypy's settings and the warnings policy.
  Read it before you add a test file or a script.
- [CI and workflows](docs/development/ci.md) describes `ci.yml`'s jobs and the reports they post, the Claude workflows and `/autofix`.
  Read it before you change a workflow or a recipe that CI runs.
- [repoutils and repository settings](docs/development/repoutils.md) describes how this repository uses repoutils, the GitHub settings it declares, and how dependency updates work.
- [Repository checks](docs/development/checks.md) describes the checks on the repository itself, such as whitespace, action pins and `.git-blame-ignore-revs`.
  Read it when one of these checks fails, or before you change a `uses:`.

Codex loads at most 32 KiB of instructions, so repoutils' `check-agents-md` fails if this file is larger.
Keep it to 12 to 16 KiB, to leave room for growth, and put detail that only some changes need in a topic document, linked from the list above with a note on when to read it.
When a change makes a topic document out of date, update the document in the same PR.

## Commands

CI (`.github/workflows/ci.yml`) delegates each step to the `justfile`; run `just ci` to run everything CI runs, or `just --list` for the recipes.
`just check` runs every check without fixing anything, and `just fix` fixes what it can (formatting, lint autofixes, doubled spaces, dependency minimums, `actions.lock`).
Both need `gh`, logged in, with the gh-actions-lock extension, which Claude Code sessions can't use, as it needs GitHub's GraphQL API.
In those sessions, run the other recipes `check` lists instead; after a `uses:` change, `/autofix` on the PR relocks `actions.lock` in Actions (see [CI and workflows](docs/development/ci.md#pr-fixes)).

```bash
./run.sh                    # Start the app (sync deps, migrate, create superuser, runserver)
uv run pytest               # Run all tests, in parallel with pytest-xdist
uv run pytest tests/taxtracker/test_models.py::ItemModelTests::test_str_root   # One class or test
just coverage               # Tests under coverage, writing coverage.xml
just patch-coverage         # Then the changed lines the tests miss, against the PR's base
just screenshots            # Screenshot the admin pages, light and dark, into screenshots/
just exolot --exit-zero     # SonarQube analysis (extra arguments go to exolot)
just long-files             # Files over the line limit, changed ones first
just added-strings          # NOSONAR, noqa and type: ignore comments the branch adds
just lint                   # ruff (and `just templates-lint` for djlint)
just mypy                   # Type-check src, scripts, tests and screenshot_tests
uv run lifetracker-cli --help   # CLI utilities (email/PDF/zip helpers)
```

Before opening a PR, run `just patch-coverage`, which exits 0 even with lines missing, so read its report, and cover the changed lines where the coverage is worth the extra test complexity.

## Conventions

### Type checking

`just mypy` type-checks `src/`, `scripts/`, `tests/` and `screenshot_tests/` with mypy in strict mode, with the `django-stubs` plugin, so every function needs annotations, tests' included (`-> None` on each test and `setUp`).
A `# type: ignore` needs an error code, and fails once it no longer hides an error.
Every method that overrides a base class's (`__str__`, `clean`, a `ModelAdmin`'s or a `TestCase`'s `setUp` included) is marked `@override` (`from typing import override`).
Write Django's classes that django-stubs makes generic with their type arguments (`admin.ModelAdmin[Item]`, `forms.ModelForm[Attachment]`, `ContentFile[bytes]`); `settings.py` calls `django_stubs_ext.monkeypatch()` so that works at runtime.
[Tests and type checking](docs/development/testing.md#type-checking) has the rest, including how to type test clients, fixtures and mixins.

### Test warnings

`[tool.pytest.ini_options]` sets `filterwarnings = ["error"]`, so any warning raised during the test suite fails that test.
If it's a real signal (e.g. a deprecation warning), fix the underlying cause so it stops firing.
If it's expected and benign, assert it with `pytest.warns(WarningType, match=...)` around the minimal block that triggers it, rather than adding a `filterwarnings` ignore entry, as `pytest.warns` also fails once the warning stops (see [Test warnings](docs/development/testing.md#test-warnings)).

### Exolot findings

CI's `exolot` job runs [exolot](https://github.com/skissane/exolot) (SonarQube for IDE's analysers) on the code and posts its findings to the PR, for information only (see [Exolot](docs/development/ci.md#exolot)).

- For each finding your PR adds, sketch the change that would fix it, then judge whether the code would be better or worse with it: if better, fix it; if worse, leave it be.
  Judge the fix on its merits, not on an earlier decision to leave a similar finding.
  Look for the fix that works, not just the one Sonar names: `Number.isNaN(date)` is always false for a `Date`, but `Number.isNaN(date.getTime())` is right.
- For a cognitive complexity finding (`python:S3776`), the threshold only decides which functions get looked at; whether to refactor depends only on whether the refactored code would read better than the current code.
  How far the score is over the threshold isn't a reason either way: don't leave a function because it's only just over, or refactor one only because it's far over.
  Refactoring helps when it pulls out a step with its own name and purpose (e.g. a view's planning apart from applying it, a formatting step inside a loop, a parser's line cursor apart from the grammar it parses, or a group of guard clauses that together answer one question), or removes redundant state or repetition.
  It hurts when the pieces only make sense together, e.g. a polling loop's give-up checks that share its state, so a reader would have to jump between functions to follow one idea.
  When you recommend leaving one, say which of these applies, not how close to the threshold it is.
- Pay most attention to findings on lines your PR changes.
  Don't widen a PR to fix findings elsewhere unless asked.
- A finding you've chosen to ignore doesn't block a PR, and needs no reply or explanation.
- Don't suppress a single finding with a `NOSONAR` or `noqa` comment.
- `pyproject.toml`'s `[tool.exolot.rules]` turns off rules, or changes their parameters, project-wide, each with a comment saying why.
  Add one only for a rule whose findings in this repo are consistently noise, not to clear one finding.
  Cognitive complexity (`python:S3776`) keeps Sonar's default threshold of 15: the threshold only picks which functions to look at, so it isn't raised to hide ones that merely score low.
  The app has one user, its owner, and runs only in its own container or on the owner's machine, so rules that guard against other local users (`/tmp` use, file modes) or are about accessibility are off; turn off any others like them that appear.

### Long files

We aim for source files under 500 lines, but only split one where splitting makes the code better, e.g. moving out a cohesive piece that has no reason to sit there, not just to get under the number.
A long file that is already one cohesive unit can stay as it is, and needs no reply or explanation.
The same goes for tests, which follow one test file per source file as a guideline (see [Test layout](docs/development/testing.md#test-layout)).
`just long-files` lists the files over their limit, and CI posts the same report to PRs (see [Long files report](docs/development/ci.md#long-files-report)).

### Added suppressions

`just added-strings` lists the `NOSONAR`, `# noqa` and `# type: ignore` comments the working tree adds, and CI posts the same report to PRs (see [Added suppressions report](docs/development/ci.md#added-suppressions-report)).
The report is for information only: keep each added suppression that's actually needed, with no reply or explanation, and remove the rest.

## Issue labels

Issues are labelled `dimension:value`.
When you file an issue, give it one `type:` and one `priority:` label, a `size:` label unless it's a parent issue, and any `concern:` labels that apply.

- `type:` (exactly one): `bug` (something behaves wrongly), `feature` (a new capability or module), `improvement` (makes something that already works better), `maintenance` (refactors, dead code, CI, dependencies; no visible change) or `docs` (documentation only).
- `priority:` (exactly one), defined by what to do about it: `p0` (drop everything: production is broken or data is at risk), `p1` (do next), `p2` (worth doing when convenient) or `p3` (someday/maybe).
- `size:` (exactly one, except on parent issues), by how many PRs it takes rather than hours: `s` (one small PR), `m` (one PR that needs some design) or `l` (several PRs).
  An `l` issue should become a parent issue with sub-issues; parent issues get no `size:` label, their sub-issues do.
- `concern:` (zero or more): `security` (a security risk or hardening) and `data-integrity` (could lose or corrupt data).
  These are separate from `type:`, as a security problem can be a bug, a missing feature or a maintenance job.

An open issue with no `priority:` label is untriaged; find them with `is:open -label:priority:p0 -label:priority:p1 -label:priority:p2 -label:priority:p3`.
When asked what to work on next, start from the `priority:p1` issues.
Update an issue's labels when you learn more about it, e.g. a fix turns out bigger than its `size:`, or it's split into sub-issues and so loses its `size:`.
`pyproject.toml`'s `[[tool.repoutils.labels]]` defines them (see [GitHub settings](docs/development/repoutils.md#github-settings)), with `dependencies` and `python:uv`, which Dependabot adds to its PRs.
Use only these labels: applying a label that doesn't exist creates a new grey one, so a typo or a new value silently adds to the scheme.
Propose a new dimension or value to the owner rather than inventing one.

## Pitfalls

**Only Linux (x86_64 and aarch64) and macOS are supported; Windows deliberately isn't.**
`pyproject.toml`'s `[tool.uv] environments` restricts resolution to `darwin`, and to `linux` on `x86_64`/`aarch64` only, which keeps wheels for other Linux architectures (ppc64le, s390x, armv7l, riscv64) out of `uv.lock`.
Don't flag or "fix" Windows portability issues (e.g. relying on `HOME`, POSIX shell syntax in the `justfile` or scripts, `/` path separators, file permission bits), and don't add Windows-specific workarounds.
musl Linux (e.g. Alpine) isn't supported either, as some dev tools, such as jactionlint, ship only glibc and macOS wheels; don't work around that for musl's sake.

**`except A, B, C:` is valid Python 3 syntax.**
Do not flag comma-separated exception types (without parentheses) as "Python 2-style syntax" or a SyntaxError.
This is valid in Python 3, and ruff format will restore it if you remove it.

**Legacy-upgraded databases keep old `tracker_`-prefixed index names.**
Databases from before the `lifetracker`/`core`/`taxtracker` split had their `tracker_*` tables renamed in place, which SQLite can't do for indexes, so they keep index names like `tracker_item_parent_id_d6e76dee`.
This is cosmetic only — Django never looks up indexes by name at runtime — do not "fix" it.

**Always use `uv run python` for ad-hoc scripts.**
Use `uv run python -c '...'` not `python -c` or `python3 -c` — the bare commands won't use the project's virtualenv and may not even exist on the system.

**The Docker container starts as root on purpose, then drops to `lifetracker`.**
`docker-entrypoint.sh` needs root to renumber the `lifetracker` user and group, re-own `/data` and open up the Fly Machines API socket, then re-runs itself via `setpriv`.
Don't replace this with a Dockerfile `USER` line, and use `docker exec -u lifetracker` (or `just docker-shell`) so commands don't leave root-owned files in `/data` (see [Deployment](docs/development/deployment.md#the-container-starts-as-root)).

**`justfile` recipe doc comments must be one line.**
`just --list` shows only the last line of the comment directly above a recipe, so a multi-line comment there turns into a meaningless fragment in the listing.
Keep that comment to a single-line summary; put any longer explanation in a separate comment block above it, separated by a blank line (see `docker-run`).
Check the result with `just --list`.

**A job downstream of a skipped job needs an explicit `if:` in `ci.yml`.**
`dependabot-fix` is skipped on every non-Dependabot run, so a job depending on it, directly or through `test`, is silently skipped unless its `if:` uses `always()` or `!cancelled()` and checks `needs.<job>.result` itself (see [Jobs downstream of a skipped job](docs/development/ci.md#jobs-downstream-of-a-skipped-job)).
PRs never run `publish`/`deploy`, so a regression only shows up after merging.
