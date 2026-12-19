# Deployment: zashboard (Caddy) + zashd + PostgreSQL + mihomo

This document covers the optional container deployment. The frontend image can still be
built and served on its own in browser mode; zashd, OIDC, URL mode and the image proxy
require the full stack below.

## Topology

- **web**: root [Dockerfile](../Dockerfile) builds the frontend with Vite and serves
  [dist](../dist) through Caddy with [Caddyfile](../Caddyfile).
  - /api/* -> zashd:8787 with the /api prefix stripped and flush_interval -1 (streaming).
  - /api -> 308 /api/ (keeps the bare API base out of the SPA fallback).
  - /manifest.json -> static file with Cache-Control: no-store; missing file falls back to
    index.html (still no-store).
  - everything else -> try_files {path} /index.html (SPA fallback; the app uses hash routes).
- **zashd**: built from [server/Dockerfile](../server/Dockerfile) (context ./server),
  listens on 8787 inside the compose network. It proxies /clash/* to mihomo and serves the
  image proxy at /image?url=. The entrypoint runs database migrations once and then starts
  the server (set ZASHD_RUN_MIGRATIONS=0 to skip migrations).
- **postgres**: internal only; no host port is published.
- **mihomo**: internal only; the controller is not published. zashd reaches it at
  mihomo:9090.

Same-origin deployment is required for URL mode and the image proxy (cookies, CSRF, CORP).
The external API base (truth) is https://<host>/api in the examples.

## Prerequisites (files you create)

1. **zashd config** - copy the example and edit it:

   ```sh
   cp server/config.example.yaml server/config.yaml
   ```

   At minimum set:
   - server.public-url: https://<host>/api (browser-visible API base; includes /api)
   - server.allowed-origins: ["https://<host>"]
   - server.cookie-path: "/api" (cookie-secure must be true behind HTTPS; for plain HTTP
     localhost testing, use public-url http://localhost/api and cookie-secure: false)
   - auth.oidc.issuer / client-id / redirect-url: https://<host>/api/auth/callback
   - auth.oidc.allowed-grp / readonly-grp (Keycloak group full paths; no overlap)
   - auth.oidc.client-secret: "${ZASHD_OIDC_CLIENT_SECRET}"
   - database.url: "${ZASHD_DATABASE_URL}"
   - image-proxy: mode public|allowlist, allow-http, allow-svg, cache-dir etc.

   The file is mounted read-only at /app/config.yaml; it is not baked into the image.
   Do not put secrets in it; reference environment variables as in the example.

2. **mihomo config** - create mihomo/config.yaml (mounted at
   /root/.config/mihomo/config.yaml). Example minimal config for the compose network:

   ```yaml
   mixed-port: 7890
   allow-lan: false
   mode: rule
   log-level: info
   external-controller: 0.0.0.0:9090
   secret: "replace-with-a-long-random-token"
   proxies: []
   proxy-groups: []
   rules:
     - MATCH,DIRECT
   ```

   The controller must listen on 0.0.0.0:9090 inside the container and the secret must be
   non-empty. Keep port 9090 unpublished. In URL mode the zashd backend's host/port are
   zashd-to-mihomo addresses: use host mihomo and port 9090 in the zashd setup form, with
   the same token as secret. A browser syncing its local config into zashd must already
   have a backend pointing at an address zashd can reach (mihomo:9090 in compose), not
   localhost:9090 from the browser's point of view.
   TUN/networking features are intentionally not enabled here; add host networking or
   capabilities yourself if you need them.

3. **Secrets** - create server/.env (gitignored) and pass it with --env-file:

   ```sh
   ZASHD_OIDC_CLIENT_SECRET=replace-with-keycloak-client-secret
   ZASHD_DB_PASSWORD=replace-with-a-strong-db-password
   # Optional:
   # ZASHD_OIDC_TRANSACTION_SECRET=...   # empty/absent derives a key from the client secret
   # ZASHD_RUN_MIGRATIONS=1
   # ZASHD_LOG_LEVEL=info
   # WEB_PORT=80
   # MANIFEST_FILE=./manifest.url.json
   ```

   `--env-file server/.env` feeds Compose interpolation; the container receives the values
   through the environment block in docker-compose.yml. Variables can also be exported in
   the shell instead. Empty ZASHD_OIDC_CLIENT_SECRET makes zashd fail at startup.
   ZASHD_DB_PASSWORD is interpolated into the psycopg URL; use a URL-safe password (or
   replace the URL in server/.env with an appropriately encoded one).

4. **Truth manifest (URL mode only)** - the repo ships [public/manifest.json](../public/manifest.json)
   with {"truth":"browser"} (browser mode). To enable URL mode, create a separate file
   (e.g. manifest.url.json, git has no default) containing:

   ```json
   {"truth": "https://<host>/api"}
   ```

   and set MANIFEST_FILE=./manifest.url.json (in server/.env or the shell) before starting
   web. The compose web service bind-mounts that file at /srv/manifest.json (read-only),
   overriding the built-in copy without rebuilding. The manifest is served no-store and is
   not precached by the Service Worker. For a rebuild-free rollback, set truth back to
   "browser" and reload pages once the new Service Worker is active.

## Start

```sh
docker compose --env-file server/.env up -d --build
docker compose ps
docker compose logs -f zashd web
```

The web container publishes ${WEB_PORT:-80} on the host (Caddy listens on :80). If port 80
is in use, set WEB_PORT=8080 and adjust public-url/redirect-url/allowed-origins to the
actual host:port in URL mode.

Checks (through Caddy):

```sh
curl -i http://localhost/manifest.json            # Cache-Control: no-store
curl -i http://localhost/api/healthz              # zashd public health
curl -i http://localhost/api/readyz               # DB readiness
curl -i http://localhost/api/auth/session         # 401 when not logged in (URL mode)
curl -i http://localhost/api/auth/login           # 302 to Keycloak (URL mode)
```

Migrations run once in the zashd entrypoint; keep zashd at one replica. For a separate
migration job, set ZASHD_RUN_MIGRATIONS=0 and run the same image with the migrate entry.

## TLS and production

- [Caddyfile](../Caddyfile) listens on plain :80 for use behind a TLS-terminating proxy or
  for local labs. In production, terminate TLS in Caddy (replace :80 with your site address
  and configure TLS) or in a front proxy; then use https://<host>/api as truth/public-url so
  the __Secure- session cookie works. Caddy's reverse_proxy passes WebSocket upgrades; keep
  flush_interval -1 and do not enable response buffering for /api/*.
- Non-Caddy fronts (Nginx / OpenResty / Nginx Proxy Manager): `/api/clash/logs`,
  `/api/clash/traffic`, `/api/clash/memory` and `/api/clash/connections` are WebSocket
  upgrades. The `/api/` location that proxies to zashd must set `proxy_http_version 1.1`,
  `proxy_set_header Upgrade $http_upgrade` and `proxy_set_header Connection $http_connection`.
  In NPM enable **Websockets Support** on the proxy host, and make sure any custom `/api/`
  location does not shadow the generated location without those headers. Otherwise the upgrade
  is downgraded to plain HTTP: mihomo's streaming endpoints hang and zashd eventually returns
  504, while the browser reconnect loop triggers error overlays. zashd accepts the browser
  socket only after its upstream mihomo WS handshake succeeds (`proxy.ws-open-timeout-seconds`,
  default 10s); the frontend allows 15s per browser handshake, so keep the upstream timeout
  below that.
- If you change the external API prefix (e.g. /backend instead of /api), update the
  handle_path /api/* and handle /api matchers in Caddyfile and the manifest truth; the
  Service Worker fallback does not depend on the API path.
- Do not expose postgres or the mihomo controller to untrusted networks. Change the default
  DB password for anything beyond a local test.
- Avoid access logs that record full URLs: /image?url=... may contain signed query strings
  and /auth/callback?code=... contains an authorization code. zashd logs should be redacted.
- Keycloak: set the client's Valid Redirect URIs to https://<host>/api/auth/callback; add
  the group-membership mapper (full group path) to the ID token; use a separate realm for
  tests. zashd does not perform RP-initiated logout: URL mode logs out locally and
  re-authenticates with prompt=login, so the Keycloak SSO session remains.
- Image proxy: keep image-proxy.enabled, mode public or allowlist, allow-http false and
  allow-svg false unless you need them. The same-origin proxy is what lets the UI display
  http(s) backgrounds/icons without mixed-content or CORS problems and without exposing a
  token to the browser.

## Service Worker and upgrades

The PWA's navigation fallback is restricted to the app entry (/ and /index.html) in
[vite.config.ts](../vite.config.ts); all other same-origin navigations (any API/truth prefix,
OIDC callbacks, /manifest.json, /image) go to the network. No runtime caching is configured
for API/manifest responses.

- Users who installed an older Service Worker may still have /api/auth/login and other API
  navigations intercepted by the old SW until the new SW takes over (one refresh/reload, or
  an update prompt). Mention this in release notes; if login misbehaves after upgrading,
  refresh once. Front proxies that cache static assets should serve `/sw.js` with
  `Cache-Control: no-cache` or purge the cache for it on deploy; NPM caches generic `.js`
  assets for 30 minutes, which delays SW updates.
- Production `manifest.json` is site-specific (e.g. `{"truth":"https://<host>/api"}`). The
  repo's `public/manifest.json` is `{"truth":"browser"}` for standalone/browser use; do not
  let a frontend `dist` sync overwrite the production file.
- If the UI is served under a subpath such as /ui/, change navigateFallbackAllowlist in
  vite.config.ts to [/^\/ui\/(?:index\.html)?$/] (the manifest is still at the origin root,
  see the design doc).
- Offline behavior: browser mode keeps the cached app shell; URL mode requires zashd and
  shows an error rather than cached configuration.

## Image URL-only behavior (what changed)

- Background and custom group icon settings accept only absolute http(s) URLs. The upload
  buttons, drag/drop and file inputs are gone; no image upload endpoint exists.
- Legacy browser data stays readable but is not syncable: a background stored as
  local-image-* still loads from IndexedDB, and legacy data:/SVG data-URL custom icons still
  render via ProxyIcon. The sync precheck and zashd reject those values; replace them with
  http(s) URLs.
- Display URLs are resolved through src/helper/image-url.ts. When the image proxy is
  available (URL mode after login; browser mode with a same-origin zashd target and a
  session), http(s) backgrounds are loaded as /api/image?url=<encoded original> (the base
  comes from the runtime, not hardcoded). The background's daily v=YYYY-MM-DD cache-buster
  is appended to the original URL before encoding so the proxy's cache refreshes daily.
- Provider icons, custom CSS url(...) references, GeoIP databases, IP-check APIs and speed
  test URLs are intentionally not proxied; they remain direct browser requests.

## Standalone frontend image

The root Dockerfile still builds a self-contained Caddy image for browser mode:

```sh
docker build -t zashboard-web .
docker run --rm -p 8080:80 zashboard-web
```

In that mode /manifest.json is {"truth":"browser"} and the app connects to mihomo/dae
directly as before. The Caddyfile's /api/* upstream (zashd:8787) is only resolvable in the
compose network; a standalone container returns 502 for /api/*, which browser mode does not
use. To point the frontend at a zashd running elsewhere, edit Caddyfile and rebuild the web
image, or use the compose stack.
