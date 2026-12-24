set minimum-version := '1.58.0'

# Runs repoutils (see docs/development/repoutils.md) with nothing else installed, for recipes CI
# runs with a write-capable token or on a Dependabot branch: --only-group
# installs only the repoutils group, checking its hashes against uv.lock, and
# doesn't install the project or its other dependencies. --project, so a recipe
# run from another directory still uses this checkout's uv.lock.
repoutils := "uv run --project " + quote(justfile_directory()) + " --only-group repoutils repoutils"

# Dummy assignment, so every recipe run sets up the repo's local Git config
# (see `repoutils git-config-setup`). `eager` makes just evaluate it even though
# nothing uses it, whether or not `set lazy` is on (casey/just#3759). It runs
# before any recipe, so its `uv run` must not update a stale uv.lock (`--frozen`
# and `--no-project` stop it), which `just lock-check` would then miss.
eager _ := shell('uv run --frozen --only-group repoutils repoutils git-config-setup')

# List available recipes
default:
    @just --list

# Check that uv.lock is up to date with pyproject.toml
lock-check:
    uv lock --check

# Sync dependencies (including dev group)
sync:
    uv sync --group dev

# Check that dependency minimums in pyproject.toml match uv.lock
requirements-check:
    {{ repoutils }} requirements-min-versions check

# Rewrite dependency minimums in pyproject.toml to the versions in uv.lock, and re-lock
requirements-fix:
    {{ repoutils }} requirements-min-versions fix
    uv lock

# Check that uv.lock only has wheels for the platforms pyproject.toml allows
lock-platforms-check:
    {{ repoutils }} check-lock-platforms

# Check Git-tracked text files for trailing whitespace and bad newlines
whitespace-check:
    {{ repoutils }} check-whitespace

# Check AGENTS.md, README.md and docs/**/*.md stay one sentence per line
sentence-per-line-check:
    {{ repoutils }} check-sentence-per-line

# Check relative links in AGENTS.md, README.md and docs/**/*.md point at files and headings that exist
links-check:
    {{ repoutils }} check-links

# Check that screenshots/ has nothing tracked but its unchanged .gitignore
screenshots-dir-check:
    {{ repoutils }} check-screenshots-dir

# Check that .git-blame-ignore-revs lists only full hashes of commits in the target's history (default: $BLAME_IGNORE_REVS_TARGET, else a PR's base, as a PR's own commits are lost when it's squash-merged, else HEAD)
blame-ignore-revs-check target="":
    {{ repoutils }} check-blame-ignore-revs {{ if target == "" { "" } else { quote(target) } }}

# Fails on ruff's warnings too, as ruff only warns about such things as an
# invalid noqa directive (see `repoutils ruff-check --help`).

# Lint Python code with ruff, failing on any warning too
lint:
    uv run --group dev repoutils ruff-check .

# Type-check src, scripts, tests and screenshot_tests with mypy (strict; see pyproject.toml's [tool.mypy])
mypy:
    uv run --group dev --group screenshots mypy

# Check the code for copy-pasted blocks with pylint (see pyproject.toml's [tool.repoutils.duplicate-code])
duplicate-code-check:
    uv run --group dev repoutils check-duplicate-code

# Autofix Python lint issues with ruff
lint-fix:
    uv run --group dev ruff check --fix --exit-zero .

# Check Python formatting with ruff
fmt-check:
    uv run --group dev ruff format --check .

# Format Python code with ruff
fmt:
    uv run --group dev ruff format .

# Lint the templates with djlint (see pyproject.toml's [tool.djlint])
templates-lint:
    uv run --group dev djlint --lint .

# Check the templates are formatted with djlint, without changing them
templates-fmt-check:
    uv run --group dev djlint --check .

# djlint --reformat exits 1 when it changes a file, so then check the result
# instead, which fails only if something is still wrong.

# Format the templates with djlint
templates-fmt:
    uv run --group dev djlint --reformat . || uv run --group dev djlint --check .

# Run the test suite in parallel with pytest-xdist
test:
    uv run --group dev pytest

# Run the test suite in parallel, print a coverage report, and write coverage.xml (extra args go to pytest)
[positional-arguments]
coverage *args:
    uv run --group dev pytest --cov=src/lifetracker --cov=scripts --cov-report=term --cov-report=xml "$@"

# The base is the branch to compare with (default: origin/$GITHUB_BASE_REF on a
# PR, else origin/master); diff-cover's further arguments go to diff-cover,
# e.g. `--format markdown:patch-coverage.md`, as CI passes to post the report
# as a PR comment. It exits 0 even with lines missing, so read its report.

# Run coverage, then report coverage of the lines changed since base
patch-coverage base='': coverage (diff-cover base)

# Report coverage of the lines changed since base (default: origin/$GITHUB_BASE_REF if set, else the default branch) from an existing coverage.xml (extra args go to diff-cover)
diff-cover base='' *args:
    uv run --group dev diff-cover coverage.xml --compare-branch={{ quote(if base != '' { base } else if env('GITHUB_BASE_REF', '') != '' { 'origin/' + env('GITHUB_BASE_REF') } else { 'origin/master' }) }} --branch-coverage {{ args }}

# The screenshot tests live outside `testpaths`, so plain `pytest` (and
# `just test`/`just coverage`) never collects them; `-n 0` because two tests
# don't justify a worker per core. It needs Playwright's Chromium, which
# `uv run --group screenshots playwright install chromium` downloads (CI's
# take-screenshots action does that first). The admin header shows
# LIFETRACKER_COMMIT_ID, set from SCREENSHOTS_COMMIT_ID, or else kept if
# already set, or else HEAD; the take-screenshots action sets SCREENSHOTS_COMMIT_ID to a PR's head
# commit, because on a PR actions/checkout checks out a merge commit instead.

# Screenshot admin screens into screenshots/ (needs a Playwright Chromium)
screenshots:
    LIFETRACKER_COMMIT_ID="${SCREENSHOTS_COMMIT_ID:-${LIFETRACKER_COMMIT_ID:-$(git rev-parse HEAD)}}" uv run --group dev --group screenshots pytest screenshot_tests -n 0

# screenshots-post's arguments are a PR number and, optionally, --commit and
# --run-url for the comment's "Taken for" line (see --help for the rest); with
# --commit, it posts nothing unless that's still the PR's head commit. It
# uploads the images with $SCREENSHOTS_TOKEN (a user token) and comments with
# $GITHUB_TOKEN, each defaulting to `gh auth token`, so locally it posts as
# you. It edits the previous screenshot comment by the same author, found by a
# hidden marker, rather than posting another.

# Post screenshots/ to a PR as a comment, or update the existing one
[positional-arguments]
screenshots-post *args:
    {{ repoutils }} post-screenshots "$@"

# patch-coverage-post's arguments are a PR number and, optionally, --report
# (default patch-coverage.md, from `just patch-coverage '' --format
# markdown:patch-coverage.md`), --coverage-report and --base (to show the
# project's coverage and its change from the base commit's coverage/project
# status), --commit and --run-url (see --help for the rest); like
# screenshots-post, it comments with $GITHUB_TOKEN (default `gh auth token`),
# posts nothing unless --commit is still the PR's head, and edits its previous
# comment rather than posting another. --output <file> writes the comment to a
# file instead, e.g. the job summary.

# Post a patch coverage report to a PR as a comment, or update the existing one
[positional-arguments]
patch-coverage-post *args:
    {{ repoutils }} post-patch-coverage "$@"

# Post the coverage in coverage.xml (and --patch-report) as commit statuses on a commit (argument: its SHA)
[positional-arguments]
coverage-status-post *args:
    {{ repoutils }} post-coverage-status "$@"

# Wait (up to 10 minutes) for a PR base commit's coverage/project status: arguments are owner/repo and the base SHA
[positional-arguments]
wait-for-base-coverage *args:
    {{ repoutils }} wait-for-base-coverage "$@"

# Run exolot on this repo's code; extra args go to exolot, e.g. --exit-zero. Like
# `just integration` in exolot, it downloads the language server (about 250 MB)
# on first run, so `just ci` leaves it out; CI's exolot job runs it.

# Analyze this repo's code with exolot
[positional-arguments]
exolot *args:
    uv run --group dev exolot "$@"

# Post a `just exolot --format github-comment` report to a PR, hiding the ones posted before: arguments are the PR number and the report
[positional-arguments]
exolot-post *args:
    {{ repoutils }} post-comment --name exolot-findings --hide-previous "$@"

# long-files' options are --base (default origin/$GITHUB_BASE_REF, else
# origin/master; files the HEAD's working tree changes since its merge base
# with it are listed first) and --post <PR> to comment instead of printing,
# editing the previous comment, with $GITHUB_TOKEN (default `gh auth
# token`); see --help. Like exolot-post it installs only repoutils, as CI runs
# it with a write-capable token. It reports on the working tree it's run in
# ([no-cd]), so CI can run this justfile, from the PR's base, on a checkout of
# the PR's head beside it.

# List files over pyproject.toml's line limit as Markdown, or post that to a PR
[no-cd]
[positional-arguments]
long-files *args:
    {{ repoutils }} long-files "$@"

# Like long-files, it reports on the working tree it's run in ([no-cd]), so CI
# can run this justfile, from the PR's base, on a checkout of the PR's head.

# List the suppression comments (NOSONAR, noqa, type: ignore) added since a base as Markdown, or post that to a PR (--post <PR>)
[no-cd]
[positional-arguments]
added-strings *args:
    {{ repoutils }} added-strings "$@"

# Build the container image
docker-build:
    docker build --build-arg LIFETRACKER_COMMIT_ID="$(git rev-parse HEAD)" -t lifetracker .

# docker-smoke runs the image as production does (DEBUG off), with a throwaway
# data volume, waits up to a minute for the login page through the published
# port, checks that /healthz/ answers without a login and that Envoy, not
# Django (which would 404), redirects a request for any other page without a
# JWT to the login page, then checks from inside the container that Envoy's
# port answers on the container's own address and gunicorn's (8001) doesn't,
# and waits up to 30 seconds for the client IP collector to record the
# requests (without downloading the DB-IP databases, to spare db-ip.com a
# download every CI run).
# It prints the container's log if anything fails.

# Start the image from docker-build and check requests reach Django through Envoy
docker-smoke:
    #!/usr/bin/env sh
    set -eu
    name=lifetracker-smoke
    docker run -d --rm --name "$name" -p 127.0.0.1::8000 -e LIFETRACKER_ALLOWED_HOSTS=127.0.0.1 -e LIFETRACKER_INITIAL_ADMIN_PASSWORD=smoke-test -e LIFETRACKER_GEOIP_DOWNLOAD=0 lifetracker >/dev/null
    trap 'status=$?; [ "$status" -eq 0 ] || docker logs "$name"; docker rm -f "$name" >/dev/null' EXIT
    base="http://$(docker port "$name" 8000/tcp | head -n 1)"
    url="$base/admin/login/"
    i=0
    until curl -fs -o /dev/null "$url"; do
      i=$((i + 1))
      if [ "$i" -ge 60 ]; then
        echo "docker-smoke: no response from $url" >&2
        exit 1
      fi
      sleep 1
    done
    curl -fs -o /dev/null "$base/healthz/"
    redirect="$(curl -s -o /dev/null -w '%{http_code} %header{location}' "$base/no-such-page/?a=b")"
    if [ "$redirect" != "302 /admin/login/?next=/no-such-page/%3Fa%3Db" ]; then
      echo "docker-smoke: expected Envoy's login redirect, got: $redirect" >&2
      exit 1
    fi
    docker exec "$name" python -c 'import socket; ip = socket.gethostbyname(socket.gethostname()); socket.create_connection((ip, 8000)).close(); s = socket.socket(); assert s.connect_ex((ip, 8001)) != 0, "gunicorn is reachable from outside the container"'
    i=0
    until docker exec -u lifetracker "$name" python -c 'import sqlite3, sys; sys.exit(not sqlite3.connect("file:/data/client_ips.sqlite3?mode=ro", uri=True).execute("SELECT count(*) FROM client_ip").fetchone()[0])' 2>/dev/null; do
      i=$((i + 1))
      if [ "$i" -ge 30 ]; then
        echo "docker-smoke: no client IPs recorded" >&2
        exit 1
      fi
      sleep 1
    done
    echo "docker-smoke: OK"

# Host config directory (secret key, initial admin password) that `just
# docker-run` mounts read-only, the same one ./run.sh uses by default. Made
# absolute (a relative path is taken from the repo root), since docker treats a
# relative -v source as a named volume.
#
# docker-run first imports settings on the host (`manage.py check`), which
# creates this directory and the secret key as the current user if missing,
# then runs `manage.py ensure_jwt_key` there, which creates the JWT key pair.
# Otherwise the Docker daemon would create a missing directory as root on
# Linux, and the container couldn't generate the keys in a read-only mount.
#
# The container runs as your host UID/GID (LIFETRACKER_UID/LIFETRACKER_GID),
# since the secret key is only readable by its owner (mode 0600).
config_dir := absolute_path(env("LIFETRACKER_CONFIG_DIR", env("HOME") / ".config/lifetracker"))

# docker-run's arguments replace the Gunicorn server with a command, run after
# migrations, e.g. `just docker-run python manage.py shell`. -t only with a
# terminal on stdin, so it still works piped or in CI. The host port is
# LIFETRACKER_DOCKER_PORT (default 8000). It can't run alongside a running
# server container (same container name); use docker-shell for that.
# Like run.sh, it passes ./.env to the container (--env-file) if present, e.g.
# for the LIFETRACKER_BACKUP_S3_* settings; the recipe's own -e flags win over
# the file. It sets LIFETRACKER_BACKUP_HOSTNAME to docker.<host's hostname>, since
# the container's own hostname is a meaningless ID and its database is separate
# from local dev's, so their cloud backups need distinct prefixes.

# Run the app container locally (DEBUG on, loopback only, host config read-only)
[positional-arguments]
docker-run *args:
    LIFETRACKER_CONFIG_DIR="{{ config_dir }}" uv run python manage.py check
    LIFETRACKER_CONFIG_DIR="{{ config_dir }}" uv run python manage.py ensure_jwt_key
    docker run -i $([ -t 0 ] && echo -t) --rm --name=lifetracker -p 127.0.0.1:${LIFETRACKER_DOCKER_PORT:-8000}:8000 $([ -f .env ] && echo --env-file .env) -e LIFETRACKER_DEBUG=1 -e LIFETRACKER_BACKUP_HOSTNAME="docker.$(hostname)" -v lifetracker-data:/data -v "{{ config_dir }}:/config:ro" -e LIFETRACKER_CONFIG_DIR=/config -e LIFETRACKER_UID="$(id -u)" -e LIFETRACKER_GID="$(id -g)" lifetracker "$@"

# docker-shell's arguments replace bash with a command run in the running
# container, e.g. `just docker-shell python manage.py shell`. -t only with a
# terminal on stdin, as in docker-run. The default and the exec share one line
# since just runs each recipe line in its own shell.

# Open a bash shell (or run a command) in the running container from docker-run
[positional-arguments]
docker-shell *args:
    [ $# -gt 0 ] || set -- /bin/bash; docker exec -i $([ -t 0 ] && echo -t) -u lifetracker lifetracker "$@"

# Create whatever's missing of the Fly app, volume and secrets from .env
[positional-arguments]
fly-setup *args:
    ./fly-setup.sh "$@"

# Lint the GitHub Actions workflows with jactionlint
lint-workflows:
    uv run --group dev jactionlint

# Check that every workflow pins the uv and just versions the project requires, and the Dockerfile the same uv
check-pins:
    {{ repoutils }} check-pins

# Update outdated action version references in Markdown files to match uv.lock
pins-fix:
    {{ repoutils }} check-pins --fix

# Check that every actions/checkout step sets persist-credentials, so none keeps its token by default
check-checkout-credentials:
    {{ repoutils }} check-checkout-credentials

# Check that the workflows use exactly the secrets pyproject.toml lists
secrets-workflows-check:
    {{ repoutils }} secrets check-workflows

# Check that the workflows use exactly the variables pyproject.toml lists
variables-workflows-check:
    {{ repoutils }} variables check-workflows

# Check the GitHub settings that pyproject.toml declares (labels, rulesets, environments, ...); needs an admin token, so CI doesn't run it
[positional-arguments]
github-settings-check *args:
    {{ repoutils }} github-settings check "$@"

# Apply the GitHub settings that pyproject.toml declares, creating what's missing; needs an admin token
[positional-arguments]
github-settings-ensure *args:
    {{ repoutils }} github-settings ensure "$@"

# Run the Inspect Secrets workflow on the default branch and print what it found about each secret (token types, owners, expiry); needs a token with Actions write access
[positional-arguments]
inspect-secrets *args:
    {{ repoutils }} secrets inspect-remote "$@"

# Run the Export Secrets workflow on the default branch, decrypt its export with your SSH key, print it and delete the artifacts; needs a token with Actions write access
[positional-arguments]
export-secrets *args:
    {{ repoutils }} secrets export-remote "$@"

# Format the justfile with just's built-in formatter
just-fmt:
    {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} --fmt

# Check AGENTS.md, README.md and docs/**/*.md prose for doubled spaces between words
doubled-spaces-check:
    {{ repoutils }} check-doubled-spaces

# Collapse doubled spaces between words in AGENTS.md, README.md and docs/**/*.md prose to one space
doubled-spaces-fix:
    {{ repoutils }} check-doubled-spaces --fix

# Check AGENTS.md, README.md and docs/**/*.md prose for long, clause-heavy sentences, or too many short ones
prose-check:
    {{ repoutils }} check-prose

# Check that the justfile has the standard recipes, and that check, fix, ci and patch-coverage reach the standard ones
check-justfile:
    {{ repoutils }} check-justfile --just {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }}

# Check that the project has the standard GitHub Actions workflows, with their names and the repoutils actions they use
check-workflows:
    {{ repoutils }} check-workflows

# Check that .github/dependabot.yml has the standard updates, with their labels and ignores
check-dependabot:
    {{ repoutils }} check-dependabot

# Check that pyproject.toml enables and configures repoutils' hatchling build hooks
check-build-hooks:
    {{ repoutils }} check-build-hooks

# Check that pyproject.toml has a repoutils dependency group, holding only repoutils, that dev includes
check-repoutils-group:
    {{ repoutils }} check-repoutils-group

# Check that pyproject.toml defines the labels that a repoutils project needs
check-labels:
    {{ repoutils }} check-labels

# Check that AGENTS.md is no larger than the 32 KiB that Codex reads
check-agents-md:
    {{ repoutils }} check-agents-md

# Check `secrets export` round-trips made-up secrets through age (on the PATH), also encrypting to the GitHub key given as USER/SHA256:FINGERPRINT
secrets-export-test $SECRETS_EXPORT_KEY='':
    {{ repoutils }} secrets export --self-test ${SECRETS_EXPORT_KEY:+--github-key "$SECRETS_EXPORT_KEY"}

# Check .github/workflows/actions.lock pins every action the workflows use, transitive ones included, to a commit that still verifies upstream (needs gh, logged in, with the github/gh-actions-lock extension)
actions-lock-check:
    gh actions-lock --verify

# Pin every action the workflows use in .github/workflows/actions.lock, relocking if verification fails (needs gh, logged in, with the github/gh-actions-lock extension)
actions-lock:
    {{ repoutils }} actions-lock

# Check that the justfile is formatted as just's built-in formatter would
just-fmt-check:
    {{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} --fmt --check

# Run every check, without fixing anything or running tests (actions-lock-check needs gh with the gh-actions-lock extension)
check: lock-platforms-check requirements-check whitespace-check sentence-per-line-check doubled-spaces-check prose-check screenshots-dir-check blame-ignore-revs-check lint fmt-check mypy templates-lint templates-fmt-check lint-workflows actions-lock-check check-pins check-checkout-credentials secrets-workflows-check variables-workflows-check just-fmt-check duplicate-code-check links-check check-justfile check-workflows check-dependabot check-build-hooks check-repoutils-group check-labels check-agents-md

# Formatting first fixes the long lines it can, so lint-fix stops only on
# findings that need a hand edit.

# Reformat code, autofix lint issues, reformat templates, the justfile and prose, sync dependency minimums, update Markdown action references, and relock actions.lock (actions-lock needs gh with the gh-actions-lock extension)
fix: fmt lint-fix templates-fmt just-fmt doubled-spaces-fix requirements-fix pins-fix actions-lock

# Run everything the CI workflow runs
ci: lock-check sync check coverage docker-build docker-smoke
