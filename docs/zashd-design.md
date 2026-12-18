# zashd 与 truth 模式设计方案（v3，已确认）

> 状态：需求与方案均已确认；实现已落地，差异、验证证据与部署注意事项见 [`docs/zashd-implementation.md`](./zashd-implementation.md)。基线：`main` @ `0efdd39`（已提交上一轮延迟测速修复）。
>
> 2026-12-19 最终确认：服务端持有 token（配置库 active backend password）；browser 同步目标与登录范围；单份中心配置；`allowed-grp`=writer、`readonly-grp`=reader（两组并集授予访问；同时直接属于两组则登录拒绝；reader 全面只读，含 mihomo 变更；两组不得有交集、至少一组非空）；URL 模式空配置直接进入 zashboard 配置页；后端实例在 devmode 下可编辑；图片策略；Keycloak + ID token groups（**Full group path 开启**，配置写完整路径如 `/evr/zashd-lab`；claim 只含直接成员）；不做 RP-initiated logout / form_post；登出后跳 `prompt=login` 重新认证（已接受）。

## 0. 结论速览

1. **配置模型**：zashd 在 Postgres 中保存**单份全局**“持久配置”：`config/*` 原始字符串快照 + 后端实例数组 + `activeUuid`。不保存 `cache/*`、dae 临时会话、IndexedDB 历史/背景图。不按用户分存；设置值按浏览器原样字符串存储。
2. **truth 模式**：站点根目录 `/manifest.json` 由静态站点提供，只有 `truth` 一个字段。browser 模式保持现状；URL 模式启动先完成 OIDC 会话和 `GET /config`。last-known 为 remote 时 manifest 缺失/被 SPA fallback 成 HTML 一律 fail closed。
3. **两套运行时隔离**：browser 模式继续使用真实 `localStorage`（browser 配置不被远程模式覆盖）；URL 模式使用内存存储，加载服务端真实后端实例（密码脱敏）+ `activeUuid`；**所有 mihomo 流量统一走 `${truth}/clash`**，后端 host/port 只作为 zashd 上游配置与展示信息。切回 browser 模式原配置仍在。
4. **后端代理与 token（已确认）**：mihomo 地址与 token 来自 Postgres 配置中的 **active backend**；token 即该 backend 的 password，由 devmode 下前端 PUT / 同步写入，**浏览器永远拿不到**。zashd 注入 Bearer；存储 token 为空 → 503，mihomo 401/403 → 503，上游不可达 → 502/504。前端传入的 `Authorization` 和 WS `?token=` 丢弃。
5. **认证与角色（Keycloak，groups 在 ID token）**：OIDC Authorization Code + PKCE（S256）、服务端会话。`allowed-grp` = 可写角色，`readonly-grp` = 只读角色（可为空）；两者并集授予访问，同时直接属于两组则拒绝登录；reader 全面只读。Keycloak **Full group path 开启**，`allowed-grp`/`readonly-grp` 写完整组路径（如 `/evr/zashd-lab`）；`groups` claim 只含直接成员。
6. **写权限**：`devmode` 只控制“配置写入”。Writer + devmode=true：可 PUT 配置；Writer + devmode=false：配置只读，但 mihomo 运行态操作仍可用；Reader：配置和 mihomo 变更都禁止（GET/WS 订阅、登录/登出、图片等只读操作可用）。browser 模式“同步配置”同样受角色/devmode 约束。
7. **URL 模式空配置与后端管理**：登录后若没有配置，直接进入 zashboard 自己的配置页（SetupPage 改造版）；提交时把配置 PUT 到 zashd，而不是写浏览器本地。进入面板后，面板设置与后端实例（增删改/切换）都在 devmode + writer 下直接编辑并写回 zashd；browser 同步只是迁移捷径。
8. **同步配置**：左下角后端菜单 + DashboardSettings 提供入口；默认目标同源 `/api`、可编辑记住；未登录跳 IdP 后自动续传；非 devmode / reader 明确报错。
9. **图片（已确认）**：背景 + 自定义分组图标 URL-only，移除上传；URL 模式经 `${truth}/image?url=...` 反代；默认 HTTPS、SVG 拒绝（可配）、公网 URL + SSRF 防护（可切白名单）；反代仅同源目标；旧版本地上传图仍可 browser 本地显示但阻止同步。
10. **部署与登出**：保留 Caddy 静态 + `/api/*` 去前缀反代；SW 用“仅应用入口”导航回退；zashd 路由从根开始。**不做 RP-initiated logout**：登出只清本地会话；URL 模式登出后跳 `/auth/login?prompt=login` 强制 Keycloak 重新认证（Keycloak SSO 会话保留）；browser 模式留在面板。不实现 form_post。

---

## 1. 已确认决策与剩余假设

| 议题 | 结论（2026-12-19） | 说明 |
|---|---|---|
| manifest | 静态文件，只有 `truth` | 不要求 zashd 生成；URL 模式支持同源任意前缀，SW 不再依赖 `/api`。 |
| token 归属/载体 | zashd 服务端持有；来自配置库 active backend 的 `password`；devmode 下前端 PUT/同步 | 浏览器不发送、不保存 mihomo token。 |
| 上游地址 | active backend 的 `protocol/host/port/secondaryPath`；可选 `proxy.upstream-url` 覆盖 | 地址必须是 zashd 可达的。 |
| 503 语义 | 存储 token 缺失/空 → 503；mihomo 401/403 → 503 | 上游不可达 502，超时 504；zashd 会话缺失 401。 |
| 配置共享 | 单份全局配置；所有有权限身份共享；不按用户存储 | devmode + writer 都可写同一份。 |
| 角色 | `allowed-grp` = 可写；`readonly-grp` = 只读；并集授予访问；同时直接属于两组 → 登录拒绝；reader 全面只读 | 两组不得有交集、至少一组非空；`readonly-grp` 可为空；直接成员 = ID token `groups` 精确出现的完整组路径。 |
| devmode | 只门控配置 PUT；writer 的 mihomo 运行态操作不受 devmode 限制 | Reader 始终只读（含 mihomo 变更）。 |
| URL 模式后端 | 后端实例是配置的一部分；devmode + writer 下可在 URL 面板增删改/切换 | 密码只写不读；保存走控制面 PUT + 重载。 |
| URL 模式面板设置 | writer + devmode 自动保存；其余只读 | 带 `If-Match`。 |
| URL 模式空配置 | 登录后进入 zashboard 配置页；保存 PUT 到 zashd | 不是阻塞空态；browser 同步只是迁移捷径。 |
| dae | URL 模式不支持；browser 模式保持现状 | URL 模式配置页不提供 dae；active 为 dae 时进入不支持状态，可切到 clash。 |
| 图片范围 | 背景 + 自定义分组图标；provider 图标、CSS 外链不代理 | 旧上传图不再同步。 |
| OIDC | Keycloak；`groups` claim 在 ID token；回调 query；不做 RP-initiated logout | 登出本地清除后 `prompt=login` 重新认证。 |
| 同步范围 | `config/*` 原始值 + 后端实例 + activeUuid | 不含 cache、dae 临时 token、IndexedDB、本地 target。 |
| 认证范围 | URL 模式启动/401 自动跳 IdP；browser 模式加载不强制登录 | browser 仅同步/主动登录/同源图片反代按需认证。 |

**只读/可写矩阵（按当前实现假设）**

| 角色 | devmode | 配置 PUT（含后端实例） | mihomo 非 GET 变更 | 读取/WS 订阅/延迟测试(GET)/图片 | 备注 |
|---|---|---|---|---|---|
| writer（allowed-grp） | true | ✅ | ✅ | ✅ | 可在 URL 面板直接编辑 |
| writer | false | ❌ | ✅ | ✅ | 面板配置只读；mihomo 运行态可操作 |
| reader（readonly-grp） | 任意 | ❌ | ❌ | ✅ | 强制只读；UI 只读横幅 |
| 同时直接属于两组 | 任意 | — | — | — | 登录拒绝；已有会话撤销 |
| 两组都不在 | 任意 | — | — | — | 无访问权限 |

> 只读语义已确认：只读用户只需加入 `readonly-grp` 即获得只读访问；reader 同时禁止配置写入与 mihomo 变更；writer + devmode=false 仅配置只读。

---

## 2. 现状调研

### 2.1 浏览器配置模型

- 所有设置经 [use-storage.ts](../src/composables/use-storage.ts#L5) 封装 VueUse `useStorage`，落在 `localStorage` 的**扁平字符串 Map**：字符串原样，布尔为 `"true"/"false"`，对象/数组为 JSON。默认值只在代码里，未写过就没有 key；没有 schema/version key。
- 持久配置分为：
  - `config/*`：约 100+ 项面板设置，定义在 [store/settings.ts](../src/store/settings.ts)、[store/proxy-folders.ts](../src/store/proxy-folders.ts#L40)、[store/connections.ts](../src/store/connections.ts)、[store/logs.ts](../src/store/logs.ts)、[helper/auto-import-settings.ts](../src/helper/auto-import-settings.ts#L8) 等。包含背景 URL、自定义图标列表（可含 data URL）、自定义 CSS/主题、代理文件夹等。
  - `setup/api-list` = `Backend[]`、`setup/active-uuid` = 当前后端，见 [store/setup.ts](../src/store/setup.ts#L18-L28)。**后端 password（mihomo secret / dae 凭据）明文存于此**。
  - `setup/dae-sessions` = dae bearer token 缓存，见 [api/dae-auth.ts](../src/api/dae-auth.ts#L10)。
  - `cache/*`、`sessionStorage`、IndexedDB（背景 base64、连接历史、GeoIP 块）属于缓存/本地数据。
- 现有导出/导入/核心同步只覆盖 `config/*`：[utils.ts](../src/helper/utils.ts#L42-L80)；`setup/*` 从不导出。`importSettingsFromUrl` 却会写入任意 key（[auto-import-settings.ts](../src/helper/auto-import-settings.ts#L174-L179)），在 URL 模式下必须禁用或收紧。
- “设置完成”没有独立标志，等价于 `activeUuid` 有效且能在 `api-list` 找到（[router/index.ts](../src/router/index.ts#L82-L88)）。

### 2.2 启动与请求链路

- 启动是**急切**的：`main.ts` 直接挂载；路由静态导入 HomePage → [assembly/session.ts](../src/assembly/session.ts#L75) 的 immediate watcher 立刻探测并抓取；`App.vue` 还导入连接历史并立即启动。因此 **manifest、会话、配置必须在导入 router/App 之前解析完**（或在启动前完成异步门控），否则会先按 browser 模式探测、闪 Setup 页，甚至提前发出未认证请求。
- 所有后端 URL 来自 [getUrlFromBackend](../src/helper/utils.ts#L88-L95)；axios 在 [api/http.ts](../src/api/http.ts#L14-L31) 注入 `baseURL` 与 Bearer；Clash WS 在 [api/clash.ts](../src/api/clash.ts#L129-L158) 追加 `token` 查询参数；probe 用裸 fetch（同文件 L160-218）。
- 当前 401 处理：axios 401 会打开后端编辑弹窗（[http.ts](../src/api/http.ts#L65-L76)）；probe 401 被当作“后端密码错误”。URL 模式下 401 必须改为 zashd 会话失效/未登录，绝不能再弹后端密码框。
- 当前没有 503 的专门状态；probe 把 503 当普通 HTTP 错误；[BackendConnectionError.vue](../src/components/common/BackendConnectionError.vue) 会弹出“重试/编辑后端/切换后端”覆盖层。URL 模式需要区分：OIDC 401 / 会话过期、mihomo token/上游 503、zashd 不可达。
- dae 的 `/api/v1`、SSE、登录流程与 Clash 不同，且 discovery 的 `base_path` 未使用；URL 模式不支持 dae。

### 2.3 UI 与图片

- 左下角实际是 BackendSwitch 弹层（[BackendSwitch.vue](../src/components/settings/backend/BackendSwitch.vue)）：后端列表 + “操作”子菜单 + “管理后端”；折叠态由 [SidebarButtons.vue](../src/components/sidebar/SidebarButtons.vue) 提供紧凑入口；移动端没有侧栏，只有底部路由 tab。
- 设置页由注册表 [config/settings-items.ts](../src/config/settings-items.ts)、[SettingsPage.vue](../src/views/SettingsPage.vue) 驱动，新分类需要同步改 `SETTINGS_MENU_KEY`、默认顺序、Search、4 个 locale（`en/zh/zh-tw/ru`，type-check 强制补全）。
- 背景设置 [BackgroundSettings.vue](../src/components/settings/general/BackgroundSettings.vue#L90-L204) 同时支持 URL 输入与上传；上传写 data URL 到 IndexedDB，配置存 `local-image-<ts>`（[indexeddb.ts](../src/helper/indexeddb.ts#L102-L139)）。消费方通过 `backgroundImage` computed 注入 CSS（[App.vue](../src/App.vue#L131-L133)）。
- 自定义分组图标 [IconSettings.vue](../src/components/settings/proxies/IconSettings.vue#L159-L226) 也支持 URL 与上传/drag-drop，data URL 存在 `config/icon-reflect-list`；渲染经 [ProxyIcon.vue](../src/components/proxies/ProxyIcon.vue#L8-L13)（SVG data URL 走 DOMPurify 内联，其余 `<img>`），注入点在 [actions.ts](../src/assembly/proxies/actions.ts#L75-L80)。
- 现有“同步设置”是 mihomo `/storage/zashboard` 的上传/下载（[assembly/storage.ts](../src/assembly/storage.ts)、[DashboardSettings.vue](../src/components/common/DashboardSettings.vue#L287-L306)），与 zashd 配置同步是两件事。URL 模式下必须避免两个真相源互相覆盖。

### 2.4 部署与 PWA

- 当前交付是纯静态：`pnpm build` + Caddy（[Dockerfile](../Dockerfile#L10-L19)、[Caddyfile](../Caddyfile#L1-L6)）。基础路径 `./`，路由是 hash（[vite.config.ts](../vite.config.ts#L36)、[router/index.ts](../src/router/index.ts#L52-L53)）。`manifest.json` 与 VitePWA 生成的 `manifest.webmanifest` 不冲突；PWA 预缓存不包含 json。
- **两个 fallback 会吞掉 API**：
  1. Caddy 的 `try_files {path} /index.html`：若 `/api/*` 不先路由，会返回 200 HTML。
  2. **Service Worker 导航回退**：当前 VitePWA 默认 `navigateFallback: index.html` 且没有 allowlist/denylist；对 `/api/auth/login`、`/api/auth/callback` 等任意同源顶层导航都会返回缓存的 index.html，**直接破坏 OIDC 登录**。由于应用是 hash 路由，应在 [vite.config.ts](../vite.config.ts#L40-L51) 用 `navigateFallbackAllowlist` 把导航回退限制到应用入口（如 `/^\/$/`、`/^\/index\.html$/`），其余路径全部走网络；不要依赖固定的 `/api` denylist（truth 前缀可配置）。已安装的旧 SW 需要一次更新/刷新才能生效，部署时要在发布说明里提示。
- 建议沿用 Caddy 公网入口：它继续服务静态资源和 `/manifest.json`，同时把 `/api/*` 去前缀反代到 zashd；zashd 不负责静态文件。

---

## 3. 总体架构

```
                          ┌──────────────────────────────┐
  Browser (static SPA) ──▶│ Caddy :443                   │
   /manifest.json ────────▶│  /api/*  ── strip /api ─────┐│
   /api/auth/*  ──────────▶│  /manifest.json (static)    ││
   /api/config  ──────────▶│  /api/clash/* (HTTP+WS)     ││
   /api/image   ──────────▶│  /api/auth/* (login/callback)││
   /api/clash/* ──────────▶│                             ││
                          └─────────────────────────────┼┘
                                                        ▼
                                                 ┌──────────────┐
                                                 │ zashd :8787  │
                                                 │ routes /...  │
                                                 └──┬─────┬─────┘
                               ┌────────────────────┘     └──────────────────┐
                               ▼                                             ▼
                         PostgreSQL                                   mihomo controller
                    config / sessions / revisions                (Bearer token injected)
                               │
                               └──────────── OIDC IdP (browser redirect + server token exchange)
```

**两种模式**

| | truth = `browser` | truth = URL（remote） |
|---|---|---|
| 配置真相 | 浏览器 localStorage | zashd Postgres |
| 后端连接 | 浏览器直连 mihomo/dae（同现状） | 浏览器只访问 zashd `/clash`，zashd 反代 mihomo |
| 认证 | 无需登录即可用；同步/登录/图片代理时按需 OIDC | 启动即要求 OIDC；401 自动跳 IdP |
| 静态 UI | 不变 | 同构建产物；启动前读取远程配置 |
| 图片 | URL 输入；若已配置 zashd 目标且已登录则走反代，否则直连 | 全部走 zashd `/image` |
| 写配置 | 本地修改；手动“同步配置” PUT 到 zashd | writer + devmode 下直接编辑面板设置与后端实例；writer+devmode=false 时面板配置只读、mihomo 操作可用；reader 全只读 |

**路径约定**（以 truth = `https://clash.lab.coxre.net/api` 为例）：

- 对外：`/api/auth/*`、`/api/config`、`/api/clash/*`、`/api/image`、`/api/healthz`。
- zashd 内部：`/auth/*`、`/config`、`/clash/*`、`/image`、`/healthz`。Caddy 用 `handle_path /api/*` 去掉 `/api`。zashd 路由不感知前缀。
- `public-url`（如 `https://clash.lab.coxre.net/api`）只用于生成 OIDC redirect URI、cookie Path 和 Origin/CORS 校验，不参与路由匹配。
- 浏览器由 `truth` 推导出：`clashBase = ${truth}/clash`、`configUrl = ${truth}/config`、`imageUrl = ${truth}/image`、`loginUrl = ${truth}/auth/login`。不依赖 manifest 的额外字段。

---

## 4. zashd 技术选型与项目结构

### 4.1 技术栈

| 关注点 | 推荐 |
|---|---|
| 运行时 | Python 3.12+，`uvicorn[standard]` |
| Web 框架 | FastAPI（Starlette） |
| OIDC | **Authlib ≥ 1.9.11**（当前 1.9.12）。注意 2026-12 的高危公告 GHSA-j9px-qhmf-w8c3，低于 1.9.11 的版本不要用；启用 S256 PKCE、state/nonce，并依赖其 discovery/JWKS/ID Token 校验；不对自定义 claims 校验做共享 options 对象的复用。 |
| 数据库 | PostgreSQL 15/16；SQLAlchemy 2.0 async + psycopg 3；Alembic |
| HTTP 反代 | `httpx.AsyncClient`（流式、禁用自动重定向、`trust_env=False`） |
| WS 反代 | `websockets` asyncio client（`additional_headers`、`proxy=None`） |
| 配置 | PyYAML + Pydantic v2；`${ENV}` 展开；secrets 只从环境变量/secret 文件注入 |
| 日志 | structlog JSON，请求 ID，token/cookie/query 脱敏 |
| 测试 | pytest + pytest-asyncio + httpx ASGITransport + testcontainers-postgres + fake IdP + fake mihomo（HTTP+WS） |

### 4.2 目录建议

```
server/
  pyproject.toml
  alembic.ini
  config.example.yaml          # 实际 config.yaml 不入库
  Dockerfile
  migrations/
  src/zashd/
    __main__.py
    config.py                  # Pydantic 配置模型、env 展开
    app.py                     # FastAPI 装配、中间件
    db.py / models.py
    auth/
      oidc.py                  # Authlib 客户端、回调、claims/groups
      sessions.py              # 会话、cookie、CSRF、角色组（allowed/readonly）
      pages.py                 # 403 拒绝页 / 登录错误页（最小 HTML）
    api/
      auth.py config.py proxy.py image.py health.py
    services/
      config_store.py          # 乐观并发、校验、脱敏
      backend_target.py        # active backend → 上游地址 + token
      proxy.py                 # HTTP 流式 + WS 转发
      image_proxy.py           # SSRF 校验、抓取、缓存
  tests/
```

配置通过 `ZASHD_CONFIG` / `--config` 指定，默认 `config.yaml`。密钥通过环境变量注入。启动时做配置校验；迁移由部署步骤执行 `alembic upgrade head`，不要求每个 worker 自动迁移。

---

## 5. 配置模型与 Postgres

### 5.1 与浏览器存储的映射

| 浏览器 | zashd | 说明 |
|---|---|---|
| `localStorage["config/*"]`（原始字符串） | `settings jsonb`：`{"config/key": "raw string"}` | 不做类型解析/重序列化；未知 key 原样保留，兼容未来前端新增设置。 |
| `setup/api-list`（Backend[]） | `backends jsonb`：完整 Backend 对象数组（含 password） | 数据库保存完整模型；HTTP GET 永远脱敏 password。 |
| `setup/active-uuid` | `active_uuid text` | 必须指向 backends 中的 uuid；为空表示未配置完成。 |
| `setup/dae-sessions`、`cache/*`、sessionStorage、IndexedDB | **不保存** | 临时令牌、缓存、连接历史、背景图字节、GeoIP 数据。 |
| 本地同步目标（如 `zashd/sync-target`） | **不保存** | 仅 browser 本地偏好。 |
| 图片配置 | 仅 URL | `config/custom-background-image`、`config/icon-reflect-list` 中的 data URL / `local-image-*` 会被服务端校验拒绝。 |

**“所有配置”的边界**：同步的是可跨设备恢复的持久配置（面板设置 + 后端实例 + activeUuid）；缓存、dae 临时 token、IndexedDB 历史不属于配置。这个边界会在同步对话框中明确展示和确认。

### 5.2 Postgres 表

```sql
CREATE TABLE zashd_config (
  id             smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  schema_version integer NOT NULL DEFAULT 1,
  revision       bigint  NOT NULL DEFAULT 0,
  settings       jsonb   NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(settings) = 'object'),
  backends       jsonb   NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(backends) = 'array'),
  active_uuid    text    NOT NULL DEFAULT '',
  updated_at     timestamptz NOT NULL DEFAULT now(),
  updated_by_sub text,
  updated_by_name text
);
INSERT INTO zashd_config (id) VALUES (1) ON CONFLICT DO NOTHING;

CREATE TABLE zashd_sessions (
  token_hash        bytea PRIMARY KEY,       -- sha256(opaque cookie token)
  subject           text NOT NULL,
  username          text,
  display_name      text,
  email             text,
  groups            jsonb NOT NULL DEFAULT '[]'::jsonb,
  csrf_hash         bytea NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  last_seen_at      timestamptz NOT NULL DEFAULT now(),
  expires_at        timestamptz NOT NULL,    -- 滑动/空闲过期
  absolute_expires  timestamptz NOT NULL,
  revoked_at        timestamptz
);
CREATE INDEX zashd_sessions_expiry_idx ON zashd_sessions (expires_at) WHERE revoked_at IS NULL;
```

- 单例行；不需要租户/用户配置表。可选增加 `zashd_config_history` 做审计/回滚（需同时考虑其中的秘密；首版可不做，只保留 `updated_by`/`updated_at`）。
- 会话只保存身份/组/CSRF/过期信息；**不存 access token、refresh token、id_token**（不做 RP-initiated logout，无需 id_token_hint）。
- OIDC 登录事务（state/nonce/PKCE verifier/return_to/prompt）放短期签名 HttpOnly cookie 或 Authlib 的共享 cache/表；必须一次性、约 10 分钟过期、多 worker 可用。不要放进程内内存。
- 过期会话定期清理。`backends` 中密码可选做应用层加密（key 来自 env）或依赖 DB 静态加密/最小权限；至少保证 HTTP GET 永不返回、日志不打印。**密码按 UUID 做“只写/保留”语义**（见 5.3）：远程编辑不必回显或重传已有 token。
- 不把图片放进 Postgres；图片缓存落磁盘（可选），可随时丢弃。认证/配置/身份 API 响应带 `Cache-Control: no-store`（图片按私有缓存策略）。

### 5.3 配置 API

所有接口都相对于 `truth` 基地址；下表用外部路径说明，zashd 内部去掉 `/api`。

| 方法与路径 | 认证 | 说明 |
|---|---|---|
| `GET /config` | 会话 | 200；返回当前配置（password 脱敏），带 `ETag: "<revision>"`；尚未配置时也返回 200（`configured: false`，backends 为空）。 |
| `PUT /config` | 会话 + CSRF + writer + (devmode 仅配置) | 写配置；支持浏览器全量替换、远程设置自动保存、远程后端增删改/切换；规则见下。reader 或无权限一律 403 `read_only`；writer+devmode=false 配置写入 403 `read_only`。 |
| `GET /auth/session` | 可选 | 未登录 401；已登录返回身份、`role`、`csrfToken`、`devmode` 与 capabilities（`writeConfig`/`writeMihomo`）。 |
| `GET /auth/login?return_to=...&prompt=...` | 公开 | 302 到 IdP；仅允许 `prompt=login`（用于登出后强制重新认证）。只有此端点做重定向。 |
| `GET /auth/callback` | 公开（state cookie） | 换取 token、校验、组/角色判定、建会话、302 回前端；失败/冲突/无权限返回 zashd 错误页。 |
| `POST /auth/logout` | 会话 + CSRF | 撤销会话、清 cookie；204 无重定向（不做 RP-initiated logout）；前端按模式处理重新登录。 |
| `ANY /clash/{path}` | 会话；非安全方法 + CSRF；HTTP 全部校验 Fetch Metadata/Origin；WS 校验 Origin；非 GET 需 writer | 反代 mihomo；reader 的非 GET 返回 403 `read_only`；见第 7 节。 |
| `GET /image?url=...` | 会话 | 反代图片；见第 8 节。 |
| `GET /healthz`、`GET /readyz` | 公开 | 存活 / DB 就绪；不把 IdP/mihomo 故障当作 zashd 不存活。 |

除 `/auth/login`、`/auth/callback`（以及它们失败时的 HTML 错误页）外，所有 API（含 `/auth/session`、`/config`、`/clash/*`、`/image`）成功与失败都返回 JSON（错误统一 `{ "error": { "code", "message" } }`），并带 `Cache-Control: no-store`（图片按私有缓存）；避免 302/HTML 被前端误当成有效响应。

#### GET /config 响应

```json
{
  "schemaVersion": 1,
  "revision": 42,
  "configured": true,
  "settings": { "config/language": "en-US", "config/custom-background-image": "https://example.com/bg.jpg" },
  "backends": [
    {
      "uuid": "…", "type": "clash", "protocol": "https", "host": "mihomo.example.com",
      "port": "9090", "secondaryPath": "", "hasPassword": true,
      "label": "主后端"
    }
  ],
  "activeUuid": "…",
  "updatedAt": "2026-12-18T00:00:00Z",
  "updatedBy": { "sub": "…", "name": "…" }
}
```

- `backends[].password` 永远不返回；用 `hasPassword` 表示是否已设置。`label/host/port/uuid/type` 返回供展示/编辑。
- `settings` 保持原始字符串。**`configured = bool(backends)`**；非空 backends 时必须存在合法 `activeUuid`（见下）。
- URL 模式运行时把返回的 `backends`（脱敏）作为**后端元数据**加载：名称/标签/上游地址供展示与编辑、activeUuid 用于选择活跃后端；但实际 mihomo 传输统一走 `${apiBase}/clash`（见第 9 节），浏览器不持有、不使用后端 token，也不直接连接后端 host/port。

#### PUT /config 语义

请求体：

```json
{
  "schemaVersion": 1,
  "settings": { "config/language": "zh-CN" },
  "backends": [ /* 可省略 */ ],
  "activeUuid": "…"
}
```

规则：

| 场景 | 请求 | If-Match | 语义 |
|---|---|---|---|
| browser 模式“同步配置” | `settings` + `backends` + `activeUuid`（全部必填；password 显式） | **不带** | 全量替换（用户已确认覆盖）；递增 revision；密码按字符串设置。 |
| URL 模式设置自动保存 | 仅 `settings` | 带 | 只替换 settings；保留 backends/activeUuid。 |
| URL 模式后端新增/编辑/删除/切换 | `backends` 和/或 `activeUuid`（可带 `settings`） | 带 | 部分更新；backends 若出现则整体替换（密码按下方保留规则）；activeUuid 可单独更新。 |
| URL 模式首次初始化（SetupPage） | `settings` + `backends` + `activeUuid` | 带 | 初始 revision 通常为 0；成功后进入面板。 |

- **不带 If-Match 仅允许 browser“同步配置”这种全量请求**（必须同时带 settings/backends/activeUuid），否则 400 `if_match_required`。URL 模式的所有写入都带 `If-Match: "<revision>"`；revision 不匹配 → 409。这样远程编辑/自动保存不会静默覆盖其他人的修改，而 browser 同步是用户明确确认的覆盖。
- `settings` 省略：保留；出现：整体替换。
- `backends` 省略：保留；出现：按 uuid 整体替换列表。**密码只写语义**：
  - 某 backend 的 `password` 为字符串 → 设置为该值（空串表示清除）；
  - `password` 省略或为 `null` → 若 uuid 已存在则**保留原密码**，若为新 uuid 则视为空；
  - 客户端回传的 `hasPassword` 忽略（只读字段）。
  这样 URL 面板编辑后端时不必知道/回显 token；browser 全量同步发送实际密码。
- `activeUuid`：最终 backends 非空时，出现则必须等于列表中的 uuid；省略则保留原 active（若原 active 已不在最终列表 → 422，要求显式指定）；最终 backends 为空时 active 必须为空（省略视为空，自动清空）。非空 activeUuid 指向不存在后端 → 422。
- `configured = bool(backends)`；非空 backends 必须有合法 activeUuid，因此不会出现“有后端但未配置”的状态。
- **鉴权顺序**：未认证 → 401；Origin/CSRF 失败 → 403 `csrf_failed`；reader（readonly-grp）→ 403 `read_only`；writer 且 devmode=false → 403 `read_only`；之后才做 payload 校验（400/413/422）。只读/未授权不会泄露配置内容。Reader 即使在 devmode=true 也不能 PUT。
- 成功返回更新后的 GET 响应（新的 `ETag`）。
- 冲突 409 返回当前 revision/ETag，前端提示“配置已在别处更新”，引导重新加载；不要自动强制覆盖。
- 校验：
  - `schemaVersion` 必须存在且等于服务端支持版本，否则 422。
  - `settings` 只能是对象；key 必须 `config/` 前缀、长度/字符限制；值必须是字符串；拒绝 `setup/*`、`cache/*` 混入；未知 `config/*` 接受。
  - 图片 key：`config/custom-background-image` 只能为空或 `http(s)` 绝对 URL；`config/icon-reflect-list` 中每个 `icon` 只能是 `http(s)` URL（拒绝 data URI、`local-image-*`）。旧版本地上传图片会得到 422 和明确错误，前端同步前先预检。
  - `backends`：按 [Backend 类型](../src/types/index.d.ts#L4-L18) 校验必填字段（uuid 唯一、type clash/dae、protocol http/https、host、port、password 可为字符串/null/省略等）；**username、label、disableUpgradeCore、disableTunMode 等现有可选字段必须原样保留**；不校验可达性；未知字段按 `schemaVersion=1` 拒绝（422），新增字段须提升 schemaVersion；token 可为空（URL 模式代理会 503；首次 SetupPage 会要求非空）。`hasPassword` 不作为输入。
  - 容量：总大小默认 2 MiB、单值 512 KiB、key 数 500（可配置）；请求体上限 2.5 MiB；超限 413。
- API 不实现上传二进制；全部通过配置 URL 引用。

---

## 6. OIDC、会话与身份

### 6.1 登录与角色判定

1. 前端未登录时跳转 `${truth}/auth/login?return_to=<当前完整 URL>`（URL 模式启动、运行时 401、browser 同步/账号登录）。显式重新登录/登出后可附加 `prompt=login`。
2. zashd 校验 `return_to`（默认前端根；仅允许 `allowed-origins` 下的 http(s) URL 或站内相对路径；拒绝 `//`、反斜杠、scheme 注入等）；`prompt` 只接受 `login`（可选）。生成 state + nonce + PKCE S256 verifier，存入短期签名事务 cookie；302 到 Keycloak authorization endpoint（`response_mode=query`）。
3. Keycloak 回调 `GET /auth/callback?code&state`：校验 state/一次性/过期、PKCE、换 token、验证 ID Token（签名、iss、aud、exp、nonce、alg；拒绝 none）；从 **ID Token 的 `groups` claim** 读取组（Keycloak；字符串数组，按精确值匹配）。
4. 角色判定（直接成员 = `groups` claim 中精确出现的组，不做继承/模糊匹配；见 6.2 Keycloak 配置）：
   - `allowed-grp` 直接成员 → **writer**（可写角色）；
   - `readonly-grp` 直接成员 → **reader**（只读角色）；
   - 同时是两组直接成员 → **role_conflict**：不建会话，返回 403 页面（提示角色冲突，不暴露组配置细节）；
   - 两组都不是 → **forbidden**：不建会话，返回 403 页面；
   - 访问权限 = allowed ∪ readonly（已确认）。
5. 通过：创建新的不透明会话（256-bit 随机 token，DB 只存 hash），保存 subject/name/email/groups；设置会话 cookie；删除事务 cookie；302 回 `return_to`。
6. 错误处理：state/兑换/校验/Keycloak 不可达 → zashd 错误页（400/502），带“重新登录”，不泄露 token/断言；**不要回前端**造成 401 自动跳转循环。角色冲突/无权限页也不自动重登，提供“重新登录/切换账号”链接；用户需修正 Keycloak 组或联系管理员。
7. 角色在**每次请求**按当前加载的组配置与 session 内 groups 重新计算：
   - 若变成同时属于两组 → 撤销该会话并返回 403 `role_conflict`；
   - 若不再属于任何角色 → 撤销会话并返回 403 `forbidden`；
   - 角色从 writer 变 reader → 后续写请求按 reader 拒绝；前端收到 403 后刷新 `/auth/session` 更新 UI。
   修改 `allowed-grp`/`readonly-grp` 后需重启/重载 zashd；已有会话的组本身不会变（Keycloak 组变更在下次登录生效，TTL 内）。
8. 不实现 RP-initiated logout，不实现 form_post；回调固定 GET query。

### 6.2 配置项与 Keycloak 设置

- 发现：`issuer` + 可选 `discovery-url`（默认 `issuer + /.well-known/openid-configuration`）；也可显式配置 `authorization-endpoint`、`token-endpoint`、`userinfo-endpoint`、`jwks-uri` 以适配特殊网络；不配置 end-session。
- 客户端：`client-id`、`client-secret`（secret 用 env）、`scopes`（默认 `openid profile email`）、`redirect-url`（如 `https://clash.lab.coxre.net/api/auth/callback`，与 Keycloak client 的 Valid Redirect URIs 完全一致）。
- 角色组：
  - `allowed-grp`：可写组列表，值为完整组路径，例如 `["/evr/zashd-lab"]`；
  - `readonly-grp`：只读组列表，值为完整组路径，例如 `["/evr/zashd-lab-readonly"]`，可以为空；
  - 两组都可为数组；**不能有交集**（否则启动报错）；至少一组非空（否则启动报错）；不支持 `"*"` 通配（需要开放给所有认证用户时，请使用实际的组名）。
- 组提取：固定从 ID token 读取 `groups-claim`（默认 `groups`）；必须为字符串数组，逐项精确匹配（区分大小写、去首尾空白）；不读取 userinfo 作为组来源，不做嵌套 claim/分隔符解析（Keycloak 场景足够）。不要把 email 当身份主键，`sub` 是用户主键。
- **Keycloak 配置建议**（实施文档会给出逐步说明）：
  1. 创建 OIDC client（confidential，Standard Flow；client secret 与 zashd 一致；Redirect URI 精确匹配）。
  2. 添加 “Group Membership” mapper 到 ID token（可放在 default client scope 或专用 scope 并设为默认）；Token Claim Name 设为 `groups`；按你的环境**开启 Full group path**，claim 返回直接成员组的完整路径（如 `/evr/zashd-lab`、`/evr/zashd-lab-readonly`）。zashd 的 `allowed-grp`/`readonly-grp` 直接写这些完整路径；`groups` claim 只返回直接成员，因此“直接成员”判定与 claim 精确一致。
  3. 不再需要“区分祖先组/自定义 mapper/Admin API”的兼容逻辑：按你的确认，claim 只包含直接成员；zashd 只对 claim 的完整路径做精确匹配。
  4. 验证方法：用测试用户登录，解码 ID token 检查 `groups` 数组；确保只含其直接组路径；同时加入两个测试组时两个路径都出现（用于冲突拒绝验证）。
- 校验：Authlib 负责 discovery issuer、JWKS 签名、iss/aud/exp/nonce；PKCE S256；`leeway-seconds` 可配；拒绝 unsigned/`alg=none`；如 Keycloak 签名算法非 RS256/PS256，配置允许算法。
- 端点为单 IdP（Keycloak）；多 IdP 不在首版。

### 6.3 会话与 Cookie

- 不透明随机 token（≥256 bit）；DB 存 SHA-256；cookie 属性 `HttpOnly; Secure; SameSite=Lax; Path=<API 基路径>`；无 Domain。
  - 若 `public-url` 路径为 `/api`，Cookie Path 为 `/api`，此时不能用 `__Host-`（要求 Path=/）；可用 `__Secure-` 前缀或普通名。根路径部署可用 `__Host-`。名称可配置。
  - SameSite=Lax 能覆盖 Keycloak 顶层回调；OIDC 事务 cookie 同样 Lax/HttpOnly。跨站（不同 registrable domain）第三方 cookie 不可靠，不支持为默认拓扑。
- TTL：默认会话 8 小时、空闲 1 小时（可配）；滑动更新 last_seen，绝对过期上限；重新登录/轮换 token；登出撤销；过期清理。**不保存 access/refresh/id_token**。
- CSRF：会话内随机 CSRF token（`/auth/session` 返回）。所有**非安全方法**（`POST/PUT/PATCH/DELETE`）——配置写入、登出、代理的状态变更请求——必须带 `X-Zashd-CSRF`，并校验会话绑定 hash、Origin/Referer 与 `allowed-origins`。`GET`/`HEAD` 不要求 CSRF header；对 `/clash` 的**所有** HTTP 请求额外校验 Fetch Metadata（拒绝 `Sec-Fetch-Site: cross-site`；非浏览器客户端无该头时依靠会话）；`/clash` 的 WS 用 cookie + Origin 校验。所有状态变更不用 GET。
- 代理使用服务端 token，因此 CSRF 防护不能只依赖“攻击者不知道 token”。非安全方法的 CSRF 头由 mihomo 层 axios 拦截器自动加；GET 探针不需要 CSRF 头，但必须带凭据并经过 401/503 处理。
- CORS：同源推荐，无需 CORS；跨源仅支持同站子域等允许场景：`allowed-origins` 精确匹配、`Access-Control-Allow-Credentials: true`、允许 `X-Zashd-CSRF` 等头、`Vary: Origin`；禁止通配符与 `Origin: null`；预检 `OPTIONS` 在认证前处理且不携带凭据。跨站（第三方 cookie 被浏览器拦截）不支持。
- 回调/cookie 路径必须来自显式 `public-url`/`redirect-url`，不能从 Host/X-Forwarded-Host 推导（防 host header 注入）。如启用 Uvicorn 的 proxy headers，只信任 Caddy 所在网络/地址；容器/Compose 场景不能硬编码 `127.0.0.1`。本方案不依赖 `X-Forwarded-*` 生成浏览器可见 URL。

### 6.4 身份、登出与只读角色

- `GET /auth/session` 成功返回：

```json
{
  "user": { "sub": "…", "name": "…", "username": "…", "email": "…", "groups": ["…"] },
  "role": "writer",
  "csrfToken": "…",
  "devmode": true,
  "capabilities": { "writeConfig": true, "writeMihomo": true }
}
```

  只返回展示/鉴权所需字段；不返回 token/原始断言。`role` 为 `writer`/`reader`；`writeConfig = (role==writer && devmode)`；`writeMihomo = (role==writer)`。`groups` 用于设置页展示。
- 设置页新增“账户”分类（详见第 9.7 节），显示姓名、用户名、邮箱、组、角色（可写/只读）、zashd 地址与登录状态，提供“退出登录”；browser 模式下若已配置 zashd 目标但未登录，显示登录入口；URL 模式始终显示身份。
- **登出（不做 RP-initiated logout）**：
  - `POST /auth/logout` 撤销会话、清 cookie，204 返回（无 IdP end-session 重定向）。
  - URL 模式：前端清除内存配置/身份后立即跳转 `${truth}/auth/login?prompt=login&return_to=<当前URL>`；`prompt=login` 让 Keycloak 显示登录页，避免 SSO 静默重登（满足“未登录自动跳 IdP”）。Keycloak 的 SSO 会话本身不会被清除；如需彻底登出 Keycloak，请使用 Keycloak 账户控制台。若用户取消登录返回应用，下一次启动仍会按未登录自动跳转（无 prompt 时 SSO 可能直接登录）；此限制在文档中说明（登出行为已确认接受）。
  - browser 模式：仅清除 zashd 身份并留在面板；用户可继续本地使用，或从账户页重新登录。
  - 角色冲突/无权限页不自动重登；页面提供“重新登录/切换账号”链接（可带 `prompt=login`）。要切换账号，建议先登出或用 `prompt=login` 重新认证。
- 只读角色影响：
  - reader：配置 PUT、所有 mihomo 非 GET 变更均被服务端拒绝（403 `read_only`）；GET/WS 订阅、延迟测试 GET、登录/登出、图片可用；UI 显示只读横幅并禁用/隐藏写入口（见 9.6）。
  - writer + devmode=false：配置写入口禁用；mihomo 运行态操作可用（节点切换、连接关闭、规则/核心操作等）。
  - writer + devmode=true：可在 URL 面板直接修改配置与后端。
  - 角色判定失败/组变更：每次请求重算；前端收到 403 `role_conflict`/`forbidden`/`read_only` 时刷新 `/auth/session`，更新角色/只读状态。
- 代理已建立的 WS 在登出/会话过期后不会立即断开；zashd 给 WS 设置最大生命周期/会话关闭码，前端在关闭后复验会话（见 9.6）。

---

## 7. mihomo 反向代理

### 7.1 上游与 token

- 每次请求从 DB 读取当前配置，解析 active backend：
  - 必须存在、`type == "clash"`、`protocol in {http,https}`、host/port 合法，否则 503 `proxy_not_configured`（dae active → 503 `proxy_backend_unsupported`）。
  - `password` 必须非空，否则 503 `proxy_token_missing`。
  - 上游地址优先取配置 `proxy.upstream-url`（可选运维覆盖），否则 `protocol://host:port + secondaryPath`。若使用覆盖地址，token 仍取 active backend 的 password，文档提示二者必须指向同一个 mihomo。
- 请求携带的 `Authorization`、其他认证头、`Cookie`、WS 的 `?token=` 全部**不转发**；zashd 注入 `Authorization: Bearer <stored token>`（WS 握手同样加 header；同时从查询串移除 `token`）。
- 远程运行时浏览器内存中的后端 password 为空（密码只写不读）；任何前端传来的 token/Authorization 都不会被信任或转发；mihomo token 不出服务端。
- 鉴权/角色顺序：未登录或会话失效 → 401 JSON；CSRF/Origin 失败 → 403 `csrf_failed`；reader 的**非 GET**（含 WS 之外的变更方法）→ 403 `read_only`；writer 放行（devmode 不影响 mihomo 变更）；token 缺失/被 mihomo 拒绝 → 503；上游连接失败/超时 → 502/504。**mihomo 的 401/403 绝不原样返回**，否则会触发前端旧逻辑“后端密码错误/编辑后端”。
- WS 订阅是只读操作，reader 允许；握手仍校验会话与 Origin；写/变更 WS 端点不存在（mihomo WS 均为订阅流）。
- 部署要求：mihomo 自身必须设置非空 `secret`，否则 mihomo 不校验认证，zashd 无法识别“错误 token”；同时 zashd 侧仍要求 active backend 配置非空 token。active backend 的 host/port 必须从 zashd 可访问（可配合 `proxy.upstream-url`）。

### 7.2 转发规则

- 外部路径 `${truth}/clash/{path}` → zashd `/clash/{path}` → 上游 `{upstreamBase}/{rawPath}?{rawQuery}`。
- **保留原始编码路径与查询串**，不做 decode/re-encode，直接基于 ASGI `raw_path`/query 拼接；这对含 emoji、`|`、空格、`%2F` 的节点/组名至关重要（也是上一轮测速问题的同类风险点）。上游 host 固定，不做开放代理；拒绝 absolute-form、`//` 开头、反斜杠、控制字符，以及**作为独立路径段**的 `.`/`..`（含整段百分号编码的 `%2e%2e`）；不要拒绝节点名内部的 `..`（如 `US..01`）或名字中的编码斜杠。不使用 `urljoin` 处理用户路径；不自动跟随上游重定向（防 token 泄露到其他 host）。需有经 Caddy 的原始路径（`%2F`、点号、空格、emoji）端到端测试。
- 允许方法：GET/POST/PUT/PATCH/DELETE（覆盖现有 [api/clash.ts](../src/api/clash.ts) 所有端点）；拒绝 TRACE/CONNECT；其他返回 405 JSON。请求体流式转发；默认上限 32 MiB（`/configs` 可能带 YAML）。
- 请求头剥离：`Authorization`、`Cookie`、`Host`、`Origin`、`Referer`、`X-Forwarded-*`、hop-by-hop（Connection/Keep-Alive/Proxy-*/TE/Trailer/Transfer-Encoding/Upgrade）；由 httpx 重建。保留 `Accept`、`Content-Type`、`User-Agent`、查询参数、条件头等。WS 保留子协议/必要参数。
- 响应：过滤 hop-by-hop、`Set-Cookie`、`WWW-Authenticate`、上游 CORS 头；保留 status/Content-Type 等；CORS 由 zashd 自己按配置设置。上游 401/403 → 503（见上）；其他状态透传。
- 流式/长连接：httpx 使用 `stream()`、`aiter_bytes` 并关闭上游压缩（或正确透传 content-encoding）；请求/响应流式，客户端断开时取消上游；读取超时可配置/长连接不设短超时。Caddy 对 API 路径设置 `flush_interval -1` 防止缓冲。
- WS：Starlette WebSocket 端点；用 `websockets` 连接上游（`additional_headers={"Authorization": ...}`、`proxy=None`、限制消息大小，connections 可能很大），双向转发 text/binary，传播关闭码与取消；校验 Origin 白名单；对会话失效/断线定期或断开处理。认证/token 错误在握手阶段尽量返回 401/503（利用 ASGI WebSocket denial response；如服务器不支持则明确 close code 并在前端停止重连）。不在日志中记录 token 查询串。
- 代理是固定上游 + 固定路由，不是开放代理；但 **mihomo 自身的 API 具有 SSRF/控制能力**（`POST /configs`、延迟测试的 `url` 参数、provider healthcheck 等）。因此 writer 组必须是可信管理员；reader 只能读/测速，不能变更，但仍能读取 mihomo 状态（节点/连接/规则等），需信任。不要把 URL 模式权限给不可信用户。

### 7.3 错误码与前端映射

| 场景 | HTTP | code | 前端行为 |
|---|---|---|---|
| 无/失效会话 | 401 | `unauthenticated` | URL 模式自动跳 IdP；browser 同步关闭登录流程 |
| reader 写操作 / writer+devmode=false 写配置 | 403 | `read_only` | 显示只读提示；刷新 `/auth/session` 同步角色/只读状态（预检已显示则一般不请求） |
| 不在任一角色组 | 403 | `forbidden` | 显示无权限/退出；不自动重登 |
| 同时直接属于 allowed/readonly 两组 | 403 | `role_conflict` | 拒绝登录/撤销会话；错误页说明角色冲突；修正 Keycloak 组后重登；不自动循环 |
| CSRF/Origin 失败 | 403 | `csrf_failed` | 刷新会话，提示重试 |
| revision 冲突 | 409 | `revision_conflict` | 提示配置已更新，重新加载/合并 |
| token 缺失/为空 | 503 | `proxy_token_missing` | 显示“mihomo token 未配置”；有写权限者到后端设置/SetupPage 配置 token；不弹旧的浏览器式编辑弹窗 |
| token 被 mihomo 拒绝 | 503 | `proxy_token_rejected` | 同上，提示 token 错误 |
| 无 active/dae/地址无效 | 503 | `proxy_not_configured` / `proxy_backend_unsupported` | 显示对应说明 |
| 上游不可达/超时 | 502 / 504 | `proxy_upstream_unreachable` / `proxy_upstream_timeout` | 显示 mihomo 不可达/重试；不跳登录 |
| zashd 不可达/DB 错误 | 502/503 | — | 启动错误页/重试；不回退 browser |

---

## 8. 图片 URL 化与反代

### 8.1 前端行为

- 背景 [BackgroundSettings.vue](../src/components/settings/general/BackgroundSettings.vue)：
  - 去掉上传按钮、file input、FileReader、IndexedDB 写入和上传后的亮度检测逻辑；只保留 URL 输入 + 校验（必须是 `http(s)` 绝对 URL，不能是 `data:`）。
  - 旧配置里 `local-image-*` 仍可在 browser 模式和旧 IndexedDB 下显示（兼容读取），但同步预检会报错，要求替换为 URL。URL 模式下服务端不会出现此值。
- 自定义分组图标 [IconSettings.vue](../src/components/settings/proxies/IconSettings.vue)：
  - 去掉 file/drag-drop/上传，只保留 URL 输入（占位符“Icon URL”）；新条目只接受 http(s)。
  - 旧的 data URI 图标（包括 SVG data URL）在 browser 模式继续由 [ProxyIcon.vue](../src/components/proxies/ProxyIcon.vue) 渲染；不参与同步；需要替换为 URL。URL 模式的数据中不会包含。
- 统一解析器（建议 `src/helper/image-url.ts` 或 runtime 模块）：
  - `resolveImageUrl(raw)`：`data:` / 旧 `local-image-*` / 非 http(s) → 原样；否则在“图片反代可用”时返回 `${apiBase}/image?url=${encodeURIComponent(raw)}`。
  - 背景：`backgroundImageSource` 改用解析器；为保留现有每日刷新语义，把 `v=YYYY-MM-DD` 加到**原始图片 URL** 上再编码（或显式计入反代缓存 key），不要只加在代理外层导致缓存不刷新；并确保 CSS `url('...')` 的引号/转义安全。
  - 自定义图标：在 [actions.ts](../src/assembly/proxies/actions.ts#L75-L80) 注入 `proxyMap` 时使用解析后的 URL；设置页预览同样使用解析器。**不改** provider 自带图标（不属于用户图片配置）；如后续要统一也可在 ProxyIcon 集中处理。
  - 可用的判定：
    - URL 模式：会话通过且 `apiBase` 与页面**同源**时始终可用；跨源 URL 模式本身不推荐（cookie/CORP/第三方 cookie），其图片由浏览器直连或直接报错。
    - browser 模式：保存了 zashd 目标、当前已登录且目标与页面**同源**时可用；未配置/未登录/跨源目标 → 直连原 URL（不会因 401 跳登录，也不阻塞页面）。跨源目标若未来要代理，需单独设计 CORS/凭据与 CORP，首版不做。
  - 响应式：browser 模式启动时若配置了目标，会启动时获取 session；身份从无到有后图片 URL 自动切到反代。图片请求失败（会话过期）仅表现为图片缺失，下一次 API 调用 401 会触发重新登录。
- 其他：
  - 不代理 mihomo 返回的 provider 图标；不拦截自定义 CSS 中手写的 `url(...)`（浏览器仍会直接请求）；GeoIP 数据库、IP 检测、测速目标 URL 等也保持直连。这些在文档中明确为范围外。
  - 上传相关 IndexedDB 写入/清理代码可保留只读兼容路径；同步时不再丢弃背景/图标（因为已无 data URI），而是预检拒绝旧值。
  - 旧版“根据背景亮度自动切换主题”属于上传流程；URL 化后可移除，或改为经代理同源图片加载后检测（可选，不阻塞主需求）。建议首版移除该自动检测，保留手动主题。
- **同步预检**：快照时检查背景/图标是否含 legacy data/local-image；如存在，列出条目并阻止同步，提示先改为 URL。服务端也做相同校验（双重保障）。

### 8.2 服务端 `GET /image?url=`

- 鉴权：OIDC 会话（未登录 401 JSON）；首版仅 GET（不支持 HEAD，避免无法做内容校验的歧义）；不需要 CSRF（只读、无状态变更）；仅面向同源页面使用（响应 `Cross-Origin-Resource-Policy: same-origin`）。
- 参数：必须是一个完整的 `http(s)` URL；默认只允许 HTTPS（`allow-http: true` 可显式放开 HTTP）；拒绝 data/file/ftp、带 userinfo、控制字符、过长 URL、非 http(s) 端口策略（可配）；解析失败 400。
- SSRF 防护：
  - 解析 DNS（全部 A/AAAA），拒绝 loopback、private、link-local、CGNAT、multicast、unspecified、reserved、IPv4-mapped IPv6、云 metadata 地址等；解析失败失败关闭。
  - 不跟随重定向（或每次重定向重新校验并限制次数）；推荐直接拒绝 3xx。
  - 防护 DNS rebinding：连接时固定已校验 IP（或使用自定义 transport 解析并连接已校验地址），并设置 Host 头；配合 egress 网络策略。
  - 不转发浏览器的 Cookie/Authorization/Referer；使用独立 httpx client（`trust_env=False`、单独 UA、超时）；不记录完整 URL 查询串（可能含签名）。
  - 并发限制/限速；响应大小流式计数上限（默认 5 MiB，超限中断）；连接/读取超时。
  - 禁止代理到自身或 allowlist 之外（public 模式下至少阻止 zashd 自身 origin/内网）。
- 内容校验：先看 Content-Type，再校验 magic bytes；允许位图（PNG/JPEG/WebP/GIF/AVIF）默认；**SVG 默认拒绝**，可通过 `allow-svg: true` 显式开启，开启时响应带 `Content-Security-Policy: sandbox; default-src 'none'; style-src 'unsafe-inline'`、`X-Content-Type-Options: nosniff`、`Content-Disposition: inline`，前端只通过 `<img>`/CSS 使用。若需要直接代理 SVG 图标，这是配置选择（已确认默认拒绝、可开启）。
- 反代响应：`Content-Type`、`Content-Length`（若已知）、`Cache-Control: private, max-age=...`、`X-Content-Type-Options: nosniff`、`Cross-Origin-Resource-Policy: same-origin`；不要透传上游 Set-Cookie/CSP/编码问题。
- 缓存（建议实现，可后置）：按 URL 的 hash 落磁盘，受总容量/时效限制；避免重复抓取外部图；缓存条目不包含用户凭据；缓存命中仍走鉴权。缓存失败不得缓存错误响应。背景 URL 的 `v` 日期参数可作为缓存刷新。
- 部署模式：`image-proxy.mode: public`（默认，允许任意公网 http(s) 图片，但强制上述 SSRF/内容/大小防护）或 `allowlist`（仅 `allowed-hosts` 精确/后缀匹配，SSRF 风险更低）。考虑“用户只提供图片 URL”的可用性，默认 public；对安全敏感部署建议 allowlist。

---

## 9. 前端设计

### 9.1 启动与 truth 解析

新增 runtime 层（建议 `src/assembly/runtime/`）：

- `manifest.ts`：请求**站点根** `new URL('/manifest.json', location.origin)`（`cache: "no-store"`、`Accept: application/json`、短超时）。按你的描述，即使 UI 挂在子路径（如 `/ui/`），manifest 仍在 origin 根；该约定会被测试覆盖。
  - 200 + 合法 JSON：`truth === "browser"` → browser；否则解析/校验为 http(s) URL 或站内绝对路径，规范化（去末尾斜杠；拒绝 credentials/query/fragment 等不合法形态）→ remote，`apiBase`。**不读取/不支持额外字段**。
  - 404，或 200 但非 JSON/是 HTML（Caddy/SPA fallback 返回 index.html）：若 last-known 是 remote → 启动错误/重试（**fail closed**，不能因为 manifest 丢失/被 fallback 就掉进 browser）；若 last-known 是 browser 或没有记录 → browser（兼容旧部署）。一旦观察到 remote，后续缺失不自动回退；要切回 browser 应显式写 `{"truth":"browser"}`。
  - 非法 JSON / truth 非法 → 启动错误页（不要静默进 browser，避免绕过认证的误配置）。
  - 网络错误/5xx：若上次已知模式是 remote，则错误/重试（fail closed）；若上次是 browser 或没有记录，则 browser（保留 PWA 离线能力）。last-known 存在本地非同步 key。
  - manifest 变化在下次整页加载生效；不做实时轮询。首次访问且 manifest 缺失时无法与旧部署区分，只能按 browser；这是兼容旧站点的必然取舍（文档明确）。
- `boot.ts`：**boot 必须先于任何读取配置的模块执行**。当前 `main.ts` 静态导入 `@/helper` 与 `@/i18n`，二者又导入 `store/settings`；`store/settings.ts` 在 import 时创建约 100 个 `useStorage` ref 并执行 localStorage 迁移。VueUse 在调用时捕获 storage 对象，因此只把 createApp/router 移入动态模块是不够的。`main.ts` 必须只保留最薄的 boot 引导（以及 loading/error 渲染）；boot 完成 runtime storage 初始化/配置注入后，再动态 import 新的应用入口（如 `src/app.ts`），由它导入 `helper`、`i18n`、router、App，并执行 `applyCustomThemes`/`applyCustomCSS`/`applyKsuTheme`、`loadFonts`。启动迁移/补默认值产生的写入要抑制，不能触发自动保存。
  - browser：读取合法的同步目标（本地 key）；若目标存在可先尝试 `GET /auth/session`（超时/401 忽略，不跳转），记录身份/CSRF/角色；然后导入应用。
  - remote：`GET /auth/session` → 401 则 `location.replace(loginUrl(return_to=location.href))`；其他错误显示启动错误/重试；成功 → `GET /config`：
    - `configured=true`：把服务端 `settings`、**脱敏后的真实 backends** 与 `activeUuid` 预置进内存；建立远程传输覆盖（见 9.2）；若 active 为 dae → 进入“不支持”状态（不启动 dae 驱动；可切换/管理后端，见 9.5）；否则导入应用。
    - `configured=false`：预置服务端已有的 `settings`（可能为空）与空的 backends/active，不建立 mihomo 会话；导入应用，路由守卫把页面带到 `/setup`。`SetupPage` 在 URL 模式走远程初始化（见 9.5）；不显示阻塞空态。reader / 无写权限时 SetupPage 只读提示。
  - 启动过程显示轻量 loading/error 状态（在 index.html 或最小 Vue 页面），避免闪 Setup。
  - 401 重定向计数/单飞：防 cookie 不可写等情况导致循环；连续失败显示错误与“重新登录”。
- 路由守卫：URL 模式仅在 `configured=false` 时允许进入 `/setup`；已配置后 URL 模式禁止 SetupPage，避免覆盖已有配置；配置修改走设置页/后端管理。browser 模式保留现有逻辑（含 URL 参数自动后端、origin auto-detect）。
- 必须测试：URL 模式启动全程不读写浏览器 localStorage（除 last-known/本地 target 等非配置 key）；远程语言/主题/CSS 生效；当前 browser 配置不被覆盖；空配置进入 SetupPage；有配置但 active dae 的错误/切换路径。

### 9.2 运行时存储、控制面客户端与远程传输

- **存储层**：
  - browser 模式：`runtimeStorage` 必须**就是 `window.localStorage` 对象本身**，不能是包装器；VueUse 14.4 内部用 `storage instanceof Storage` 决定是否监听跨 tab `storage` 事件，包装器会丢失该能力。browser 模式行为与跨 tab 不变。
  - remote 模式：`runtimeStorage` 为内存 `Map`（实现 `getItem/setItem/removeItem`），启动时由服务端配置填充；**不读写浏览器配置类 localStorage**。页面刷新重新拉服务端配置；不支持离线启动 URL 模式（fail closed）。浏览器原配置完整保留。
  - [use-storage.ts](../src/composables/use-storage.ts#L5) 默认 storage 改为 `runtimeStorage`；直接调用 localStorage 的配置读写（[store/settings.ts](../src/store/settings.ts#L34-L113) 迁移、[helper/utils.ts](../src/helper/utils.ts#L42-L80) 导入导出/reset、[auto-import-settings.ts](../src/helper/auto-import-settings.ts) 等）重构为通过存储适配器，或在 URL 模式下禁用。**`store/proxy-folders.ts` 显式传了 localStorage 第三参数，必须去掉**，否则 URL 模式会绕过服务端配置/只读/自动保存，browser 模式也可能绕过适配器。`cache/*` 走 useStorage 的进入内存；直接 localStorage 的缓存（reverse-dns/fetchWithLocalCache）可保留为全局缓存。
  - remote 内存键包括：服务端 `settings` 的 `config/*`；服务端回传的 backends（脱敏，`password` 不复现，保留 `hasPassword`）；`setup/api-list` = 这些后端；`setup/active-uuid` = `activeUuid`。不写真实密码、dae 会话、缓存。
- **zashd 控制面客户端（必须与 mihomo 请求层分离）**：
  - 新增独立的 `zashdClient`（推荐 `fetch` 封装，或独立 `axios.create`，**不挂载 `api/http.ts` 的拦截器**），专门调用 `/auth/session`、`/auth/logout`、`/config`（GET/PUT）、同步 PUT、健康检查。它只带 cookie/credentials 与（非安全方法的）`X-Zashd-CSRF`，**不带 mihomo `Authorization`**；自行处理 401/403/409/503 的 JSON 错误，并维护 `If-Match` 所用 revision。
  - 现有全局 axios 实例只服务 mihomo（远程统一走 `apiBase/clash`）；其 baseURL 由 `getUrlFromBackend` 等解析。**禁止**用全局 axios 调 `/config` 或同步 PUT：否则 baseURL 会变成 `/clash/config`，会误带 mihomo Bearer，且 401 会打开旧的后端编辑弹窗。同步/后端写请求体里的 backends/password 是“配置内容”，不是认证头；控制面只用 cookie + CSRF。
  - 测试必须断言：控制面请求不携带 mihomo Authorization；自动保存实际打到 `${apiBase}/config`；同步 PUT 打到 `${target}/config` 而不是 `/clash/config`。
- **远程传输覆盖（不再使用“单合成后端”假设）**：
  - URL 模式下，所有 mihomo API/WS/probe 的基地址统一解析为 `${apiBase}/clash`（例如在 `getUrlFromBackend` 的远程分支 / API 层统一 resolver 中实现；见 `assembly/session.ts`、`api/http.ts`、`api/clash.ts`、`api/dae.ts` 等入口）。后端对象的 `host/port/protocol/secondaryPath` 只用于：① 展示/编辑；② 传回 zashd 作为上游地址；**不用于浏览器直连**。
  - 后端 password 在远程内存中为空；axios/WS 不会带有效 mihomo token；zashd 按服务端 active backend 注入。WS 的 `?token=` 为空并会被剥离。
  - 后端切换/编辑/新增后：zashd active backend 改变 → 前端重载（或重新 boot）使 active backend、label、IDB/来源 IP scope 对齐；传输基地址不变。
  - 列表探测：URL 模式下所有后端都通过同一个 zashd 代理，逐后端探测会得到同一结果；因此禁用/隐藏 `useBackendListProbe` 的多后端状态点，只显示 active 后端经代理的实时状态；切换后重载再探测。
  - 级联：后端 label/标题来自真实后端；provider/connection 正常；Core 识别依赖代理 `/version`；dae 后端不实例化 dae 驱动。
- **模型同步**：URL 模式设置自动保存只发 `settings`；后端实例变更走专门的后端写流程（backends/activeUuid + If-Match，密码保留语义）；browser 模式同步仍是全量替换。后端写成功后整页重载，避免浏览器侧 token/active 状态与 zashd 不一致。

### 9.3 角色、自动保存与只读

- `/auth/session` 的 `role` / `capabilities.writeConfig` / `capabilities.writeMihomo` / `devmode` 决定：
  - **writer + devmode=true**：配置可写（面板设置自动保存、后端管理可用），mihomo 变更可用。
  - **writer + devmode=false**：配置只读（隐藏/禁用配置写入口、后端管理不可用、不发送配置 PUT）；mihomo 变更可用。
  - **reader（readonly-grp）**：配置和 mihomo 变更全部禁用；只读横幅；只保留 GET/WS 订阅、延迟测试 GET、登录/登出、图片。
  - 403 `read_only`/`role_conflict`/`forbidden`：刷新 `/auth/session`，按最新 role/capabilities 更新界面；必要时重新登录。
- **自动保存（仅 writer + devmode=true）**：
  - 启动抑制：boot 填充服务端配置及启动期迁移产生的写入不得触发保存；首轮 revision/会话就绪后再开启自动保存。
  - remote 存储对 `config/*` 的写入触发防抖保存（如 500ms），聚合为一次 `PUT /config`（`If-Match: "<revision>"`、`settings`、`X-Zashd-CSRF`）。保存队列串行；成功后更新 revision/ETag；新写入合并到下一次。
  - 409：获取最新配置/提示“已在别处更新”；可重新加载，不自动覆盖。403 read_only：切只读并刷新 session。401：跳登录。网络/5xx：保留内存 dirty，退避重试，界面显示“未保存/重试”。
  - 不自动保存 cache；`config/*` 删除（ref 置 null）从 settings snapshot 消失，服务端整体替换 settings 即删除。
  - 后端实例变更通过 `9.5` 流程；与自动保存共用串行队列，避免 revision 竞争。
- **只读/写入口收口**：
  - 配置写入口（writer+devmode 才可用）：设置中的 General/Overview/Proxies/Connections 等纯面板配置分类、Settings 自定义设置页（hiddenSettingsItems/settingsMenuOrder）、DashboardSettings 的导入/重置/同步/核心设置同步、后端实例增删改/切换、代理文件夹管理及 activeId、图标/背景编辑、来源 IP 标签、ConnectionTable 的 table-column-width/排序等隐式持久化控件。
  - Backend 分类混合了 mihomo 运行态设置与少量面板配置（check-upgrade-core、auto-upgrade-core、display-all-features）：按 key 分类；writer+devmode=false 时面板配置禁用、mihomo 操作保留；reader 时 mihomo 操作也禁用。
  - reader 额外禁用：节点/分组选择、连接关闭、规则/规则提供者变更、代理提供者更新/健康检查之外的状态变更、核心升级/重启/重载/配置更新、缓存清理、核心设置上传/删除等所有非 GET；延迟测试（GET）可保留为只读诊断。
  - 服务端始终是最终防线：reader 的配置 PUT / 非 GET 代理请求 403；writer+devmode=false 的配置 PUT 403。前端 runtime storage 对 durable key 的写入口在 configWritable=false 时拒绝 setItem/removeItem 并不排队保存；嵌套 ref 的临时内存变更不保证立即回滚，但不会持久化，刷新/重进后回服务端状态。测试覆盖 table-column-width、settings customization、proxy folders 等易漏写入点及 reader 的 mihomo 写请求。
- 与多端的关系：无实时推送；同一页面保存用 revision；另一客户端/browser 同步改过时 409。首版不做 WebSocket 推送配置。

### 9.4 browser 模式“同步配置”

- **定位**：browser 模式的迁移捷径，不是 URL 模式编辑配置的唯一方式；URL 模式可直接在面板里配置。
- **入口**：左下角 BackendSwitch 弹层新增一行“同步配置”（browser 模式显示；折叠/展开都通过同一弹层到达）。**同时在 DashboardSettings 中提供同一入口**（Settings 页、SetupPage、移动端都可达，且不依赖 activeBackend；BackendSwitch 在无活动后端/移动端不可达）。不要与现有的 mihomo “从核心下载设置”混淆，使用独立 i18n key/文案“同步配置 / Sync Configuration”。
- **对话框**：
  - 目标地址：输入框，默认上次保存的本地目标，否则 `${location.origin}/api`；提示“zashd 的 API 基地址（含 /api 前缀）”。保存到本地非同步 key（如 `zashd/sync-target`）。
  - 摘要：将同步的配置项数量、后端数量、当前 active backend label；明确说明“将覆盖 zashd 当前配置；不含缓存/dae 临时 token/连接历史/本地上传图片”；提示 token 非空/后端地址需 zashd 可达/dae 在 URL 模式不支持。**不提供/修改 zashd 的 readonly-grp 等角色配置**。
  - 预检：旧版上传图片（背景 local-image / 图标 data:）→ 阻止并列出；无活动后端 → 警告（URL 模式将进入配置页）；active backend password 为空 → 警告 URL 模式代理会 503；dae 类型 → 提示 URL 模式不支持。
  - 确认按钮（可带 showConfirmDialog 风格覆盖确认）。
- **流程**：
  1. `GET ${target}/auth/session`（带 credentials）。若 401 → 把待同步意图写入 sessionStorage（目标 + 时间戳 + 当前 URL，**5 分钟 TTL、一次性消费**；取消/关闭对话框即清除），跳转 `${target}/auth/login?return_to=<当前URL + sync标记>`；zashd 回调回来后，boot 识别标记、校验 target 与当前目标一致，再自动继续同步（用户已在对话框中确认过）。stale/不匹配的意图直接丢弃，不静默覆盖。
  2. 已登录但 `writeConfig=false`（reader 或 devmode=false）→ 直接报错“zashd 当前为只读/无写权限，无法同步配置”；也可让 PUT 返回 403 后提示。reader 无法通过 browser 同步写入。
  3. 获取最新 session/csrf；快照 browser 配置；`PUT ${target}/config`（带 backends/settings/activeUuid，不带 If-Match；带 CSRF）。backends 密码显式发送。
  4. 成功 toast（含 revision）；失败按 401/403/409/413/422/网络分类提示；若 PUT 时遇 401，带 pending 意图重新登录并续传；`notifyRequestError` 可复用但注意现有通知用 innerHTML 渲染错误文本，需转义/固定文案。
  5. 不清除浏览器本地配置；同步后切到 URL 模式由管理员编辑 manifest；可提示“配置已就绪”。URL 模式登录后直接读取该配置并进入面板（空配置例外会进入 SetupPage）。
- **认证与 CORS**：同源默认无需 CORS；跨源需 zashd allowed-origins/CORS + cookie；返回 URL 必须被 zashd 允许。若目标不是 zashd/返回 HTML，提示“不是有效的 zashd API”。
- **非 devmode/reader**：401 → 登录 → 看到只读/无权限错误，符合“正常报错即可”。
- **“未认证请求认证”**：通过整页跳转 IdP；browser 配置在 localStorage 中不会丢失；代价是一次页面跳转。返回后自动继续同步。
- **browser 模式账号登录**（无待同步操作）：同样跳 IdP，返回后留在当前页面；用于图片反代/查看身份。
- 本地目标地址与身份在 browser 模式启动时若有目标则获取 session（401 不跳转）。Account 设置页显示目标与登录状态，便于修改/登录。

### 9.5 URL 模式：空配置初始化与后端管理

#### 9.5.1 空配置进入 zashboard 配置页

- URL 模式启动 `GET /config` 得 `configured=false`（backends 为空）时：不显示阻塞空态；预置服务端已有 settings/空后端，导入应用，路由到 `/setup`。
- `SetupPage` 的 URL 模式分支（与 browser 模式分支区分）：
  - 跳过 `getBackendFromUrl`/`getOriginBackend`/autoDetect/本地可达性探测；不添加浏览器本地后端；不调用 `syncSettingsFromCore`。
  - 表单：type 固定 `clash`（不显示 dae）；字段为 protocol、host、port、secondaryPath、label、password（mihomo token）。文案说明：**host/port 是 zashd 访问 mihomo 的地址**，不是浏览器地址；token 应对应 mihomo 的非空 secret；首次初始化要求 token 非空（否则代理必然 503）。
  - 可写条件：`capabilities.writeConfig`（writer + devmode）。reader / devmode=false 时显示只读提示、禁用提交；用户可查看账户/登出。
  - 页面需提供当前身份（姓名/组/角色）与登出入口（Account 入口或按钮）；隐藏/禁用 DashboardSettings 中会写本地配置或 mihomo 核心存储的导入/重置/核心同步/浏览器同步入口；保留语言/主题等只读外观项（若可安全应用）。 
  - 提交流程：
    1. 构造新 backend（uuid 新生成；type clash；password 用户输入；其余字段），携带当前内存 settings、`backends=[new]`、`activeUuid=new.uuid`、`schemaVersion`，用控制面 `PUT /config`，带 `If-Match: "<当前 revision>"` 与 CSRF。
    2. 409 → 另一处已初始化/修改：重新拉配置/重载（可能直接进入面板或重新进入 Setup）；401 → 登录；403 → 提示只读/权限。
    3. 成功后保存新 revision；用 zashd 代理调用 `/clash/version` 做连接验证（需要会话；GET；无需 CSRF）：
       - 200 且版本有效 → 整页重载，boot 读取配置进入面板；
       - 503/502/504 → 在 SetupPage 显示明确错误（token 错/缺失、上游不可达）；配置已保存，用户可修改后再次提交（带最新 If-Match）；如刷新/离开，则进入面板并显示远程错误层，可在后端管理里改。提供“仍进入面板”链接（可选）。
    4. 成功后不再写浏览器本地设置；后续面板配置自动保存到 zashd。
  - 若空配置 + reader 或无 devmode：无法初始化；提示“zashd 当前为只读/当前用户只读，无法创建初始配置”，并保留登录/登出。
- 说明：首次 setup 之后，所有后续配置编辑都在面板内完成；URL 模式不再触发 SetupPage。若用户删除全部后端，则 `configured=false`，重载后回到该 SetupPage。

#### 9.5.2 URL 模式后端管理（增删改/切换）

- 后端实例是配置的一部分；writer + devmode 可在 URL 面板直接管理，不再要求回 browser 模式。
- 入口/UI：复用设置页 Backend 分类的列表/表单（或等价的远程后端管理组件），受 `capabilities.writeConfig` 门控；BackendSwitch 切换也走远程写流程。reader / writer+devmode=false 时隐藏/禁用增删改与切换入口。
- 由于 GET 不返回密码、运行时 password 为空：
  - 表单用 `hasPassword` 展示“已设置 token”；密码输入框留空表示“保持不变”；填写新值表示更新；提供“清除 token”操作（发送 `password: ""`）。保存时未修改则发送 `password: null`/省略，由服务端按 uuid 保留。
  - 新增后端需填写 token（推荐必填；空值允许但代理会 503，并警告）；type 固定 clash（不提供 dae）。已有 dae 后端在 URL 模式仅展示“不支持”，不可激活/编辑（可删除）。
- 写流程（新增/编辑/删除/切换）：
  1. 等待/串行化当前自动保存队列（或复用配置写队列），确保使用最新 revision；如带上 settings 则用当前内存 settings 一并提交。
  2. 控制面 `PUT /config`，带 `If-Match`、CSRF：
     - 切换：`{schemaVersion, activeUuid}`（或同时带 backends 以保留/更新，但非必须）；
     - 新增/编辑/删除：`{schemaVersion, backends, activeUuid?}`；涉及 active 删除时显式给出下一个 active 或空；空 backends 时 activeUuid 为空；新增通常设为 active。
     - 密码按 9.5.2 的只写/保留规则。
  3. 成功后**整页重载**（重新 boot 读取配置、脱敏 backends、activeUuid），使 active/标签/来源 IP scope/探测一致；重载前不并发发 mihomo 请求。409 → 提示并重载；401/403 → 对应处理。
  4. 保存后如果 active 后端不可用（503/502/504），面板显示远程错误层并保留后端管理入口；用户可继续修正。切换/保存不再要求预先探测候选后端（浏览器无法直接探测）。
- 运行时约束：
  - 传输统一走 `${apiBase}/clash`；后端 host/port 仅作为 zashd 上游地址与展示。
  - 禁用逐后端列表探测（所有后端都经同一代理）；仅探测 active；切换后重载再探测。
  - dae：URL 模式不实例化 dae 驱动。若 active 为 dae：启动进入“不支持”错误页/面板错误层；writer+devmode 可通过后端管理切到 clash（或删除 dae）；否则提示在 browser 模式切换后同步/联系管理员。
  - active 后端被删除、或全部删除：按上述规则 activeUuid 空/重载；全部删除后回到 SetupPage（若仍有写权限）；只读用户看到空配置只读提示。
- 与 browser 模式的差异：browser 模式的预保存可达性探测（`useBackendReachability`）不适用于 URL 模式；表单保存按钮不应依赖候选探测在线。

### 9.6 401/403/503、WS 与旧 UI 收口

- **axios 拦截器**：在 URL 模式，401 不再打开 BackendManager；统一触发 `redirectToLogin(currentUrl)`（单飞、带循环保护）；browser 模式保持现有 401 逻辑（直连 mihomo 时）。非安全方法带 CSRF 头，所有 mihomo 请求带 credentials；控制面请求走独立 client。
- **两条探测路径都要处理**：`probeClashChannel`（裸 fetch，用于可达性/后端列表）与 `assembly/version.ts` 的 `fetchClashVersion`（全局 axios，用于 Core 识别）。URL 模式下 401 → 登录；503 → 读取 `error.code` 并显示 mihomo 配置错误；不把错误 token 显示成“密码错误”。[BackendConnectionError.vue](../src/components/common/BackendConnectionError.vue) 在 URL 模式改为/替换成远程错误层：显示 zashd/mihomo 状态、重试、登出；若 `writeConfig` 提供“打开后端设置”/“打开配置页”入口（后端管理已可在 URL 面板使用），不再使用浏览器模式的“编辑/切换浏览器后端”弹窗；reader 只显示状态/重试/登出。
- **角色/只读响应**：403 `read_only` → 刷新 `/auth/session`，按 role/capabilities 切只读并提示；403 `role_conflict`/`forbidden` → 显示错误与登出/重新认证；不要继续重试写请求。reader 的 mihomo 写操作被 403 时同样刷新状态。
- **WS 契约**：浏览器 WebSocket API 不暴露握手 HTTP 状态，`ReconnectingWebSocket` 又会自动重连，因此不能只靠“握手返回 401/503”。zashd 在握手时校验会话与 Origin；设置 WS 最大生命周期为会话剩余时间与短周期（如 15 分钟）的较小值，到期或会话失效时用应用关闭码（如 `4401` 未登录/过期、`4503` token/上游不可用）关闭，并尽可能在握手阶段发送 401/503 denial response。前端扩展 `createClashWebSocket`：收到关闭事件后调用控制面 `revalidateRemote()`（`GET /auth/session`；401 → 跳登录；再用控制面/探测查 `/version`，503 → 显示 mihomo 错误）；对 `4401`/`4503` 等致命关闭**停止自动重连**并提示，其余按退避重连。登出跳转本身会关闭页面连接；另做 WS 最长生命周期，避免会话撤销后旧连接无限存活。`/image` 401 无法跳转，只表现为图片失败；下一次 API 调用会触发重新登录。
- **403**：只读/无权限/角色冲突/CSRF 分别提示；无权限/角色冲突不自动重登，显示错误与登出/重新认证。
- **旧功能收口**（URL 模式）：
  - 不执行 `autoSwitchToURLBackendIfExists`（不因 URL 参数添加/切换浏览器后端）；忽略 URL 后端参数。
  - SetupPage 仅在 `configured=false` 时允许进入（URL 模式远程初始化，见 9.5）；已配置后不再进入；不进行 origin auto-detect。reader / 无写权限时 SetupPage 只读提示。
  - 不执行 `autoImportSettings`/`autoSyncSettings`；隐藏/禁用 DashboardSettings 中的核心设置上传/下载/自动同步、导入/自动导入/重置（避免与 zashd 真相冲突）。导出可按当前设置只读导出（可选）；如保留导入，需明确走 zashd 自动保存且只允许 config/*。
  - 后端实例管理/切换在 URL 模式 **writer+devmode 下可用**（走 9.5.2 的远程流程）；reader / writer+devmode=false 时隐藏/禁用。mihomo 运行态操作对 writer 保留（含 devmode=false）；reader 禁用全部非 GET。browser 模式这些功能保持现状。
  - `syncSettings` 相关 UI 在 URL 模式去掉；`/storage/zashboard` 代理本身可保留但不作为 UI 真相。
- **登录重定向循环**：记录尝试次数/时间；若回调后 session 仍 401（如跨站 cookie 被拦），显示明确错误而不是无限跳转。建议部署同源。
- **Service Worker**：见第 10 节；旧 SW 需更新。

### 9.7 账户设置与身份展示

- 新增设置分类“账户 / Account”：
  - 注册：`SETTINGS_MENU_KEY.account`、`DEFAULT_SETTINGS_MENU_ORDER`、`SETTINGS_CATEGORIES`、`SETTINGS_MENU_LABELS`、设置组件映射、搜索条目、4 个 locale。可见性：URL 模式始终；browser 模式仅在已配置 zashd 目标（且/或已有身份）时显示（需在设置分类过滤处增加 runtime 判断；若不想改分类过滤，可始终显示“未登录/zashd 未连接”状态，但会改变 browser 模式观感）。
  - 内容：头像/首字母、显示名、用户名、邮箱、组（chips）、角色（可写 writer / 只读 reader）、用户 ID（可折叠/截断）、zashd API 地址、登录状态；按钮：“退出登录”；未登录时“登录”；browser 模式显示目标地址（可引导到同步对话框）。退出前确认（showConfirmDialog，说明“仅退出本面板，Keycloak 会话保留；随后跳转 Keycloak 登录”）；URL 模式退出后跳 `prompt=login` 重新认证；browser 模式留在面板。reader 显示“只读用户”标识与横幅。
  - i18n 键：`settingsMenuAccount`、`settingsDescriptionAccount`、`accountSettings`、`profile`、`displayName`、`username`、`email`、`groups`、`role`、`roleWriter`、`roleReader`、`readOnlyUser`、`readOnlyConfig`、`signedInAs`、`login`、`logout`、`logoutConfirm`、`signedOut`、`sessionExpired`、`syncConfig`、`syncConfigTarget`、`syncConfigSuccess`、`syncConfigReadOnly` 等；en/zh/zh-tw/ru 全部补齐。
  - 快捷入口（可选）：在 BackendSwitch 弹层显示当前账户行/退出；不是硬需求，设置页已满足。
- 用户未登录时，前端不显示虚假身份；URL 模式会先被重定向；browser 模式不展示账户分类（或显示未登录）。

### 9.8 前端改动文件清单（实现阶段参考）

- 新增：`src/assembly/runtime/*`（manifest/boot/storage/auth/config/sync/image/roles）；`src/app.ts`（或等效入口）；`src/components/settings/account/AccountSettings.vue`；`src/components/common/SyncConfigDialog.vue`；`src/helper/image-url.ts`；remote 错误/只读横幅组件；远程后端管理适配（可复用既有 BackendManager/后端表单）；URL 模式 Setup 适配。
- 修改：`main.ts`、`App.vue`、`router/index.ts`、`api/http.ts`、`api/clash.ts`、`store/setup.ts`、`store/settings.ts`、`composables/use-storage.ts`、`helper/utils.ts`、`helper/auto-import-settings.ts`、`helper/indexeddb.ts`、`components/sidebar/*`、`components/settings/backend/*`、`components/common/DashboardSettings.vue`、`views/SetupPage.vue`、`views/SettingsPage.vue`、`config/settings-items.ts`、`constant/index.ts`、`i18n/{en,zh,zh-tw,ru}.ts`、`components/settings/general/BackgroundSettings.vue`、`components/settings/proxies/IconSettings.vue`、`components/proxies/ProxyIcon.vue`（或仅 actions/settings）、`vite.config.ts`、`Caddyfile`、`Dockerfile`/`compose`、测试。
- 不修改：延迟测速修复（已提交）；浏览器模式核心 API 驱动路径（远程传输覆盖可放在 API 层）；PWA manifest.webmanifest。

---

## 10. 部署、Caddy 与 PWA

### 10.1 拓扑与 Caddy

- 推荐同源：前端静态站点 + `/api/*`（zashd）+ `/manifest.json`（静态）在同一 origin。用户示例 `https://clash.lab.coxre.net/api` 即此形态。
- Caddy 示例（保留静态 fallback，但 API 必须优先；`handle_path` 去掉 `/api` 前缀，zashd 路由从根开始）：

```caddy
:80 {
  handle_path /api/* {
    reverse_proxy zashd:8787 {
      # mihomo 的流式响应（非 SSE）需要立即 flush；WS 自动透传
      flush_interval -1
    }
  }

  handle {
    root * .
    @manifest path /manifest.json
    header @manifest Cache-Control "no-store"
    try_files {path} /index.html
    file_server
  }
}
```

- 说明：
  - 示例按 truth = `/api` 编写；若 truth 是其他同源前缀（如 `/backend`），把 `handle_path` 改成该前缀（SW 的仅入口回退已不依赖它）。`handle_path` 同时匹配并剥离 `/api`，外部 `/api/auth/login` → zashd `/auth/login`，外部 `/api/clash/...` → zashd `/clash/...`。
  - 不在 API 路径做 SPA fallback；不在 API 路径启用压缩（避免缓冲/流式问题）。
  - `/manifest.json` 由静态站点提供且 no-store；文件缺失时 fallback 到 index.html。前端对 404/HTML 的处理遵循 9.1：last-known 为 remote 时 fail closed，否则按 browser（旧部署）。**zashd 不拥有 manifest**（若未来要“zashd 动态生成 truth”，是另一项改动；本方案按你的描述由你创建静态文件）。仓库可提供一个默认 `public/manifest.json`（`{"truth":"browser"}`）方便开发与旧部署，部署时按需替换；不要把它加入 SW 预缓存。
  - `public-url` 必须写成外部 `https://host/api`；OIDC redirect URI 为 `https://host/api/auth/callback`；Cookie Path 为 `/api`（或根路径）；这些是浏览器可见元数据，不改变 zashd 内部路由。
  - 若 zashd 与前端不同源（跨源）：需 CORS + 允许的 origin + 跨站 cookie（目前浏览器第三方 cookie 限制，不推荐）；`allowed-origins` 同时用于 return_to/CORS/Origin。若 API 放在其它同站子域，可支持但需 `withCredentials`、SameSite 兼容与 CORS；图片反代暂只支持同源（见 8.1），同站跨源目标在 browser 模式回退直连。最稳妥仍是同源。
  - 若 zashd 挂了：Caddy 对 `/api/*` 返回 502；manifest 仍是 URL 或 browser，由静态决定；前端 URL 模式下 5xx/网络错误显示启动错误，不落回 browser。
- 可选：再加 `/api` 精确匹配；`healthz` 不对外暴露敏感信息。Postgres/mihomo 不应暴露公网；mihomo controller 仅内网 + 非空 secret。
- 日志：Caddy/zashd 访问日志关闭或脱敏 query；`/image?url=...` 可能含签名参数，`/auth/callback?code=...` 含授权码，均不应明文落日志。
- Docker：保留现有前端 Dockerfile/Caddy；新增 `server/Dockerfile` 与 compose（web/zashd/postgres/mihomo，manifest 挂载/替换，secrets 注入）；或单机开发 zashd 服务静态文件（非首选）。

### 10.2 Service Worker 与 PWA

- [vite.config.ts](../vite.config.ts#L40-L51) 的 Workbox 配置**不应依赖 `/api` 路径**。应用是 hash 路由，只有应用入口需要 SPA fallback，因此用 VitePWA 支持的 `navigateFallbackAllowlist` 把导航回退限制到应用入口，其余同源路径（任意 truth 前缀、OIDC 回调、image 新标签页、manifest）全部走网络：

```ts
workbox: {
  navigateFallback: 'index.html',
  // 根部署只允许 / 与 /index.html；若部署在 /ui/，改成 /^\/ui\/(?:index\.html)?$/
  navigateFallbackAllowlist: [/^\/$/, /^\/index\.html$/],
  // 不需要再维护 navigateFallbackDenylist 的 API 前缀列表
}
```

- 该方案不依赖 API 挂载路径，支持同源任意 truth 前缀（如 `/api`、`/backend`）；Caddy 只需按实际 truth 路径路由。测试要覆盖：非 `/api` 同源 truth；UI 在 `/ui/` 子路径且 manifest 在 origin 根；已安装 SW 下的 OIDC 回调（顶部导航）。
- 不要为 `/api/*`、`/manifest.json` 添加 runtimeCaching；配置/身份/代理响应不进缓存。
- 已安装旧 SW 的用户：旧 SW 仍会拦截 `/api/auth/login` 等导航；发布后需要新 SW 生效（一次刷新/重载）。发布说明应提示；若可接受，登录失败时提示刷新。
- PWA 离线：browser 模式保持离线外壳可用（manifest 网络失败时用 last-known browser）；URL 模式依赖服务端配置/认证，离线不可用，显示明确错误而非缓存旧配置。last-known truth 与同步目标不放进 SW 预缓存。
- `manifest.json` 与 `manifest.webmanifest` 不冲突。

### 10.3 Keycloak 对接与测试

- Keycloak 可以独立部署或作为 compose 服务；zashd 通过内部/外部 issuer 访问 discovery 与 token endpoint；浏览器访问 authorization endpoint。测试环境用独立 realm（不要把生产 realm 给 E2E）。
- 在 Keycloak 创建 confidential OIDC client（Standard Flow；PKCE 可要求；client secret 与 `ZASHD_OIDC_CLIENT_SECRET` 一致）；Valid Redirect URIs 精确填 `public-url + /auth/callback`；Web Origins 按 CORS 需要；不做 RP-initiated logout / post-logout 配置。
- 配置 Group Membership mapper 输出 `groups` 到 ID token；**开启 Full group path**，claim 返回直接成员组的完整路径（如 `/evr/zashd-lab` / `/evr/zashd-lab-readonly`）；把这套 mapper 放入 client 的 default client scope，确保 ID token 真的包含 groups（用测试用户解码验证）。
- 创建测试用户/组：writer（仅在 allowed 组）、reader（仅在 readonly 组）、both（同时在两个组，期望登录拒绝）、none（不在组，期望 403）。把 `allowed-grp`/`readonly-grp` 写成组名或完整路径，与 claim 完全一致。
- 部署/测试时验证：401→跳 Keycloak；回调→会话；组冲突/无权限页；reader 的写请求 403；writer+devmode 写；登出→`prompt=login`；Keycloak SSO 未清。
- 密钥：client secret 用 env/secret；测试账号密码不要入仓库；生产关闭 Keycloak 的测试用户。
- 说明：按你的确认，`groups` claim 只返回直接成员组；zashd 对完整路径做精确匹配，不解析层级/祖先。

---

## 11. 安全模型与取舍

- **传输**：生产必须 HTTPS（Caddy 终止 TLS）；mihomo token 同步、session cookie、OIDC 断言仅经 TLS；cookie Secure。HTTP 仅限本地开发。
- **信任边界**：writer（allowed-grp）被信任为管理员：可写配置、控制 mihomo、通过 mihomo API 发起其能力范围内的网络请求；reader（readonly-grp）只读，但可读取 mihomo 状态/配置并在浏览器本地使用 browser 模式。两个角色都须是可信用户；没有匿名/公开访问。同时直接属于两组 → 登录拒绝并撤销已有会话；两组配置不得重叠。
- **mihomo token**：只存服务端、只注入上游、GET 脱敏、不写日志/错误/manifest；浏览器请求中的 token 不参与认证。mihomo 自身必须启用非空 secret。
- **browser 配置秘密**：浏览器模式仍把 mihomo password/dae token 放 localStorage（现状）；URL 模式不把 mihomo token 放浏览器。自定义 CSS/主题是活跃内容，属可信组控制范围。
- **OIDC/角色**：state/nonce/PKCE/签名/iss/aud/exp；`groups` 取 ID token，直接成员精确匹配；allowed/readonly 两组；缺组/冲突拒绝；失败关闭；拒绝页不泄露组配置；open redirect 校验；Authlib 版本修补；IdP 不可用以错误页呈现；会话 TTL 与组变更延迟（重启/重载后按当前组配置重算角色；Keycloak 组变更下次登录生效）。**不做 RP-initiated logout**：登出只清本地会话；Keycloak SSO 仍在，URL 模式用 `prompt=login` 强制重新认证；文档说明。
- **CSRF/CSWSH**：SameSite + 会话绑定 CSRF header（配置写入、登出、代理非安全方法）；代理所有 HTTP 校验 Fetch Metadata（拒绝 cross-site），WS Origin 校验；CORS 精确白名单、无通配、拒绝 `Origin: null`；不允许状态变更 GET。
- **代理**：固定上游、原始路径、拒绝越界/重定向、剥离认证/主机/CORS/hop-by-hop；服务端 token；超时/body/WS 大小限制；日志脱敏；mihomo 自身 SSRF 能力需可信组。
- **图片反代**：SSRF（DNS 全解析、私网/metadata 拒绝、rebinding 防护、无重定向/逐跳校验、独立 egress）、大小/类型/超时/并发、认证、不转发凭据、缓存隔离；SVG 默认关闭/沙箱；public vs allowlist。
- **配置**：devmode 外全部写拒绝；只接受 config/* + backends + activeUuid；值大小/总数；图片 URL 校验；revision 冲突；密码 GET 脱敏；请求体/日志限制。**backends 密码在库内默认明文**是已知风险：生产建议应用层加密（key 来自 env）或 DB 静态加密 + 最小权限 + 备份保护；至少确保 GET 脱敏、日志不打印。
- **会话**：不透明 token 哈希存储、HttpOnly/Secure/SameSite、轮换、过期/撤销、CSRF hash；不存 access/refresh/id_token（无需 RP logout/hint）。
- **前端**：URL 模式内存隔离；401 循环保护；不把错误文本未经转义写入通知（现有 notification 用 innerHTML，服务端错误信息要固定文案/转义）；不要在 localStorage/日志遗留 secrets；SW 排除 API。
- **明确取舍/非目标**：
  - 单全局配置，无用户隔离；两个角色（writer/reader）；并发编辑靠 If-Match，冲突 409。
  - URL 模式 dae 不支持（仅 clash 后端运行；dae 配置可保留/删除）；无实时配置推送；远程离线不可用。
  - 只读角色仍可执行 GET 延迟测试等只读诊断；如需禁止出站探测需额外按路径限制（首版不做）。
  - 不做 RP-initiated logout；Keycloak SSO 会话保留，URL 模式登出后以 `prompt=login` 重新认证。
  - provider 图标、自定义 CSS 外链、IP 检测、GeoIP 下载、测速 URL 等仍由浏览器直连，不经 zashd。
  - 旧版上传图片/图标不同步；需改为 URL。
  - 无图片上传接口。
  - 浏览器模式与 URL 模式各自独立，切回 browser 不丢原配置（因为远程不写 localStorage）；因此切换到 URL 模式后，原浏览器 localStorage 中的 mihomo/dae 密钥仍留在本机（与现状一致），浏览器模式仍可直接使用；如安全要求清除，应作为显式用户操作。
  - 多 worker 共享会话/配置走 DB；OIDC 事务状态不能用进程内存。

---

## 12. 测试与验收

### 12.1 后端（pytest）

- 配置/DB：未认证 401 → CSRF/Origin 403 → reader / writer+devmode=false 403 `read_only`（顺序与不泄露配置）；writer+devmode=true 写入；If-Match 并发（两 PUT 一胜一 409）；无 If-Match 仅 settings/部分字段 → 400；browser 全量替换；backends 省略保留；空 backends + active 自动清空 / 非空 activeUuid 校验；密码脱敏与 `hasPassword`；密码“字符串设置 / null 或省略保留 / 新 uuid 为空”；username/disable* 字段保留；`hasPassword` 输入忽略；非法 key（setup/cache）/非字符串值/超大 payload/超大单值/畸形 JSON/旧版图片 data URL → 4xx；未知 backend 字段 422；持久化/重启；迁移；settings 删除 key；后端增删改/切换/删除 active/空 backends；API 响应 no-store。
- OIDC/角色（fake Keycloak IdP）：发现/显式端点；PKCE S256；state/nonce 重放/过期/缺失；错误签名/alg=none/aud/iss/exp；`groups` 缺失/空/非数组 → 拒绝；allowed 写 / readonly 读 / 两组直接成员冲突 → 403 且无会话；两组都不是 → 403；组配置交集/全空 → 启动失败；直接成员精确匹配（含父子组样例）；角色在每次请求重算（writer→reader、加只读组冲突、移除组）→ 撤销/403；prompt=login 透传；CSRF/Origin；open redirect 变形；cookie 属性/Path/`__Secure-`；本地 logout 撤销/幂等（无 end-session/id_token_hint）；拒绝/冲突页；不测 form_post。
- 代理：writer/reader 权限矩阵（reader 非 GET 403，GET/WS 允许；writer devmode 不影响）；方法/路径/查询/原始编码（emoji、`|`、空格、`%2F`、含 `..` 子串的名称）；token 注入；浏览器 Authorization/token 被剥离；缺 token→503、mihomo 401/403→503；上游连接失败→502、超时→504；CORS/hop-by-hop/Set-Cookie 剥离；原始编码路径不被解码；独立段 traversal/absolute-form/反斜杠/控制字符；body cap；HTTP 流式 flush；WS 建连/关闭/大消息/鉴权失败/Origin/最大生命周期/关闭码；会话过期期间的 WS；非安全方法 CSRF、GET Fetch Metadata 拒绝 cross-site；CORS 预检与 `Origin: null`。
- 图片：公开 URL 成功；私网/loopback/metadata/IPv6/v4-mapped/DNS→私网/重定向/非图片/伪造 Content-Type/超时/超大/并发限制；缓存命中/失效；SVG 默认拒绝/开启时响应头；未登录 401；日志无 URL token。
- 运维/安全：`/healthz`/`/readyz`；DB/IdP/mihomo 故障；多 worker 会话/并发；日志脱敏；迁移/备份；请求 ID；配置校验失败启动报错。

### 12.2 前端/E2E（扩展现有 test/ harness）

- 启动/存储隔离：URL 模式启动全过程不读写浏览器配置类 localStorage（`config/*`、`setup/api-list`、`setup/active-uuid`）；远程语言/主题/自定义 CSS 生效（验证 helper/i18n 在 boot 后导入）；browser 模式跨 tab storage 事件仍工作；`proxy-folders` 在 URL 模式读取服务端配置并触发自动保存。
- 控制面隔离：同步 PUT、`/config`、`/auth/session`、logout 请求不携带 mihomo `Authorization`；自动保存打到 `/config` 而非 `/clash/config`；zashd 401 不打开 BackendManager；mihomo 401/403 被映射为 503 并展示远程错误层。
- manifest：缺失/404、HTML fallback、`browser`、合法 URL、非法 JSON/URL、网络失败；last-known remote 时缺失/HTML **fail closed**；last-known browser 时离线回退；无刷新快照；UI 在 `/ui/` 子路径且 manifest 在 origin 根。
- browser 模式回归：现有 `test/verify.mjs`、`test/setup.mjs`、`test/collapse.mjs`、延迟测速脚本全过；原有 localStorage 后端/设置不被远程模式覆盖；切回 browser 仍用原配置。
- URL 模式：未登录启动自动跳 IdP（经 Caddy + 已安装 SW 验证）；登录后加载配置；401 重定向；403 拒绝/角色冲突页；空配置进入 SetupPage；active dae 错误与切换；503 token 错误/缺失提示；502 上游不可达；本地登出后跳 `/auth/login?prompt=login`（验证 prompt 到达 Keycloak、SSO 下仍出现登录页）；browser 模式登出留在面板。
- URL 初始化与后端管理：空配置 SetupPage 提交 PUT（带 If-Match）→ 验证成功 reload 入面板 / token 错时停留提示；409 冲突；reader/devmode=false 只读提示；后端新增（token 必填警告）、编辑（留空保留 token、填写更新、清除）、删除、切换 active；保存后重载；密码不回显/不泄露到浏览器请求；空 backends 回 SetupPage；dae 后端标记不支持、不可激活；列表状态探测禁用。
- 角色/只读：writer+devmode=true 可配置/后端管理；writer+devmode=false 配置只读但节点切换/关闭连接/规则/核心操作可用；reader 配置与所有 mihomo 非 GET 被 UI 禁用且服务端 403；reader 可查看、测试延迟、看日志/连接、订阅 WS；角色变化（另一管理员改配置后重启或模拟 403）刷新 session；role_conflict/forbidden 页面。
- 代理/WS：通过 zashd 的节点列表/测速/延迟/连接/日志/流量；emoji/特殊节点名与含 `.`/`..` 子串的名称；经 Caddy 的 `%2F`/点号/空格/emoji 原始路径；WS 重连、致命关闭码 `4401`/`4503` 停止重连并提示、会话过期关闭；两条 probe 路径；GET 的 Fetch Metadata 校验、非安全方法 CSRF/cookie；CORS 预检/`Origin: null`。
- 同步：browser 模式左下菜单/DashboardSettings 入口；对话框目标/预检；未登录跳转并自动续传；reader/devmode=false 报错；成功覆盖并可在 URL 模式读取；旧版图片阻止；无活动后端/token 警告；并发 revision 冲突（远程自动保存 vs browser 同步）；同步后 URL 模式空/非空行为。
- 自动保存/只读：writer+devmode=true 修改设置持久化；writer+devmode=false 配置写入被拒/UI 只读、mihomo 操作可用；reader 全部写操作被拒/只读横幅；刷新后服务端状态；`table-column-width`、settings customization、proxy folders、source IP labels 等隐式写入口不持久化；后端写操作与自动保存串行、无 revision 竞争。
- 图片：URL 输入；无上传按钮；URL 模式背景/图标经 `/image` 加载；browser 模式未登录直连/登录后反代；legacy 本地图仍显示但不被同步；SVG 策略；图片 401/错误时页面不崩。
- 账户：身份展示/groups/角色（writer/reader）/登录/退出；browser 模式登录状态；设置搜索/菜单自定义（新分类加入排序、旧用户顺序补全）；退出确认与 prompt=login 跳转。
- PWA/Caddy：`/api/auth/login`、`/api/auth/callback`、`/api/image` 顶层导航不被 SW 拦截；**非 `/api` 同源 truth（如 `/backend`）也正常**；Caddy 不把 API 回退 index.html；manifest no-store；旧 SW 更新路径。

### 12.3 需求验收对照

| 需求 | 验收点 |
|---|---|
| manifest browser/url | 根 manifest 驱动；browser 行为回归通过；URL 模式从 API 取配置并通过 API 访问 mihomo。 |
| Python zashd | 位于 `server/`；配置/Postgres 模型；devmode 写开关；代理前缀；Keycloak OIDC + allowed/readonly-grp；身份/登出。 |
| 配置存储 | `config/*` 原样字符串 + 后端实例 + activeUuid；单份全局配置；PUT/GET；版本冲突；密码脱敏/只写保留；角色与只读 403。 |
| 代理 | `/api/clash` 反代；token 缺失/错误 503；HTTP/WS/流式；浏览器无法获得 token；reader 非 GET 403。 |
| 认证 | 未登录业务接口 401；URL 模式自动跳 IdP；角色/组校验（writer/reader/冲突/无权限）；设置显示身份/角色/登出。 |
| URL 模式配置 | 空配置进入 SetupPage 并 PUT 到 zashd；面板设置自动保存；后端实例增删改/切换；后端写后重载；dae 不支持。 |
| 同步配置 | browser 左下菜单 + DashboardSettings；PUT 全部持久配置；未认证触发认证；非 devmode/reader 报错；迁移后可 URL 模式读取。 |
| 图片 | 背景/自定义图标只接受 URL；zashd 同源反代；旧上传不同步；HTTPS/SVG/SSRF/白名单可配。 |
| 登出 | 无 RP-initiated logout；本地会话撤销；URL 模式 `prompt=login` 重新认证；Keycloak SSO 保留说明。 |
| 安全/部署 | SW/Caddy 不吞 API；同源部署；token/secret 不出服务端；SSRF/CSRF/重定向/角色冲突防护。 |

---

## 13. 实施顺序（建议）

1. **M0 收尾确认**：确认文末 3 项（只读语义、Keycloak 直接成员口径、登出 prompt=login）；准备测试 Keycloak realm/client/mapper；确定同源 `/api` 部署。
2. **M1 zashd 底座**：FastAPI 骨架、config.yaml、Postgres 模型/迁移、`/config` GET/PUT（含密码只写/保留、If-Match、角色/只读）、校验/脱敏、revision、测试。
3. **M2 Keycloak/OIDC/角色**：Authlib 登录/回调/退出、会话表/cookie/CSRF、`groups` 解析、allowed/readonly 角色、冲突/拒绝页、`/auth/session`、prompt=login、fake Keycloak 测试。
4. **M3 代理与图片**：`/clash` HTTP/WS/流式、reader 非 GET 403、token 503 语义、错误映射；`/image` 与 SSRF/缓存/测试。
5. **M4 前端 browser 模式增量**：`truth`/runtime/boot 改造（browser 分支先行，确保现有测试过）；同步对话框/入口；账户/角色/登录/登出；图片 URL 化与解析器；SW/Caddy 路由；browser 模式端到端。
6. **M5 URL 模式**：远程 boot（空配置 SetupPage、真实后端元数据+传输覆盖）、初始化 PUT、面板自动保存、远程后端管理、只读/角色门控、401/403/503/WS 错误层、禁用旧 UI/自动导入；端到端。
7. **M6 收尾**：Caddy/Docker compose、日志/健康检查、备份/部署文档、PWA/旧 SW 说明、权限矩阵与安全复查。

> 上一轮延迟测速修复已独立提交（`0efdd39`），本方案不动其逻辑。

---

## 14. 最终确认结果（2026-12-19）

全部决策已确认，按以下实现：

1. **只读角色**：`allowed-grp` = writer，`readonly-grp` = reader；两组并集授予访问；只读用户只需加入 `readonly-grp`；同时直接属于两组 → 登录拒绝；两组不得有交集、至少一组非空（`allowed-grp` 可为空、`readonly-grp` 可为空但不能同时为空）。reader **全面只读**（配置写入 + mihomo 非 GET 变更都禁止；GET/WS 订阅、延迟测试 GET、登录/登出、图片可用）；writer + devmode=false 仅配置只读、mihomo 运行态操作仍可用。
2. **Keycloak**：Full group path **开启**；`groups` claim 只包含用户直接成员的完整组路径（如 `/evr/zashd-lab`）；`allowed-grp`/`readonly-grp` 写完整路径并精确匹配；直接成员冲突判定直接基于 claim；不做祖先/继承解析。
3. **登出**：不做 RP-initiated logout；本地撤销会话后，URL 模式立即跳 `/auth/login?prompt=login` 强制 Keycloak 登录（Keycloak 全局 SSO 会话保留）；browser 模式留在面板。
4. 其余此前确认项（服务端 token、browser 同步目标/登录范围、单份中心配置、URL 模式空配置进入配置页、后端实例可编辑、图片策略、dae 不支持 URL、回调 query）不变。

实现按第 13 节 M1→M6 推进；方案文档先提交。

---

## 附录 A：config.yaml 示例（推荐默认值）

> 示例中的 secrets 均通过环境变量注入；实际 config.yaml 不入库。zashd 路由从根开始；`public-url` 是外部 API 基地址（含 `/api` 前缀）。

```yaml
devmode: false

server:
  listen: "0.0.0.0:8787"
  public-url: "https://clash.lab.coxre.net/api"
  allowed-origins:
    - "https://clash.lab.coxre.net"
  cookie-path: "/api"
  # 不依赖 X-Forwarded-Host 等推导浏览器可见 URL；public-url 是权威值
  # 如启用 Uvicorn proxy headers，仅信任 Caddy 的容器/网络地址，不要硬编码 127.0.0.1

database:
  url: "${ZASHD_DATABASE_URL}"
  pool-size: 5

session:
  ttl-seconds: 28800
  idle-seconds: 3600
  cookie-name: "__Secure-zashd_session"
  cookie-secure: true
  cookie-same-site: lax

auth:
  oidc:
    issuer: "https://keycloak.example.com/realms/main"
    discovery-url: null
    client-id: "zashboard"
    client-secret: "${ZASHD_OIDC_CLIENT_SECRET}"
    scopes: ["openid", "profile", "email"]
    redirect-url: "https://clash.lab.coxre.net/api/auth/callback"
    authorization-endpoint: null
    token-endpoint: null
    jwks-uri: null
    # 角色组：Keycloak ID token 的 groups claim 精确匹配；两组不得有交集，至少一组非空
    allowed-grp: ["/evr/zashd-lab"]           # writer：可写配置 + 控制 mihomo
    readonly-grp: ["/evr/zashd-lab-readonly"]  # reader：只读访问；可为 []
    groups-claim: "groups"
    leeway-seconds: 60
    pkce: true

proxy:
  # 可选；为空时使用配置库 active backend 的 protocol/host/port/secondaryPath
  upstream-url: null
  connect-timeout-seconds: 5
  read-timeout-seconds: 60
  max-body-bytes: 33554432
  ws-max-message-bytes: 16777216

image-proxy:
  enabled: true
  mode: "public"        # public | allowlist
  allowed-hosts: []
  allow-http: false
  allow-svg: false
  max-bytes: 5242880
  timeout-seconds: 10
  cache-dir: "/var/cache/zashd/images"
  cache-max-bytes: 268435456

config:
  max-total-bytes: 2097152
  max-value-bytes: 524288
  max-settings-keys: 500

logging:
  level: info
  format: json
```

注意：

- 不要在此文件放 mihomo token；它来自配置库 active backend 的 `password`，由 devmode 下前端 PUT/同步写入。`proxy.upstream-url` 只是地址覆盖；若设置，需与 active backend 指向同一 mihomo。
- `allowed-grp`/`readonly-grp`：两组不得有交集，至少一组非空；读取 ID token `groups` 的完整路径精确值；不支持 `"*"` 通配。角色语义见 1/6 节；只读用户只需加入 `readonly-grp`。
- **Keycloak**：配置 Group Membership mapper 到 ID token，Token Claim Name `groups`，**开启 Full group path**（claim 只含直接成员组的完整路径，如 `/evr/zashd-lab`）；具体步骤见 6.2。
- `public-url` 含外部 `/api` 前缀；zashd 内部路由从根开始。
- Cookie 名使用 `__Secure-`（Path=/api 时不能用 `__Host-`）；若 public-url 为根路径可用 `__Host-` 并将 cookie-path 设为 `/`。
- 不做 RP-initiated logout / form_post / id_token 存储；URL 模式登出后使用 `prompt=login` 重新认证。
- `devmode`、`allowed-grp`、`readonly-grp` 在启动时读取；修改后需重启 zashd（或显式实现重载）。

---

## 附录 B：关键现状证据索引

- 存储/设置：[use-storage.ts](../src/composables/use-storage.ts#L5-L15)、[store/settings.ts](../src/store/settings.ts)、[store/setup.ts](../src/store/setup.ts#L18-L28)、[helper/utils.ts](../src/helper/utils.ts#L42-L95)、[api/dae-auth.ts](../src/api/dae-auth.ts#L10)。
- 启动/请求：[main.ts](../src/main.ts#L27-L31)、[router/index.ts](../src/router/index.ts#L52-L88)、[assembly/session.ts](../src/assembly/session.ts#L47-L75)、[api/http.ts](../src/api/http.ts#L14-L79)、[api/clash.ts](../src/api/clash.ts#L129-L218)。
- UI：[BackendSwitch.vue](../src/components/settings/backend/BackendSwitch.vue)、[SidebarButtons.vue](../src/components/sidebar/SidebarButtons.vue)、[SettingsPage.vue](../src/views/SettingsPage.vue)、[config/settings-items.ts](../src/config/settings-items.ts)、[BackgroundSettings.vue](../src/components/settings/general/BackgroundSettings.vue)、[IconSettings.vue](../src/components/settings/proxies/IconSettings.vue)、[helper/indexeddb.ts](../src/helper/indexeddb.ts#L102-L197)。
- 部署/PWA：[Caddyfile](../Caddyfile)、[Dockerfile](../Dockerfile)、[vite.config.ts](../vite.config.ts#L30-L84)。
- 外部参考：Authlib Starlette/OIDC 文档；Keycloak Server Administration Guide（Group Membership mapper / groups claim）；GHSA-j9px-qhmf-w8c3；mihomo API/auth；Caddy reverse_proxy/`flush_interval`；Workbox NavigationRoute；RFC 9700；OWASP CSRF/Session/SSRF。
