import {
  clearSessionState,
  handleForbiddenError,
  logout,
  redirectToLogin,
  requestSession,
  startLogin,
} from './auth'
import { activateAutoSave } from './autosave'
import { applyRemoteConfig, loadRemoteConfig } from './config'
import { ManifestError, resolveTruth } from './manifest'
import {
  apiBase,
  bootPhase,
  isRemoteMode,
  remoteConfigured,
  remoteError,
  remoteRevision,
  setRemoteError,
  truthMode,
} from './state'
import { useBrowserRuntimeStorage, useMemoryRuntimeStorage } from './storage'
import { resumePendingSync } from './sync'
import { getSavedSyncTarget, initBrowserSyncTarget } from './targets'
import { ZashdError } from './zashd-client'

type BootLocale = 'en' | 'zh'

const BOOT_TEXT: Record<BootLocale, Record<string, string>> = {
  en: {
    loading: 'Loading zashboard...',
    redirecting: 'Redirecting to sign in...',
    manifestInvalid: 'Invalid /manifest.json configuration',
    manifestRemoteUnavailable:
      'The dashboard is configured to use a remote zashd API, but /manifest.json is unavailable.',
    manifestDetail:
      'The manifest was missing, returned HTML, or was invalid JSON. Restart the web server so /manifest.json is served correctly.',
    manifestTruthInvalid:
      'The truth value in /manifest.json is invalid. Use "browser" or an http(s) API base URL.',
    loginLoop: 'Sign-in did not complete. Your browser may be blocking session cookies.',
    sessionError: 'Unable to reach the zashd API.',
    configError: 'Unable to load the configuration from zashd.',
    roleConflict:
      'Your account belongs to both the writer and reader groups. Access is denied until an administrator fixes the group membership.',
    forbidden: 'Your account is not allowed to access this zashd instance.',
    retry: 'Retry',
    login: 'Sign in again',
    logout: 'Sign out',
    sessionExpiredHint: 'Sign in again, or check that cookies are enabled for this site.',
    apiBaseLabel: 'API',
  },
  zh: {
    loading: '正在加载 zashboard...',
    redirecting: '正在跳转到登录页面...',
    manifestInvalid: '/manifest.json 配置无效',
    manifestRemoteUnavailable: '面板配置为使用远程 zashd API，但 /manifest.json 无法访问。',
    manifestDetail:
      'manifest 缺失、返回了 HTML 或不是合法 JSON。请检查 Web 服务器是否正确提供 /manifest.json。',
    manifestTruthInvalid:
      '/manifest.json 中的 truth 值无效。请使用 "browser" 或 http(s) API 基地址。',
    loginLoop: '登录未完成，浏览器可能阻止了会话 Cookie。',
    sessionError: '无法连接 zashd API。',
    configError: '无法从 zashd 加载配置。',
    roleConflict: '你的账号同时属于可写组与只读组，访问被拒绝。请联系管理员修正组配置后重试。',
    forbidden: '你的账号无权访问此 zashd 实例。',
    retry: '重试',
    login: '重新登录',
    logout: '退出登录',
    sessionExpiredHint: '请重新登录，或检查浏览器是否允许本站 Cookie。',
    apiBaseLabel: 'API',
  },
}

const bootLocale = (): BootLocale =>
  typeof navigator !== 'undefined' && navigator.language.toLowerCase().startsWith('zh')
    ? 'zh'
    : 'en'

const bootText = (key: string) => BOOT_TEXT[bootLocale()][key] ?? BOOT_TEXT.en[key] ?? key

const ensureBootRoot = (): HTMLElement | null => {
  if (typeof document === 'undefined') return null
  return document.getElementById('app')
}

// Render boot UI in a fixed overlay instead of styling #app itself. Inline styles placed on
// the Vue mount host outlive the boot phase and become part of the app shell (flex centering,
// padding and the dark backdrop), which shrinks #app-content and leaves a border around it.
// A child overlay is removed automatically when Vue mounts into #app.
const createBootViewport = (root: HTMLElement): HTMLElement => {
  root.replaceChildren()
  const viewport = document.createElement('div')
  viewport.dataset.bootViewport = 'true'
  viewport.style.cssText = [
    'position: fixed',
    'inset: 0',
    'z-index: 2147483646',
    'box-sizing: border-box',
    'display: flex',
    'padding: 24px',
    'overflow: auto',
    'background: #111827',
    'color: #f9fafb',
    "font-family: system-ui, -apple-system, 'Segoe UI', sans-serif",
  ].join(';')
  root.append(viewport)
  return viewport
}

const renderBootLoading = (message = bootText('loading')) => {
  const root = ensureBootRoot()
  if (!root) return
  const viewport = createBootViewport(root)

  const box = document.createElement('div')
  box.style.display = 'flex'
  box.style.flexDirection = 'column'
  box.style.alignItems = 'center'
  box.style.gap = '12px'
  box.style.margin = 'auto'
  box.style.textAlign = 'center'
  box.dataset.bootState = 'loading'

  const spinner = document.createElement('span')
  spinner.setAttribute('aria-hidden', 'true')
  spinner.style.width = '28px'
  spinner.style.height = '28px'
  spinner.style.borderRadius = '9999px'
  spinner.style.border = '3px solid rgba(255,255,255,.2)'
  spinner.style.borderTopColor = '#fff'
  spinner.style.animation = 'zashd-boot-spin 0.8s linear infinite'

  const style = document.createElement('style')
  style.textContent = '@keyframes zashd-boot-spin { to { transform: rotate(360deg); } }'

  const text = document.createElement('p')
  text.textContent = message
  text.style.margin = '0'

  box.append(spinner, text)
  viewport.append(style, box)
}

const renderBootRedirecting = () => {
  renderBootLoading(bootText('redirecting'))
}

export type BootErrorAction = 'retry' | 'login' | 'logout'

const renderBootError = (options: {
  title: string
  detail?: string
  code?: string
  actions?: BootErrorAction[]
}) => {
  const root = ensureBootRoot()
  if (!root) return
  const viewport = createBootViewport(root)

  const card = document.createElement('div')
  card.dataset.bootState = 'error'
  card.style.maxWidth = '520px'
  card.style.width = '100%'
  card.style.margin = 'auto'
  card.style.background = '#1f2937'
  card.style.border = '1px solid rgba(255,255,255,.12)'
  card.style.borderRadius = '16px'
  card.style.padding = '24px'
  card.style.boxShadow = '0 20px 60px rgba(0,0,0,.45)'

  const title = document.createElement('h1')
  title.textContent = options.title
  title.style.fontSize = '18px'
  title.style.margin = '0 0 10px'
  title.style.lineHeight = '1.4'

  const detail = document.createElement('p')
  detail.textContent = options.detail || ''
  detail.style.margin = '0 0 12px'
  detail.style.fontSize = '13px'
  detail.style.lineHeight = '1.6'
  detail.style.color = '#d1d5db'
  detail.style.whiteSpace = 'pre-line'
  detail.style.wordBreak = 'break-word'

  const code = document.createElement('p')
  code.textContent = options.code ? `${bootText('apiBaseLabel')}: ${options.code}` : ''
  code.style.margin = '0 0 18px'
  code.style.fontSize = '12px'
  code.style.color = '#9ca3af'
  code.style.wordBreak = 'break-all'

  const actions = document.createElement('div')
  actions.style.display = 'flex'
  actions.style.flexWrap = 'wrap'
  actions.style.gap = '8px'

  const makeButton = (label: string, primary: boolean, onClick: () => void) => {
    const button = document.createElement('button')
    button.type = 'button'
    button.textContent = label
    button.style.padding = '8px 14px'
    button.style.borderRadius = '10px'
    button.style.fontSize = '13px'
    button.style.cursor = 'pointer'
    button.style.border = primary ? '1px solid transparent' : '1px solid rgba(255,255,255,.18)'
    button.style.background = primary ? '#f9fafb' : 'transparent'
    button.style.color = primary ? '#111827' : '#f9fafb'
    button.addEventListener('click', onClick)
    return button
  }

  for (const action of options.actions ?? ['retry']) {
    if (action === 'retry') {
      actions.append(makeButton(bootText('retry'), true, () => window.location.reload()))
    } else if (action === 'login') {
      actions.append(
        makeButton(bootText('login'), false, () => {
          if (isRemoteMode.value) startLogin({ prompt: 'login' })
          else window.location.reload()
        }),
      )
    } else if (action === 'logout') {
      actions.append(
        makeButton(bootText('logout'), false, () => {
          void logout().then(({ redirected }) => {
            if (!redirected) window.location.reload()
          })
        }),
      )
    }
  }

  card.append(title)
  if (options.detail) card.append(detail)
  if (options.code) card.append(code)
  if (actions.childElementCount) card.append(actions)
  viewport.append(card)
}

export const renderBootFailure = (error: unknown) => {
  const message = error instanceof Error ? error.message : String(error)
  renderBootError({
    title: bootText('configError'),
    detail: `${bootText('sessionExpiredHint')}\n${message}`,
    actions: ['retry'],
  })
}

const failManifest = (error: ManifestError) => {
  if (error.code === 'manifest_unavailable_remote') {
    renderBootError({
      title: bootText('manifestRemoteUnavailable'),
      detail: bootText('manifestDetail'),
      actions: ['retry'],
    })
    return
  }

  if (error.code === 'invalid_truth') {
    renderBootError({
      title: bootText('manifestInvalid'),
      detail: bootText('manifestTruthInvalid'),
      actions: ['retry'],
    })
    return
  }

  renderBootError({
    title: bootText('manifestInvalid'),
    detail: `${bootText('manifestDetail')}\n${bootText('sessionExpiredHint')}`,
    actions: ['retry'],
  })
}

/**
 * Thin boot gate. Must run before any module that reads runtime settings is imported.
 * Returns continue=true when the app entry may be dynamically imported.
 */
export const bootRuntime = async (): Promise<{ continue: boolean }> => {
  renderBootLoading()

  let truth
  try {
    truth = await resolveTruth()
  } catch (error) {
    if (error instanceof ManifestError) {
      failManifest(error)
    } else {
      renderBootError({
        title: bootText('manifestInvalid'),
        detail: error instanceof Error ? error.message : String(error),
        actions: ['retry'],
      })
    }
    return { continue: false }
  }

  if (truth.mode === 'browser') {
    truthMode.value = 'browser'
    apiBase.value = null
    remoteError.value = null
    remoteConfigClear()
    useBrowserRuntimeStorage()
    initBrowserSyncTarget()

    const savedTarget = getSavedSyncTarget()
    if (savedTarget) {
      const controller = new AbortController()
      const timer = window.setTimeout(() => controller.abort(), 2500)
      try {
        await requestSession(savedTarget, controller.signal).catch(() => null)
      } finally {
        window.clearTimeout(timer)
      }
    }

    return { continue: true }
  }

  truthMode.value = 'remote'
  apiBase.value = truth.apiBase
  remoteError.value = null
  useMemoryRuntimeStorage()
  remoteConfigClear()

  const target = truth.apiBase
  const redirectForUnauthorized = (): { continue: boolean } => {
    const redirected = redirectToLogin({ target, returnTo: window.location.href })
    if (redirected) {
      renderBootRedirecting()
      return { continue: false }
    }
    renderBootError({
      title: bootText('loginLoop'),
      detail: bootText('sessionExpiredHint'),
      code: target,
      actions: ['retry', 'login'],
    })
    return { continue: false }
  }

  let sessionResult
  try {
    sessionResult = await requestSession(target)
  } catch (error) {
    if (error instanceof ZashdError && error.status === 403) {
      await handleForbiddenError(error, target)
      renderBootError({
        title: error.code === 'role_conflict' ? bootText('roleConflict') : bootText('forbidden'),
        detail: bootText('sessionExpiredHint'),
        code: error.code,
        actions: ['login', 'logout'],
      })
      return { continue: false }
    }
    renderBootError({
      title: bootText('sessionError'),
      detail: error instanceof Error ? error.message : String(error),
      code: target,
      actions: ['retry', 'login'],
    })
    return { continue: false }
  }

  if (!sessionResult.ok) {
    if (sessionResult.reason === 'unauthorized') {
      return redirectForUnauthorized()
    }
    renderBootError({
      title:
        sessionResult.code === 'role_conflict' ? bootText('roleConflict') : bootText('forbidden'),
      detail: bootText('sessionExpiredHint'),
      code: sessionResult.code,
      actions: ['login', 'logout'],
    })
    return { continue: false }
  }

  let config
  try {
    config = await loadRemoteConfig(target)
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.status === 401) {
        clearSessionState()
        return redirectForUnauthorized()
      }
      if (error.status === 403) {
        await handleForbiddenError(error, target)
        renderBootError({
          title: error.code === 'role_conflict' ? bootText('roleConflict') : bootText('forbidden'),
          detail: bootText('sessionExpiredHint'),
          code: error.code,
          actions: ['login', 'logout'],
        })
        return { continue: false }
      }
      renderBootError({
        title: bootText('configError'),
        detail: `${error.message} (${error.code})`,
        code: target,
        actions: ['retry', 'logout'],
      })
      return { continue: false }
    }
    renderBootError({
      title: bootText('configError'),
      detail: error instanceof Error ? error.message : String(error),
      code: target,
      actions: ['retry', 'logout'],
    })
    return { continue: false }
  }

  applyRemoteConfig(config)
  remoteRevision.value = config.revision
  remoteConfigured.value = config.configured

  if (config.configured) {
    const active = config.backends.find((backend) => backend.uuid === config.activeUuid)
    if (active?.type === 'dae') {
      setRemoteError({ kind: 'unsupported', code: 'proxy_backend_unsupported' })
    }
  }

  return { continue: true }
}

const remoteConfigClear = () => {
  remoteConfigured.value = false
  remoteRevision.value = 0
}

/** Called after the Vue app has mounted: lifts boot write suppression and resumes sync. */
export const activateRuntime = async () => {
  bootPhase.value = false
  if (isRemoteMode.value) {
    activateAutoSave()
    return
  }
  try {
    await resumePendingSync()
  } catch {
    // Sync resume failures are surfaced through lastSyncResult; never block app startup.
  }
}
