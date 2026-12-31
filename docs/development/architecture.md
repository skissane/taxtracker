# Architecture

This describes the packages, the models, file storage, configuration and logging.
Read it before you add a module or model, or to find where something lives.

## Stack

The app uses Django 6.x, Python 3.14 and SQLite, with `uv` for package management.
`pyproject.toml`'s `[tool.uv] required-version` sets the oldest uv allowed, as older ones write `uv.lock` in an older format.
Three places pin one exact uv, so raise all three together.
They are the uv version of each `setup-uv` and `setup-uv-just` step in the workflows, and the `ghcr.io/astral-sh/uv` image tag in the `Dockerfile`.
`just check-pins` fails if they differ.

## Package layout

`src/lifetracker/` is the Django project (settings, urls).
It contains four apps, and two packages that aren't apps:

- `src/lifetracker/core/` (label `core`) is generic infrastructure that any future module can reuse.
  It's listed in more detail below.
- `src/lifetracker/taxtracker/` (label `taxtracker`) is the tax-tracking module.
  It has `FinancialYear`, `Item` and `Attachment`, archive import, their admin views and templates, and its REST API endpoints (`taxtracker/api.py`).
  This was the original module.
  More modules, such as banking, portfolio or insurance, may be added as siblings of `taxtracker` under `lifetracker` in future.
- `src/lifetracker/tasktracker/` (label `tasktracker`) is the task-tracking module.
  Its REST API endpoints live in `tasktracker/api.py`.
  It has `TaskType`, `Task` and `TaskAttachment`, with plain admin views and no custom templates.
- `src/lifetracker/mailtracker/` (label `mailtracker`) is the mail-tracking module (issue #448).
  It keeps the metadata of mail messages, but not their bodies, in `MailAccount`, `MailLabel`, `MailingList`, `MailMessage` and `MailAttachment`.
  It has admin views, the Sync now page's templates, and its REST API endpoints (`mailtracker/api.py`).
  `GmailConnection` and `mailtracker/gmail.py` connect an account to Gmail with OAuth (see [Gmail connection](#gmail-connection)).
  `mailtracker/sync.py` and `mailtracker/gmail_sync.py` sync its messages from Gmail (see [Mail sync](#mail-sync)).
- `src/lifetracker/api/` is not an app, but holds the REST API (see [REST API](rest-api.md)).
  `api/main.py` has its `NinjaAPI`, which adds each module's router.
  `api/pagination.py` has the page shape its lists share.
  `api/registry.py` is the registry of what it exposes of each model.
- `src/lifetracker/cli/` holds standalone `click`-based command-line utilities, unrelated to the Django app.
  They're `.eml`, HAR and ZIP extraction and conversion helpers.
  It's not a Django app, and not in `INSTALLED_APPS`.
  Its `fly-api` command wraps `core/fly_api.py`, and `process-dates` uses `taxtracker/financial_year.py`.
  `extract-fidelity-pdfs` uses `taxtracker/fidelity_har.py`.
  Those are its only imports from the app packages, and none needs Django.
  It's run as the `lifetracker-cli` console script, e.g. `uv run lifetracker-cli extract-eml <file> <out.zip>`.
  That's an entry point (`[project.scripts]` in `pyproject.toml`) that `uv sync` generates from the editable-installed `lifetracker` package.

`core` holds:

- the file-type registry (`FileType`, `MimeType` and `FileExtension`);
- DB-backed file storage (`DBStoredFile` and `DatabaseStorage`) and the file-serving admin view;
- shared attachment fields and behaviour (`core/attachments.py`'s abstract `AttachmentBase` model), which autofills the date and file type from the filename and cleans up stored files on delete;
- `FlexibleDateField` (`core/forms.py`);
- ZIP-of-PDFs archive import and duplicate-filename skipping (`core/archives.py`, see [Archive import formats](admin.md#archive-import-formats));
- shared tree fields and behaviour for self-referential models (`core/trees.py`'s abstract `TreeNode` model, described below);
- whole-database backups, both DB download and cloud backup (`core/backup.py`, with `CloudBackupStatus`);
- the idle watchdog (`core/idle_watchdog.py`) and the uptime log it writes (`core/uptime_log.py`), both described in [Deployment](deployment.md);
- the client IP record (`core/client_ips.py`) and its IPs' locations (`core/ip_location.py`), both described in [Client IPs](client-ips.md);
- the SQLite helpers those share (`core/sqlite_helpers.py`);
- encryption of secrets stored in the database (`core/encryption.py`), with its key file (see [Secret key and configuration](#secret-key-and-configuration));
- the JWT cookie for the authenticating front proxy, and that proxy's config (`core/jwt_auth.py`, `core/auth_whitelist.py` and `core/envoy_config.py`, see [Auth front layer](auth.md));
- REST API tokens and the API's authentication (`core/api_tokens.py`, with `APIToken`), and the API's core endpoints (`core/api.py`, see [REST API](rest-api.md));
- a client for the Fly Machines API over the Machine's `/.fly/api` socket (`core/fly_api.py`, with no Django imports, see [Deployment](deployment.md));
- `core/static/core/admin_pages.css` for custom admin pages.

`TreeNode` gives the `title`, `status`, `notes` and `order` fields, the pending/done status choices and `is_done`.
Each subclass declares its own `parent` foreign key, as django-stubs would type one declared on `TreeNode` as a `TreeNode`.
It builds the `A > B > C` path for `__str__` and `get_folder_path()`, and detects parent cycles for `clean()`.
Its `prefetch_ancestors()` loads many nodes' ancestors in one query per tree level.
`core/tree_admin.py` uses that for changelists, and for `parent` list filters, which offer only the nodes that are some row's parent.

`taxtracker` and `tasktracker` depend on `core`, through their attachments' `file_type` FK and `DatabaseStorage`.
`mailtracker` depends on `core` only for `core/encryption.py`, and `core/idle_watchdog.py`'s `record_request()`.
`core` depends on none of the modules, and they don't depend on each other.

## Models

- **`FinancialYear`** (taxtracker) is an Australian FY ending 30 June of `year`.
  For example, `year=2024` is 1 Jul 2023 to 30 Jun 2024.
  `taxtracker/financial_year.py`'s `financial_year_for_date` gives a date's `year`, so use it rather than repeating the 1 July rule.
  It has no Django imports, so the CLI uses it too.
  The default lodgement date is 31 Oct, which can be overridden.
- **`Item`** (taxtracker) is a tax checklist item, in a tree through its self-referential `parent`.
  Child items always inherit their parent's `year_id`, enforced in both `clean()` and `save()`.
  An item's year can change when a root's year is edited, or when the item is re-parented under another year's item.
  Either way, `save()` moves all its descendants to the new year too.
  Its tree behaviour (path, status, cycle check) comes from `core.trees.TreeNode`, shared with `Task`.
- **`FileType`**, **`MimeType`** and **`FileExtension`** (core) are the file type registry.
  Each `FileType` must have exactly one primary MIME type and one primary extension, as `_AtLeastOnePrimaryFormSet` enforces.
- **`DBStoredFile`** (core) is a raw binary storage row, managed by `DatabaseStorage`.
- **`Attachment`** (taxtracker) is a file attached to exactly one `Item` or `ReceivedDocument`.
  Its `title`, `date`, `notes` and `file` fields come from `core.attachments.AttachmentBase`, and its `file_type` is its own.
  On `save()`, `AttachmentBase` fills in a blank `title` from the filename.
  It fills in `file_type` by extension lookup (`file_type_for_filename`).
  It fills in `date` from an ISO or compact date in the filename (`extract_date_from_filename`).
- **`ReceivedDocument`** (taxtracker) is a document received back from the tax agent or office for a `FinancialYear`, with its own attachments.
- **`CloudBackupStatus`** (core) is a single row (`CLOUD_BACKUP_STATUS_PK`) recording the last successful cloud backup.
  It holds that backup's time, S3 object key and size in bytes.
  It moved from taxtracker, as core's `0002` creates its table, and taxtracker's `0004` copies the row across and drops the old one (and the reverse).
- **`APIToken`** (core) is a REST API token's record, with its `jti`, user, name, scope, expiry and revocation time (see [REST API](rest-api.md)).
- **`AppIcon`** (core) is a single row (`APP_ICON_PK`) holding the uploaded app icon, a `DatabaseStorage` file, with its size and SHA-256.
  No row means the default icon (see [Admin site](admin.md#admin-site)).
- **`TaskType`** (tasktracker) is a kind of task, which can be restricted to linking to one model (`content_type`).
  The built-in "Generic" type (`TaskType.GENERIC_PK`, created by a data migration) is the default.
  It can't be renamed, linked to a model or deleted.
- **`Task`** (tasktracker) is a pending or done task, in a tree through its self-referential `parent`.
  It can link to one object through a generic FK (`content_type` and `object_id`).
  `clean()` allows only a link to its task type's model, and rejects parent cycles through `TreeNode`, as for `Item`.
  `clean()` also rejects a link to an object that doesn't exist.
  Deleting the linked object leaves the link dangling, and the admin shows it as "(missing: …)".
  So the task must be relinked or unlinked before it can be saved again.
  On a task, the admin offers only the content types that some task type allows.
  On a task type, it offers only this project's own models, plus any that a task type already uses.
- **`TaskAttachment`** (tasktracker) is a file attached to a `Task`, stored with `DatabaseStorage`.
  It subclasses the same `AttachmentBase` as `Attachment`.
  Its admin form (`TaskAttachmentForm`) uses the same `core.forms.FlexibleDateField`.

- **`MailAccount`** (mailtracker) is a mailbox whose messages' metadata is synced, with its provider and how many days back a sync looks (`lookback_days`).
  Gmail is the only provider so far.
  The mailtracker models hold only provider-neutral fields, so another provider can be added without migrating them.
  Each provider's connection details are to go in a model of its own, one-to-one with `MailAccount`.
- **`MailLabel`** (mailtracker) is whatever a provider groups mail by, such as a Gmail label, an IMAP folder or a Microsoft category.
  Its `label_id` is unique within its account.
  Its admin is read-only, and links each label's message count to its messages.
  It also shows when the label's latest message was received.
  Both count `gone` messages.
  Its "has messages" filter hides labels with no messages unless asked, as its default is "Yes" and it has its own "All".
- **`MailingList`** (mailtracker) is a mailing list, as messages' RFC 2919 `List-Id` headers name it (issue #459).
  It isn't per account, as one list id means the same list in any mailbox.
  `list_id` is the identifier inside the header's angle brackets, without whitespace and casefolded, so `<Bar>` and `<bar>` are one list.
  A header with no angle brackets is taken whole.
  `name` is the display phrase of the latest message that has one, by `received_at`, as a list's phrase can change or be dropped.
  `mailing_lists.mailing_list_for()` parses a header, and stores the list or updates its name.
  Its admin works like `MailLabel`'s, with the same message count, latest message and "has messages" filter.
- **`MailMessage`** (mailtracker) is one message's headers and flags, with its labels (many-to-many).
  Its `provider_message_id` is unique within its account.
  `to`, `cc` and `bcc` are JSON lists of `{name, address}`.
  `received_at` is the provider's own arrival time, and `gone` marks a message no longer seen inside the sync window.
  It keeps the `List-Id` header (decoded, like the subject), with its `mailing_list`, and the raw `List-Unsubscribe` header, which isn't linked to the list.
  Its admin can filter for messages on no list, on any list, or on one list.
  Its admin is read-only, as only syncing writes messages.
  Its page links to the message in Gmail's web UI, by the API's message id, which Gmail still accepts in `#all/` URLs though that isn't documented.
- **`MailAttachment`** (mailtracker) is an attachment's filename, MIME type and size, but not its content.
- **`MailSyncRun`** (mailtracker) is one sync of an account: its kind (full or incremental), status, times and heartbeat.
  It also holds its counts of messages fetched, new, updated and gone, and the provider's quota units it used.
  A constraint allows one running run per account.
  Its admin is read-only, and a running run's page reloads itself every few seconds.
- **`GmailConnection`** (mailtracker) is one-to-one with a Gmail `MailAccount`.
  It holds the account's OAuth client, and the refresh token the owner granted.
  The client ID and Google Cloud project ID are plain text, but the client secret and refresh token are encrypted.
  They're read only through its `client_secret()` and `refresh_token()` methods.
  `needs_reconnect` is set when Google refuses the refresh token.

### Gmail connection

Each mailbox has its own Google Cloud project in Personal mode, with a Web application OAuth client.
The account's admin page has the client's fields as an inline, typed or from its downloaded `client_secret_<client id>.json`.
The client secret field is write-only.
A new client ID needs its own secret, and drops the stored refresh token.
Saving a new client ID or secret has `gmail.check_client()` check it with Google, with no user, and the form fails if Google rejects it or can't be asked.
Google's OAuth clients have no client credentials grant, so it asks for a made-up refresh token.
Google answers `invalid_client` for a wrong client, and otherwise `invalid_grant` for the token, which isn't documented but is widely relied on.
The inline's **Connect** button (`gmail_connect_view`) sends the owner to Google with PKCE, `access_type=offline` and `prompt=consent`.
It keeps the `state` and code verifier in the session.
Google sends the owner back to `/admin/mailtracker/mailaccount/gmail/callback/` (`gmail_callback_view`), one URL for every account.
That's a top-level GET from a logged-in browser, so the SameSite=Lax JWT cookie gets it past Envoy.
The callback checks the `state`, swaps the code for a refresh token, and checks that the mailbox's address is the account's.
`mailtracker/gmail.py` calls Google's endpoints with `requests`, as `google-auth-oauthlib` has no type hints.
Its `access_token()` is for a sync, which gets a new access token each time, as they're never stored.
An `invalid_grant` there sets `needs_reconnect`, which the account's list and page show as "Needs reconnecting".

### Mail sync

The account page's **Sync now** button (`sync_view`) asks whether to sync in full and how many days back, defaulting to the account's `lookback_days`.
It then starts the sync in the background with `mailtracker/sync_runs.py`'s `start()`, and redirects to the new `MailSyncRun`'s page.
If the account is already syncing, it redirects to that run instead.
The account page lists the account's five latest runs.

`start()` runs the sync in a daemon thread of the gunicorn worker, as a full sync can take minutes.
A second thread sets the run's `heartbeat_at` every 10 seconds, and touches the idle watchdog's request file, so the Machine isn't stopped mid-sync.
A run killed with its process, such as by a deploy, stops beating.
After 2 minutes without a heartbeat it shows as stopped, and the account's next `start()` or Sync now page marks it failed, setting `last_sync_error`.

`mailtracker/sync.py` is the provider-neutral engine, and `mailtracker/gmail_sync.py`'s `GmailAdapter` reads Gmail for it.
The adapter is a `MailAdapter` protocol that only reads, returning the engine's dataclasses.
So another provider needs its own adapter and connection model, and `sync_view` to pick them for its accounts, but no change to the engine.
A full sync checks every message the adapter lists as received in the run's window.
An incremental sync asks the adapter what changed since the account's `sync_cursor`, which the last successful sync stored.
It falls back to a full sync of `lookback_days` when there's no cursor, or the provider has expired it.
It stores newly added messages, updates stored ones that changed, and ignores changes to messages it never stored.

The engine fetches and writes 100 messages at a time, each batch in its own transaction, updating the run's progress.
It calls the adapter outside its transactions, so the database isn't locked while the provider is slow.
It refreshes the labels, deleting those the provider no longer has, and stores new messages with their attachments.
It updates the read status, labels and mailing list headers of messages it already has.
Only once every batch is done does it mark messages `gone`, store the new cursor and set `last_synced_at`.
A full sync marks those in the window that the provider no longer lists.
An incremental one marks those the provider deleted or now leaves out, such as ones moved to the trash.
A failed sync keeps the batches it wrote, and records why on the run and in `last_sync_error`.
It keeps the old cursor, so the next sync checks the same changes again.
`gmail.access_token()` also writes, setting `needs_reconnect` when Google refuses the refresh token.
`sync.set_labels()` refuses a label of another account, as the many-to-many can't.

The Gmail adapter lists ids with `q=after:<cutoff> -in:drafts`, which leaves out spam and trash too, and skips any message labelled `DRAFT`, `SPAM` or `TRASH`.
It fetches new messages with `format=metadata`, and again with `format=full` when their type is `multipart/mixed`, for the attachments' names, types and sizes.
It fetches messages already stored with `format=metadata` too, but only for the `List-Id` and `List-Unsubscribe` headers.
That costs the same 20 units as `format=minimal`, so a full sync fills in those headers on the stored messages in its window.
A longer lookback on the Sync now page reaches older ones.
For an incremental sync, it reads `history.list` from the cursor, which is the mailbox's `historyId`, and treats a 404 there as an expired cursor.
It fetches messages in batch requests of 50.

Gmail allows each user 6,000 quota units a minute, and a message costs 20 units, or 60 with `format=full`.
So the adapter's `_Quota` paces requests to at most 5,000 units in any minute.
It counts the units each request costs, and waits until a request fits in the last minute's budget.
The adapter retries a 429, 500, 502, 503 or 504 with exponential backoff, waiting up to 64 seconds at a time, over three minutes in all.
It retries a 403 the same way when its reason is `rateLimitExceeded`, `userRateLimitExceeded` or `quotaExceeded`, or its status is `RESOURCE_EXHAUSTED`.
A run records the units used, and the time spent waiting, for quota and after errors.

## File storage

All uploaded attachments are stored in the SQLite database, not on disk.
A model's row can have a `DatabaseStorage` `FileField`.
When such a row is deleted, `core.attachments.delete_stored_files` deletes its `DBStoredFile` too.
It's a `post_delete` receiver that `CoreConfig.ready()` connects to each such model.
It isn't connected to every sender, as that would turn off fast bulk deletes everywhere.
So cascades and `QuerySet.delete()` (e.g. the admin's "Delete selected") clean up as well, which a `delete()` override wouldn't.

Rows deleted before that receiver existed left their `DBStoredFile`s behind.
Core's `purge_orphaned_files` management command reports those that no such field on any model refers to, with their count and total size.
It deletes them only with `--delete`.
It finds them with `core.attachments.orphaned_stored_file_pks`, which finds the fields through `database_storage_file_fields`, so core needn't know the modules.

`DatabaseStorage` (in `core/models.py`) is a custom Django storage backend that writes file content to `DBStoredFile` rows.
Storage paths have the form `db/<pk>/<filename>`.
`get_available_name` shortens a long filename, keeping its extension.
Then the whole path fits the `FileField`'s `max_length`, even with the longest `BigAutoField` pk of 19 digits.
So with the default of 100, a filename keeps at most 77 characters.

Files are served through `DBStoredFileAdmin.serve_file_view` at `/admin/core/dbstoredfile/file/<pk>/`.
A superuser can open any file.
Anyone else needs view permission on a row of a registered model whose `DatabaseStorage` field holds `db/<pk>/...`.
That's the model admin's `has_view_permission`.
So orphaned files, and those of unregistered models such as `AppIcon`, are superuser-only (issue #148).
It guesses the type from the filename.
It falls back to `application/octet-stream` if it can't, or if the name gives an encoding such as `.gz`.
It shows only `INLINE_CONTENT_TYPES` inline, which are PDF, common raster images and plain text.
Anything else, HTML and SVG included, is sent as an `attachment` download.
So an attached file can't run script on the admin origin with the viewer's session (issue #140).
Every response has `X-Content-Type-Options: nosniff`.
All but PDFs also get `Content-Security-Policy: sandbox; default-src 'none'`.
PDFs are left out, as browsers' built-in PDF viewers won't run in a sandboxed document.

## Secret key and configuration

The Django `SECRET_KEY` is stored in `~/.config/lifetracker/secret_key`, which is generated on first run.
`LIFETRACKER_SECRET_KEY_FILE` overrides that.
On first run under the new config location, a key from the pre-rename `~/.config/taxtracker/secret_key` is copied forward if it exists.
That way existing sessions and logins survive.
The JWT key pair (see [Auth front layer](auth.md)) lives there too.
So does `encryption_key`, the Fernet key for secrets stored in the database (`core/encryption.py`), created on first use.
`LIFETRACKER_ENCRYPTION_KEY_FILE` overrides its path.
A DB download or cloud backup then holds only those secrets' ciphertext.
A database restored without the key loads, but its Gmail accounts need their client secret entered again and reconnecting.
The key's directory is `settings.LIFETRACKER_CONFIG_DIR`.
That's `$LIFETRACKER_CONFIG_DIR` if set, else `$LIFETRACKER_DATA_DIR` if set (the Docker image sets it to `/data`), else `~/.config/lifetracker`.
The legacy key is only copied for the `~/.config` default.
`LIFETRACKER_DATA_DIR` also moves the database to `$LIFETRACKER_DATA_DIR/db.sqlite3`, which `LIFETRACKER_DB_PATH` overrides.
The `ensure_superuser` command can take an initial admin password from `$LIFETRACKER_INITIAL_ADMIN_PASSWORD`, if that isn't blank.
Otherwise it reads `initial_admin_password` in the config directory, which `LIFETRACKER_INITIAL_ADMIN_PASSWORD_FILE` overrides.
It's only used when creating the user, and never printed.

`run.sh` loads a `.env` file from the repo root, if there is one, by exporting `UV_ENV_FILE=.env`.
So every `uv run` it makes sees the same variables.
It skips that if `UV_ENV_FILE` is already set.
uv parses the file as dotenv, not shell, so it isn't executed.
Variables already set in the shell override the file.
A missing file is a hard error in uv, hence the existence check.
For ad-hoc commands outside `run.sh`, use `UV_ENV_FILE=.env uv run python manage.py ...`.
`.env` and `.env.*` are gitignored.
Its main use is holding the cloud backup's `LIFETRACKER_BACKUP_S3_*` credentials, so they don't have to be exported in every shell.
`just docker-run` also passes it to the container with `--env-file`.
Docker keeps quotes as part of the value, though uv strips them, so values in `.env` should be unquoted.
The recipe's own `-e` flags override the file.

## Logging

`settings.LOGGING` sends the `django` and `lifetracker` loggers (INFO and up) to one stderr `StreamHandler`, whatever `DEBUG` is.
So production 500s' tracebacks and the app's own `logging` calls reach the container log and `fly logs`.
Django's default config prints only while `DEBUG` is on, and otherwise mails `ADMINS`, which is unset here.
Get module loggers with `logging.getLogger(__name__)`, so they fall under `lifetracker`.
Lines are `<asctime> <LEVEL> <logger>: <message>`.
`LIFETRACKER_LOG_TIMESTAMPS=0` drops the timestamp, and `fly.toml` sets it, as Fly stamps each line itself.
Configuring `django` resets Django's default `django.server` logger, `runserver`'s coloured request log.
So `LOGGING` also re-declares it as Django's defaults do, with its own `ServerFormatter` handler and `propagate: False`.

Gunicorn's access log (`--access-logfile -` in `docker-entrypoint.sh`) is separate.
`lifetracker/gunicorn_conf.py` sets its `access_log_format` to gunicorn's default with `%({fly-client-ip}i)s` in front.
That's the client's IP as Fly Proxy sets it in the `Fly-Client-IP` header, or `-` without it, e.g. locally.
The default's own `%(h)s` is the connection's peer.
In the container that's always Envoy, `127.0.0.1` (see [Deployment](deployment.md)).
Gunicorn never takes it from `X-Forwarded-For`, and `forwarded_allow_ips` only affects the scheme.
Django's `REMOTE_ADDR` is `127.0.0.1` too, but nothing reads it yet, so nothing rewrites it from `Fly-Client-IP`.

Envoy passes `Fly-Client-IP` through untouched.
Its own access log starts each line with `envoy: ` and the same client IP.
It doesn't duplicate gunicorn's, as it covers only two kinds of request.
The first is those with a response flag, which Envoy answered itself or failed to pass on, such as `UF` when gunicorn refused the connection.
The second is those that `jwt_authn` turned away, which set no flag.
They're found by the `jwt_failure` key that its `failed_status_in_metadata` writes, and the reason is in `%RESPONSE_CODE_DETAILS%`.
Envoy also logs every request as JSON to a file, for the client IP record (see [Client IPs](client-ips.md)).

## Legacy index names

Databases created before the `lifetracker`/`core`/`taxtracker` split were upgraded in place, by renaming their `tracker_*` tables.
A since-removed `upgrade_legacy_db` command did that.
SQLite's `ALTER TABLE ... RENAME TO` has no equivalent for indexes.
So such a database keeps index names like `tracker_item_parent_id_d6e76dee` on the renamed `taxtracker_item` table.
They don't match what a fresh install would generate.
This is cosmetic only, as Django never looks up indexes by name at runtime, so do not "fix" it.
