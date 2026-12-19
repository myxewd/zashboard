# zashd / truth 模式实现记录

本文件记录按 [`docs/zashd-design.md`](./zashd-design.md) v3 落地的实现内容、与原方案的少量差异、验证证据和上线注意事项。方案本身（已确认决策、角色矩阵、接口与安全模型）仍以上述设计文档为准。

## 1. 交付内容

| 范围 | 位置 | 内容 |
| --- | --- | --- |
| 后端 | `server/src/zashd/` | FastAPI 服务：配置加载、SQLAlchemy 模型与 Alembic 迁移、Postgres/SQLite 存储、Keycloak OIDC（Authlib，Code + PKCE S256）、会话/CSRF、全局配置 GET/PUT（If-Match、密码只写、角色与 devmode 门禁）、mihomo HTTP/WS 反向代理（服务端注入 token）、图片代理（SSRF/内容/大小/缓存） |
| 后端交付物 | `server/` | `config.example.yaml`、`Dockerfile`、`docker-entrypoint.sh`、`entrypoint.sh`、`requirements.txt`、`README.md`、`pyproject.toml`、`migrations/`、`tests/`（含假 Keycloak、假 mihomo、假图片服务） |
| 前端运行时 | `src/assembly/runtime/`、`src/app.ts`、`src/main.ts` | `/manifest.json` 解析与 fail-closed、启动前引导、浏览器/URL 双模式存储、独立 zashd 控制面客户端、mihomo 传输重写、会话/角色/能力、自动保存、浏览器同步、账号与只读层 |
| 前端 UI | `src/views/SetupPage.vue`、`src/components/settings/account/`、`src/components/settings/backend/RemoteBackendManager.vue`、`src/components/common/SyncConfigDialog.vue` 等 | URL 模式初始化、远端后端管理（新增/编辑/删除/切换、token 留空保留/填写替换/清空）、左下角与 DashboardSettings 的“同步配置”、账户设置分类、只读横幅与操作门禁、4 语言文案 |
| 图片 URL 化 | `src/helper/image-url.ts`、`src/helper/indexeddb.ts`、背景/图标设置 | 背景与自定义图标只接受 http(s) URL；URL 模式下经 zashd `/image` 反代；旧的本地上传图片在浏览器本地继续可读；含旧图片的浏览器配置在同步前被拦截 |
| 部署 | `Caddyfile`、`docker-compose.yml`、`docs/deployment.md`、`vite.config.ts` | Caddy `/api/*` 去前缀反代 + 静态托管 + manifest no-store；compose（web/zashd/postgres/mihomo）；SW 导航回退白名单仅覆盖应用入口 |

默认 `public/manifest.json` 为 `{"truth":"browser"}`，保持原有浏览器模式；URL 模式部署时用站点根目录的 `manifest.json` 覆盖（compose 通过 `MANIFEST_FILE` 挂载）。

## 2. 与方案的差异 / 实现决策

1. **缺失的 truth 字段按“没有 manifest”处理**：若 `/manifest.json` 返回 200 JSON 但对象中没有 `truth`（或为空字符串），按缺失 manifest 处理：无远程记忆时回退浏览器模式，最近一次为远程时仍然 fail-closed；只有显式非法 truth（错误类型、非法 URL、凭据/query/fragment 等）才进入启动错误页。这样既兼容 SPA/代理对未知路径返回 `{}` 的部署，也修复了原有浏览器模式回归测试（其 mock 服务器对未知路径返回 `{}`）。
2. **同步对话框挂载时机**：`DialogWrapper` teleport 到 `#app-content`，而该元素正是 `App` 自己的根节点；浏览器模式下同步对话框原本在首次挂载时就渲染，导致 teleport 目标尚不存在并在打开时抛错。现在等 `App` 挂载完成后再挂载该对话框（`appReady`），其余按需打开的对话框不受影响。
3. **Caddy 额外处理裸 `/api`**：`/api` 以 308 跳到 `/api/`，避免裸 API 基地址落到 SPA 回退。
4. **只读 UI 的“视觉禁用”是部分覆盖**：服务端对读用户的所有非 GET 请求和配置写入强制 403；前端对主要动作（节点选择、规则/Provider 更新、连接关闭/屏蔽、内核操作、后端/文件夹/设置写入等）加了处理器级拦截和只读提示，存储层也阻止持久配置写入；连接表格/代理卡片的少数次要按钮仅做处理器拦截，未逐一加 `disabled` 外观。
5. **旧本地图片**：不迁移、不上传，只在浏览器本地继续显示；同步前预检发现 `data:`/非 http(s) 背景或图标会阻止整次同步并列出条目（与服务端拒绝非 URL 图片配置一致）。
6. **无 RP-initiated logout、无 form_post**：按确认结论，仅本地撤销会话、清 Cookie，URL 模式随后跳 `/auth/login?prompt=login`；Keycloak SSO 保留。
7. **URL 模式无 per-user 配置/无 dae 驱动**：单一全局配置，writer+devmode 可改；dae 后端在 URL 模式标记为不支持、不可激活、可由可写用户删除或切换。
8. **浏览器同步目标**：默认同源 `/api`，可在同步对话框或“账户”设置中修改并只保存在本地；同步快照只包含 `config/*`、后端实例（显式含密码）和 activeUuid，不包含缓存、dae 临时 token、连接历史、浏览器本地图片。
9. **目标浏览器**：浏览器模式保留原行为（含 URL 参数/同源/127.0.0.1 自动连接与原有设置导入/同步）；URL 模式忽略这些浏览器入口。
10. **图片代理私有地址显式白名单**：默认仍拒绝私有/环回/链路本地/元数据等地址；新增 `image-proxy.allowed-private-cidrs`（默认空，仅 `mode=allowlist` 时允许非空，CIDR 字符串/裸 IP，拒绝 `/0`），只放行显式列出的目标网段（IPv4-mapped IPv6 按 IPv4 匹配），不放宽 `allowed-hosts`、其他 SSRF 检查、内容类型与大小限制。用于允许经 split-horizon DNS 解析到内网地址的图片域名（如 `static.coxre.net -> 192.168.16.10`）。

## 3. 验证记录

### 3.1 自动测试 / 构建

- 前端：`pnpm type-check` 通过；`pnpm build` 通过（PWA generateSW，323 个预缓存条目；`dist/sw.js` 的导航回退白名单仅 `/` 与 `/index.html`，`manifest.json` 不预缓存）。
- 浏览器回归（构建产物 + 系统 Chrome）：
  - `node test/setup.mjs`：30/30 场景通过；
  - `node test/verify.mjs`：14/14 通过；
  - `node test/collapse.mjs`：9/9 通过；
  - 既有组延迟/单节点延迟修复仍由对应脚本覆盖（本次未改动延迟语义）。
- 后端（`cd server && .venv312\Scripts\python.exe -m pytest -q`）：**104 passed, 0 failed**（约 4 分钟；2 条依赖弃用 warning），覆盖配置校验（11）、Keycloak 登录/回调/角色/冲突/登出（32）、配置 API 的 If-Match/密码语义（18）、mihomo HTTP 代理（14）、WebSocket 代理（8）、图片代理 SSRF/内容/缓存与私有 CIDR 白名单（18）、迁移（1）与健康检查（2）。测试使用 SQLite 与本地假 Keycloak / 假 mihomo / 假图片服务，不依赖 Docker 或外网。
- Docker/Caddy：`docker compose config --quiet` 通过；Caddy v2.11.9 配置校验通过并做了路由烟测（镜像构建与真实容器未在本机执行，Docker daemon 不可用）。

### 3.2 手动 URL 模式联调（SQLite zashd + mock mihomo + 本地静态/API 代理）

为验证真实前后端契约，在临时目录以 SQLite 启动 zashd（`devmode: true`）、`test/mock-server.mjs` 模拟 mihomo，并用一个同时托管 `dist`、把 `/api/*` 去前缀代理到 zashd（含 WebSocket upgrade）的临时 Node 服务作为同源入口；会话通过数据库种子生成（未提交的临时脚本）。已验证：

- 已有配置的 writer：`/auth/session` → `/config` → 代理数据/WS 正常；URL 模式下 `localStorage` 不出现 `config/*`/`setup/*`。
- 账号设置显示身份、角色、devmode、用户组、zashd 基地址与登录状态；退出登录先本地撤销，随后跳转到 `/api/auth/login?prompt=login&return_to=...`（未配置真实 IdP 时显示登录服务不可用页，符合预期）。
- 自动保存：在面板内折叠侧栏后，`PUT /config` 携带 If-Match 成功，revision 递增且新配置落库。
- 空配置：首次进入落到远程初始化页，显示身份/只读提示；填写 host/port/token 提交后配置写入、探测 `/clash/version` 成功并进入面板。
- 远端后端管理：通过 UI 新增后端、编辑端口/标签（密码留空保留 `hasPassword`）、切换 activeUuid 均成功并重载。
- reader：面板显示只读横幅；配置与 mihomo 写请求在服务端 403；GET/WS 订阅正常。
- 浏览器模式“同步配置”：将浏览器 `config/*`、后端（含密码）与 activeUuid 全量 PUT 到同源 zashd，服务端 revision 递增，后端与设置落库；旧本地图片会被预检拦截。
- 图片：URL 模式下背景预加载请求为 `<apiBase>/image?url=<encodeURIComponent(原URL%3Fv%3D日期)>`；服务端图片测试覆盖 SSRF、内容类型、大小、重定向、缓存等。

### 3.3 未在本机验证 / 上线前需确认

- 真实 Keycloak 实例的登录/回调/组 claim（尤其 Full group path 与直接成员关系）、真实 PostgreSQL、Caddy/TLS、Docker 镜像构建与容器编排未在本机端到端执行；OIDC 流程由假 IdP 自动测试覆盖（含 state/nonce/PKCE、ID token 签名/iss/aud/exp/nonce 校验、groups 形状与角色冲突），Keycloak 配置步骤见 `server/README.md`。
- 反向代理后的真实浏览器 Cookie/Secure 行为（HTTPS、`__Secure-`、Path=/api）需在实际域名验证。
- 真实 mihomo 的 WS 长连接、token 错误映射和浏览器旧版 SW 升级需在目标环境复核。

## 4. 部署要点

1. 准备 `server/config.yaml`（从 `server/config.example.yaml` 复制）与 Keycloak；`public-url` 必须等于浏览器可见 API 基地址（如 `https://host/api`），`allowed-origins` 填站点源。
2. Keycloak：confidential client、标准授权码流程、关闭 Direct Access Grants；Valid Redirect URI 精确匹配 `public-url + /auth/callback`；给客户端的 ID token 增加 Group Membership mapper，claim `groups`、Full group path ON；`allowed-grp`/`readonly-grp` 填完整路径（如 `/evr/zashd-lab`），两列表不相交且至少一个非空。
3. 初始化数据库：`entrypoint.sh` 与容器默认 `ZASHD_RUN_MIGRATIONS=1` 自动执行；需要分开跑时设为 `0`，并先 `python -m zashd.migrate --config config.yaml`（裸机入口见 `server/README.md` 的 Entrypoint 一节）。
4. 站点根目录放 `manifest.json`：`{"truth":"browser"}` 或 `{"truth":"https://host/api"}`；切换后刷新页面（Service Worker 升级后旧版本可能缓存旧 manifest，发版时按 `docs/deployment.md` 处理）。
5. 图片代理默认只允许公网 HTTPS、拒绝 SVG 和私有地址；如需内网图床/HTTP，请显式配置 `image-proxy.mode=allowlist`、`allowed-hosts`、`allow-http` 等，并理解相应 SSRF 风险。若允许的图片域名经内网 DNS（split-horizon）解析到私有地址（如 `static.coxre.net -> 192.168.16.10`），在 `mode=allowlist` 下显式设置 `image-proxy.allowed-private-cidrs`（默认空，CIDR 字符串，裸 IP 按 `/32` 或 `/128`，拒绝 `/0`）；仅命中列表的目标 IP 放行（IPv4-mapped IPv6 按 IPv4 匹配），其余 SSRF/内容/大小检查保持不变。
6. 备份 `zashd_config`（包含 mihomo token，按密钥管理）与数据库；`devmode` 只影响配置写入，生产建议默认关闭，需要改配置时临时开启。

## 5. 已知限制

- URL 模式不支持 dae 驱动；dae 后端只能查看元数据、切换/删除。
- 旧版已上传的背景/图标不会同步到 zashd；新配置只接受 URL。
- 浏览器模式下 Account 设置分类在后端目标/会话存在时出现；没有目标时通过“同步配置”对话框设置目标。
- 同步/自动保存的实时协同以 revision + If-Match 为准：多写者冲突返回 409，前端提示刷新/重试，不自动合并。
