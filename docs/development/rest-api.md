# REST API

This describes the REST API at `/api/v1/`, its tokens and its registry of exposed models.
Read it before you add an endpoint, a model or a model field, as each new model and field needs an API decision.

Issue #46 adds a read-only REST API at `/api/v1/`, with [Django Ninja](https://django-ninja.dev/) (chosen over DRF in the issue: non-ORM data such as the client IP record, model rules in `clean()`/`save()` that serializers wouldn't call, and handwritten Pydantic schemas that strict mypy can check).
`api/main.py`'s `NinjaAPI` (URL namespace `api`) adds core's router at the root (`/api/v1/client-ips`) and each module's under its label (so far only taxtracker's, `/api/v1/taxtracker/financial-years`); `ninja` is in `INSTALLED_APPS` only for its static Swagger UI, at `/api/v1/docs` with the schema at `/api/v1/openapi.json`, both for logged-in superusers only (`docs_decorator`).
Each list endpoint returns `api/pagination.py`'s `Page` (`count` and `items`, Ninja's own pagination shape) in a stable order, with `PageParams`' `limit` (1–1000, default 100) and `offset`.
Write endpoints are to be purpose-built and explicit, not generic CRUD.
Every endpoint takes `api_tokens.API_AUTH`: an `Authorization: Bearer` API token (`APITokenAuth`) or a logged-in superuser's session (Ninja's `SessionAuthSuperUser`, which checks CSRF on unsafe methods), as the API serves what the admin shows superusers.
An API token is a JWT signed with the session tokens' key, with claims `iss`, `aud` `lifetracker-api`, `sub`, `jti`, `scope`, `iat` and `exp`, made by `create_token`, which records its `jti` in an `APIToken` row (core) with its name, user, scope (`read` or `read-write`, there from the start as adding scopes later would mean reissuing tokens), expiry and revocation time; the token itself is never stored.
`token_problem` checks the JWT, then that its row exists, isn't revoked, is for the `sub` user, whose user is an active superuser, and whose scope (the row's, not the claim's) allows the method (`read`: `GET`, `HEAD` and `OPTIONS` only).
`APITokenAuth` leaves `request.user` alone (the token's row is `request.auth`), as `JWTCookieMiddleware` would otherwise give an API client a session cookie.
Core's `api_token` management command creates (`create --user --name [--scope] [--days]`, default `api_tokens.DEFAULT_DAYS`, 365, printing the token to stdout), lists and revokes tokens.
`APITokenAdmin` (superuser-only) lists them and revokes the selected ones, with no change or delete, and its usual add page off, as it has nowhere to show the token.
Instead its changelist links `create/` (URL name `admin:core_apitoken_create`, `create_view`), a form (`APITokenCreateForm`: name, scope, days) that creates a token for the logged-in superuser and shows it once, in the response to that POST rather than after a redirect, so it's never stored; `admin_view`'s `never_cache` keeps caches from keeping it.
`api/registry.py`'s `MODELS` gives every concrete model, Django's and installed packages' included, either `Exposed` (its read schema, and the fields that schema leaves out, each with why) or `Excluded` (why), and `SENSITIVE_FIELDS` the fields no schema may include; `tests/api/test_registry.py` fails on a model or field with no decision or a sensitive field exposed, so a new model or field needs an API decision in the PR that adds it.
Schemas are handwritten `ninja.Schema`s, not `ModelSchema`s, so a new field isn't exposed by accident; a non-ORM endpoint checks its schema likewise (`tests/core/test_api.py` checks `ClientIP`'s fields are `client_ip`'s columns).
