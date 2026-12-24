# Deployment

This describes production on Fly.io, the Docker image, and Envoy and gunicorn in it.
It also covers the idle watchdog, the uptime log, automatic backups and CI's deploy.
Read it before you change `fly.toml`, the `Dockerfile`, `docker-entrypoint.sh`, `gunicorn_conf.py`, the idle watchdog, or the `publish` and `deploy` jobs.

## Fly.io

Production runs on Fly.io (Sydney), configured by `fly.toml`.
The human-facing setup steps are in README.md's Fly.io section, so keep the two in sync.
The app's name is deliberately kept out of the public repo, so `fly.toml` has no `app` line.
CI passes the name to `flyctl` as `FLY_APP`, from the `FLY_APP` repo secret.
For manual `fly` commands, use `./flyctl.sh`, which exports `FLY_APP` from `.env` and execs `flyctl` with its arguments.
It exits 1 if `FLY_APP` is missing or blank there.
Or export `FLY_APP` yourself, or pass `-a`.
Don't add the name to any committed file.

`./flyssh.sh` runs `./flyctl.sh ssh console` with a command that drops to the `lifetracker` user, as `docker-entrypoint.sh` does.
It drops with `env HOME=/home/lifetracker USER=lifetracker LOGNAME=lifetracker setpriv --reuid=lifetracker --regid=lifetracker --init-groups`.
Then it `cd`s to `${LIFETRACKER_APP_DIR:-/app}` and execs its arguments, or plain `bash` if there are none.
Each argument is single-quoted for Fly's word-splitting of `--command`, and no shell parses them after that.
A leading `--user=<name>` drops to that user instead, with `HOME` set to `/home/<name>`, or `/root` for root.
The name is checked against `^[a-z_][a-z0-9_-]*$`, as it's interpolated unquoted.
`--` ends its options, and any other leading `--` argument is an error.
It doesn't use `su -` or `bash -l`, as a login shell drops the Machine's environment.
That's `LIFETRACKER_DATA_DIR`, the venv on `PATH` and the Fly secrets, and Debian's `/etc/profile` also resets `PATH`.
`USER` and `LOGNAME` are set too, as the SSH session leaves them unset.
It passes `--pty` only if stdin and stdout are both terminals.

`fly ssh console` doesn't start a stopped Machine, so `./flyssh.sh` does that first.
It checks `./flyctl.sh machine list --json`, and if the Machine isn't `started`, runs `machine start`, then `machine wait --state started`.
For a `starting` Machine it only waits.
For a `stopping` or `suspending` one, it first waits for `stopped` or `suspended`.
It connects to that Machine with `--machine`.
`./fly-machine-id.sh` prints the Machine's ID, the first `id` in `./flyctl.sh machine list --json`, with `jq`.
The app has only one Machine.
It's for commands such as `./flyctl.sh machine status $(./fly-machine-id.sh)`.
If there's no Machine, it fails rather than print `null`.

`lifetracker-cli fly-api <path>` (`cli/fly_api.py` over `core/fly_api.py`) GETs a Machines API path through `/.fly/api`.
With `--post` it POSTs to it instead.
That's the socket Fly provides on the Machine, which authenticates as the Machine, so it needs no token.
An example is `./flyssh.sh lifetracker-cli fly-api /v1/apps/{app}/machines`.
It replaces `{app}` and `{machine}` with `FLY_APP_NAME` and `FLY_MACHINE_ID`, as `./flyssh.sh` runs no shell on the Machine.
It pretty-prints a JSON body, and exits 1 on a non-2xx status.
Methods are options, not a method argument.
It GETs by default, `--post` POSTs, and any future ones will work likewise, such as `--delete`.
A POST has an empty body (`Content-Length: 0`), unless `--json` gives a JSON object, which is sent as `application/json`.
`--json` without `--post`, invalid JSON, or JSON that isn't an object is a usage error.
Neither flyctl nor curl is in the image.
flyctl is 114 MB, and it can't use the socket, as it requires a token and only takes an http(s) Machines API URL.

`just fly-setup` (`fly-setup.sh`) creates whatever's missing from `.env`, and is safe to re-run.
It creates the app and the volume, reading the volume's name and region from `fly.toml`.
It creates the Fly secrets: `LIFETRACKER_INITIAL_ADMIN_PASSWORD`, the S3 settings, and `LIFETRACKER_UNAUTHENTICATED_SITE_NAME` if present.
It also creates the `LIFETRACKER_GOOGLE_SSO_*` secrets that are present, other than `CALLBACK_DOMAIN`.
Production shares them with local dev, through one OAuth client with both redirect URIs.
It creates the `FLY_APP` and `FLY_API_TOKEN` GitHub secrets too.
`--replace-token` overwrites `FLY_API_TOKEN` with a fresh deploy token.
It checks a new token, with the same `flyctl status` call as CI's `check-fly` job, before storing it.
It runs locally, so it may print the app name.
Only CI output, where GitHub masks secret values, must not reveal it.

On the Machine, `LIFETRACKER_ALLOWED_HOSTS` and `LIFETRACKER_BACKUP_HOSTNAME` both default to `<app>.fly.dev`.
They get the name from `FLY_APP_NAME`, which Fly sets at runtime.
`settings.LIFETRACKER_FLY_MACHINE_URL` is the Machine's page in Fly's dashboard, built by `settings.fly_machine_url`.
That's `https://fly.io/apps/<FLY_APP_NAME>/machines/<FLY_MACHINE_ID>`, as Fly sets both.
It's empty unless both are non-blank.
`LifetrackerAdminSite.each_context` passes it as `fly_machine_url`.
When it's non-empty, `base_site.html` links it from the top bar for superusers, as "Fly Machine", in a new tab.

The app runs one Machine with the image CI publishes to GHCR.
A Fly volume is mounted at `/data` for the database and secret key.
The Machine is stopped when idle, and started on the next request.
Fly Proxy's auto-stop only sees traffic through the proxy, not SSH, which goes over the private network.
So it could stop the Machine mid-session (issue #135).
`fly.toml` turns it off with `auto_stop_machines = "off"`, but keeps `auto_start_machines`.
The idle watchdog, `core/idle_watchdog.py`, replaces it.
Other non-secret settings are in `fly.toml`'s `[env]`.
The `LIFETRACKER_BACKUP_S3_*` credentials are Fly secrets (`fly secrets set`), never in `fly.toml`.
A volume attaches to one Machine, so the app must never be scaled past one.
CI's deploy passes `--ha=false`, so that an app with no Machine yet (e.g. on the first deploy) gets one, not two.
Manual `fly deploy`s should pass it too.
`.env` is in `.dockerignore`, so it's never baked into an image.

## Envoy in the container

In the container, Envoy (`envoy/envoy.yaml`, issue #178) listens on `${LIFETRACKER_HOST:-0.0.0.0}:${PORT:-8000}`.
So `fly.toml`'s `internal_port` is unchanged.
Envoy passes requests with a valid JWT, and the whitelist's, to gunicorn (see [Auth front layer](auth.md)).
Gunicorn listens on `127.0.0.1:${LIFETRACKER_GUNICORN_PORT:-8001}`, which nothing outside the container can reach.
The `Dockerfile` copies the `envoy` binary from the pinned `envoyproxy/envoy:distroless-v<version>` image.
It's glibc-linked and needs nothing else.
Raise the tag to upgrade it.
Dependabot's `docker` entry proposes a new tag weekly, with the same 7-day cooldown as the other ecosystems.
It ignores the `uv` image, whose tag moves with the other uv pins (see [Pins and checkout credentials](checks.md#pins-and-checkout-credentials)).
It also ignores new Python minor and major versions, which go with `requires-python` and CI's Python.

`envoy/envoy.yaml` is a template, as Envoy can't read environment variables.
`docker-entrypoint.sh` fills it in with `manage.py envoy_config` (see [Auth front layer](auth.md)).
It passes `LIFETRACKER_HOST`, `PORT` and `LIFETRACKER_GUNICORN_PORT`, or their defaults, as `--listen-host`, `--listen-port` and `--upstream-port`.
The command checks that the host is an IP address, and that the ports are 1–65535 and differ.
It writes the config to `${TMPDIR:-/tmp}/lifetracker-envoy.yaml`.
Then the entrypoint starts Envoy (`--concurrency 1 --disable-hot-restart --log-level warn`, with no admin interface).
Envoy runs in a background loop that restarts it a second after it exits.
The entrypoint then `exec`s gunicorn as before, so gunicorn stays the main process.
Its exit, the idle watchdog's SIGTERM included, ends the container and Envoy with it.
Given arguments, the entrypoint runs them instead, without Envoy.

If Envoy exits within a minute of starting 5 times in a row (e.g. with a bad config or address), the loop gives up.
It creates `LIFETRACKER_ENVOY_FAILED_FILE`, and SIGTERMs gunicorn.
The entrypoint exports that as `${TMPDIR:-/tmp}/lifetracker-envoy-failed`, and removes it at startup.
Gunicorn's `on_exit` hook in `gunicorn_conf.py` then calls `sys.exit(1)` if the file exists.
So the container exits 1, which Fly's `on-failure` policy restarts (up to 10 times) and records as a failed exit.
Exiting 0 would look like an idle stop.
Gunicorn's own SIGTERM exit is always 0, and `on_exit` is the last thing `Arbiter.halt` runs before `sys.exit(exit_status)`.

Envoy starts before gunicorn listens.
So the route retries `connect-failure` and `reset-before-request` 20 times, with 0.1–1 second backoff, for about 10 seconds.
Those are safe for any method, as gunicorn never saw the request.
The cluster allows 100 concurrent retries, where Envoy's default is 3.
So a request that arrives while gunicorn starts waits rather than failing.
Envoy opens a new upstream connection for each request (`max_requests_per_connection: 1`).
Reusing one that gunicorn is closing after its 2-second keep-alive would fail the request.
The route has no overall timeout (`timeout: 0s`), only Envoy's default 5-minute `stream_idle_timeout`.
Envoy's default of 15 seconds would cut off DB backup downloads, ZIP exports and uploads.
Envoy sets no body size limit.

The connection manager trusts one hop, Fly Proxy, with `use_remote_address` and `xff_num_trusted_hops: 1`.
Envoy then keeps Fly's `X-Forwarded-Proto`.
With no trusted hop, it would overwrite that with `http`, which would break `LIFETRACKER_TRUST_X_FORWARDED_PROTO`.
It appends the proxy's address to `X-Forwarded-For`, and passes `Host` and `Fly-Client-IP` unchanged.
Gunicorn's peer is now `127.0.0.1`, which is in its default `forwarded_allow_ips`.
So gunicorn also sets the WSGI scheme from `X-Forwarded-Proto`.

`internal_address_config` lists only `0.0.0.0/32`, so no client counts as internal.
So Envoy strips the `x-envoy-*` request headers that a client sends, such as `x-envoy-upstream-rq-timeout-ms`, rather than obeying them.
An empty list would mean Envoy's defaults, RFC 1918 and loopback, which include Fly Proxy's and Docker's addresses.
That was checked: a client without `X-Forwarded-For` could then set a request's timeout.
Envoy also doesn't generate `x-request-id`, and leaves the `Server` header alone.
The router adds no `x-envoy-*` response headers.

Envoy closes a downstream connection after 5 idle seconds, where its default is an hour, plus its 5-second drain timeout.
So an idle keep-alive connection from Fly Proxy doesn't count as activity to the idle watchdog for ever.
Envoy doesn't otherwise change the watchdog's defaults.
HTTP from Fly Proxy still arrives on port 8000, which is now Envoy's.
Gunicorn's `post_request` hook still touches the request file.
It doesn't for requests that Envoy turns away for want of a JWT, as they never reach gunicorn.
`./run.sh` uses `runserver` without Envoy, while `just docker-run` runs the image, so it goes through Envoy.
`just docker-smoke` (part of `just ci`, and a `build` job step after `docker-build`) runs the built image with DEBUG off and a throwaway volume.
It waits up to a minute for `/admin/login/` through the published port.
Then it checks, from inside the container, that port 8000 answers on the container's own address and 8001 doesn't.

## Gunicorn and SQLite

`docker-entrypoint.sh` runs gunicorn with gthread workers (`--threads ${LIFETRACKER_GUNICORN_THREADS:-8}`).
It doesn't use gunicorn's default single sync worker, which blocks on a browser's idle spare connection and leaves other requests queued (issue #172).
gthread holds a thread up to 5 seconds on a new idle connection, hence several threads.
Under gthread, `--timeout` only restarts a worker whose main loop hangs, and never aborts a slow request.

As requests can now write concurrently, `DATABASES` sets SQLite's `transaction_mode` to `IMMEDIATE`.
So a transaction that reads and then writes waits for the lock, instead of failing with "database is locked".
It also sets a 30-second `timeout`.
Its `init_command` puts the database in WAL mode (issue #152).
So readers don't wait for a writer, including management commands run over SSH, such as `cloud_backup`.
The mode persists in the file, which then has `-wal` and `-shm` files beside it, both gitignored and dockerignored.
`backup_database()` reads through SQLite, so backups include changes not yet checkpointed from the `-wal` file.
But copying `db.sqlite3` alone while the app runs may miss them.
The tests' in-memory database stays in `memory` mode.

## Idle watchdog

`lifetracker/gunicorn_conf.py` starts the idle watchdog from gunicorn's `when_ready` hook, which runs only in the master.
`docker-entrypoint.sh` passes that file as `--config python:lifetracker.gunicorn_conf`.
The watchdog is a separate process started with `subprocess.Popen`.
It's not a thread, as the master forks replacement workers later, and forking a multi-threaded process can deadlock.
It's not `os.fork()` either, which would inherit gunicorn's signal handlers and listening sockets.

Every `LIFETRACKER_IDLE_STOP_INTERVAL_SECONDS` it counts ESTABLISHED connections to the local ports in `LIFETRACKER_IDLE_STOP_PORTS`.
The ports default to `$PORT` or 8000, and 22.
It counts in both `/proc/net/tcp` and `/proc/net/tcp6`, as on Fly, HTTP from the proxy arrives over IPv4 and SSH over IPv6.
That only sees connections open at the instant of a check, which misses most HTTP requests.
Gunicorn closes a connection a couple of seconds after its last request at most.
So `gunicorn_conf`'s `post_request` hook, which runs in the workers, touches `LIFETRACKER_IDLE_STOP_REQUEST_FILE` with `record_request`.
That file defaults to `/tmp/lifetracker-last-request`, and the master reads its path once, at import.
A modification time newer than the last activity also counts as activity.
One from before the watchdog started is ignored.
Every check, it rewrites a JSON status file atomically.
That's `LIFETRACKER_IDLE_STOP_STATUS_FILE`, which defaults to `/tmp/lifetracker-idle-watchdog.json`.

In `stop` mode, after `LIFETRACKER_IDLE_STOP_MINUTES` with no activity, it sends the master SIGTERM, so gunicorn exits 0.
`fly.toml`'s `[[restart]]` policy `on-failure`, which is also what `fly deploy` uses by default, then leaves the Machine stopped.
It stays stopped until the proxy starts it.
In `monitor` mode the watchdog only logs and writes the status.
It exits if its parent PID stops being the master's.
`LIFETRACKER_IDLE_STOP` is `off` by default.
A bad setting, or a missing `/proc/net/tcp`, logs and leaves it off rather than failing gunicorn's startup.
`fly.toml` sets `stop`, after SSH sessions were confirmed to show on port 22 in `monitor` mode first.

## Uptime log

The same process also records uptime (`core/uptime_log.py`).
Every second it sets that second's bit in a file for the UTC day, `<YYYY-MM-DD>.bin`.
That's 10,800 bytes, with one bit per POSIX second, most significant bit first.
The files go in `LIFETRACKER_UPTIME_DIR`, which defaults to `$LIFETRACKER_DATA_DIR/uptime`, so `/data/uptime` on Fly.
Setting it to `off` turns the log off.
The log makes the process wake every second, but it still checks for idleness only every interval.
The process runs when either feature is on.
Each second's byte goes straight to the file with `os.pwrite`, with no mmap and no file held open.
It does an `fsync` every check interval, even with idle checks off, and when a day ends.
Gaps of up to 5 seconds between wakes are filled in.
Longer ones stay as gaps, so they count as a stop and start.
Seconds that a failed write missed are recorded by the next one that works.
At startup, the seconds since boot are recorded too, if `/proc/uptime` is at most 300.
That means a fresh Machine, not a gunicorn restart or local Docker's host uptime.
Core's `uptime_report` management command prints each recent day's share up and start count.
The admin's Uptime page shows the same.

## Automatic backups

The same process also runs automatic cloud backups (issue #83, `core/auto_backup.py`), if `LIFETRACKER_AUTO_BACKUP` is `on`.
It's `off` by default, and `fly.toml` sets it `on`.
It backs up at startup, every `LIFETRACKER_AUTO_BACKUP_INTERVAL_HOURS` (default 6) while up, and in `stop` mode before stopping.
Each backup is a `python -m django cloud_backup --if-changed` subprocess, so an unchanged database uploads nothing.
It sets `DJANGO_SETTINGS_MODULE`, as the master hasn't loaded `wsgi.py`.
Backups aren't on a clock, as the Machine is usually stopped, when nothing can change.
The startup backup covers stops that skipped the one before stopping.
Those are a crash, an OOM kill, or Fly stopping a running Machine on a deploy, with only its kill timeout.

Backups run one at a time, and never block the loop.
The loop polls a running one every 5 seconds (`POLL_SECONDS`), and kills one still running after 30 minutes (`TIMEOUT_SECONDS`).
So a hung upload can't keep the Machine up for ever.
When the idle timeout is reached in `stop` mode, the watchdog starts the backup before stopping.
It first waits for any backup already running.
It stays in the `backing up` state until the backup ends.
Then it stops at the next check, whether or not the backup succeeded.
A failure is logged, and the next startup backs up.
Activity in the meantime calls the stop off.
The status file's `auto_backup` section is None when backups are off.
Otherwise it has the latest backup's reason, start, finish and exit status, and when the next is due.
The Idle Watchdog page shows them.

## CI's deploy

On every push to `master`, once tests pass, CI deploys the exact image the `build` job built, rather than rebuilding it.
`build` saves the image with `docker save`, as a workflow artifact.
`publish` loads it and pushes it to GHCR (public) as `ghcr.io/skissane/taxtracker:<sha>` and `:latest`, with repoutils' `ghcr-push` action.
It's the only job with `packages: write`, and it runs no repo code.
`deploy` runs `flyctl deploy --ha=false --image ghcr.io/skissane/taxtracker@<digest>`, so Fly pulls the image by digest.
`ghcr-push` takes the digest from the registry's reply to the push, not the local `RepoDigests`.
With Docker's containerd image store, as on the `ubuntu-26.04` runner, those list the local `lifetracker@<digest>` first, which Fly can't pull.
`deploy` uses the `FLY_API_TOKEN` repo secret, a deploy token scoped to the app.
Deploys queue rather than cancel each other.

`flyctl deploy` restarts a running Machine on the new image, and smoke-checks it.
But it only updates a stopped one, and leaves it stopped (flyctl's `shouldSkipLaunch`), which with the idle watchdog is usual.
Nothing would then boot the new image, and run its migrations, until the next visit.
So `deploy` then runs `scripts/check_deploy.py`, with `uv run --no-project`.
It uses only the standard library, and is Fly-specific, so it stays here rather than in repoutils.
It polls `https://$FLY_APP.fly.dev/healthz/` every 5 seconds for up to 5 minutes, and Fly Proxy starts the Machine on the first request.
It waits for a 200 with `"status": "ok"` and `"commit"` equal to `GITHUB_SHA`, and otherwise fails the job.
It never prints the URL, which holds the app's name.

`/healthz/` is `core/health.py`'s `healthz`, unauthenticated and on the auth whitelist.
It returns `{"status": "ok", "commit": LIFETRACKER_COMMIT_ID}`.
On a problem it returns a 503 with `"status": "error"` and a short fixed `"problem"`, and logs the details.
The problem is `database error` if `SELECT 1` or loading the migration plan raises a `DatabaseError`.
It's `unapplied migrations` if the plan isn't empty, and `unhealthy` for any other exception.
`docker-entrypoint.sh` migrates before starting gunicorn, so any answer at all means `migrate` ran.
Don't point Fly's `[[http_service.checks]]` at it, as each request touches the idle watchdog's request file.
Regular checks would then keep the Machine from ever idling out.
CI's single check only keeps it up for one idle timeout.

On every run, PRs included, the `check-fly` job checks the Fly secrets, and `deploy` also waits on it.
It fails the build unless `FLY_APP` and `FLY_API_TOKEN` are set, and `flyctl status -a "$FLY_APP"` succeeds with that token.
It doesn't use `flyctl apps list`, which a deploy token isn't authorised for.
It's skipped when `github.actor` is `dependabot[bot]`, as Dependabot's runs don't get the repo's Actions secrets.
But PRs from forks, which don't get them either, fail it.
`fly.toml`'s `[build] image` is `:latest`, so a manual `fly deploy` redeploys master's most recently published image.
To deploy local changes, publish them through CI rather than building on Fly.
Every boot runs `migrate` against the only copy of the data, so run a cloud backup before merging a risky migration.
Fly's daily volume snapshots are the only automatic fallback.

## The container starts as root

`docker-entrypoint.sh` needs root only to set up the container, and then re-runs itself through `setpriv`.
It renumbers the `lifetracker` user and group to `LIFETRACKER_UID` and `LIFETRACKER_GID`, and re-owns `/data`.
If `/.fly/api` is a socket, it runs `chgrp lifetracker` and `chmod g+rw` on it (issue #211).
That's the Fly Machines API, which is otherwise root-only.
The socket step comes after `groupmod`, so it gets the final GID.
It does nothing off Fly, such as under `just docker-run` or `just docker-smoke`.
Don't replace this with a Dockerfile `USER` line, as the UID and GID couldn't then change at runtime.
`just docker-run` relies on that to read the host's mode-0600 `secret_key`.
Use `docker exec -u lifetracker` (or `just docker-shell`), so commands don't run as root and leave root-owned files in `/data`.
