# REST API

This describes the REST API at `/api/v1/`, its tokens and its registry of exposed models.
Read it before you add an endpoint, a model or a model field, as each new model and field needs an API decision.

Issue #46 adds a read-only REST API at `/api/v1/`, with [Django Ninja](https://django-ninja.dev/).
The issue chose it over DRF for three reasons.
Some data, such as the client IP record, isn't in the ORM.
Serializers wouldn't call the model rules in `clean()` and `save()`.
And strict mypy can check handwritten Pydantic schemas.

`api/main.py`'s `NinjaAPI` (URL namespace `api`) adds core's router at the root (`/api/v1/client-ips`).
It adds each module's router under its label, such as taxtracker's (`/api/v1/taxtracker/financial-years`).
The mailtracker router (`/api/v1/mailtracker/`) lists accounts, labels, mailing lists, messages, attachments, sync runs and Gmail connections.
It gets one account, message, sync run or Gmail connection.
An account's `sync_cursor` isn't exposed, as only the provider can make sense of it.
Nor is a mailing list's `name_received_at`, the sync's record of which message gave the list its name.
A Gmail connection's encrypted client secret and refresh token are in `SENSITIVE_FIELDS`, so no schema can include them.
`ninja` is in `INSTALLED_APPS` only for its static Swagger UI, at `/api/v1/docs`.
The schema is at `/api/v1/openapi.json`.
Both are for logged-in superusers only (`docs_decorator`).
`base_site.html` links the Swagger UI from the admin top bar for superusers, as "API Docs".
Each list endpoint returns `api/pagination.py`'s `Page` in a stable order.
That's `count` and `items`, Ninja's own pagination shape.
It takes `PageParams`' `limit` (1–1000, default 100) and `offset`.
`pagination.paginate()` builds that page from an ordered queryset.
A filter on a foreign key takes `pagination.ID`, which keeps it in SQLite's integer range so a huge value is a 422, not a 500.
Write endpoints are to be purpose-built and explicit, not generic CRUD.

## Reading tax, task and core records

Existing read tokens can read all these resources, including tax records and task notes.
Use GET on each collection below or append `/{id}` for one row by primary key.
The existing `taxtracker/financial-years/{year}` route uses the ending year instead.
Combine filters to narrow the results.
The count includes all matches before paging.

| Collection under `/api/v1/` | Optional filters | Order before the primary key |
| --- | --- | --- |
| `taxtracker/items` | `year`, `parent_id`, `status` | Ending year, order, title |
| `taxtracker/received-documents` | `year` | Newest date first, title |
| `taxtracker/attachments` | `year`, `item_id`, `received_document_id`, `file_type_id` | Title |
| `taxtracker/financial-year-status-history` | `year` | Latest transition first, highest ID first on ties |
| `tasktracker/task-types` | — | Name |
| `tasktracker/tasks` | `task_type_id`, `parent_id`, `status` | Order, title |
| `tasktracker/attachments` | `task_id`, `file_type_id` | Title |
| `file-types` | — | Short name |
| `mime-types` | `file_type_id`, `is_primary` | File type ID, MIME type |
| `file-extensions` | `file_type_id`, `is_primary` | File type ID, extension |

The `year` filter takes an ending year such as 2025, while `year_id` and `financial_year_id` in responses are primary keys.
A tax attachment takes its year from whichever parent it has, an item or a received document.
Tax and task attachments omit file content and internal storage references.
Items and tasks form flat lists with a null `parent_id` at each root.
Task links expose the stored `content_type_id` and `object_id` even if the target has gone away.
Content type IDs are local to the database.
`GET /api/v1/cloud-backup-status` isn't a list, as there's only one status.
It returns the last successful backup's time and size in bytes, both null if there's been none, and never creates the row.
The private storage key is in `SENSITIVE_FIELDS`.

## Authentication

Every endpoint takes `api_tokens.API_AUTH`, as the API serves what the admin shows superusers.
That accepts an `Authorization: Bearer` API token (`APITokenAuth`).
It also accepts a logged-in superuser's session (Ninja's `SessionAuthSuperUser`, which checks CSRF on unsafe methods).

An API token is a JWT signed with the session tokens' key.
Its claims are `iss`, `aud` (with the value `lifetracker-api`), `sub`, `jti`, `scope`, `iat` and `exp`.
`create_token` makes it, and records its `jti` in an `APIToken` row (core).
The row keeps the token's name, user, scope, expiry and revocation time, but never the token itself.
The scope is `read` or `read-write`.
It was there from the start, as adding scopes later would mean reissuing tokens.
`token_problem` checks the JWT, then that its row exists and isn't revoked.
It also checks that the row is for the `sub` user, and that the user is an active superuser.
Last, it checks that the row's scope, not the claim's, allows the method.
`read` allows only `GET`, `HEAD` and `OPTIONS`.
`APITokenAuth` leaves `request.user` alone, and the token's row is `request.auth`.
Otherwise `JWTCookieMiddleware` would give an API client a session cookie.

Core's `api_token` management command creates, lists and revokes tokens.
`create --user --name [--scope] [--days]` prints the token to stdout.
Its default for `--days` is `api_tokens.DEFAULT_DAYS`, 365.
`APITokenAdmin` (superuser-only) lists tokens and revokes the selected ones.
It has no change or delete, and its usual add page is off, as it has nowhere to show the token.
Instead its changelist links `create/` (URL name `admin:core_apitoken_create`, `create_view`).
That's a form (`APITokenCreateForm`: name, scope, days) that creates a token for the logged-in superuser.
It shows the token once, in the response to that POST rather than after a redirect, so it's never stored.
`admin_view`'s `never_cache` keeps caches from keeping it.

## Registry

`api/registry.py`'s `MODELS` gives every concrete model a decision, Django's and installed packages' included.
A model is either `Exposed` or `Excluded`.
`Exposed` names its read schema, and the fields that schema leaves out, each with why.
`Excluded` says why.
`SENSITIVE_FIELDS` lists the fields no schema may include.
`tests/api/test_registry.py` fails on a model or field with no decision, or on a sensitive field that's exposed.
So a new model or field needs an API decision in the PR that adds it.
Schemas are handwritten `ninja.Schema`s, not `ModelSchema`s, so a new field isn't exposed by accident.
A non-ORM endpoint checks its schema likewise.
For example, `tests/core/test_api.py` checks that `ClientIP`'s fields are `client_ip`'s columns.
