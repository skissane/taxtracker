# Admin pages, exports and imports

This describes the admin site's custom pages, the financial year ZIP exports and the archive imports.
Read it before you change an admin page, `base_site.html`, the backups, the ZIPs or the imports.

## Admin site

`admin.site` is a `LifetrackerAdminSite` (`src/lifetracker/admin_site.py`).
It's installed by listing `lifetracker.apps.LifetrackerAdminConfig` in `INSTALLED_APPS`, in place of `django.contrib.admin`.
Its `each_context` builds the admin header (with `_build_admin_site_header`) and `site_title` per request.
They depend on whether the visitor is logged in, so don't set them on `admin.site`, which is shared across requests.
The header shows the site name, the running commit and the instance name.
The commit is `LIFETRACKER_COMMIT_ID` as a short ID.
For logged-in users only, it links to `LIFETRACKER_COMMIT_URL_BASE`, which defaults to this repo's GitHub commit URL.
The instance name is `LIFETRACKER_BACKUP_HOSTNAME` (see the backup pages below).
The site name, in the header and page titles, is "Life Tracker" for logged-in users.
For anyone else it's `LIFETRACKER_UNAUTHENTICATED_SITE_NAME`, which also defaults to "Life Tracker".
`run.sh` sets the commit ID from `git rev-parse HEAD`.
`just docker-build`, which CI uses, bakes it into the image as a build arg.
With no commit ID, only the instance name is shown.

### Backup pages

`CloudBackupStatusAdmin` (core) hosts the backup pages, which cover the whole database rather than one module.
It replaces the model's usual admin URLs with these pages, all superuser-only.
Its `has_module_permission` and `has_view_permission` are superuser-only too.
So only superusers see its **Backups** entry under Core on the admin index.
The logic lives in `core/backup.py` as plain functions, such as `run_cloud_backup`, `list_cloud_backups` and `backup_database`.
They're not admin methods, so that scheduled backups, for example, can reuse them.

**Backups** (`/admin/core/cloudbackupstatus/`, the changelist URL) is the cloud backup status page.
Its "Run Backup Now" button uploads a copy of the SQLite DB to an S3-compatible bucket.
It uses `boto3`'s `upload_fileobj`, which streams it, in parts once it's big enough.
The object is named `<hostname>/db-backup.<YYYY-MM-DD.HH.MM.SS>.sqlite3`, and the page shows the hostname.
`<hostname>` is `LIFETRACKER_BACKUP_HOSTNAME` if set, else `socket.gethostname()`.
`just docker-run` sets it to `docker.$(hostname)`, as the container's DB is separate from local dev's and its own hostname is a random ID.

Core's `cloud_backup` management command does the same from the command line, through the same `run_cloud_backup`.
It prints the object key.
It raises `CommandError` on the same failures (`CLOUD_BACKUP_ERRORS`, shared with the admin views).
That includes when the upload succeeded but recording `CloudBackupStatus` didn't.
With `--if-changed`, as the automatic backups run it (see [Deployment](deployment.md)), it may upload nothing.
Then it succeeds without a backup, unless `backup.database_changed()`.

After each backup, `run_cloud_backup` runs `PRAGMA wal_checkpoint(TRUNCATE)` and records the database's signature.
That's `database_signature()`, the database file's device, inode, size and `st_mtime_ns`.
It's None unless the `-wal` file is missing or empty.
It's recorded with the bucket, endpoint and hostname in `LIFETRACKER_BACKUP_STATE_FILE`.
That defaults to `<database>-backup-state.json`, so `/data/db.sqlite3-backup-state.json` on Fly.
A later commit is then either in the log or, once checkpointed, has changed the file's modification time.
Reads change neither.
That was checked: the boot's `migrate`, `ensure_superuser` and `ensure_jwt_key` don't count either.
The backup's own `CloudBackupStatus` write comes before the checkpoint, so it doesn't count.
Another connection might commit during the backup, and that commit might not be in the backup.
It shows as a change in `PRAGMA data_version` on Django's connection, between the start and after the signature is taken.
Then the state file is removed rather than written, so the next `--if-changed` backs up.
An in-memory database (the tests') has no signature, so it's handled the same way.

Core's `restore_cloud_backup <key>` command restores a backup, in these steps:

1. `download_cloud_backup` downloads it to a temporary file.
2. `check_backup_file` checks it, with `PRAGMA quick_check` and a check for a `django_migrations` table.
3. It asks for a typed `yes`, unless `--no-input` is given.
4. `run_cloud_backup` backs up the current database.
   If any step so far fails, it stops before changing anything.
   It carries on if only recording that backup's status fails, as the backup itself is uploaded.
5. `restore_database` copies the backup in, and then `migrate` runs.

It puts back the `CloudBackupStatus` row as it was just before the restore.
So the row names that backup, rather than the restored database's last one.
`restore_database` copies the file into the live database with SQLite's online backup API, through Django's connection.
It copies all in one step (`pages=-1`), so it's one write transaction.
Concurrent requests' writes wait for it, up to `DATABASES`' 30-second `timeout`.
Readers see the old database or the new, never a mix.
SQLite keeps the `-wal` and `-shm` files consistent and the database in WAL mode.
So the web app needn't be stopped or locked out.
It refuses a backup whose page size differs.
SQLite can't change a WAL database's page size, and would fail with "attempt to write a readonly database".
Like `backup_database()`, it refuses to run inside a transaction, and it closes Django's connection afterwards.
Its tests copy into a file-backed connection (`RestoreDatabaseTests`), as copying over the in-memory test database would destroy it.
The command's tests replace it.
The restore is manual only, and nothing schedules it.

The `LIFETRACKER_BACKUP_S3_*` environment variables, read in `settings.py`, configure the cloud backup.
`BUCKET_NAME`, `ACCESS_KEY_ID` and `SECRET_ACCESS_KEY` are required.
Until they're set, the button is disabled and the missing names are listed.
`ENDPOINT_URL` (blank means AWS) and `REGION_NAME` are optional.
Locally, these normally go in `.env` (see [Secret key and configuration](architecture.md#secret-key-and-configuration)).

**DB backup** (`download-db-backup/`) downloads the same copy as a `FileResponse`, and the backups page links it.
**Cloud backup list** (`list/`) is also linked from the backups page.
It lists the bucket's objects (`list_objects_v2`, paginated), newest first, with their key, size and last-modified time in UTC.
The `prefix` query parameter picks what to list.
Without it, the page lists this instance's `<hostname>/`, and an empty one lists the whole bucket.
Links to each top-level folder, one per hostname from a `Delimiter="/"` listing, let you switch.
Missing settings and S3 errors are shown on the page.
Both cloud backup pages get their client from `cloud_backup_s3_client`.

The cloud backup and the DB backup download both get their copy from `backup_database()`.
It uses SQLite's online backup API (`sqlite3.Connection.backup()`) to write the copy to a temporary file.
It returns that file open and already unlinked.
It doesn't use `serialize()`, which would hold the whole database, every attachment included, in memory on a Machine with 512 MB.
The temporary directory needs room for one full copy of the database while a backup runs.
That's `/tmp`, or `$TMPDIR`, and on Fly it's the Machine's root filesystem, not the `/data` volume.
If it fills, SQLite raises `sqlite3.OperationalError`, which is in `CLOUD_BACKUP_ERRORS` with `OSError`.
So a full disk is reported as a failed backup, not a 500.
`backup_database()` raises `RuntimeError` inside a transaction (`in_atomic_block`).
SQLite won't back up from a connection that's writing, and `backup()` would retry forever.
So tests that run a backup are `TransactionTestCase`s, not `TestCase`s.

### Idle Watchdog page

The superuser-only **Idle Watchdog** page is at `/admin/idle-watchdog/`, with URL name `admin:idle_watchdog`.
It belongs to no model, so it has no admin index entry.
Instead `LifetrackerAdminSite.get_urls` serves `core.admin_views.idle_watchdog_view` there.
`src/lifetracker/templates/admin/base_site.html` links it from the top bar for superusers, before "View site".
That template is in `TEMPLATES`' `DIRS`, so it comes ahead of the admin's own templates, which it extends.
Its view is in `core/admin_views.py`, apart from `core/admin.py`'s `ModelAdmin`s, like those of the other model-less pages below.
Add any further model-less pages the same way, rather than giving them a tableless model.
If the links grow numerous, make them a menu.

`idle_watchdog_page_context` (in `core/admin_views.py`) builds the page from four sources:

- `idle_watchdog.config_from_env()`, as the web process has the watchdog's environment;
- the status file (`idle_watchdog.read_status`);
- the request file's modification time (`last_request_time`), read directly, as the status file's copy is only as fresh as the last check (issue #172);
- `/proc/uptime` (`system_uptime`).

It shows durations to the second (`_format_duration`), since `timesince` rounds anything under a minute to "0 minutes".
It warns that the watchdog has probably stopped when its last check is more than three check intervals old.
If it hasn't checked yet, its start time is used instead.
Invalid settings, an unreadable status file and unexpected contents are shown as errors on the page.
Times are in the site's time zone.

### Uptime pages

The superuser-only **Uptime** page (`/admin/uptime/`, URL name `admin:uptime_report`) is served and linked the same way.
`core.admin_views.uptime_report_view` serves it.
It shows the same report as the `uptime_report` command, newest day first.
Both get it from `uptime_log.daily_report`, as a list of `DayUptime`.
Its `days` query parameter (default 7, at most 366) is the command's `--days`.
An invalid one is reported on the page, and the default used.
Dates are UTC days, as the files are.

Each day's Starts count, unless it's "No data", links to that day's drill-down page.
That's `/admin/uptime/<YYYY-MM-DD>/` (URL name `admin:uptime_day`, `core.admin_views.uptime_day_view`), which isn't in the top bar.
It lists the day's up periods (`uptime_log.day_periods`, from `up_periods`, one `UpPeriod` per start).
Each has its start, last second up and duration, all as `HH:MM:SS`.
It notes a period that began the day before, as it was up at midnight and at the previous day's last second.
It also notes one that continued into the next day.
And it notes one that may still be going, which is today's, if it ended within `MAX_FILLED_GAP_SECONDS` of now.
An invalid date, or one after today, is a 404.
The page keeps the report's `days` for its links back and to the days either side.

Both pages also show times in the browser's time zone.
The drill-down shows each period's start and last second up that way, after the UTC time, e.g. `(Fri 02:59 local)`.
It shows the UTC day's span too.
The report page shows when today's UTC day began.
The pages put UTC ISO 8601 times in `<time data-lt-local datetime="...Z">` elements.
`core/static/core/local_times.js`, loaded from the templates' `extrahead`, rewrites each as `YYYY-MM-DD HH:MM` local time.
It leaves out the seconds, as they match UTC's, and writes `Fri 02:59` for `data-lt-local="weekday"`.
It fills each `[data-lt-time-zone]` with the zone's IANA name.
It unhides each `[data-lt-local-only]` element, which the page renders `hidden` so nothing shows empty without JavaScript.
The screenshot tests set the browser's time zone to `Australia/Sydney`, so their local times differ from UTC.

### Client IPs page

The superuser-only **Client IPs** page (`/admin/client-ips/`, URL name `admin:client_ips`) is served and linked the same way.
`core.admin_views.client_ips_view` serves it, and reads the client IP record read-only (`sqlite_helpers.connect_read_only`).
First it shows a table of the networks (ASNs) that requests with a valid JWT came from (`logged_in_networks`).
Then it shows the `_CLIENT_IPS_LIMIT` (500) IPs seen most recently (`recent_ips`).
With `?logged_in=1`, it shows only those with logged-in requests.
Each network's row counts its Private Relay IPs.
Each IP's network cell marks it **iCloud Private Relay**, with the city and region Apple's list gives (`relay_location`).
Above them, a table from `status.json` shows the last download attempt and success of each DB-IP database and of the relay ranges.
It shows the outcome and URL, and a failure's traceback in a collapsed `<details>`.
An unreadable file, or unexpected contents, gets an error note.
Times are UTC in the HTML, and `local_times.js` shows them in the browser's time zone.
An IP can wrap after each colon, as `_client_ip_row` adds `<wbr>`, so a 39-character IPv6 address doesn't widen the table.
It links db-ip.com, as DB-IP Lite's CC BY 4.0 licence asks of anything showing its data.

### Web app manifest and app icon

Every admin page's head links the web app manifest, `/manifest.webmanifest` (URL name `web_manifest`).
`core/web_manifest.py`'s `web_manifest` view generates it, so "Add to Home Screen" on iOS opens the admin as a standalone app.
It's on the auth whitelist, as browsers fetch it without cookies.
So it always names the site `LIFETRACKER_UNAUTHENTICATED_SITE_NAME`, whoever asks, which is why it's a view rather than a static file.
`base_site.html`'s `extrahead` block links it and the icon, so the login page includes them all.
The icon is linked as the favicon and the `apple-touch-icon`, with the `app_icon` template tag.
The block also sets `apple-mobile-web-app-title` to the page's `site_title`.
There's no `apple-mobile-web-app-capable` tag, as it's deprecated and the manifest's `display: standalone` replaces it.

`core/app_icon.py`'s `current_icon()` gives the icon that all of these use.
By default it's `core/static/core/app_icon.png`, which is 512x512 and opaque.
That's rendered from `app_icon.svg` beside it, which is the default favicon.
Otherwise it's the PNG a superuser uploaded on the **App Icon** page, which can also reset it to the default.
That page is at `/admin/app-icon/` (URL name `admin:app_icon_page`, `core.admin_views.app_icon_view`).
It's served and linked from the top bar like the Idle Watchdog page.
An upload must be a square PNG, at least 512x512 and at most 1 MiB.
`check_icon` reads the chunk structure and IHDR with the standard library, not Pillow.
The page warns of transparency, which iOS fills in with black.
That's an alpha colour type or a `tRNS` chunk.

The icon is stored as the single `AppIcon` row.
Its `DatabaseStorage` file goes with it when `save_icon` or `reset_icon` deletes the row.
The `app_icon` view serves it publicly at `/app-icon.png`, which is on the auth whitelist.
When there's none, it redirects to the default, uncached.
Links to it add `?v=` and the first 16 hex digits of its SHA-256.
A response for the current version is cached for a year (`immutable`), and any other `v` not at all.
The manifest's one-hour cache can still name the previous icon for up to an hour.

### Page timing

Every admin page's footer shows how long the page took to generate ("Page generated in 0.042 seconds").
`core/timing.py`'s `RequestTimingMiddleware` records when Django started on the request.
It's first in `MIDDLEWARE`, so it covers the others.
`base_site.html`'s `footer` block shows the time so far with the `page_generation_time` tag, styled by its `extrastyle` block.
The tag is in `core/templatetags/page_timing.py`, and is empty without the middleware or a request in the context.
The middleware also adds a `Server-Timing: app;dur=<ms>` header to every response, with the total.
That also covers what follows the footer, so it's a little more.

Custom admin pages in any module link `core/admin_pages.css` (static).
It sizes buttons consistently, and provides the `lt-info-box`, `lt-table` and `lt-label` box of labelled values.

### Financial year and item admin

`FinancialYearAdmin` adds:

- **Summary view** (`/admin/taxtracker/financialyear/<pk>/summary/`), the item tree with done and pending counts.
- **Single-year ZIP** (`download-zip/`), all attachments in a folder hierarchy with an `index.md`.
- **Multi-year ZIP** (`download-multi-zip/`), several FYs, each under a top-level `FY<year>/` prefix.
  It also supports a "View Index (Markdown)" action.
- **Copy to new year** (`copy-to-new-year/`), which clones the item tree into `year+1` without notes, status or attachments.

Both ZIPs are built in a `SpooledTemporaryFile`, in memory up to `ZIP_SPOOL_MAX_SIZE` (10 MB), then on disk.
They copy in one attachment at a time, and are returned as a `FileResponse`.
So they never hold every attachment in memory at once.

`ItemAdmin` adds:

- **Import archive** (`<pk>/import-archive/`), which uploads a `.har` (Fidelity) or `.zip` file.
  It creates an `Attachment` for each extracted PDF.
  It skips a PDF whose filename is already attached to that item, but not one attached to any other item.
  `ReceivedDocumentAdmin`'s import picks each PDF's FY from its filename's year prefix.
  It likewise skips only names already attached to a received document of that FY.
  Both imports warn with a count for each reason files were skipped (`_warn_skipped`).
  They name up to three files in the warning, and put longer lists in a collapsed `<details>`.
- **Reassign attachments** (`<pk>/reassign-attachments/`), which finds attachments whose `date` is outside the item's FY.
  It offers to move them to the equivalent item in the correct FY, matched by their title and order path signature.
  The matching, planning and moving are in `taxtracker/reassign.py`, which the Prev/Next Year links below also use.
  Moving follows post/redirect/get.
  The POST stores the summary from before the move, and each attachment's result, in the session.
  The next GET shows them once, so refreshing the results doesn't resubmit the form.
- Prev/Next Year navigation links on the change form, matched by path signature.

## ZIP export rules

`taxtracker/zip_export.py` builds the ZIPs and their `index.md`, apart from the admin views that serve them.

- Spaces in item titles become underscores in ZIP paths (`_safe_component`).
- Names that would clash in a folder, compared case-insensitively, get ` (2)`, ` (3)` and so on (`_unique_folder_paths`, `_dedupe_name`).
  For attachments, the suffix goes before the extension.
  That covers sibling items' folders, an item's attachments and its child folders, and `index.md` at the top.
  Items in a parent cycle keep `_folder_path`'s `…`-prefixed path, with only the last component suffixed.
- Items appear in the index only if they have attachments or notes.
- ATX headings in `item.notes` are re-levelled so the shallowest heading becomes `item_heading_level + 1` (`adjust_notes_headings`).
  Lines inside fenced code blocks (```` ``` ```` or `~~~`) are left alone, and don't count towards the shallowest level.
  Both the ZIP's `index.md` and the View Index action put an item's notes *after* its attachments.
  The action uses `build_fy_index_md`, which `_write_fy_to_zip` also uses.

## Archive import formats

`taxtracker/archives.py` dispatches on file extension:

- **`.har`** is a Fidelity HAR file.
  The import extracts PDFs embedded as base64 `fileContent` in JSON responses from `netbenefitsww.fidelity.com` activity URLs.
  `taxtracker/fidelity_har.py`'s `extract_pdfs_from_har` does the extraction, with no Django imports.
  The CLI's `extract-fidelity-pdfs` also uses it.
  It prints a warning through `on_skip` for each matching Fidelity entry it can't extract, which the archive import skips silently.
- **`.zip`** goes to `core/archives.py`'s `extract_pdfs_from_zip`, which is generic so other modules can reuse it.
  It extracts `.pdf` and `.PDF` files only.
  It reports these entries as skipped: non-PDF entries, and PDFs over `MAX_ZIP_PDF_MEMBER_BYTES` (20 MiB).
  It also skips PDFs past `MAX_ZIP_PDF_TOTAL_BYTES` (100 MiB in all), ones neither stored nor deflated, and ones whose data is corrupt.
  It raises `zipfile.BadZipFile`, which taxtracker turns into its `UnsupportedArchiveError`.

`core/archives.py`'s `select_importable_files` drops extracted files whose basename is already attached, or earlier in the same archive.
`ItemAdmin`'s import uses it, while `ReceivedDocumentAdmin`'s checks names per FY itself.
