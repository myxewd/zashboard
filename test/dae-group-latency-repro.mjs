/*
 * Regression: dae native probe rows with ip_version=any.
 *
 * Real dae expands ip_version "any" into an ipv4 row followed by an ipv6 row
 * for every member (cmd/nativeapi_probes.go, executeProbe). The dashboard used
 * to keep only the last row per member, so ipv4-only nodes were reported as
 * timed out after a group test while a single-node test (first row) succeeded.
 *
 * This script starts the dae mock, puts a small proxy in front of it that
 * expands every probe row into [ipv4 healthy, ipv6 unavailable], renames the
 * fixture nodes to "🇫🇷|法国-IEPL 00X", then drives the built dashboard in
 * headless Chrome:
 *   1. group test -> all member latencies and the summary toast must be healthy
 *   2. single-node test -> the returned latency must replace the group one
 *   3. names containing emoji and "|" must survive the display-name mapping
 *
 * Usage:
 *   pnpm build
 *   CHROME_BIN="C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" \\
 *     node test/dae-group-latency-repro.mjs
 *
 * Exit code 0 when every check passes, 1 otherwise.
 */
import { existsSync } from 'node:fs'
import { createServer } from 'node:http'
import { join } from 'node:path'
import { connectBrowser, sleep, waitFor } from './lib/cdp.mjs'
import { launchChrome } from './lib/chrome.mjs'
import { findFreePort } from './lib/ports.mjs'
import { serveDirectory } from './lib/static-server.mjs'
import { createMockDaeServer } from './mock-dae-server.mjs'

const REPO_ROOT = join(import.meta.dirname, '..')
const DIST_DIR = join(REPO_ROOT, 'dist')
const FIXTURE_NODES = 6
const FIXTURE_GROUPS = 2
const GROUP_NAME = 'Group-000'
const GROUP_MEMBERS = [0, 2, 4]
const SINGLE_NODE_INDEX = 2
const SINGLE_MEMBER_POSITION = 1
const GROUP_IPV4_LATENCIES = [100, 101, 102]
const SINGLE_IPV4_LATENCY = 100
const NODE_NAMES = Array.from(
  { length: FIXTURE_NODES },
  (_, i) => `🇫🇷|法国-IEPL ${String(i).padStart(3, '0')}`,
)
const GROUP_MEMBER_NAMES = GROUP_MEMBERS.map((i) => NODE_NAMES[i])

if (!existsSync(join(DIST_DIR, 'index.html'))) {
  console.error('dist/ has no build output, run `pnpm build` first')
  process.exit(1)
}

// test/lib/chrome.mjs resolves bare command names before Windows paths; use
// CHROME_BIN explicitly (the documented way to run this script) and fall back
// to the standard Windows install so the script also works when invoked bare.
if (!process.env.CHROME_BIN && process.platform === 'win32') {
  const candidate = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'

  if (existsSync(candidate)) process.env.CHROME_BIN = candidate
}

const checks = []
let fatalError

const check = (name, ok, detail = '') => {
  checks.push({ name, ok })
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}

const fail = (name, detail) => check(name, false, detail)

const proxyFixture = (mockPort) => {
  const probeRequests = []
  const probeOperationRows = []

  const server = createServer(async (req, res) => {
    try {
      const chunks = []

      for await (const chunk of req) chunks.push(chunk)

      const body = Buffer.concat(chunks)
      const url = new URL(req.url, `http://127.0.0.1:${mockPort}`)
      const headers = { ...req.headers }

      delete headers.host
      delete headers['content-length']
      delete headers['accept-encoding']

      const upstream = await fetch(url, {
        method: req.method,
        headers,
        body: !['GET', 'HEAD'].includes(req.method) ? body : undefined,
      })
      const contentType = upstream.headers.get('content-type') || ''
      const responseHeaders = {}

      upstream.headers.forEach((value, key) => {
        if (!['content-encoding', 'content-length', 'transfer-encoding'].includes(key)) {
          responseHeaders[key] = value
        }
      })

      if (contentType.includes('application/json')) {
        let text = await upstream.text()

        // Give the fixture nodes the emoji/'|' names from the bug report. The
        // same rewrite runs on /nodes, /groups/{id} and /groups list payloads,
        // so node names and group member names stay consistent.
        text = text.replace(/Node-(\d{3}) 🇭🇰/g, '🇫🇷|法国-IEPL $1')

        if (url.pathname === '/api/v1/probes' && req.method === 'POST') {
          try {
            probeRequests.push(JSON.parse(body.toString()))
          } catch {
            probeRequests.push(body.toString())
          }
        }

        if (
          req.method === 'GET' &&
          upstream.status === 200 &&
          /^\/api\/v1\/operations\/[^/]+$/.test(url.pathname)
        ) {
          try {
            const operation = JSON.parse(text)

            if (
              operation.kind === 'probe' &&
              operation.result &&
              Array.isArray(operation.result.results)
            ) {
              const rows = []

              operation.result.results.forEach((row, index) => {
                if (row.ip_version === 'ipv6') {
                  rows.push({
                    ...row,
                    health_updated: false,
                    state: 'unavailable',
                    latency_ms: null,
                    error: 'ipv6 unavailable',
                  })
                  return
                }

                // Real dae emits ipv4 then ipv6 for ip_version "any".
                rows.push({
                  ...row,
                  ip_version: 'ipv4',
                  health_updated: false,
                  state: 'healthy',
                  latency_ms: 100 + index,
                  error: null,
                })
                rows.push({
                  ...row,
                  ip_version: 'ipv6',
                  health_updated: false,
                  state: 'unavailable',
                  latency_ms: null,
                  error: 'ipv6 unavailable',
                })
              })

              operation.result.results = rows
              probeOperationRows.push(rows)
              text = JSON.stringify(operation)
            }
          } catch {}
        }

        res.writeHead(upstream.status, responseHeaders)
        res.end(text)
        return
      }

      res.writeHead(upstream.status, responseHeaders)

      if (upstream.body) {
        const reader = upstream.body.getReader()

        ;(async () => {
          try {
            for (;;) {
              const { done, value } = await reader.read()

              if (done) break

              res.write(Buffer.from(value))
            }
          } catch {
          } finally {
            res.end()
          }
        })()
      } else {
        res.end()
      }
    } catch (error) {
      res.writeHead(502, { 'content-type': 'text/plain' })
      res.end(String(error))
    }
  })

  return new Promise((resolve) => {
    server.listen(0, '127.0.0.1', () => {
      resolve({
        port: server.address().port,
        probeRequests,
        probeOperationRows,
        close: () =>
          new Promise((done) => {
            server.closeAllConnections?.()
            server.close(done)
          }),
      })
    })
  })
}

const readGroup = (page) =>
  page.evaluateJson(
    '(() => {' +
      'const card = document.querySelector(' +
      JSON.stringify(`[data-group-name="${GROUP_NAME}"]`) +
      ');' +
      "if (!card) return JSON.stringify({ error: 'missing group card' });" +
      "const headerTag = card.querySelector('.collapse-motion-header .latency-tag');" +
      "const nodes = [...card.querySelectorAll('.proxies-scrollable-parent .cursor-pointer')].map((el) => ({" +
      "  name: (el.innerText.split('\\n')[0] ?? '').trim()," +
      "  latency: (el.querySelector('.latency-tag')?.textContent ?? '').replace(/\\s+/g, ' ').trim()," +
      '}));' +
      'return JSON.stringify({' +
      "  headerLatency: (headerTag?.textContent ?? '').replace(/\\s+/g, ' ').trim()," +
      '  nodes,' +
      '});' +
      '})()',
  )

const readToasts = (page) =>
  page.evaluateJson(
    'JSON.stringify([...document.querySelectorAll(".app-toast")].map((el) => ({' +
      "  type: el.dataset.toastType || ''," +
      "  text: (el.querySelector('.app-toast__content')?.innerText ?? '').replace(/\\n/g, ' / ').trim()," +
      '})))',
  )

const boxOf = (page, selector) =>
  page.evaluateJson(
    '(() => {' +
      'const el = document.querySelector(' +
      JSON.stringify(selector) +
      ');' +
      'if (!el) return JSON.stringify(null);' +
      'const r = el.getBoundingClientRect();' +
      'return JSON.stringify({ x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) });' +
      '})()',
  )

const nodeLatenciesMatch = (ui, expected) =>
  Array.isArray(ui.nodes) &&
  ui.nodes.length === expected.length &&
  expected.every((value, index) => ui.nodes[index].latency === String(value))

const mock = await createMockDaeServer({
  groups: FIXTURE_GROUPS,
  nodes: FIXTURE_NODES,
  connections: 0,
  providers: 1,
  port: 0,
  host: '127.0.0.1',
})
const mockPort = mock.server.address().port
let proxy
let app
let chrome
let browser
let page

try {
  proxy = await proxyFixture(mockPort)
  app = await serveDirectory(DIST_DIR)
  const debuggingPort = await findFreePort()

  chrome = await launchChrome({ port: debuggingPort, headless: true })
  browser = await connectBrowser(debuggingPort)
  page = await browser.newPage({ width: 1440, height: 900 })

  await page.goto(app.url)
  const loaded = await waitFor(async () => (await page.evaluate('location.origin')) === app.url, {
    timeout: 30000,
  })

  if (loaded === null) throw new Error('app did not load at ' + app.url)

  const seed = {
    'setup/api-list': JSON.stringify([
      {
        uuid: 'dae-repro',
        type: 'dae',
        protocol: 'http',
        host: '127.0.0.1',
        port: String(proxy.port),
        password: '',
        secondaryPath: '',
        label: 'dae-repro',
        disableUpgradeCore: true,
      },
    ]),
    'setup/active-uuid': 'dae-repro',
    'config/speedtest-mode': 'core',
    'config/independent-latency-test': 'false',
    'config/speedtest-url': 'https://www.gstatic.com/generate_204',
    'config/group-test-urls': '[]',
    'config/check-upgrade-core': 'false',
    'config/language': 'en-US',
    'config/proxy-sort-type': 'defaultsort',
    'config/hide-unavailable-proxies': 'false',
    'config/ipv6-test': 'false',
    'cache/collapse-group-map': JSON.stringify({ [GROUP_NAME]: true, 'Group-001': true }),
  }

  await page.evaluate(
    '(() => { const items = ' +
      JSON.stringify(seed) +
      '; for (const [k, v] of Object.entries(items)) localStorage.setItem(k, v); })()',
  )
  await page.goto(app.url + '/#/proxies')
  await page.reload()

  const ready = await waitFor(
    async () =>
      (await page.evaluate("document.querySelectorAll('[data-group-name]').length")) >=
      FIXTURE_GROUPS,
    { timeout: 30000, interval: 150 },
  )

  if (ready === null) throw new Error('proxy groups did not render')

  await sleep(900)

  // 1. Emoji/'|' names must render from /nodes and /groups.
  const initial = await readGroup(page)
  const initialNames = (initial.nodes ?? []).map((node) => node.name)
  check(
    'emoji/| node names render in group card',
    JSON.stringify(initialNames) === JSON.stringify(GROUP_MEMBER_NAMES),
    JSON.stringify(initialNames),
  )

  // 2. Group test: ipv4 healthy + ipv6 unavailable per member must still show latencies.
  const groupTag = await boxOf(
    page,
    `[data-group-name="${GROUP_NAME}"] .collapse-motion-header .latency-tag`,
  )

  if (!groupTag) throw new Error('group latency tag not found')

  await page.click(groupTag.x, groupTag.y)

  const sawGroupToast = await waitFor(
    async () => (await readToasts(page)).some((toast) => /Test completed:/.test(toast.text)),
    { timeout: 30000, interval: 150 },
  )

  check('group test produced summary toast', sawGroupToast !== null)

  const groupUiReady = await waitFor(
    async () => nodeLatenciesMatch(await readGroup(page), GROUP_IPV4_LATENCIES),
    { timeout: 8000, interval: 150 },
  )
  const groupUi = await readGroup(page)
  const groupToasts = await readToasts(page)
  const groupSummary = groupToasts.find((toast) => /Test completed:/.test(toast.text)) ?? {
    type: '',
    text: '',
  }
  const groupReq = proxy.probeRequests.find((request) => request?.target?.type === 'group')
  const groupRows = proxy.probeOperationRows[0] ?? []
  const groupRowsShape = groupRows
    .map((row) => `${row.member_id}:${row.ip_version}:${row.state}:${row.latency_ms}`)
    .join(', ')

  check(
    'group probe request uses ip_version=any, members=leaves, group id',
    Boolean(
      groupReq &&
      groupReq.ip_version === 'any' &&
      groupReq.members === 'leaves' &&
      groupReq.target?.group_id === 'group-0' &&
      groupReq.kind === 'http' &&
      JSON.stringify(groupReq.transport) === JSON.stringify(['tcp']),
    ),
    JSON.stringify(groupReq),
  )
  check(
    'probe operation returned ipv4 healthy + ipv6 unavailable per member',
    groupRows.length === GROUP_MEMBERS.length * 2 &&
      groupRows.every((row, index) =>
        index % 2 === 0
          ? row.ip_version === 'ipv4' &&
            row.state === 'healthy' &&
            row.latency_ms === 100 + index / 2
          : row.ip_version === 'ipv6' && row.state === 'unavailable' && row.latency_ms === null,
      ),
    groupRowsShape,
  )
  check(
    'group test shows healthy latencies for all members',
    groupUiReady !== null && nodeLatenciesMatch(groupUi, GROUP_IPV4_LATENCIES),
    JSON.stringify(groupUi.nodes),
  )
  check(
    'group summary toast reports 3 succeeded, 0 timed out',
    /3 succeeded, 0 timed out/.test(groupSummary.text) && groupSummary.type === 'success',
    JSON.stringify(groupSummary),
  )

  const headerReady = await waitFor(
    async () => (await readGroup(page)).headerLatency === String(GROUP_IPV4_LATENCIES[0]),
    { timeout: 5000, interval: 150 },
  )
  check(
    'group header latency reflects selected member (100)',
    headerReady !== null,
    (await readGroup(page)).headerLatency,
  )

  // Wait for the group toast to expire so the single-node check starts clean.
  await waitFor(async () => (await readToasts(page)).length === 0, { timeout: 6000, interval: 150 })

  // 3. Single-node test: the returned ipv4 row must be applied (100, not ipv6).
  const singleName = NODE_NAMES[SINGLE_NODE_INDEX]

  const singleCoords = await page.evaluateJson(
    '(() => {' +
      'const card = document.querySelector(' +
      JSON.stringify(`[data-group-name="${GROUP_NAME}"]`) +
      ');' +
      'if (!card) return JSON.stringify(null);' +
      'const target = ' +
      JSON.stringify(singleName) +
      ';' +
      "const el = [...card.querySelectorAll('.proxies-scrollable-parent .cursor-pointer')].find((item) => (item.innerText.split('\\n')[0] ?? '').trim() === target);" +
      'if (!el) return JSON.stringify(null);' +
      "const r = el.querySelector('.latency-tag').getBoundingClientRect();" +
      'return JSON.stringify({ x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) });' +
      '})()',
  )

  if (!singleCoords) throw new Error('single node card not found: ' + singleName)

  await page.click(singleCoords.x, singleCoords.y)

  const singleReady = await waitFor(
    async () => {
      const ui = await readGroup(page)

      return ui.nodes?.[SINGLE_MEMBER_POSITION]?.latency === String(SINGLE_IPV4_LATENCY)
    },
    { timeout: 10000, interval: 150 },
  )
  // Let count-up animations settle before snapshotting the final UI state.
  await sleep(1300)
  const singleUi = await readGroup(page)
  const singleToasts = await readToasts(page)
  const singleRequests = proxy.probeRequests.filter((request) => request?.target?.type === 'node')
  const singleReq = singleRequests[0]
  const singleRows = proxy.probeOperationRows[1] ?? []

  check(
    'single probe request targets node-002 by id with ip_version=any',
    Boolean(
      singleReq &&
      singleReq.target?.node_id === 'node-002' &&
      singleReq.ip_version === 'any' &&
      singleReq.kind === 'http' &&
      !('members' in singleReq),
    ),
    JSON.stringify(singleReq),
  )
  check(
    'single operation returned ipv4 healthy 100 + ipv6 unavailable',
    singleRows.length === 2 &&
      singleRows[0].ip_version === 'ipv4' &&
      singleRows[0].state === 'healthy' &&
      singleRows[0].latency_ms === SINGLE_IPV4_LATENCY &&
      singleRows[1].ip_version === 'ipv6' &&
      singleRows[1].state === 'unavailable',
    singleRows
      .map((row) => `${row.member_id}:${row.ip_version}:${row.state}:${row.latency_ms}`)
      .join(', '),
  )
  check(
    'single-node test applies returned latency (100)',
    singleReady !== null && singleUi.nodes?.[SINGLE_MEMBER_POSITION]?.latency === '100',
    JSON.stringify(singleUi.nodes),
  )
  check(
    'single-node test shows no error toast',
    singleToasts.every((toast) => toast.type !== 'error' && !/Test failed/.test(toast.text)),
    JSON.stringify(singleToasts),
  )
  check(
    'emoji/| node names remain intact after both tests',
    JSON.stringify((singleUi.nodes ?? []).map((node) => node.name)) ===
      JSON.stringify(GROUP_MEMBER_NAMES),
    JSON.stringify((singleUi.nodes ?? []).map((node) => node.name)),
  )
} catch (error) {
  fatalError = error
  fail(
    'repro completed without exception',
    error instanceof Error ? (error.stack ?? error.message) : String(error),
  )
} finally {
  try {
    await page?.close()
  } catch {}
  try {
    browser?.close()
  } catch {}
  try {
    await chrome?.close()
  } catch {}
  try {
    await app?.close()
  } catch {}
  try {
    await proxy?.close()
  } catch {}
  try {
    mock.server.closeAllConnections?.()
    await new Promise((done) => mock.server.close(done))
  } catch {}
}

const passed = checks.filter((item) => item.ok).length
const failed = checks.length - passed

console.log('\n=== summary ===')
console.log(`${passed}/${checks.length} checks passed${failed ? `, ${failed} failed` : ''}`)

if (fatalError || failed) process.exitCode = 1
