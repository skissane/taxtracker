# Client IPs

This describes the record of where requests come from, and its locations and iCloud Private Relay marking.
Read it before you change `core/client_ips.py`, `core/ip_location.py`, Envoy's request log or the Client IPs page.

Issue #201 keeps a lasting record of where requests come from, as `fly logs` keeps only a short window.
Alerting on it (e.g. a logged-in request from a new ASN) is #213, after #212 builds a way to send alerts.

## Envoy's request log

Envoy sees every request, including those `jwt_authn` turns away, which never reach gunicorn.
So a second access log in `envoy/envoy.yaml` (a file logger with `json_format`) writes one JSON line per request to `@REQUEST_LOG@`.
Each line has the start time, `Fly-Client-IP`, the direct peer, method, path, status and user agent.
It also has `jwt_failure` (`failed_status_in_metadata`) and `jwt_sub` (the `sub` from `payload_in_metadata: jwt_payload`).
Each missing value is `null`.
The `envoy_config` command fills in `client_ips.config_from_env().request_log`, deleting the file first.
The default is `lifetracker-envoy-requests.jsonl` in `$TMPDIR`, else in `/tmp`, and `LIFETRACKER_CLIENT_IP_REQUEST_LOG` changes it.
If recording is off, the log goes to `/dev/null`.
When Envoy restarts under the entrypoint's loop, it keeps appending to the same file.
Envoy flushes file access logs every 10 seconds (its default).

## The collector

`core/client_ips.py` has no Django imports, like the idle watchdog.
It's a collector process that `gunicorn_conf.when_ready` starts with `client_ips.spawn` alongside the watchdog.
It exits when its parent stops being the master.
Every 5 seconds it reads the complete lines added since last time (`RequestLogReader`) and records them.
Requests it couldn't record (e.g. on a full disk) stay pending in memory, and are retried with the next batch.
It keeps the newest `MAX_PENDING_REQUESTS` (100,000) of them, as the reader has already moved past them.
Once it has read the whole file, and the file is at least 1 MiB, it truncates it.
Envoy appends, so it carries on at offset 0.
A line written in between is lost, which is accepted.
`parse_line` takes the IP from `Fly-Client-IP` if that's a valid IP address, else the peer (e.g. under `just docker-run`).
Nothing trusts it beyond this record.

## The record

`record` adds each batch up per IP in one `BEGIN IMMEDIATE` transaction, in a SQLite file of its own.
That's `LIFETRACKER_CLIENT_IP_DB`, deliberately not the main database.
It defaults to `$LIFETRACKER_DATA_DIR/client_ips.sqlite3`, is unset without `LIFETRACKER_DATA_DIR`, and `off` turns it off.
Its table `client_ip` has one row per IP, with these columns:

- first and last seen, as POSIX times;
- counts of requests, rejected ones (`jwt_failure` set) and logged-in ones (`jwt_sub` set);
- first and last logged-in times;
- the latest request line, status and user agent (cut to 500 characters);
- country, country name, ASN and AS organisation;
- whether it's an iCloud Private Relay egress address (`private_relay`: 1, 0, or NULL if not checked yet);
- the relay's country, region and city.

A logged-in request carries a valid JWT, though only Django checks it against the session.
The file is in WAL mode, with `user_version` 2.
`connect` adds version 2's relay columns to an older table with `ALTER TABLE`, as NULL, so not checked yet.
A row's location is looked up when first seen and kept.
Rows without one are looked up again when next seen, and by `fill_in_locations`.
Its Private Relay columns are rechecked every time it's seen, so they're as of when last seen.
They're kept as they were if there are no ranges to check against.
`fill_in_relay` checks the rows not checked yet, including those recorded before this existed.

## Locations

`core/ip_location.py` has no Django imports either.
It downloads the databases and relay ranges below (`update_geoip`) and looks IPs up in them (`GeoIP`).
`core/client_ips.py` keeps the collector, the recording and the fill-ins (`fill_in_locations`, `fill_in_relay`, `refresh_geoip`).
Locations come from DB-IP's Lite country and ASN `.mmdb` files (`maxminddb`).
They were chosen over MaxMind GeoLite2, as they need no account or licence key.
There's no city database, as it's over 100 MB and ASN is the more useful signal.

`update_geoip` keeps `<name>-<YYYY-MM>.mmdb` for each in `LIFETRACKER_GEOIP_DIR`, which defaults to `geoip` beside the record.
It downloads this month's from `https://download.db-ip.com/free/<name>-<YYYY-MM>.mmdb.gz` with `requests`, unless it's there.
It falls back to last month's on a 404.
It checks a download opens before renaming it into place, and deletes older months' files.
It tries each database even if the other fails, catching any exception.
A cut-off download can raise `EOFError` or `zlib.error`, not just `requests`' and `maxminddb`'s errors.
It writes each one's outcome to `status.json` in the same directory.
It writes atomically, with `idle_watchdog.write_status`, and `read_geoip_status` reads it back.
The outcome has the attempt time, the last URL tried, and `downloaded`, `up to date` or `failed`.
It also has whether it fell back to last month's, and the file in use.
The last success is kept from the previous file across failures.
A failure also records its `repr` and traceback.

The collector runs `update_geoip`, then `fill_in_locations` and `fill_in_relay`, at startup unless `LIFETRACKER_GEOIP_DOWNLOAD=0`.
It logs each failure rather than exiting, as nothing would restart it.
It also logs any exception `update_geoip` raises, which can only be an `OSError` from creating the directory or writing the status file.
So in production it's refreshed at the first boot each month once that month's files are out.
Until then each boot costs one 404 per database.
The Dockerfile doesn't fetch it, as that would make builds depend on the date.
Core's `update_geoip` management command does the same by hand.
It fails if a download did, after filling in locations and checking IPs against the relay ranges.
`GeoIP` opens the newest file for each, and reopens when a newer one appears.

## Exports

Core's `client_ips_export` management command writes every row to stdout as JSON Lines, first seen first.
It reads the record read-only, and `--logged-in` keeps only rows with logged-in requests.
`export_rows` does `SELECT *` in the table's column order, so columns that a later schema adds come last.
It writes `TIME_COLUMNS` as ISO 8601 UTC with milliseconds and `Z`.
The REST API's `/api/v1/client-ips` serves the same rows a page at a time, with `export_rows`' `seen_since`, `limit` and `offset`.

## iCloud Private Relay

`update_geoip` also downloads Apple's iCloud Private Relay egress ranges, from `RELAY_RANGES_URL`.
That's `https://mask-api.icloud.com/egress-ip-ranges.csv`, an RFC 8805 geofeed with lines like `prefix,country,region,city,`.
In October 2026 it was about 12 MB and 285,000 prefixes, mostly IPv6 /64s.
`status.json` records it as `icloud-private-relay`.
Apple's server answers `If-None-Match` with a 304, so `update_geoip` sends the ETag.
The ETag is kept in the status, and only while the file it came with is there.
So the list is checked at every boot, but only downloaded when it changes.

`build_relay_ranges` streams it into a new SQLite file, `icloud-private-relay.sqlite3` in the GeoIP directory, of about 18 MB.
Its table `relay_range` holds each range's first and last address as 16-byte big-endian blobs.
IPv4 is stored as IPv4-mapped IPv6, so the blobs sort as addresses do.
It skips lines that aren't prefixes, fails if none are, and renames the file into place.
That takes about 3 seconds.
`RelayRanges` (owned by `GeoIP`, as `GeoIP.relay`) opens it read-only, and reopens it when it's replaced.
It finds an IP's range with one indexed query, for the last range starting at or before it, then checks that range's end.
Apple's ranges don't overlap.
Tests never download it, as `tests/conftest.py` replaces `_download_relay_ranges` with one that always reports the list unchanged.

## Limits and tests

Nothing prunes `client_ip`.
Each new IP adds a row of a few hundred bytes, which is fine for this app's traffic.
But a scanner rotating through an IPv6 range could grow it.
If that ever matters, add pruning, e.g. of rows with no logged-in requests after N days.
`just docker-smoke` passes `LIFETRACKER_GEOIP_DOWNLOAD=0`, so CI doesn't download from db-ip.com every run.
It waits for the smoke test's requests to show up in the record.
`tests/core/mmdb_writer.py` writes small test databases for the screenshot tests and two test files.
Those are `tests/core/test_client_ips.py` and `tests/core/test_ip_location.py`, which share `tests/core/client_ip_helpers.py`.
`EnvoyAuthTests.test_request_log` checks that the real Envoy's lines parse as expected.
