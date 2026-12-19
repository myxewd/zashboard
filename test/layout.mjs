// pnpm build && pnpm test:layout
import assert from 'node:assert/strict'
import { createReadStream, existsSync, statSync } from 'node:fs'
import { createServer } from 'node:http'
import { extname, join, normalize } from 'node:path'
import { connectBrowser, sleep, waitFor } from './lib/cdp.mjs'
import { launchChrome } from './lib/chrome.mjs'
import { DIST_DIR } from './lib/harness.mjs'
import { findFreePort } from './lib/ports.mjs'

const MIME = {
  '.css': 'text/css',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.js': 'text/javascript',
  '.json': 'application/json',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.webmanifest': 'application/manifest+json',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
}

const serveWithManifest = (manifest) =>
  new Promise((resolve) => {
    const server = createServer((req, res) => {
      const path = decodeURIComponent(new URL(req.url, 'http://localhost').pathname)

      if (path === '/manifest.json') {
        const respond = () => {
          res.writeHead(manifest.status ?? 200, { 'content-type': 'application/json' })
          res.end(manifest.body)
        }
        if (manifest.delay) setTimeout(respond, manifest.delay)
        else respond()
        return
      }

      const candidate = normalize(join(DIST_DIR, path))
      const file =
        path !== '/' &&
        candidate.startsWith(DIST_DIR) &&
        existsSync(candidate) &&
        statSync(candidate).isFile()
          ? candidate
          : join(DIST_DIR, 'index.html')

      res.writeHead(200, { 'content-type': MIME[extname(file)] ?? 'application/octet-stream' })
      createReadStream(file).pipe(res)
    })

    server.listen(0, '127.0.0.1', () => {
      resolve({
        url: `http://127.0.0.1:${server.address().port}`,
        close: () =>
          new Promise((done) => {
            server.closeAllConnections?.()
            server.close(done)
          }),
      })
    })
  })

const readLayout = (page) =>
  page.evaluateJson(`JSON.stringify((() => {
    const box = (el) => {
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { x: r.x, y: r.y, width: r.width, height: r.height }
    }
    const app = document.getElementById('app')
    const overlay = document.querySelector('[data-boot-viewport]')
    const boot = document.querySelector('[data-boot-state]')
    return {
      viewport: { width: innerWidth, height: innerHeight },
      app: box(app),
      appStyle: app?.getAttribute('style') ?? null,
      appContent: box(document.getElementById('app-content')),
      overlay: box(overlay),
      overlayPosition: overlay ? getComputedStyle(overlay).position : null,
      bootState: boot?.getAttribute('data-boot-state') ?? null,
      bootCard: box(boot),
    }
  })())`)

const assertFillsViewport = (box, viewport, label) => {
  assert.ok(box, `${label} should exist`)
  assert.ok(
    Math.abs(box.x) <= 0.5 && Math.abs(box.y) <= 0.5,
    `${label} should start at 0,0: ${JSON.stringify(box)}`,
  )
  assert.ok(
    Math.abs(box.width - viewport.width) <= 0.5 && Math.abs(box.height - viewport.height) <= 0.5,
    `${label} should fill the viewport ${viewport.width}x${viewport.height}: ${JSON.stringify(box)}`,
  )
}

const assertBootOverlayCoversViewport = (layout, label) => {
  assert.equal(layout.overlayPosition, 'fixed', `${label}: boot overlay should be fixed`)
  assertFillsViewport(layout.overlay, layout.viewport, `${label}: boot overlay`)
  assert.equal(
    layout.appStyle,
    null,
    `${label}: #app is the Vue mount host and must not carry boot inline styles`,
  )
  assert.equal(layout.appContent, null, `${label}: app should still be booting`)
}

const assertShellFillsViewport = (layout, label) => {
  assertFillsViewport(layout.app, layout.viewport, `${label}: #app`)
  assertFillsViewport(layout.appContent, layout.viewport, `${label}: #app-content`)
  assert.equal(layout.appStyle, null, `${label}: boot styles must not leak onto #app after mount`)
  assert.equal(layout.overlay, null, `${label}: boot overlay should be removed after mount`)
}

if (!existsSync(join(DIST_DIR, 'index.html'))) {
  throw new Error('dist/ 里没有构建产物,先跑 pnpm build')
}

const port = await findFreePort()
const chrome = await launchChrome({ port })
const browser = await connectBrowser(port)
const viewports = [
  { name: 'desktop', width: 1440, height: 900, mobile: false },
  { name: 'mobile', width: 390, height: 844, mobile: true },
]

try {
  const loadingServer = await serveWithManifest({
    delay: 1200,
    body: JSON.stringify({ truth: 'browser' }),
  })

  try {
    for (const { name, width, height, mobile } of viewports) {
      const page = await browser.newPage({ width, height, mobile })
      try {
        await page.goto(loadingServer.url)

        const loadingSeen = await waitFor(
          async () => (await readLayout(page)).bootState === 'loading',
          { timeout: 5000, interval: 50 },
        )
        assert.notEqual(loadingSeen, null, `${name}: boot loading state should appear`)
        assertBootOverlayCoversViewport(await readLayout(page), `${name} loading`)

        const mountedSeen = await waitFor(
          async () => {
            const layout = await readLayout(page)
            return Boolean(layout.appContent && !layout.overlay)
          },
          { timeout: 15000 },
        )
        assert.notEqual(mountedSeen, null, `${name}: app should mount after boot`)
        assertShellFillsViewport(await readLayout(page), `${name} mounted`)

        await sleep(200)
        assertShellFillsViewport(await readLayout(page), `${name} settled`)
        console.log(`✓ ${name}: boot overlay and app shell fill the viewport`)
      } finally {
        await page.close()
      }
    }
  } finally {
    await loadingServer.close()
  }

  const errorServer = await serveWithManifest({
    body: JSON.stringify({ truth: 'ftp://invalid.example/api' }),
  })

  try {
    const page = await browser.newPage({ width: 1440, height: 900 })
    try {
      await page.goto(errorServer.url)
      const failedSeen = await waitFor(async () => (await readLayout(page)).bootState === 'error', {
        timeout: 10000,
        interval: 50,
      })
      assert.notEqual(failedSeen, null, 'invalid manifest should render the boot error state')
      const failed = await readLayout(page)
      assertBootOverlayCoversViewport(failed, 'error')
      assert.ok(failed.bootCard, 'error card should be rendered')
      assert.ok(
        failed.bootCard.y >= 0 &&
          failed.bootCard.y + failed.bootCard.height <= failed.viewport.height,
        `error card should stay inside the viewport: ${JSON.stringify(failed.bootCard)}`,
      )
      console.log('✓ invalid manifest: error overlay covers the viewport')
    } finally {
      await page.close()
    }
  } finally {
    await errorServer.close()
  }
} finally {
  browser.close()
  await chrome.close()
}
