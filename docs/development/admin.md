# Admin pages, exports and imports

This describes the admin site's custom pages, the financial year ZIP exports and the archive imports.
Read it before you change an admin page, `base_site.html`, the backups, the ZIPs or the imports.

## Admin site

`admin.site` is a `LifetrackerAdminSite` (`src/lifetracker/admin_site.py`), installed by listing `lifetracker.apps.LifetrackerAdminConfig` in `INSTALLED_APPS` in place of `django.contrib.admin`.
Its `each_context` builds the admin header (via `_build_admin_site_header`) and `site_title` per request, since they depend on whether the visitor is logged in; don't set them on `admin.site`, which is shared across requests.
The header shows the site name, the running commit and the instance name: `LIFETRACKER_COMMIT_ID` as a short ID, linking to `LIFETRACKER_COMMIT_URL_BASE` (default: this repo's GitHub commit URL) only for logged-in users, and `LIFETRACKER_BACKUP_HOSTNAME` (see the backup pages below).
The site name (header and page titles) is "Life Tracker" for logged-in users, else `LIFETRACKER_UNAUTHENTICATED_SITE_NAME` (default also "Life Tracker").
`run.sh` sets the commit ID from `git rev-parse HEAD`; `just docker-build` (which CI uses) bakes it into the image as a build arg.
With no commit ID, only the instance name is shown.

`CloudBackupStatusAdmin` (core) hosts the backup pages, which cover the whole database rather than one module.
It replaces the model's usual admin URLs with these, all superuser-only (`has_module_permission`/`has_view_permission` are superuser-only too, so only superusers see its **Backups** entry under Core on the admin index).
The logic lives in `core/backup.py` as plain functions (`run_cloud_backup`, `list_cloud_backups`, `backup_database`, etc.), not admin methods, so e.g. scheduled backups can reuse it:
- **Backups** (`/admin/core/cloudbackupstatus/`, the changelist URL) — cloud backup status page with a "Run Backup Now" button that uploads a copy of the SQLite DB to an S3-compatible bucket (via `boto3`'s `upload_fileobj`, which streams it, in parts once it's big enough) as `<hostname>/db-backup.<YYYY-MM-DD.HH.MM.SS>.sqlite3`, where `<hostname>` is `LIFETRACKER_BACKUP_HOSTNAME` if set, else `socket.gethostname()` (`just docker-run` sets it to `docker.$(hostname)`, as the container's DB is separate from local dev's and its own hostname is a random ID); the page shows it.
  The `cloud_backup` management command (core) does the same from the command line via the same `run_cloud_backup`, printing the object key, and raises `CommandError` on the same failures (`CLOUD_BACKUP_ERRORS`, shared with the admin views), including when the upload succeeded but recording `CloudBackupStatus` didn't.
  With `--if-changed` (as the automatic backups run it; see [Deployment](deployment.md)) it uploads nothing, and succeeds, unless `backup.database_changed()`: after each backup, `run_cloud_backup` runs `PRAGMA wal_checkpoint(TRUNCATE)` and records the database file's device, inode, size and `st_mtime_ns` (`database_signature()`, None unless the `-wal` file is missing or empty), with the bucket, endpoint and hostname, in `LIFETRACKER_BACKUP_STATE_FILE` (default `<database>-backup-state.json`, so `/data/db.sqlite3-backup-state.json` on Fly).
  A later commit is then either in the log or, once checkpointed, has changed the file's modification time, and reads change neither (checked: the boot's `migrate`, `ensure_superuser` and `ensure_jwt_key` don't count either); the backup's own `CloudBackupStatus` write comes before the checkpoint, so it doesn't count.
  A commit by another connection during the backup (seen as `PRAGMA data_version` on Django's connection changing between the start and after the signature is taken) might not be in the backup, so then the state file is removed rather than written, and the next `--if-changed` backs up; so does an in-memory database (the tests'), which has no signature.
  The `restore_cloud_backup <key>` command (core) restores one: `download_cloud_backup` to a temporary file, `check_backup_file` (`PRAGMA quick_check` and a `django_migrations` table), a typed `yes` unless `--no-input`, `run_cloud_backup` of the current database (failing before any change if any of these fail), then `restore_database`, then `migrate`; it puts back the `CloudBackupStatus` row as it was just before the restore, so it names that backup rather than the restored database's last one.
  `restore_database` copies the file into the live database with SQLite's online backup API through Django's connection, all in one step (`pages=-1`), so it's one write transaction: concurrent requests' writes wait for it (up to `DATABASES`' 30-second `timeout`) and readers see the old database or the new, never a mix; SQLite keeps the `-wal`/`-shm` files consistent and the database in WAL mode, so the web app needn't be stopped or locked out.
  It refuses a backup whose page size differs (SQLite can't change a WAL database's page size, and would fail with "attempt to write a readonly database"), and, like `backup_database()`, to run inside a transaction; it closes Django's connection afterwards.
  Its tests copy into a file-backed connection (`RestoreDatabaseTests`), as copying over the in-memory test database would destroy it, and the command's tests replace it.
  Manual only; nothing schedules it.
  Configured by the `LIFETRACKER_BACKUP_S3_*` env vars read in `settings.py`: `BUCKET_NAME`, `ACCESS_KEY_ID` and `SECRET_ACCESS_KEY` are required (the button is disabled and the missing names are listed until they're set); `ENDPOINT_URL` (blank = AWS) and `REGION_NAME` are optional.
  Locally, these normally go in `.env` (see [Secret key and configuration](architecture.md#secret-key-and-configuration)).
- **DB backup** (`download-db-backup/`) — download of the same copy (a `FileResponse`), linked from the backups page.
- **Cloud backup list** (`list/`) — linked from the backups page: lists the bucket's objects (`list_objects_v2`, paginated) with key, size and last-modified time (shown in UTC), newest first.
  The `prefix` query parameter picks what to list: absent means this instance's `<hostname>/`, empty means the whole bucket; links to each top-level folder (one per hostname, from a `Delimiter="/"` listing) let you switch.
  Missing settings and S3 errors are shown on the page.
  Both cloud backup pages get their client from `cloud_backup_s3_client`.

The cloud backup and the DB backup download both get their copy from `backup_database()`, which uses SQLite's online backup API (`sqlite3.Connection.backup()`) to write it to a temporary file and returns that file open, already unlinked, rather than `serialize()`, which would hold the whole database (every attachment included) in memory on a Machine with 512 MB.
The temporary directory (`/tmp`, or `$TMPDIR`; on Fly, the Machine's root filesystem, not the `/data` volume) needs room for one full copy of the database while a backup runs; if it fills, SQLite's `sqlite3.OperationalError` (in `CLOUD_BACKUP_ERRORS`, with `OSError`) is reported as a failed backup, not a 500.
It raises `RuntimeError` inside a transaction (`in_atomic_block`), since SQLite won't back up from a connection that's writing and `backup()` would retry forever; so tests that run a backup are `TransactionTestCase`s, not `TestCase`s.

The superuser-only **Idle Watchdog** page (`/admin/idle-watchdog/`, URL name `admin:idle_watchdog`) belongs to no model, so it has no admin index entry; instead `LifetrackerAdminSite.get_urls` serves `core.admin_views.idle_watchdog_view` there, and `src/lifetracker/templates/admin/base_site.html` (in `TEMPLATES`' `DIRS`, so ahead of the admin's own templates, which it extends) links it from the top bar for superusers, before "View site".
Its view, like those of the other pages below that belong to no model, is in `core/admin_views.py`, apart from `core/admin.py`'s `ModelAdmin`s.
Add any further model-less pages the same way, rather than giving them a tableless model; if the links grow numerous, make them a menu.
`idle_watchdog_page_context` (in `core/admin_views.py`) builds the page from `idle_watchdog.config_from_env()` (the web process has the watchdog's environment), the status file (`idle_watchdog.read_status`), the request file's modification time (`last_request_time`, read directly, as the status file's copy is only as fresh as the last check; issue #172) and `/proc/uptime` (`system_uptime`).
It shows durations to the second (`_format_duration`), since `timesince` rounds anything under a minute to "0 minutes".
It warns that the watchdog has probably stopped when its last check, or its start if it hasn't checked yet, is more than three check intervals old.
Invalid settings, an unreadable status file and unexpected contents are shown as errors on the page.
Times are in the site's time zone.

The superuser-only **Uptime** page (`/admin/uptime/`, URL name `admin:uptime_report`) is served and linked the same way, by `core.admin_views.uptime_report_view`.
It shows the same report as the `uptime_report` command, newest day first, as both get it from `uptime_log.daily_report` (a list of `DayUptime`); its `days` query parameter (default 7, at most 366) is the command's `--days`, and an invalid one is reported on the page and the default used.
Dates are UTC days, as the files are.
Each day's Starts count (unless it's "No data") links to that day's drill-down page (`/admin/uptime/<YYYY-MM-DD>/`, URL name `admin:uptime_day`, `core.admin_views.uptime_day_view`; not in the top bar).
It lists the day's up periods (`uptime_log.day_periods`, from `up_periods`, one `UpPeriod` per start) with start, last second up and duration (all `HH:MM:SS`), noting a period that began the day before (up at midnight, and the previous day's last second up), continued into the next day, or may still be going (today's, if it ended within `MAX_FILLED_GAP_SECONDS` of now).
An invalid date or one after today is a 404; the page keeps the report's `days` for its links back and to the days either side.
Both pages also show times in the browser's time zone: the drill-down each period's start and last second up (after the UTC time, as e.g. `(Fri 02:59 local)`) and the UTC day's span, the report page when today's UTC day began.
The pages put UTC ISO 8601 times in `<time data-lt-local datetime="...Z">` elements, and `core/static/core/local_times.js` (loaded from the templates' `extrahead`) rewrites each as `YYYY-MM-DD HH:MM` local time, without seconds as they match UTC's (or `Fri 02:59` with `data-lt-local="weekday"`), fills each `[data-lt-time-zone]` with the zone's IANA name and unhides each `[data-lt-local-only]` element, which the page renders `hidden` so nothing shows empty without JavaScript.
The screenshot tests set the browser's time zone to `Australia/Sydney`, so their local times differ from UTC.

The superuser-only **Client IPs** page (`/admin/client-ips/`, URL name `admin:client_ips`) is served and linked the same way, by `core.admin_views.client_ips_view`, reading the client IP record read-only (`sqlite_helpers.connect_read_only`): a table of the networks (ASNs) requests with a valid JWT came from (`logged_in_networks`), then the `_CLIENT_IPS_LIMIT` (500) IPs seen most recently (`recent_ips`), or only those with logged-in requests with `?logged_in=1`.
Each network's row counts its Private Relay IPs, and each IP's network cell marks it **iCloud Private Relay**, with the city and region Apple's list gives (`relay_location`).
Above them, a table from `status.json` shows each DB-IP database's, and the relay ranges', last download attempt and success, its outcome and URL, and a failure's traceback in a collapsed `<details>`; an unreadable file or unexpected contents is an error note.
Times are UTC in the HTML, shown in the browser's time zone by `local_times.js`.
An IP can wrap after each colon (`_client_ip_row` adds `<wbr>`), so a 39-character IPv6 address doesn't widen the table.
It links db-ip.com, as DB-IP Lite's CC BY 4.0 licence asks of anything showing its data.

Every admin page's head links the web app manifest (`/manifest.webmanifest`, URL name `web_manifest`), which `core/web_manifest.py`'s `web_manifest` view generates, so "Add to Home Screen" on iOS opens the admin as a standalone app.
It's on the auth whitelist, as browsers fetch it without cookies, so it always names the site `LIFETRACKER_UNAUTHENTICATED_SITE_NAME`, whoever asks; that's why it's a view rather than a static file.
`base_site.html`'s `extrahead` block links it and the icon (as the favicon and the `apple-touch-icon`, via the `app_icon` template tag), and sets `apple-mobile-web-app-title` to the page's `site_title`, so the login page includes them all.
No `apple-mobile-web-app-capable` tag: it's deprecated, and the manifest's `display: standalone` replaces it.
`core/app_icon.py`'s `current_icon()` gives the icon all of these use: by default `core/static/core/app_icon.png` (512x512 and opaque, rendered from `app_icon.svg` beside it, which is the default favicon), or the PNG a superuser uploaded on the **App Icon** page (`/admin/app-icon/`, URL name `admin:app_icon_page`, `core.admin_views.app_icon_view`, served and linked from the top bar like the Idle Watchdog page), which also resets it to the default.
An upload must be a square PNG, at least 512x512 and at most 1 MiB; `check_icon` reads the chunk structure and IHDR with the standard library, not Pillow, and the page warns of transparency (an alpha colour type or a `tRNS` chunk), which iOS fills in with black.
It's stored as the single `AppIcon` row, whose `DatabaseStorage` file goes with it when `save_icon` or `reset_icon` deletes it, and served publicly (it's on the auth whitelist) by the `app_icon` view at `/app-icon.png`, which redirects to the default (uncached) when there's none.
Links to it add `?v=` and the first 16 hex digits of its SHA-256, and a response for the current version is cached for a year (`immutable`), any other `v` not at all; the manifest's one-hour cache can still name the previous icon for up to an hour.

Every admin page's footer shows how long the page took to generate ("Page generated in 0.042 seconds").
`core/timing.py`'s `RequestTimingMiddleware`, first in `MIDDLEWARE` so it covers the others, records when Django started on the request; `base_site.html`'s `footer` block shows the time so far via the `page_generation_time` tag (`core/templatetags/page_timing.py`, empty without the middleware or a request in the context), styled by its `extrastyle` block.
The middleware also adds a `Server-Timing: app;dur=<ms>` header to every response with the total, which also covers what follows the footer, so it's a little more.

Custom admin pages in any module link `core/admin_pages.css` (static), which sizes buttons consistently and provides the `lt-info-box`/`lt-table`/`lt-label` box of labelled values.

`FinancialYearAdmin` adds:
- **Summary view** (`/admin/taxtracker/financialyear/<pk>/summary/`) — item tree with done/pending counts.
- **Single-year ZIP** (`download-zip/`) — all attachments in a folder hierarchy with an `index.md`.
- **Multi-year ZIP** (`download-multi-zip/`) — multiple FYs, each under a top-level `FY<year>/` prefix.
  Also supports "View Index (Markdown)" action.
- **Copy to new year** (`copy-to-new-year/`) — clones the item tree (without notes/status/attachments) into `year+1`.

Both ZIPs are built in a `SpooledTemporaryFile` (in memory up to `ZIP_SPOOL_MAX_SIZE`, 10 MB, then on disk), copying in one attachment at a time, and returned as a `FileResponse`, so they never hold every attachment in memory at once.

`ItemAdmin` adds:
- **Import archive** (`<pk>/import-archive/`) — uploads a `.har` (Fidelity) or `.zip` file and creates `Attachment` records for each extracted PDF.
  Skips a PDF whose filename is already attached to that item (not to any other item).
  `ReceivedDocumentAdmin`'s import, which picks each PDF's FY from its filename's year prefix, likewise skips only names already attached to a received document of that FY.
  Both imports warn with a count for each reason files were skipped, naming up to three files in the warning and putting longer lists in a collapsed `<details>` (`_warn_skipped`).
- **Reassign attachments** (`<pk>/reassign-attachments/`) — detects attachments whose `date` is outside the item's FY and offers to move them to the equivalent item in the correct FY (matched by title/order path signature).
  The matching, planning and moving are in `taxtracker/reassign.py`, which the Prev/Next Year links below also use.
  Moving follows post/redirect/get: the POST stores the summary from before the move and each attachment's result in the session, and the next GET shows them once, so refreshing the results doesn't resubmit the form.
- Prev/Next Year navigation links on the change form (matched by path signature).

## ZIP export rules

`taxtracker/zip_export.py` builds the ZIPs and their `index.md`, apart from the admin views that serve them.

- Spaces in item titles → underscores in ZIP paths (`_safe_component`).
- Names that would clash in a folder, compared case-insensitively, get ` (2)`, ` (3)`... (before the extension for attachments; `_unique_folder_paths`, `_dedupe_name`): sibling items' folders, an item's attachments and its child folders, and `index.md` at the top.
  Items in a parent cycle keep `_folder_path`'s `…`-prefixed path, with only the last component suffixed.
- Items appear in the index only if they have attachments or notes.
- ATX headings in `item.notes` are re-levelled so the shallowest heading becomes `item_heading_level + 1` (implemented in `adjust_notes_headings`).
  Lines inside fenced code blocks (```` ``` ```` or `~~~`) are left alone and don't count towards the shallowest level.
  Both the ZIP's `index.md` and the View Index action (`build_fy_index_md`, which `_write_fy_to_zip` also uses) put an item's notes *after* its attachments.

## Archive import formats

`taxtracker/archives.py` dispatches on file extension:
- **`.har`** — Fidelity HAR: extracts PDFs embedded as base64 `fileContent` in JSON responses from `netbenefitsww.fidelity.com` activity URLs.
  The extraction is `taxtracker/fidelity_har.py`'s `extract_pdfs_from_har` (no Django imports), which the CLI's `extract-fidelity-pdfs` also uses, printing a warning via `on_skip` for each matching Fidelity entry it cannot extract; the archive import skips those silently.
- **`.zip`** — `core/archives.py`'s `extract_pdfs_from_zip`, generic so other modules can reuse it: extracts `.pdf`/`.PDF` files only; non-PDF entries, PDFs over `MAX_ZIP_PDF_MEMBER_BYTES` (20 MiB) or past `MAX_ZIP_PDF_TOTAL_BYTES` (100 MiB in all) and ones neither stored nor deflated, or whose data is corrupt, are reported as skipped.
  It raises `zipfile.BadZipFile`, which taxtracker turns into its `UnsupportedArchiveError`.

`core/archives.py`'s `select_importable_files` drops extracted files whose basename is already attached (or earlier in the same archive); `ItemAdmin`'s import uses it, while `ReceivedDocumentAdmin`'s checks names per FY itself.
