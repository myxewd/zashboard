# zashd — zashboard backend

Python service implementing the server side of zashboard's **truth / URL mode**:

- stores the single global dashboard configuration in PostgreSQL (settings, backend instances,
  `activeUuid`, revision) and exposes `GET/PUT /config` with ETag / If-Match concurrency;
- authenticates users against Keycloak via OpenID Connect Authorization Code + PKCE (S256) and
  enforces two roles derived from the ID-token `groups` claim (`allowed-grp` = writer,
  `readonly-grp` = reader);
- reverse-proxies the mihomo controller API (HTTP streaming + WebSocket) with the server-held
  token injected upstream;
- proxies remote images with SSRF/content/size protections and an optional disk cache;
- serves `/healthz` and `/readyz`.

Routes are root-relative (`/auth/*`, `/config`, `/clash/*`, `/image`, `/healthz`, `/readyz`).
In the recommended deployment Caddy strips the external `/api` prefix before forwarding to
zashd. `server.public-url` is the browser-visible API base (e.g.
`https://clash.lab.coxre.net/api`) and is used for the OIDC redirect URI, cookie path and
origin checks — never derived from `Host` / `X-Forwarded-*`.

The confirmed design is in [`docs/zashd-design.md`](../docs/zashd-design.md).

## Quick start

Requires Python 3.11+ (tested with 3.12.10). From `server/`:

```sh
python -m venv .venv
# Windows: .venv\\Scripts\\python.exe   |   POSIX: .venv/bin/python
.venv/bin/python -m pip install -r requirements.txt   # runtime-only, pinned
# for development / tests instead: .venv/bin/python -m pip install -e ".[test]"

cp config.example.yaml config.yaml
# edit config.yaml: public-url, allowed-origins, Keycloak issuer/client, group paths, DB
export ZASHD_DATABASE_URL='postgresql+psycopg://zashd:zashd@localhost:5432/zashd'
export ZASHD_OIDC_CLIENT_SECRET='...'
# optional: export ZASHD_OIDC_TRANSACTION_SECRET='...'   (empty => derived from client secret)

./entrypoint.sh                                           # migrate + start on server.listen (default 0.0.0.0:8787)
```

Secrets are only injected through environment variables referenced as `${NAME}` (or
`${NAME:-default}`) in `config.yaml`. Never commit `config.yaml` (it is in
`server/.gitignore`).

`requirements.txt` pins the runtime versions validated with this code; `pyproject.toml` remains
the source for package metadata and the `test` extra (`pytest`, `pytest-asyncio`, ...).

### Entrypoint (bare host / process manager)

`server/entrypoint.sh` is the ordinary non-Docker entrypoint; `server/docker-entrypoint.sh` is
the container wrapper around the same steps. It can be invoked from any directory and switches
to `server/` first.

- **Interpreter:** `ZASHD_PYTHON` when set, otherwise an active `$VIRTUAL_ENV`, then
  `server/.venv` (`.venv/bin/python` or `.venv/Scripts/python.exe`), then `python3` / `python`.
- **Config:** `--config PATH` > `ZASHD_CONFIG` > `server/config.yaml`. Relative paths resolve
  from `server/`; a missing config file exits with code 2 before touching the database.
- **Migrations:** runs `python -m zashd.migrate --config "$CONFIG"` unless
  `ZASHD_RUN_MIGRATIONS=0`, then `exec`s `python -m zashd --config "$CONFIG" "$@"`.
- **Arguments:** `--host`, `--port` and other `zashd` options are forwarded. A `--config`
  argument is also used for migrations, so both steps target the same database.
- **Source tree:** `PYTHONPATH` includes `server/src`, so `pip install -r requirements.txt` is
  enough; an editable install is optional.

To run migrations separately (multiple replicas, deployment job), set `ZASHD_RUN_MIGRATIONS=0`
on the servers and run the migration once:

```sh
.venv/bin/python -m zashd.migrate --config config.yaml
ZASHD_RUN_MIGRATIONS=0 ./entrypoint.sh
```

### Local SQLite (dev / tests)

Production uses PostgreSQL; SQLite (aiosqlite) is supported for local experiments and is what
the automated tests use. For SQLite, use a URL like
`sqlite+aiosqlite:///./zashd-dev.db`, set `public-url: "http://localhost:8787/api"`,
`allowed-origins: ["http://localhost:5173"]`, `cookie-secure: false`,
`cookie-name: "zashd_session"`, and `redirect-url: "http://localhost:8787/api/auth/callback"`.
The OIDC redirect URL must be registered at your IdP. The static frontend is served by Caddy
(or Vite dev) at the same origin; see the repository `Caddyfile` / compose files.

### Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `ZASHD_CONFIG` | no | path to config.yaml (default `config.yaml` under `server/` for `entrypoint.sh`; Docker: `/app/config.yaml`; `--config` overrides) |
| `ZASHD_DATABASE_URL` | yes (via config) | SQLAlchemy URL, e.g. `postgresql+psycopg://user:pass@host:5432/zashd` |
| `ZASHD_OIDC_CLIENT_SECRET` | yes (via config) | Keycloak confidential client secret |
| `ZASHD_OIDC_TRANSACTION_SECRET` | no | key for the short-lived signed OIDC transaction cookie; empty/absent derives one from the client secret |
| `ZASHD_LOG_LEVEL` | no | overrides `logging.level` (`debug`/`info`/`warning`/`error`) |
| `ZASHD_LOG_FORMAT` | no | overrides `logging.format` (`json`/`text`) |
| `ZASHD_RUN_MIGRATIONS` | no | `entrypoint.sh` / Docker entrypoint only; default `1`. Set `0` to run migrations separately |
| `ZASHD_PYTHON` | no | interpreter used by `entrypoint.sh` (default: active virtualenv, `server/.venv`, then `python3`/`python`) |

## Configuration

See [`config.example.yaml`](config.example.yaml) for the full annotated shape. Key points:

- `devmode`: gates **configuration writes** only (`PUT /config`, full config sync). Writer +
  `devmode=false` keeps mihomo control actions available; reader is always fully read-only.
- `auth.oidc.allowed-grp` = writer groups, `auth.oidc.readonly-grp` = reader groups. Full
  group paths (Keycloak "Full group path" ON), non-empty, disjoint, no wildcards. At least one
  group list must be non-empty.
- `server.public-url` (external API base incl. prefix), `server.allowed-origins` (exact
  http(s) origins; the public origin is always added), `server.cookie-path` (defaults to the
  public-url path, e.g. `/api`).
- `auth.oidc.discovery-url` defaults to `issuer + /.well-known/openid-configuration`.
  `authorization-endpoint`, `token-endpoint`, `jwks-uri`, `userinfo-endpoint` and
  `ca-file` are optional overrides for unusual networks/IdPs. `redirect-url` must equal
  `public-url + "/auth/callback"` and match Keycloak exactly.
- `proxy.upstream-url` optionally overrides the active backend's host/port/secondaryPath for
  all mihomo traffic; the token still comes from the active backend's `password`. If set it
  must point at the same mihomo.
- `image-proxy.mode`: `public` (default: any public HTTPS URL with SSRF guards) or
  `allowlist` (only `allowed-hosts`; exact host or `*.suffix`). `allow-http`, `allow-svg`,
  size/timeout/port/concurrency/rate limits and optional disk cache (`cache-dir`, `null` to
  disable) are configurable.
- `image-proxy.allowed-private-cidrs` (default `[]`): explicit opt-in for destination IPs that
  the SSRF checks normally block (private, loopback, link-local, CGNAT, metadata, reserved, ...).
  Entries are CIDR strings (bare IP = `/32` or `/128`; canonicalized; malformed values and `/0`
  prefixes rejected) and are only valid with `mode: allowlist`. A host must still match
  `allowed-hosts`; only resolved IPs that match a listed network are unblocked, and all other
  URL/SSRF/content/size checks remain in effect.
- Changes to `devmode`, group lists and most non-secret settings require a restart (config is
  loaded once at startup). Session role is recomputed per request against the loaded lists.

## Keycloak setup

1. Create a confidential OIDC client (Standard Flow enabled, Client authentication on,
   Direct Access Grants off). Copy the client secret into `ZASHD_OIDC_CLIENT_SECRET`.
2. Set **Valid Redirect URIs** to the exact `auth.oidc.redirect-url` (e.g.
   `https://clash.lab.coxre.net/api/auth/callback`). No post-logout URI is needed — zashd does
   not implement RP-initiated logout or `form_post` (callback is GET query only).
3. Add a **Group Membership** mapper to the ID token (client scope, e.g. default scope):
   Token Claim Name `groups`, ID token enabled, **Full group path ON**. zashd reads only the
   ID-token `groups` claim (never userinfo or nested claims); it must be a JSON array of
   strings. Values are trimmed and matched exactly (case-sensitive, full paths such as
   `/evr/zashd-lab` and `/evr/zashd-lab-readonly`). Only direct memberships are returned
   when Full group path is ON.
4. Put the full group paths in `auth.oidc.allowed-grp` (writer) and
   `auth.oidc.readonly-grp` (reader). Users in neither group receive a 403 page; users in
   both are rejected and their existing sessions are revoked.
5. Verify by decoding a test user's ID token: it must contain `groups` with the direct group
   paths. Test with a writer-only user, reader-only user, both-groups user, and no-group user.

**Logout semantics:** `POST /auth/logout` revokes the local zashd session and clears its
cookie; it does **not** call Keycloak's end-session endpoint. Keycloak SSO remains. The
frontend performs the URL-mode re-login redirect with `prompt=login` (zashd forwards only
`prompt=login`; `GET /auth/login` supports `return_to` validation and rejects unsafe
redirect targets).

## API summary

All paths below are what zashd sees internally; exposed externally as `/api/...` when Caddy
strips `/api`. Except for `/auth/login` and `/auth/callback` (302 / HTML error pages), API
responses are JSON; errors use `{"error":{"code","message"}}` with `Cache-Control: no-store`.

| Method/path | Auth | Notes |
|---|---|---|
| `GET /healthz` | public | liveness |
| `GET /readyz` | public | DB readiness (SELECT 1 + config row) |
| `GET /auth/login?return_to=&prompt=` | public | 302 to Keycloak; `return_to` only allowed-origin abs URL or single-slash relative path; `prompt` only `login` |
| `GET /auth/callback` | public (OIDC tx cookie) | GET query only; validates state/nonce/PKCE/ID token; creates session or returns 403/400/502 HTML page |
| `GET /auth/session` | session | user, role, csrfToken, devmode, capabilities; 401/403 JSON |
| `POST /auth/logout` | session + CSRF | revokes local session, clears cookie, 204; idempotent 204 if no valid session; no redirect |
| `GET /config` | session | `ETag: "<revision>"`; password redacted to `hasPassword`; 200 even when unconfigured |
| `PUT /config` | session + CSRF + writer + devmode | browser full replace (no If-Match, all of settings/backends/activeUuid required) or partial update with `If-Match: "<rev>"`; 409 on revision conflict; 403 `read_only`/`csrf_failed`; 422 validation; 413 limits |
| `ANY /clash/{path}` | session; unsafe + CSRF; all HTTP + Fetch Metadata/Origin; WS Origin | reverse proxy to mihomo; reader non-GET 403; token errors → 503 |
| `GET /image?url=...` | session | image proxy; only GET (HEAD/POST/etc. 405); CORP same-origin; private cache headers |

`PUT /config` semantics (matching browser storage): `settings` is a flat map of raw
`config/*` strings (unknown `config/*` keys accepted; `setup/*`/`cache/*` rejected);
`config/custom-background-image` must be empty or an http(s) URL; every
`config/icon-reflect-list` icon must be an http(s) URL (data/local-image uploads are
rejected with 422). `backends` is the full Backend array. Password is write-only:
a string sets it (empty string clears it); `null`/omitted preserves the stored password for an
existing uuid; a new uuid without password gets an empty password; `hasPassword` is ignored on
input and computed on output. Optional fields (`username`, `label`,
`disableUpgradeCore`, `disableTunMode`, `secondaryPath`) are preserved; unknown backend
fields are rejected (422). `activeUuid` must reference a final backend when backends are
non-empty; removing the active backend requires explicitly selecting another active; empty
backends auto-clear `activeUuid`. Limits default to 2 MiB total settings, 512 KiB per value,
500 keys, 2.5 MiB request body (see `config.*`).

### Auth order / roles

- `allowed-grp` → writer: config writes (if `devmode`), all mihomo HTTP methods, WS, image.
- `readonly-grp` → reader: config GET, mihomo GET/WS subscriptions, latency-test GETs, image,
  logout. Non-GET mihomo requests and config PUT are 403 `read_only`.
- Both → `role_conflict`; neither → `forbidden`. At callback these produce HTML 403 pages and
  revoke any existing sessions for the subject; on later requests the role is recomputed and a
  conflicting/forbidden session is revoked (JSON 403 for API calls). Cookie + CSRF token are
  cleared/rotated appropriately.
- CSRF: `X-Zashd-CSRF` is returned by `GET /auth/session` and required for every unsafe
  method (config PUT, logout, mihomo non-GET). It is bound to the session token; only its hash
  is stored. `Origin`/`Referer` are checked against `allowed-origins`; `Sec-Fetch-Site:
  cross-site` is rejected for all `/clash` HTTP and unsafe non-CORS requests. CORS preflight
  is handled before authentication without credentials; allowed origins are exact, wildcard
  and `Origin: null` are rejected. Allowed request headers: `Accept`, `Content-Type`,
  `X-Zashd-CSRF`, `If-Match`; `ETag` is exposed.
- Sessions: opaque 256-bit cookie; SHA-256 hash stored in `zashd_sessions`; `HttpOnly;
  Secure; SameSite=Lax; Path=<cookie-path>`; no Domain. `__Secure-`/`__Host-` prefixes are
  validated against cookie-path/secure config. Sliding idle + absolute TTL, token rotation on
  login, revocation on logout/role failure. No access/refresh/id token is persisted.
  The OIDC transaction (state/nonce/verifier/return_to) lives in a short-lived signed
  HttpOnly cookie (`auth.oidc.transaction-ttl-seconds`, default 600s), one-time use.

## mihomo proxy

- Every request reads the current config row and resolves the active backend. No active
  backend → 503 `proxy_not_configured`; active `dae` → 503 `proxy_backend_unsupported`;
  empty token → 503 `proxy_token_missing`; mihomo 401/403 → 503 `proxy_token_rejected`;
  unreachable → 502 `proxy_upstream_unreachable`; timeout → 504 `proxy_upstream_timeout`.
  A zashd session failure is 401 JSON and is never confused with mihomo auth.
- Upstream base: `protocol://host:port + secondaryPath` of the active clash backend, or
  `proxy.upstream-url`. Browser `Authorization`, `Cookie`, `Origin`, `Referer`,
  `X-Forwarded-*`, `Host`, `X-Zashd-CSRF` and WS `?token=` are stripped. zashd injects
  `Authorization: Bearer <active backend password>` for HTTP and WS; WS also removes
  `token` from the query while preserving other parameters.
- Raw path/query are forwarded without decode/re-encode (emoji, `|`, spaces, `%2F` and names
  containing `..` are preserved). Absolute-form, scheme-relative `//`, backslashes, control
  chars and whole-segment `.`/`..` (including `%2e%2e`) are rejected with 400. No
  redirects are followed. Body cap `proxy.max-body-bytes` (32 MiB), WS cap
  `proxy.ws-max-message-bytes` (16 MiB).
- Methods: GET/POST/PUT/PATCH/DELETE; HEAD/OPTIONS/TRACE/CONNECT → 405. HTTP responses filter
  hop-by-hop, `Set-Cookie`, `WWW-Authenticate` and upstream CORS headers; `Cache-Control:
  no-store`; bodies stream. Upstream 3xx is passed through without following.
- WS: authenticates by session cookie + required `Origin`; connects upstream with
  `websockets` (`additional_headers` Bearer, `proxy=None`, max size). Welcome/echo data is
  relayed both ways, close codes propagated. WebSocket denials use the ASGI denial response
  (HTTP 401/403/502/503 JSON) where supported, otherwise close with 4401 (auth/session),
  4403 (origin/role), 4503 (token/upstream). Connections are closed with 4401 when the session
  expires/is revoked or the max lifetime (default 900s) elapses; session/role is rechecked
  every `proxy.ws-check-interval-seconds` (default 15s). Handshake failures use
  `proxy.ws-open-timeout-seconds`.

## Image proxy

`GET /image?url=<absolute http(s) URL>` requires a session (reader or writer). It is not a
general-purpose fetcher:

- default HTTPS only (`image-proxy.allow-http: true` to allow HTTP); credentials in URLs,
  spaces/control chars, overlong URLs and non-standard ports (unless
  `allow-nonstandard-ports: true`) are rejected;
- public mode blocks this service's own origins, resolves all A/AAAA records and rejects
  loopback, private, link-local, CGNAT, multicast, unspecified, reserved, metadata, IPv4-mapped
  and NAT64/6to4/Teredo/documentation ranges; DNS failures fail closed; `allowlist` mode only
  permits `allowed-hosts` (exact or `*.suffix`) and still applies SSRF checks. The only
  exception is an explicit `allowed-private-cidrs` entry (valid only in `allowlist` mode):
  a resolved destination IP matching one of those networks is permitted (IPv4-mapped IPv6
  destinations are matched against the IPv4 networks), while unlisted blocked addresses are
  still rejected and the host allowlist still applies;
- redirects are never followed (3xx → 502); connections are pinned to the validated IP while
  preserving `Host` and TLS SNI; environment proxies are disabled; browser cookies/auth/Referer
  are never forwarded;
- magic bytes must match the declared raster type (PNG/JPEG/GIF/WebP/AVIF); SVG is rejected
  unless `allow-svg: true`, in which case the response carries a sandbox CSP,
  `X-Content-Type-Options: nosniff` and `Content-Disposition: inline`;
- size cap while streaming, connect/read timeout, concurrency semaphore and optional
  per-session rate limit; responses use `Cache-Control: private, max-age=...`,
  `Cross-Origin-Resource-Policy: same-origin`, nosniff and inline disposition;
- optional disk cache keyed by SHA-256(url), TTL/total-size bounded, atomic writes; errors are
  never cached; cache hits still require authentication and URL policy checks.

`image-proxy.cache-dir` defaults to `null` in code (disabled); the example config enables
`/var/cache/zashd/images` (the Docker image creates/chowns it). No image bytes are stored in
PostgreSQL and there is no upload endpoint.

## Database & migrations

Tables (see [`migrations/init.sql`](migrations/init.sql) for the canonical PostgreSQL DDL):

- `zashd_config`: singleton row (`id=1`, `schema_version`, `revision`, `settings jsonb`,
  `backends jsonb`, `active_uuid`, `updated_at`, `updated_by_sub/name`).
- `zashd_sessions`: hashed token PK, subject/username/display_name/email, groups JSON,
  csrf hash, timestamps, expiry/idle/revocation.
- `alembic_version` is managed by Alembic.

`python -m zashd.migrate --config config.yaml` runs `alembic upgrade head` using the
configured database URL. Alternatively `alembic upgrade head` with `ZASHD_DATABASE_URL`
(or `ZASHD_CONFIG`), or apply `migrations/init.sql` manually with `psql` for bootstrap.
Run migrations once per deployment (not in every worker). PostgreSQL is the production
database; tests and local dev use SQLite via `create_all` / Alembic.

Backup: `pg_dump`/volume snapshot covers config and sessions (treat backups as sensitive —
the config row stores active backend passwords in plaintext unless DB encryption is used). The
image cache is disposable. A config export/import API is not implemented; `GET /config`
(redacted) plus database backup is the supported path.

## Docker / compose contract

`server/Dockerfile` is built with context `./server` and matches the compose file in the
repository root:

- base `python:3.12-slim`, `WORKDIR /app`, non-root user `zashd`, `EXPOSE 8787`;
- baked: `/app/src`, `/app/migrations`, `/app/alembic.ini`, `/app/pyproject.toml`,
  `/app/README.md`, `/app/config.example.yaml`, `/app/docker-entrypoint.sh`;
- `entrypoint.sh` and `requirements.txt` are for bare-host / process-manager runs and are not
  copied into the image; the image keeps `docker-entrypoint.sh` and installs from
  `pyproject.toml`;
- runtime config is **not** baked: mount `server/config.yaml` at `/app/config.yaml:ro` or
  set `ZASHD_CONFIG`;
- entrypoint: if `ZASHD_RUN_MIGRATIONS` != `0` (default `1`), runs
  `python -m zashd.migrate --config "$ZASHD_CONFIG"`, then
  `exec python -m zashd --config "$ZASHD_CONFIG"`. For multi-replica deployments run
  migrations as a separate job and set `ZASHD_RUN_MIGRATIONS=0` on replicas;
- required env: `ZASHD_DATABASE_URL`, `ZASHD_OIDC_CLIENT_SECRET`; optional
  `ZASHD_OIDC_TRANSACTION_SECRET`, `ZASHD_CONFIG` (default `/app/config.yaml`),
  `ZASHD_RUN_MIGRATIONS`, `ZASHD_LOG_LEVEL`;
- health: `GET /healthz`; readiness: `GET /readyz`.

`server/.dockerignore` excludes `.venv*`, tests, caches and local secrets from the build
context (the root `.dockerignore` does not apply to `./server`). Suggested compose service:
build `./server`, mount `./server/config.yaml:/app/config.yaml:ro`, env as above, internal
port 8787, depends on Postgres healthy; Caddy keeps serving the static frontend and routes
`/api/*` to `zashd:8787` with the prefix stripped and `flush_interval -1` for streaming.

### Reverse proxy notes

- Caddy must route `/api/*` (and `/api` if desired) to zashd before any SPA fallback and
  should not enable response compression on the API routes. `flush_interval -1` keeps mihomo
  chunked streams and WS healthy. Caddy sets `X-Forwarded-*`; zashd does **not** rely on
  them for browser-visible URLs and disables Uvicorn proxy header rewriting.
- zashd does not serve `/manifest.json` or static files; the static site / frontend owns
  `manifest.json` and the service worker fallback. A service-worker navigation fallback must
  not swallow `/api/auth/login` or `/api/auth/callback` (the frontend uses an entry-only
  allowlist; see the design doc).
- zashd does not log query strings, callback codes, tokens or cookies. It disables Uvicorn
  access logs and emits structured request logs (method, path only, status, duration, request
  id). Configure Caddy access logging accordingly (`/image?url=...` and `/auth/callback?code=...`
  should not be logged verbatim).

## Tests

```sh
cd server
.venv/bin/python -m pytest            # tests/ only; fully offline
```

The suite uses SQLite (`aiosqlite`), a local fake Keycloak OIDC provider
(`tests/fake_oidc.py`), fake mihomo HTTP/WebSocket upstreams (`tests/fake_mihomo.py`), and a
fake image origin (`tests/fake_image.py`). No Docker, PostgreSQL or network access is needed.

Coverage in this implementation:

- `tests/test_config.py`: config loading/env expansion, group-list validation (disjoint,
  non-empty, no wildcards), origin/URL normalization, redirect/cookie-prefix rules, image
  config validation (including the private-CIDR allowlist), example config load with the
  documented env names.
- `tests/test_health.py`: `/healthz` and `/readyz` (including DB failure → 503).
- `tests/test_migrations.py`: Alembic head on SQLite creates the production tables, row and
  index, and is idempotent.
- `tests/test_config_api.py`: auth/CSRF/Origin ordering, browser full replace, partial
  updates, ETag/If-Match/409, password preserve/set/clear semantics, activeUuid rules,
  fields/optional preservation/unknown rejection, image-key validation, size/count/body
  limits, concurrent If-Match race, settings clearing.
- `tests/test_auth.py`: fake-IdP login flow, PKCE S256/state/nonce/query-mode/prompt=login,
  cookie attributes, role writer/reader, forbidden and role-conflict pages, direct membership
  exactness, role recomputation and revocation, missing/non-array groups, wrong
  signature/alg none/nonce/aud/iss/exp/sub, PKCE failure, stale state/replay, error mapping,
  discovery issuer mismatch, explicit endpoint overrides, return_to open-redirect checks,
  logout/CSRF/idempotency, session rotation.
- `tests/test_proxy.py`: token 503/502/504 semantics, dae/not-configured, method/body
  forwarding, raw path/query preservation, traversal/control rejection, header stripping and
  response filtering, redirects not followed, streaming, reader/writer/devmode matrix,
  CSRF/Origin/Fetch Metadata, preflight CORS, body limits, method rejection.
- `tests/test_proxy_ws.py`: WS echo/token isolation, session + Origin denial, reader access,
  token/dae denials, upstream close propagation, max lifetime/session expiry close 4401,
  oversized upstream frame handling.
- `tests/test_image.py`: auth, URL policy, SSRF private/loopback/metadata/IPv6/v4-mapped
  blocking, DNS failure, success headers + reader access, content-type/magic/SVG policy,
  redirects, size/chunked limits, timeout, cache hit and error non-caching, allowlist mode,
  explicit private-CIDR allowlist (matching/unlisted IPv4, IPv4-mapped IPv6, allowlist-mode
  requirement), rate limit, method/disabled handling.

**Not exercised in this environment:** real Keycloak E2E (discovery/client/mapper quirks),
PostgreSQL execution of Alembic (no local PostgreSQL/Docker; the migration is exercised on
SQLite), real DNS/HTTPS image fetching through the IP-pinning path, and Caddy/Service-Worker
browser E2E. A separate smoke test exercised zashd behind a mock mihomo; those external
checks remain deployment tasks.

## Known decisions / deviations

- **Authlib audience check:** Authlib 1.9.12's OIDC client validates `azp` but does not
  enforce that `aud` contains the client id by default. zashd passes fresh per-call
  `claims_options` pinning `iss` and `aud` (plus Authlib's own nonce/exp/issuer checks).
  Authlib must be `>= 1.9.11` (GHSA-j9px-qhmf-w8c3); 1.9.12 is installed.
- **Logout:** `POST /auth/logout` is idempotent: with a valid session, CSRF is required and
  the session/cookie are revoked/cleared (204); with no valid session it clears the cookie
  and returns 204. There is no RP-initiated logout, no end-session redirect, and no
  `form_post` callback.
- **Roles:** the session stores the ID-token groups at login; role is recomputed per request
  against the loaded group lists. Keycloak group changes take effect at next login; config
  list changes require a restart/reload. No viewer role exists; reader is the read-only role.
- **`devmode`:** gates only configuration writes (`PUT /config`). Writer accounts can still
  mutate mihomo runtime state when `devmode=false` (per confirmed design); reader cannot.
- **No auth bypass / `auth.mode=none`:** OIDC is required in this version (URL mode requires
  login; browser mode calls authenticated endpoints only when syncing/logging in). For local
  development use a test Keycloak or a fake OIDC IdP; there is no unauthenticated bypass flag.
- **CORS/prefix:** same-origin is the supported default. Exact allowed-origins CORS is
  implemented; third-party-cookie cross-site deployments are not supported. `public-url`
  must include the external prefix (e.g. `/api`); zashd routes stay at the root.
- **Image proxy:** `public` mode defaults to HTTPS-only; the disk cache is optional and
  disabled by default in code. `allowed-private-cidrs` (default empty) is the only
  configuration-level way to permit destinations that the SSRF checks block; it requires
  `mode: allowlist`, still requires the host to match `allowed-hosts`, and permits only the
  listed CIDRs (e.g. `['192.168.16.10/32']` for an internal gateway resolved via split-horizon
  DNS). The test-only `ImageProxy(allow_private_hosts=True)` constructor argument bypasses all
  SSRF checks and is not exposed in YAML. Rate limits are in-process (per worker).
- **Config API:** unknown top-level fields and unknown backend fields are rejected under
  `schemaVersion: 1`. There is no config history/audit table beyond `updated_by`/`updated_at`.
  Active backend passwords are stored in PostgreSQL as part of `backends` (redacted from all
  HTTP responses and never logged); use DB-at-rest encryption/least privilege if required.
- **OIDC transaction state:** stored in a signed short-lived cookie (Authlib's Starlette
  integration), not a DB table; multi-worker safe as long as the transaction secret is shared.
