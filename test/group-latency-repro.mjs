/*
 * Focused reproduction: group-vs-single latency test behavior with node names
 * containing non-ASCII + '|' (e.g. "🇫🇷|法国-IEPL 02").
 *
 *   pnpm build && node test/group-latency-repro.mjs
 *
 * This script starts its own Clash-compatible mock backend that:
 *   - serves nodes named e.g. "🇫🇷|法国-IEPL 02" (and DIRECT / REJECT),
 *   - answers GET /group/{name}/delay with a map keyed by those node names
 *     (e.g. {"🇫🇷|法国-IEPL 02":1933,...}) WITHOUT updating /proxies histories,
 *   - answers GET /proxies/{name}/delay with a JSON body that only has a
 *     "message" field (no "delay" field).
 * Each scenario opens the real built dashboard in headless Chrome, triggers a
 * group test / node test, then prints the HTTP exchange, toast and node tags.
 *
 * It doubles as a regression suite: every scenario has expected toast/tag
 * counts, prints PASS/FAIL and exits non-zero on any mismatch. Group responses
 * can also be partial maps, {} / scalar {delay:N} / {groupName:N} responses, or
 * come from a group with a nested SubGroup member.
 */
import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { createServer } from 'node:http'
import { join } from 'node:path'
import { connectBrowser, sleep, waitFor } from './lib/cdp.mjs'
import { launchChrome } from './lib/chrome.mjs'
import { findFreePort } from './lib/ports.mjs'
import { serveDirectory } from './lib/static-server.mjs'

const REPO_ROOT = join(import.meta.dirname, '..')
const DIST_DIR = join(REPO_ROOT, 'dist')

const NODE_NAMES = ['🇫🇷|法国-IEPL 02', '🇯🇵|日本-IEPL 01', '🇭🇰|香港-IEPL 03']
const GROUP_SELECT = 'Proxy'
const GROUP_URLTEST = 'Auto'
const GROUP_TEST_URL = 'https://cp.cloudflare.com/generate_204'
const TEST_URL = 'https://www.gstatic.com/generate_204'
const SINGLE_MESSAGE = 'delay test accepted, body carries no delay field'
const GROUP_DELAY_MAP = {
  '🇫🇷|法国-IEPL 02': 1933,
  '🇯🇵|日本-IEPL 01': 812,
  '🇭🇰|香港-IEPL 03': 233,
  DIRECT: 15,
}

const CORS = {
  'access-control-allow-origin': '*',
  'access-control-allow-headers': '*',
  'access-control-allow-methods': '*',
}

const buildProxies = () => {
  const now = new Date().toISOString()
  const proxies = {}

  for (const name of NODE_NAMES) {
    proxies[name] = {
      name,
      type: 'Vmess',
      udp: true,
      xudp: false,
      alive: true,
      history: [],
      // mihomo's /proxies always serialises "extra" (empty map until a URL test runs)
      extra: {},
    }
  }
  proxies.DIRECT = {
    name: 'DIRECT',
    type: 'Direct',
    udp: true,
    alive: true,
    history: [],
    extra: {},
  }
  proxies.REJECT = {
    name: 'REJECT',
    type: 'Reject',
    udp: false,
    alive: true,
    history: [],
    extra: {},
  }

  const members = [...NODE_NAMES, 'DIRECT', 'REJECT']
  proxies[GROUP_SELECT] = {
    name: GROUP_SELECT,
    type: 'Selector',
    now: NODE_NAMES[0],
    all: [...members],
    history: [],
    alive: true,
    udp: true,
    hidden: false,
    testUrl: GROUP_TEST_URL,
  }
  proxies[GROUP_URLTEST] = {
    name: GROUP_URLTEST,
    type: 'URLTest',
    now: NODE_NAMES[1],
    all: [...members],
    history: [],
    alive: true,
    udp: true,
    hidden: false,
    testUrl: GROUP_TEST_URL,
  }
  proxies.GLOBAL = {
    name: 'GLOBAL',
    type: 'Selector',
    now: GROUP_SELECT,
    all: [GROUP_SELECT, GROUP_URLTEST, ...members],
    history: [],
    alive: true,
  }

  void now
  return proxies
}

// Minimal Clash API mock. Only the endpoints this repro needs, plus WS keepalive.
const createReproMock = async () => {
  let proxies = buildProxies()
  let requests = []
  const control = {
    groupUpdates: 'none', // none | default | extra | both
    groupResponseMode: 'map', // map | custom | empty | scalarDelay | scalarGroupName
    groupMapMembers: [], // used with groupResponseMode: 'custom'
    withNestedGroup: false, // add SubGroup (a group) into Proxy.all
    staleDelays: {}, // pre-existing /proxies histories for selected nodes
    singleResponse: 'message', // message | delay
    singleStatus: 200,
    singleUpdatesHistory: false,
    singleUpdatesExtra: false,
    singleDelayValue: 1933,
    latencyDelayMs: 0,
  }
  // Nodes are plain top-level proxies (no provider), so single-node tests hit
  // GET /proxies/{name}/delay as in the bug report.
  const providers = {}

  const json = (res, data, status = 200) => {
    res.writeHead(status, { 'content-type': 'application/json', ...CORS })
    res.end(JSON.stringify(data))
  }

  const readBody = (req) =>
    new Promise((resolve) => {
      let body = ''
      req.on('data', (chunk) => (body += chunk))
      req.on('end', () => {
        try {
          resolve(body ? JSON.parse(body) : {})
        } catch {
          resolve({})
        }
      })
    })

  const stamp = () => new Date().toISOString()

  const applyGroupUpdates = (groupName, delayMap, urlParam) => {
    const mode = control.groupUpdates
    if (mode === 'none') return

    for (const [name, delay] of Object.entries(delayMap)) {
      const node = proxies[name]
      if (!node) continue
      const sample = { time: stamp(), delay }

      if (mode === 'default' || mode === 'both') {
        node.history = [sample]
      }
      if (mode === 'extra' || mode === 'both') {
        if (!node.extra) node.extra = {}
        node.extra[urlParam || TEST_URL] = { alive: delay > 0, history: [sample] }
      }
    }
    void groupName
  }

  const server = createServer(async (req, res) => {
    const rawUrl = req.url
    const parsed = new URL(req.url, 'http://localhost')
    const pathname = parsed.pathname
    const urlParam = parsed.searchParams.get('url') || ''

    if (req.method === 'OPTIONS') {
      res.writeHead(204, CORS)
      return res.end()
    }

    if (pathname === '/version') return json(res, { version: 'v1.19.0', meta: true })

    if (pathname === '/configs') {
      if (req.method === 'PATCH') await readBody(req)
      return json(res, {
        port: 7890,
        'socks-port': 7891,
        'mixed-port': 7890,
        mode: 'rule',
        'log-level': 'info',
        'allow-lan': false,
        tun: { enable: false, stack: 'gVisor' },
        'mode-list': ['rule', 'global', 'direct'],
      })
    }

    if (pathname === '/proxies' && req.method === 'GET') {
      requests.push({
        kind: 'proxies',
        rawUrl,
        histories: snapshotHistories(),
      })
      return json(res, { proxies })
    }

    if (pathname === '/providers/proxies') {
      return json(res, { providers })
    }
    if (pathname === '/providers/rules') return json(res, { providers: {} })
    if (pathname === '/rules') return json(res, { rules: [] })
    if (pathname.startsWith('/group/') && pathname.endsWith('/weights'))
      return json(res, { message: '', weights: {} })

    // Single-node latency endpoint: body only has a "message" field by default.
    const singleMatch = /^\/proxies\/([^/]+)\/delay$/.exec(pathname)
    if (singleMatch) {
      const decodedName = decodeURIComponent(singleMatch[1])
      const node = proxies[decodedName]
      const body =
        control.singleResponse === 'message'
          ? { message: SINGLE_MESSAGE }
          : { delay: control.singleDelayValue }

      if (control.singleStatus === 200 && node) {
        const sample = { time: stamp(), delay: control.singleDelayValue }
        if (control.singleUpdatesHistory) node.history = [sample]
        if (control.singleUpdatesExtra) {
          if (!node.extra) node.extra = {}
          node.extra[urlParam || TEST_URL] = { alive: true, history: [sample] }
        }
      }

      requests.push({
        kind: 'single-delay',
        rawUrl,
        decodedName,
        urlParam,
        status: control.singleStatus,
        response: body,
        proxyExists: Boolean(node),
      })
      return setTimeout(() => json(res, body, control.singleStatus), control.latencyDelayMs)
    }

    // Group latency endpoint: map keyed by node names, or a scalar / empty response.
    const groupMatch = /^\/group\/([^/]+)\/delay$/.exec(pathname)
    if (groupMatch) {
      const decodedGroup = decodeURIComponent(groupMatch[1])
      const group = proxies[decodedGroup]
      const mode = control.groupResponseMode
      let delayMap = {}

      if (mode === 'empty') {
        delayMap = {}
      } else if (mode === 'scalarDelay') {
        delayMap = { delay: 999 }
      } else if (mode === 'scalarGroupName') {
        delayMap = { [decodedGroup]: 999 }
      } else {
        const names = mode === 'custom' ? (control.groupMapMembers ?? []) : (group?.all ?? [])

        for (const name of names) {
          if (!proxies[name]) continue
          if (proxies[name].type === 'Reject') continue
          delayMap[name] = GROUP_DELAY_MAP[name] ?? 100
        }
      }

      applyGroupUpdates(decodedGroup, delayMap, urlParam)

      requests.push({
        kind: 'group-delay',
        rawUrl,
        decodedGroup,
        urlParam,
        response: delayMap,
        mapKeys: Object.keys(delayMap),
        mapKeysEqualProxyNames: Object.keys(delayMap).every((key) => key in proxies),
      })
      return setTimeout(() => json(res, delayMap), control.latencyDelayMs)
    }

    if (pathname.startsWith('/proxies/') && req.method === 'PUT') {
      const groupName = decodeURIComponent(pathname.slice('/proxies/'.length))
      const { name } = await readBody(req)
      if (proxies[groupName] && name) proxies[groupName].now = name
      return json(res, {})
    }

    requests.push({ kind: 'other', rawUrl })
    return json(res, {})
  })

  // WebSocket keepalive (traffic/memory/connections) so the page has no noise.
  const websocketFrame = (text) => {
    const payload = Buffer.from(text)
    let header
    if (payload.length < 126) {
      header = Buffer.from([0x81, payload.length])
    } else {
      header = Buffer.alloc(4)
      header[0] = 0x81
      header[1] = 126
      header.writeUInt16BE(payload.length, 2)
    }
    return Buffer.concat([header, payload])
  }

  const liveSockets = new Set()
  server.on('upgrade', (req, socket) => {
    liveSockets.add(socket)
    socket.on('close', () => liveSockets.delete(socket))
    const accept = createHash('sha1')
      .update(req.headers['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11')
      .digest('base64')
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n' +
        'Sec-WebSocket-Accept: ' +
        accept +
        '\r\n\r\n',
    )
    const { pathname } = new URL(req.url, 'http://localhost')
    const timer = setInterval(() => {
      try {
        if (pathname.startsWith('/connections')) {
          socket.write(
            websocketFrame(
              JSON.stringify({
                downloadTotal: 0,
                uploadTotal: 0,
                memory: 0,
                connections: [],
              }),
            ),
          )
        } else if (pathname.startsWith('/traffic')) {
          socket.write(websocketFrame(JSON.stringify({ up: 0, down: 0 })))
        } else if (pathname.startsWith('/memory')) {
          socket.write(websocketFrame(JSON.stringify({ inuse: 0, oslimit: 0 })))
        }
      } catch {
        clearInterval(timer)
      }
    }, 500)
    socket.on('close', () => clearInterval(timer))
    socket.on('error', () => clearInterval(timer))
  })

  const snapshotHistories = () =>
    Object.fromEntries(
      [...NODE_NAMES, 'DIRECT'].map((name) => [
        name,
        {
          history: proxies[name].history.map((item) => item.delay),
          extra: Object.fromEntries(
            Object.entries(proxies[name].extra ?? {}).map(([url, state]) => [
              url,
              state.history.map((item) => item.delay),
            ]),
          ),
        },
      ]),
    )

  // Simulate the backend persisting fresher latency samples (used for the
  // timestamp rule: a newer backend history must win over the local overlay).
  const setBackendHistories = (delays, { timeOffsetMs = 60000 } = {}) => {
    const time = new Date(Date.now() + timeOffsetMs).toISOString()

    for (const [name, delay] of Object.entries(delays ?? {})) {
      const node = proxies[name]

      if (!node) continue

      const sample = { time, delay }

      node.history = [sample]
      if (!node.extra) node.extra = {}
      node.extra[GROUP_TEST_URL] = { alive: delay > 0, history: [sample] }
    }
  }

  const reset = (nextControl = {}) => {
    Object.assign(control, {
      groupUpdates: 'none',
      groupResponseMode: 'map',
      groupMapMembers: [],
      withNestedGroup: false,
      staleDelays: {},
      singleResponse: 'message',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleUpdatesExtra: false,
      singleDelayValue: 1933,
      latencyDelayMs: 0,
      ...nextControl,
    })
    proxies = buildProxies()
    requests = []

    if (control.withNestedGroup) {
      proxies.SubGroup = {
        name: 'SubGroup',
        type: 'Selector',
        now: NODE_NAMES[2],
        all: [NODE_NAMES[1], NODE_NAMES[2]],
        history: [],
        alive: true,
        udp: true,
        hidden: false,
        testUrl: GROUP_TEST_URL,
      }
      // Proxy.all contains a nested group instead of its leaf NODE_NAMES[2].
      proxies[GROUP_SELECT].all = [NODE_NAMES[0], NODE_NAMES[1], 'DIRECT', 'REJECT', 'SubGroup']
      proxies.GLOBAL.all = [
        GROUP_SELECT,
        GROUP_URLTEST,
        'SubGroup',
        ...NODE_NAMES,
        'DIRECT',
        'REJECT',
      ]
    }

    for (const [name, delay] of Object.entries(control.staleDelays ?? {})) {
      const node = proxies[name]

      if (!node) continue

      const sample = { time: stamp(), delay }

      node.history = [sample]
      if (!node.extra) node.extra = {}
      node.extra[GROUP_TEST_URL] = { alive: delay > 0, history: [sample] }
    }
  }

  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const port = server.address().port

  return {
    url: 'http://127.0.0.1:' + port,
    port,
    reset,
    setBackendHistories,
    control,
    snapshotHistories,
    requestsSoFar: () => requests,
    close: () =>
      new Promise((resolve) => {
        for (const socket of liveSockets) socket.destroy()
        liveSockets.clear()
        server.closeAllConnections?.()
        server.close(resolve)
      }),
  }
}

const boxOf = (page, selector, { dx, dy } = {}) =>
  page.evaluateJson(
    '(() => {' +
      'const el = document.querySelector(' +
      JSON.stringify(selector) +
      ');' +
      'if (!el) return "null";' +
      'const r = el.getBoundingClientRect();' +
      'return JSON.stringify({ x: Math.round(r.x + (' +
      (dx ?? 'null') +
      ' ?? r.width / 2)), y: Math.round(r.y + (' +
      (dy ?? 'null') +
      ' ?? r.height / 2)) });' +
      '})()',
  )

const readUi = (page, groupName) =>
  page.evaluateJson(
    '(() => {' +
      'const card = document.querySelector(' +
      JSON.stringify('[data-group-name="' + groupName + '"]') +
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

const uiMatches = (ui, scenario) => {
  const expected = scenario.expect

  if (ui.headerLatency !== expected.header) return false

  for (const [name, latency] of Object.entries(expected.nodeLatencies ?? {})) {
    const node = ui.nodes.find((item) => item.name === name)

    if (!node || node.latency !== latency) return false
  }

  return true
}

const openPage = async ({ browser, app, mock, speedtestMode, independent, collapse = true }) => {
  const page = await browser.newPage({ width: 1440, height: 900 })

  await page.goto(app.url)
  const landed = await waitFor(async () => (await page.evaluate('location.origin')) === app.url, {
    timeout: 30000,
  })
  if (landed === null) throw new Error('app did not load at ' + app.url)

  const seed = {
    'setup/api-list': JSON.stringify([
      {
        uuid: 'repro',
        type: 'clash',
        protocol: 'http',
        host: '127.0.0.1',
        port: String(mock.port),
        password: '',
        secondaryPath: '',
        label: 'repro',
        disableUpgradeCore: true,
      },
    ]),
    'setup/active-uuid': 'repro',
    'config/speedtest-mode': speedtestMode,
    'config/independent-latency-test': String(independent),
    'config/speedtest-url': TEST_URL,
    'config/group-test-urls': '[]',
    'config/check-upgrade-core': 'false',
    'config/language': 'en-US',
    'config/proxy-sort-type': 'defaultsort',
    'config/hide-unavailable-proxies': 'false',
    'config/ipv6-test': 'false',
    'cache/collapse-group-map': collapse
      ? JSON.stringify({ [GROUP_SELECT]: true, [GROUP_URLTEST]: true })
      : '{}',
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
      await page.evaluate(
        "Boolean(document.querySelector('.overflow-y-scroll')) && location.hash.includes('proxies')",
      ),
    { timeout: 30000, interval: 150 },
  )
  if (ready === null) {
    const href = await page.evaluate('location.href')
    const text = await page.evaluate('document.body.innerText.slice(0, 300)')
    await page.close()
    throw new Error('proxies page did not open (' + href + '): ' + text)
  }

  const cards = await waitFor(
    async () => (await page.evaluate("document.querySelectorAll('[data-group-name]').length")) >= 2,
    { timeout: 15000, interval: 100 },
  )
  if (cards === null) {
    await page.close()
    throw new Error('proxy groups did not render')
  }

  // Let the initial /proxies fetch settle.
  await sleep(700)
  return page
}

const clickNodeTest = async (page, groupName, nodeName) => {
  const coords = await page.evaluateJson(
    '(() => {' +
      'const card = document.querySelector(' +
      JSON.stringify('[data-group-name="' + groupName + '"]') +
      ');' +
      'if (!card) return JSON.stringify(null);' +
      'const target = ' +
      JSON.stringify(nodeName) +
      ';' +
      "const el = [...card.querySelectorAll('.proxies-scrollable-parent .cursor-pointer')].find((item) => (item.innerText.split('\\n')[0] ?? '').trim() === target);" +
      'if (!el) return JSON.stringify(null);' +
      "const r = el.querySelector('.latency-tag').getBoundingClientRect();" +
      'return JSON.stringify({ x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2) });' +
      '})()',
  )
  if (!coords) throw new Error('node card not found: ' + nodeName)
  await page.click(coords.x, coords.y)
}

const clickNodeCard = async (page, groupName, nodeName) => {
  const coords = await page.evaluateJson(
    '(() => {' +
      'const card = document.querySelector(' +
      JSON.stringify('[data-group-name="' + groupName + '"]') +
      ');' +
      'if (!card) return JSON.stringify(null);' +
      'const target = ' +
      JSON.stringify(nodeName) +
      ';' +
      "const el = [...card.querySelectorAll('.proxies-scrollable-parent .cursor-pointer')].find((item) => (item.innerText.split('\\n')[0] ?? '').trim() === target);" +
      'if (!el) return JSON.stringify(null);' +
      "const nameEl = el.querySelector('.text-sm') ?? el;" +
      'const r = nameEl.getBoundingClientRect();' +
      'return JSON.stringify({ x: Math.round(r.x + Math.min(40, r.width / 2)), y: Math.round(r.y + r.height / 2) });' +
      '})()',
  )
  if (!coords) throw new Error('node card not found: ' + nodeName)
  await page.click(coords.x, coords.y)
}

const describeRequest = (req) => {
  if (req.kind === 'group-delay') {
    return {
      kind: req.kind,
      rawUrl: req.rawUrl,
      decodedGroup: req.decodedGroup,
      urlParam: req.urlParam,
      response: req.response,
      mapKeysEqualProxyNames: req.mapKeysEqualProxyNames,
    }
  }
  if (req.kind === 'single-delay') {
    return {
      kind: req.kind,
      rawUrl: req.rawUrl,
      decodedName: req.decodedName,
      status: req.status,
      response: req.response,
    }
  }
  if (req.kind === 'proxies') {
    return { kind: req.kind, histories: req.histories }
  }
  return req
}

const scenarios = [
  {
    id: 'A',
    title: 'core / independent=off / Selector group / map returned, /proxies history NOT updated',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { groupUpdates: 'none' },
    action: 'group-test',
  },
  {
    id: 'B',
    title: 'core / independent=on / Selector group / map returned, /proxies history NOT updated',
    speedtestMode: 'core',
    independent: true,
    group: GROUP_SELECT,
    control: { groupUpdates: 'none' },
    action: 'group-test',
  },
  {
    id: 'C',
    title: 'core / independent=off / URLTest group / map returned, /proxies history NOT updated',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_URLTEST,
    control: { groupUpdates: 'none' },
    action: 'group-test',
  },
  {
    id: 'D',
    title:
      'core / independent=off / Selector group / control: /group delay DOES update /proxies history',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { groupUpdates: 'default' },
    action: 'group-test',
  },
  {
    id: 'E',
    title:
      'core / independent=on / Selector group / /group delay updates default history only (not extra[url])',
    speedtestMode: 'core',
    independent: true,
    group: GROUP_SELECT,
    control: { groupUpdates: 'default' },
    action: 'group-test',
  },
  {
    id: 'F',
    title: 'core / independent=on / Selector group / /group delay updates extra[testUrl] too',
    speedtestMode: 'core',
    independent: true,
    group: GROUP_SELECT,
    control: { groupUpdates: 'both' },
    action: 'group-test',
  },
  {
    id: 'G',
    title:
      'dashboard / independent=off / Selector group / per-node 200 {message}, /proxies history NOT updated',
    speedtestMode: 'dashboard',
    independent: false,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 200, singleUpdatesHistory: false },
    action: 'group-test',
  },
  {
    id: 'H',
    title:
      'dashboard / independent=on / Selector group / per-node 200 {message}, /proxies history NOT updated',
    speedtestMode: 'dashboard',
    independent: true,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 200, singleUpdatesHistory: false },
    action: 'group-test',
  },
  {
    id: 'I',
    title: 'dashboard / independent=off / Selector group / per-node HTTP 500 {message}',
    speedtestMode: 'dashboard',
    independent: false,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 500, singleUpdatesHistory: false },
    action: 'group-test',
  },
  {
    id: 'J',
    title:
      'dashboard / independent=off / URLTest group / group map returned, /proxies history NOT updated',
    speedtestMode: 'dashboard',
    independent: false,
    group: GROUP_URLTEST,
    control: { groupUpdates: 'none' },
    action: 'group-test',
  },
  {
    id: 'K',
    title:
      'dashboard / independent=off / single node 200 {message} + backend updates /proxies history',
    speedtestMode: 'dashboard',
    independent: false,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 200, singleUpdatesHistory: true },
    action: 'node-test',
  },
  {
    id: 'L',
    title:
      'dashboard / independent=off / single node 200 {message} + backend does NOT update /proxies history',
    speedtestMode: 'dashboard',
    independent: false,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 200, singleUpdatesHistory: false },
    action: 'node-test',
  },
  {
    id: 'M',
    title: 'core / independent=off / single node 200 {message} + backend updates /proxies history',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 200, singleUpdatesHistory: true },
    action: 'node-test',
  },
  {
    id: 'N',
    title: 'core / independent=off / single node HTTP 500 {message}',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { singleResponse: 'message', singleStatus: 500, singleUpdatesHistory: false },
    action: 'node-test',
  },
  {
    id: 'O',
    title:
      'dashboard / independent=off / single node 200 {delay:1933}, /proxies history NOT updated',
    speedtestMode: 'dashboard',
    independent: false,
    group: GROUP_SELECT,
    control: {
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 1933,
    },
    action: 'node-test',
  },
  {
    id: 'P',
    title:
      'dashboard / independent=on / single node 200 {delay:1933}, /proxies history NOT updated',
    speedtestMode: 'dashboard',
    independent: true,
    group: GROUP_SELECT,
    control: {
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 1933,
    },
    action: 'node-test',
  },
  {
    id: 'Q',
    title: 'core / independent=off / single node 200 {delay:1933}, /proxies history NOT updated',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 1933,
    },
    action: 'node-test',
  },
  {
    id: 'R',
    title: 'core / independent=on / single node 200 {delay:1933}, /proxies history NOT updated',
    speedtestMode: 'core',
    independent: true,
    group: GROUP_SELECT,
    control: {
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 1933,
    },
    action: 'node-test',
  },
  {
    id: 'S',
    title:
      'core / independent=off / partial member map (2 of 4) + stale histories on omitted members',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      groupResponseMode: 'custom',
      groupMapMembers: [NODE_NAMES[0], NODE_NAMES[1]],
      staleDelays: { [NODE_NAMES[2]]: 777, DIRECT: 888 },
    },
    action: 'group-test',
  },
  {
    id: 'T',
    title:
      'core / independent=on / partial member map (2 of 4) + stale histories on omitted members',
    speedtestMode: 'core',
    independent: true,
    group: GROUP_SELECT,
    control: {
      groupResponseMode: 'custom',
      groupMapMembers: [NODE_NAMES[0], NODE_NAMES[1]],
      staleDelays: { [NODE_NAMES[2]]: 777, DIRECT: 888 },
    },
    action: 'group-test',
  },
  {
    id: 'U',
    title: 'core / independent=off / empty {} group map + stale histories on all members',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      groupResponseMode: 'empty',
      staleDelays: { [NODE_NAMES[0]]: 555, [NODE_NAMES[1]]: 666, [NODE_NAMES[2]]: 777, DIRECT: 15 },
    },
    action: 'group-test',
  },
  {
    id: 'V',
    title:
      'core / independent=off / scalar {delay:999} group response + stale histories (must NOT mark absent)',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      groupResponseMode: 'scalarDelay',
      staleDelays: {
        [NODE_NAMES[0]]: 321,
        [NODE_NAMES[1]]: 432,
        [NODE_NAMES[2]]: 543,
        DIRECT: 654,
      },
    },
    action: 'group-test',
  },
  {
    id: 'W',
    title:
      'core / independent=off / scalar {Proxy:999} group response + stale histories (must NOT mark absent)',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      groupResponseMode: 'scalarGroupName',
      staleDelays: {
        [NODE_NAMES[0]]: 321,
        [NODE_NAMES[1]]: 432,
        [NODE_NAMES[2]]: 543,
        DIRECT: 654,
      },
    },
    action: 'group-test',
  },
  {
    id: 'X',
    title:
      'core / independent=off / nested SubGroup member absent from map is NOT force-marked timeout',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      withNestedGroup: true,
      groupResponseMode: 'custom',
      groupMapMembers: [NODE_NAMES[0], NODE_NAMES[1], 'DIRECT'],
      staleDelays: { [NODE_NAMES[2]]: 555 },
    },
    action: 'group-test',
  },
  {
    id: 'Y',
    title:
      'core / independent=off / group map-only test then single-node test: other group latencies + header survive',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      groupUpdates: 'none',
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 777,
    },
    action: 'group-then-node',
    secondNode: NODE_NAMES[1],
    secondDelay: 777,
  },
  {
    id: 'Z',
    title:
      'core / independent=on / group map-only test then single-node test: other group latencies + header survive',
    speedtestMode: 'core',
    independent: true,
    group: GROUP_SELECT,
    control: {
      groupUpdates: 'none',
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 777,
    },
    action: 'group-then-node',
    secondNode: NODE_NAMES[1],
    secondDelay: 777,
  },
  {
    id: 'AA',
    title:
      'core / independent=off / group map-only test then select another node: fetchProxies + overlay keep latencies',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { groupUpdates: 'none' },
    action: 'group-then-select',
    secondNode: NODE_NAMES[1],
  },
  {
    id: 'AB',
    title:
      'core / independent=off / refetch with NEWER backend history: backend timestamp wins over local overlay',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { groupUpdates: 'none' },
    action: 'group-then-select',
    secondNode: NODE_NAMES[1],
    backendHistories: { [NODE_NAMES[0]]: 444, [NODE_NAMES[1]]: 555 },
    backendTimeOffsetMs: 60000,
  },
  {
    id: 'AC',
    title:
      'core / independent=off / fresh group measurement wins even when /proxies carries FUTURE history timestamps',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: { groupUpdates: 'none' },
    preloadBackendHistories: {
      [NODE_NAMES[0]]: 321,
      [NODE_NAMES[1]]: 432,
      [NODE_NAMES[2]]: 543,
      DIRECT: 654,
    },
    preloadBackendTimeOffsetMs: 60000,
    action: 'group-test',
  },
  {
    id: 'AD',
    title:
      'core / independent=off / fresh single-node measurement wins even when /proxies carries a FUTURE history timestamp',
    speedtestMode: 'core',
    independent: false,
    group: GROUP_SELECT,
    control: {
      singleResponse: 'delay',
      singleStatus: 200,
      singleUpdatesHistory: false,
      singleDelayValue: 1933,
    },
    preloadBackendHistories: { [NODE_NAMES[0]]: 321 },
    preloadBackendTimeOffsetMs: 60000,
    action: 'node-test',
  },
]

const EMPTY_NODES = {
  [NODE_NAMES[0]]: '',
  [NODE_NAMES[1]]: '',
  [NODE_NAMES[2]]: '',
  DIRECT: '',
  REJECT: '',
}

const GROUP_OK_NODES = {
  [NODE_NAMES[0]]: '1933',
  [NODE_NAMES[1]]: '812',
  [NODE_NAMES[2]]: '233',
  DIRECT: '15',
  REJECT: '',
}

const SINGLE_OK_NODES = {
  [NODE_NAMES[0]]: '1933',
  [NODE_NAMES[1]]: '',
  [NODE_NAMES[2]]: '',
  DIRECT: '',
  REJECT: '',
}

const PARTIAL_NODES = {
  [NODE_NAMES[0]]: '1933',
  [NODE_NAMES[1]]: '812',
  [NODE_NAMES[2]]: '',
  DIRECT: '',
  REJECT: '',
}

const SCALAR_DELAY_STALE_NODES = {
  [NODE_NAMES[0]]: '321',
  [NODE_NAMES[1]]: '432',
  [NODE_NAMES[2]]: '543',
  DIRECT: '654',
  REJECT: '',
}

const SCALAR_GROUP_STALE_NODES = {
  [NODE_NAMES[0]]: '999',
  [NODE_NAMES[1]]: '432',
  [NODE_NAMES[2]]: '543',
  DIRECT: '654',
  REJECT: '',
}

const NESTED_NODES = {
  [NODE_NAMES[0]]: '1933',
  [NODE_NAMES[1]]: '812',
  DIRECT: '15',
  REJECT: '',
  SubGroup: '555',
}

const OVERLAY_SECOND_NODES = {
  [NODE_NAMES[0]]: '1933',
  [NODE_NAMES[1]]: '777',
  [NODE_NAMES[2]]: '233',
  DIRECT: '15',
  REJECT: '',
}

const OVERLAY_FUTURE_NODES = {
  [NODE_NAMES[0]]: '444',
  [NODE_NAMES[1]]: '555',
  [NODE_NAMES[2]]: '233',
  DIRECT: '15',
  REJECT: '',
}

const GROUP_OK_SUMMARY = { type: 'success', success: 4, failed: 0 }
const PARTIAL_SUMMARY = { type: 'warning', success: 2, failed: 2 }
const GROUP_FAIL_SUMMARY = { type: 'warning', success: 0, failed: 4 }
const GROUP_MAP_REQS = { groupDelayReqs: 1, singleDelayReqs: 0 }
const SINGLE_NODE_REQS = { groupDelayReqs: 0, singleDelayReqs: 1 }
const DASHBOARD_GROUP_REQS = { groupDelayReqs: 0, singleDelayReqs: 4 }
const GROUP_TESTED_NAMES = [...NODE_NAMES, 'DIRECT']
const SINGLE_TESTED_NAMES = [NODE_NAMES[0]]

// Acceptance criteria: each scenario must land in the expected bucket and show the
// expected latency tags. Group tests must surface the backend map even when /proxies
// history is empty; single-node tests must surface the numeric delay even when the
// backend does not update /proxies history.
const expectations = {
  A: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  B: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: GROUP_TEST_URL,
  },
  C: {
    summary: GROUP_OK_SUMMARY,
    header: '812',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  D: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  E: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: GROUP_TEST_URL,
  },
  F: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: GROUP_TEST_URL,
  },
  G: {
    summary: GROUP_FAIL_SUMMARY,
    header: '',
    nodeLatencies: EMPTY_NODES,
    ...DASHBOARD_GROUP_REQS,
    decodedSingleNames: GROUP_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  H: {
    summary: GROUP_FAIL_SUMMARY,
    header: '',
    nodeLatencies: EMPTY_NODES,
    ...DASHBOARD_GROUP_REQS,
    decodedSingleNames: GROUP_TESTED_NAMES,
    singleUrlParam: GROUP_TEST_URL,
  },
  I: {
    summary: GROUP_FAIL_SUMMARY,
    header: '',
    nodeLatencies: EMPTY_NODES,
    ...DASHBOARD_GROUP_REQS,
    decodedSingleNames: GROUP_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  J: {
    summary: GROUP_OK_SUMMARY,
    header: '812',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  K: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  L: {
    summary: null,
    header: '',
    nodeLatencies: EMPTY_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  M: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  N: {
    summary: null,
    error: 'Test failed',
    header: '',
    nodeLatencies: EMPTY_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  O: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  P: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: GROUP_TEST_URL,
  },
  Q: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
  R: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: GROUP_TEST_URL,
  },
  S: {
    summary: PARTIAL_SUMMARY,
    header: '1933',
    nodeLatencies: PARTIAL_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  T: {
    summary: PARTIAL_SUMMARY,
    header: '1933',
    nodeLatencies: PARTIAL_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: GROUP_TEST_URL,
  },
  U: {
    summary: GROUP_FAIL_SUMMARY,
    header: '',
    nodeLatencies: EMPTY_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  V: {
    summary: GROUP_OK_SUMMARY,
    header: '321',
    nodeLatencies: SCALAR_DELAY_STALE_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: false,
    groupUrlParam: TEST_URL,
  },
  W: {
    summary: GROUP_OK_SUMMARY,
    header: '999',
    nodeLatencies: SCALAR_GROUP_STALE_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  X: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: NESTED_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  Y: {
    firstSummary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: OVERLAY_SECOND_NODES,
    groupDelayReqs: 1,
    singleDelayReqs: 1,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
    decodedSingleNames: [NODE_NAMES[1]],
    singleUrlParam: TEST_URL,
  },
  Z: {
    firstSummary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: OVERLAY_SECOND_NODES,
    groupDelayReqs: 1,
    singleDelayReqs: 1,
    mapKeysMatchProxyNames: true,
    groupUrlParam: GROUP_TEST_URL,
    decodedSingleNames: [NODE_NAMES[1]],
    singleUrlParam: GROUP_TEST_URL,
  },
  AA: {
    firstSummary: GROUP_OK_SUMMARY,
    header: '812',
    nodeLatencies: GROUP_OK_NODES,
    groupDelayReqs: 1,
    singleDelayReqs: 0,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  AB: {
    firstSummary: GROUP_OK_SUMMARY,
    header: '555',
    nodeLatencies: OVERLAY_FUTURE_NODES,
    groupDelayReqs: 1,
    singleDelayReqs: 0,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  AC: {
    summary: GROUP_OK_SUMMARY,
    header: '1933',
    nodeLatencies: GROUP_OK_NODES,
    ...GROUP_MAP_REQS,
    mapKeysMatchProxyNames: true,
    groupUrlParam: TEST_URL,
  },
  AD: {
    summary: null,
    header: '1933',
    nodeLatencies: SINGLE_OK_NODES,
    ...SINGLE_NODE_REQS,
    decodedSingleNames: SINGLE_TESTED_NAMES,
    singleUrlParam: TEST_URL,
  },
}

for (const scenario of scenarios) {
  scenario.expect = expectations[scenario.id]
  if (!scenario.expect) throw new Error('missing expectations for scenario ' + scenario.id)
}

const evaluateSummary = (prefix, expectedSummary, toasts) => {
  const failures = []
  const summaryToast = toasts.find((toast) => /Test completed:/.test(toast.text))

  if (expectedSummary === null) {
    if (summaryToast)
      failures.push(prefix + ': expected no summary toast, got: ' + summaryToast.text)
  } else if (!summaryToast) {
    failures.push(prefix + ': expected summary toast, got none')
  } else {
    const match = /Test completed: (\d+) succeeded, (\d+) timed out/.exec(summaryToast.text)
    if (!match) {
      failures.push(prefix + ': cannot parse summary toast: ' + summaryToast.text)
    } else {
      if (Number(match[1]) !== expectedSummary.success)
        failures.push(prefix + ' success expected ' + expectedSummary.success + ', got ' + match[1])
      if (Number(match[2]) !== expectedSummary.failed)
        failures.push(prefix + ' failed expected ' + expectedSummary.failed + ', got ' + match[2])
      if (summaryToast.type !== expectedSummary.type)
        failures.push(
          prefix + ' type expected ' + expectedSummary.type + ', got ' + summaryToast.type,
        )
    }
  }

  return failures
}

const evaluateScenario = (scenario, observed) => {
  const expected = scenario.expect
  const failures = []
  const errorToasts = observed.toasts.filter((toast) => toast.type === 'error')

  if (expected.summary !== undefined) {
    failures.push(...evaluateSummary('summary', expected.summary, observed.toasts))
  }
  if (expected.firstSummary !== undefined) {
    failures.push(
      ...evaluateSummary('first summary', expected.firstSummary, observed.firstToasts ?? []),
    )
  }

  if (expected.error) {
    if (!errorToasts.some((toast) => toast.text.includes(expected.error)))
      failures.push(
        'expected error toast containing ' +
          JSON.stringify(expected.error) +
          ', got ' +
          JSON.stringify(errorToasts.map((toast) => toast.text)),
      )
  } else if (errorToasts.length) {
    failures.push(
      'unexpected error toast(s): ' + JSON.stringify(errorToasts.map((toast) => toast.text)),
    )
  }

  if (observed.headerLatency !== expected.header)
    failures.push(
      'header latency expected ' +
        JSON.stringify(expected.header) +
        ', got ' +
        JSON.stringify(observed.headerLatency),
    )

  for (const [name, latency] of Object.entries(expected.nodeLatencies ?? {})) {
    const node = observed.nodes.find((item) => item.name === name)
    if (!node) failures.push('node card missing: ' + name)
    else if (node.latency !== latency)
      failures.push(
        'node ' +
          JSON.stringify(name) +
          ' expected ' +
          JSON.stringify(latency) +
          ', got ' +
          JSON.stringify(node.latency),
      )
  }

  if (observed.groupDelayReqs !== expected.groupDelayReqs)
    failures.push(
      'group delay requests expected ' +
        expected.groupDelayReqs +
        ', got ' +
        observed.groupDelayReqs,
    )
  if (observed.singleDelayReqs !== expected.singleDelayReqs)
    failures.push(
      'single delay requests expected ' +
        expected.singleDelayReqs +
        ', got ' +
        observed.singleDelayReqs,
    )
  if (
    expected.mapKeysMatchProxyNames !== undefined &&
    observed.mapKeysEqualProxyNames !== expected.mapKeysMatchProxyNames
  )
    failures.push(
      'map keys match proxy names expected ' +
        expected.mapKeysMatchProxyNames +
        ', got ' +
        observed.mapKeysEqualProxyNames,
    )
  if (expected.groupUrlParam !== undefined && observed.groupUrlParam !== expected.groupUrlParam)
    failures.push(
      'group url param expected ' + expected.groupUrlParam + ', got ' + observed.groupUrlParam,
    )
  if (
    expected.singleUrlParam !== undefined &&
    !observed.singleUrlParams.every((url) => url === expected.singleUrlParam)
  )
    failures.push(
      'single url params expected all ' +
        expected.singleUrlParam +
        ', got ' +
        JSON.stringify(observed.singleUrlParams),
    )
  if (expected.decodedSingleNames !== undefined) {
    const got = [...observed.decodedSingleNames].sort()
    const want = [...expected.decodedSingleNames].sort()
    if (got.join('|') !== want.join('|'))
      failures.push(
        'decoded single names expected ' + JSON.stringify(want) + ', got ' + JSON.stringify(got),
      )
  }

  return failures
}

if (!existsSync(join(DIST_DIR, 'index.html'))) {
  throw new Error('dist/ has no build output, run pnpm build first')
}

const mock = await createReproMock()
const app = await serveDirectory(DIST_DIR)
const debuggingPort = await findFreePort()
const chrome = await launchChrome({ port: debuggingPort, headless: true })
const browser = await connectBrowser(debuggingPort)
const results = []

try {
  for (const scenario of scenarios) {
    mock.reset(scenario.control)
    if (scenario.preloadBackendHistories) {
      mock.setBackendHistories(scenario.preloadBackendHistories, {
        timeOffsetMs: scenario.preloadBackendTimeOffsetMs ?? 60000,
      })
    }
    const page = await openPage({
      browser,
      app,
      mock,
      speedtestMode: scenario.speedtestMode,
      independent: scenario.independent,
    })

    try {
      console.log('\n=== ' + scenario.id + ': ' + scenario.title + ' ===')

      let firstToasts = []

      if (
        scenario.action === 'group-test' ||
        scenario.action === 'group-then-node' ||
        scenario.action === 'group-then-select'
      ) {
        const tag = await boxOf(
          page,
          '[data-group-name="' + scenario.group + '"] .collapse-motion-header .latency-tag',
        )
        if (!tag) throw new Error('group latency tag not found')
        await page.click(tag.x, tag.y)

        const sawSummary = await waitFor(
          async () => (await readToasts(page)).some((toast) => /Test completed:/.test(toast.text)),
          { timeout: 30000, interval: 100 },
        )
        if (sawSummary === null) console.log('  (no summary toast appeared within 30s)')
        firstToasts = await readToasts(page)

        if (scenario.action === 'group-test') {
          const sawGroupUi = await waitFor(
            async () => {
              const current = await readUi(page, scenario.group)
              return uiMatches(current, scenario)
            },
            { timeout: 5000, interval: 100 },
          )
          if (sawGroupUi === null) await sleep(1000)
          else await sleep(200)
        } else {
          await sleep(1000)
        }

        if (scenario.action === 'group-then-node') {
          await clickNodeTest(page, scenario.group, scenario.secondNode)
          const sawResult = await waitFor(
            async () => {
              const current = await readUi(page, scenario.group)
              return uiMatches(current, scenario)
            },
            { timeout: 8000, interval: 100 },
          )
          if (sawResult === null) await sleep(800)
          else await sleep(300)
        } else if (scenario.action === 'group-then-select') {
          if (scenario.backendHistories) {
            mock.setBackendHistories(scenario.backendHistories, {
              timeOffsetMs: scenario.backendTimeOffsetMs ?? 60000,
            })
          }
          await clickNodeCard(page, scenario.group, scenario.secondNode)
          const sawHeader = await waitFor(
            async () => {
              const current = await readUi(page, scenario.group)
              return uiMatches(current, scenario)
            },
            { timeout: 8000, interval: 100 },
          )
          if (sawHeader === null) await sleep(800)
          else await sleep(300)
        }
      } else {
        const targetName = NODE_NAMES[0]
        await clickNodeTest(page, scenario.group, targetName)
        const sawResult = await waitFor(
          async () => {
            const toasts = await readToasts(page)
            if (toasts.length) return true
            const ui = await readUi(page, scenario.group)
            const target = ui.nodes.find((node) => node.name === targetName)
            return target?.latency === '1933'
          },
          { timeout: 4000, interval: 100 },
        )
        if (sawResult === null) await sleep(800)
        else await sleep(300)
      }

      const toasts = await readToasts(page)
      const ui = await readUi(page, scenario.group)
      const requests = mock.requestsSoFar()
      const summary = toasts.map((toast) => ({ type: toast.type, text: toast.text }))
      const groupDelayReq = requests.find((req) => req.kind === 'group-delay')
      const singleReqs = requests.filter((req) => req.kind === 'single-delay')
      const proxiesReqs = requests.filter((req) => req.kind === 'proxies')

      console.log('  delay requests:')
      for (const req of requests) {
        if (req.kind !== 'group-delay' && req.kind !== 'single-delay') continue
        console.log('    ' + JSON.stringify(describeRequest(req)))
      }
      if (!groupDelayReq && singleReqs.length === 0) {
        console.log('    (no delay endpoint request observed)')
      }
      console.log(
        '  delayRequestCounts: ' +
          JSON.stringify({
            groupDelay: groupDelayReq ? 1 : 0,
            singleDelay: singleReqs.length,
            proxiesFetches: proxiesReqs.length,
          }),
      )
      console.log('  toasts: ' + JSON.stringify(summary))
      if (firstToasts.length) console.log('  firstStepToasts: ' + JSON.stringify(firstToasts))
      console.log('  ui: ' + JSON.stringify(ui))
      console.log('  proxy histories after test: ' + JSON.stringify(mock.snapshotHistories()))

      const mapKeyCheck = groupDelayReq
        ? groupDelayReq.mapKeysEqualProxyNames
        : singleReqs.length > 0
          ? singleReqs.every(
              (req) =>
                req.proxyExists &&
                (scenario.action === 'node-test'
                  ? req.decodedName === NODE_NAMES[0]
                  : [...NODE_NAMES, 'DIRECT'].includes(req.decodedName)),
            )
          : null

      const observed = {
        toasts: summary,
        firstToasts,
        headerLatency: ui.headerLatency,
        nodes: ui.nodes,
        requests: {
          groupDelay: Boolean(groupDelayReq),
          singleDelay: singleReqs.length,
          proxiesFetches: proxiesReqs.length,
        },
        groupDelayReqs: groupDelayReq ? 1 : 0,
        singleDelayReqs: singleReqs.length,
        groupUrlParam: groupDelayReq?.urlParam,
        singleUrlParams: singleReqs.map((req) => req.urlParam),
        decodedSingleNames: singleReqs.map((req) => req.decodedName),
        mapKeysEqualProxyNames: mapKeyCheck,
      }
      const failures = evaluateScenario(scenario, observed)

      console.log('  result: ' + (failures.length ? 'FAIL — ' + failures.join('; ') : 'PASS'))

      results.push({
        id: scenario.id,
        title: scenario.title,
        ...observed,
        failures,
      })
    } finally {
      await page.close()
    }
  }
} finally {
  browser.close()
  await chrome.close()
  await app.close()
  await mock.close()
}

console.log('\n=== summary of findings ===')
let failed = 0

for (const result of results) {
  const passed = result.failures.length === 0
  if (!passed) failed++

  const summaryToast = result.toasts.find((toast) => /Test completed:/.test(toast.text))
  const otherToasts = result.toasts.filter((toast) => !/Test completed:/.test(toast.text))
  console.log(
    (passed ? 'PASS' : 'FAIL') +
      ' | ' +
      result.id +
      ' | ' +
      (summaryToast ? summaryToast.text.replace(/^.*Test completed: /, '') : '(no summary toast)') +
      ' | header=' +
      JSON.stringify(result.headerLatency) +
      ' | nodes=' +
      result.nodes.map((node) => node.latency || '-').join(',') +
      (otherToasts.length
        ? ' | otherToasts=' + JSON.stringify(otherToasts.map((toast) => toast.text))
        : '') +
      ' | delayReqs=' +
      JSON.stringify(result.requests) +
      ' | mapKeysMatchProxyNames=' +
      result.mapKeysEqualProxyNames,
  )

  for (const failure of result.failures) {
    console.log('       ✗ ' + failure)
  }
}

console.log('\n' + (results.length - failed) + '/' + results.length + ' scenarios passed')

if (failed > 0) {
  process.exitCode = 1
}
