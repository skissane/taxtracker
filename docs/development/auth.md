# Auth front layer

This describes the Envoy proxy in front of gunicorn and the JWT cookie Django issues for it.
Read it before you change login, sessions, the whitelist, `envoy/envoy.yaml` or `core/jwt_auth.py`.

Issue #176 puts an authenticating proxy (Envoy) in front of gunicorn.
It rejects any request without a valid Django-issued JWT, except for a small whitelist.
Envoy is in the container (#178, see [Deployment](deployment.md)), Django issues the JWT (#177) and Envoy checks it (#179).

## The JWT cookie

`core/jwt_auth.py`'s `JWTCookieMiddleware` sets the `lifetracker_jwt` cookie on any response to a logged-in session.
So password and Google SSO logins are both covered.
The cookie is HttpOnly and SameSite=Lax, with path `/`, and is Secure with a `max_age` like the session cookie's.
The middleware deletes the cookie from a response to a request that sent one without a logged-in session.
It sits after `AuthenticationMiddleware` and before `MessageMiddleware` in `MIDDLEWARE`.
So its response handling comes after anything else that can change the session.

The token is EdDSA (Ed25519, with PyJWT), with these claims:

- `iss`, which is `lifetracker`;
- `aud`, which is `lifetracker-web`;
- `sub`, the user's pk;
- `sid`, from `session_id_claim()`, a SHA-256 `salted_hmac` of the session key, so the cookie doesn't reveal the key;
- `iat` and `jti`;
- `exp`, equal to `request.session.get_expiry_date()`.

REST API tokens have an audience of their own, `lifetracker-api`, and any future MCP clients' tokens are to get theirs.
So neither kind can stand in for the other.
Django moves a session's expiry forward only when it saves the session.
So the token is re-issued whenever the session is modified, or its user changes, and it never expires before the session does.
Logging in modifies the session, as it cycles the session key.
With `SESSION_SAVE_EVERY_REQUEST`, every request does.

On every request, `token_problem()` checks the JWT cookie of a logged-in session that has been given a token.
It checks the signature against the current key, then `exp`, `iss` and `aud`.
It also checks that `sub` and `sid` match the session.
A missing or failing cookie logs the session out, with a warning naming the reason, so the admin sends it to the login page.
This binds the token to the session even if the proxy is bypassed.
It covers whitelisted requests too, unlike the issue's sketch.
The admin redirects a logged-in visitor from the login page to the index.
So a session that the proxy rejects but Django kept would loop between them.

The session stores only `{"sub"}` under `jwt_auth.SESSION_KEY`, recording that it's been given a token.
It never stores the token or its hash, because the session is saved whole and the last writer wins.
With stored hashes, two overlapping requests that both re-issue could leave the browser holding a token the session no longer knew.
The first version of #196 did that.
Now every token issued for the session stays valid until its `exp`.
A session with no `SESSION_KEY` record (e.g. from before this existed) isn't checked, and gets a token on that request.
So deploying this logs no one out.
No token is issued on a 500, as `SessionMiddleware` wouldn't save the session.

## The signing key

Nothing rotates the signing key.
A new one appears only if the private key file is missing at startup.
Then every existing token fails its signature check, which logs every session out once.
The private key is created on first use by `signing_key()`, which caches it per process.
It's linked into place, so concurrent workers can't overwrite each other's.
It goes in `LIFETRACKER_JWT_PRIVATE_KEY_FILE`, by default `jwt_private_key.pem` in the config directory, with mode 0600.
The public key is written for the proxy as a one-key JWKS, whose `kid` is its RFC 7638 thumbprint.
It goes in `LIFETRACKER_JWT_JWKS_FILE`, by default `jwt_jwks.json` in the same directory, with mode 0644.
The JWKS is only rewritten if its contents differ, so a read-only config directory works once both files exist.
Core's `ensure_jwt_key` command creates them.
`run.sh` runs it after `ensure_superuser`, and so does `docker-entrypoint.sh` when it's given arguments.
Without arguments, the entrypoint's `envoy_config` does the same.
`just docker-run` runs it on the host, as the container's `/config` is read-only.

## The whitelist

`core/auth_whitelist.py`'s `auth_whitelist()` is the one list of requests that need no login, for the proxy.
It names the admin login (GET/HEAD/POST), logout (POST), and the Google SSO start and callback (GET/HEAD).
Those are by exact path, from `reverse()`.
It also has everything under `STATIC_URL` (GET/HEAD), which WhiteNoise serves before the middleware anyway.
And it has the health check `/healthz/`, the web app manifest `/manifest.webmanifest` and the uploaded app icon `/app-icon.png`, all GET/HEAD.
The `auth_whitelist` command prints the list as JSON.

## Envoy's config

Envoy's config, `envoy/envoy.yaml`, is a template that `core/envoy_config.py`'s `render()` fills in.
Core's `envoy_config` command does that, and `docker-entrypoint.sh` runs it before starting Envoy.
Each `@NAME@` placeholder becomes a JSON value, which is valid YAML, so nothing needs escaping.
An unknown placeholder is an error.
Besides the listen address and gunicorn's port, it fills in several values from Django:

- the JWT's issuer, audience and cookie name (`jwt_auth`'s constants);
- the JWKS path (`LIFETRACKER_JWT_JWKS_FILE`);
- the login redirect (`reverse("admin:login")`);
- `jwt_rules()`, which are `jwt_authn`'s rules.

There's one rule per whitelist entry and method, matching the exact `:method` header and the `path` or `prefix`, and needing no JWT.
Then the REST API's `prefix: "/api/"` (`api_tokens.API_PATH_PREFIX`) requires the `django` provider.
Its `provider_and_audiences` adds the API tokens' audience.
Last, `prefix: "/"` requires the `django` provider with only its own audience, so an API token gets a 403 there.
That's the route's own match, so every request that reaches gunicorn matched a rule.
So the whitelist can't drift between Django and Envoy.

It's one provider with per-rule audiences, rather than a provider per audience, because of how `jwt_authn` records `jwt_failure`.
It records a missing token only when there's a single provider.
And under `requires_any` it records a failure from one provider even when another succeeds.
The client IP record relies on both.
The `envoy_config` command also calls `signing_key()`, so the JWKS exists before Envoy reads it.
Envoy reads it only at startup (`local_jwks` `filename`).

The provider takes the token from the `lifetracker_jwt` cookie or from `Authorization: Bearer`, with `forward: true`.
It checks its signature, `exp` (with `jwt_authn`'s default of 60 seconds' leeway), `iss` and `aud`.
It doesn't check `sub` or `sid`, which only Django can check.
Any invalid token fails the request, even with a valid one in the other place.
Of duplicate cookies, Envoy checks only the first.
Django uses the last, and logs out a session whose cookie doesn't match.
A whitelisted request's token isn't checked at all, so a stale cookie can't keep anyone from the login page.

The connection manager normalises the path before the filters and the route see it, and gunicorn gets the result.
`normalize_path` removes dot segments (including `%2e`), decodes percent-encoded unreserved characters, and turns a `\` into `/`.
`merge_slashes` merges repeated slashes.
`path_with_escaped_slashes_action: REJECT_REQUEST` gives a 400 for `%2F` or `%5C`, which Django would decode into a separator.
So no spelling of a path matches a whitelist entry but reaches a different view.

`jwt_authn` answers a missing or invalid token with a 401, or a 403 for a token with the wrong audience.
`local_reply_config` turns either into a 302 to `/admin/login/?next=<path and query>`, as Django's admin redirects.
A request with an `Authorization` header isn't from a browser, so it keeps the 401 or 403.
Local reply mappers only apply to replies Envoy generates itself, never gunicorn's.
Envoy's formatters can't percent-encode, so a Lua filter before `jwt_authn` encodes the `:path`.
It encodes all but unreserved characters and `/`, like `redirect_to_login`.
It puts the result in the `lifetracker` dynamic metadata's `next`.
The redirect's `Location` reads it with `%DYNAMIC_METADATA(lifetracker:next)%`.

## Tests

`tests/core/test_envoy.py` unit-tests `render()` and the command.
Its `EnvoyAuthTests` runs the real Envoy with the rendered config, in front of a fake upstream that echoes each request.
It sends requests with no JWT, invalid JWTs and valid ones, both in the cookie and in `Authorization`.
The invalid ones are garbage, expired, unsigned, or have the wrong audience, issuer or key.
It also sends API tokens under `/api/` and elsewhere, every whitelist entry, and other methods on whitelisted paths.
It tries near-misses, and normalisation tricks such as `..`, `%2e%2e`, `//`, `\`, `%2F` and `%5C`.

It runs the `envoy` binary at `$LIFETRACKER_ENVOY` if that's set.
Otherwise it runs the Envoy image the `Dockerfile` names, from its `FROM envoyproxy/envoy:... AS envoy` line, so there's no drift.
It pulls the image first if it's missing.
It uses `docker run --network host`, so `127.0.0.1` is the same inside the container and out, on Linux and macOS alike.
The test's temporary directory, with the config and JWKS, is mounted read-only at the same path.
Envoy runs as the test's own UID and GID, so it can read that directory.
On macOS that needs Docker Desktop's host networking (Settings → Resources → Network, 4.34 or later).
Without it Envoy never answers, and the test says to check that setting.
It waits for a request to get through to the upstream, rather than just for the port to open.
Afterwards it removes the container with `docker rm -f`.
It's skipped without Docker, when there's no `docker` command or `docker info` fails.
That's unless `LIFETRACKER_REQUIRE_ENVOY` is set, as the `test` and `coverage` jobs' test steps set it.

`just docker-smoke` checks the built image's Envoy.
`/healthz/` must answer without a login.
A request for a page that doesn't exist must get Envoy's redirect, where Django would give a 404.
`tests/conftest.py` has an autouse fixture that points both key file settings at a per-process temporary directory.
So tests never write keys to the real config directory.
