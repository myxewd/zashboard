import type { Backend } from '@/types'
import { clearPendingSyncIntent, redirectToLogin, requestSession } from './auth'
import { CONFIG_SCHEMA_VERSION, parseRemoteConfig, serializeBackendForPut } from './config'
import {
  authError,
  isRemoteMode,
  lastSyncResult,
  session,
  sessionTarget,
  type SyncResult,
} from './state'
import {
  PENDING_SYNC_KEY,
  PENDING_SYNC_TTL_MS,
  SYNC_RETURN_MARKER,
  getEffectiveBrowserTarget,
  getSavedSyncTarget,
  saveSyncTarget,
} from './targets'
import { ZashdError, normalizeApiTarget, putConfigRequest } from './zashd-client'

export const BROWSER_SYNC_SCOPE_NOTE_KEYS = [
  'syncConfigScopeNote',
  'syncConfigWarningNoBackend',
  'syncConfigWarningNoPassword',
  'syncConfigWarningDae',
] as const

export interface BrowserSyncPreview {
  target: string
  settingsCount: number
  backends: Backend[]
  activeUuid: string
  activeBackend: Backend | null
  activeLabel: string
  legacyImages: string[]
  warnings: {
    noBackend: boolean
    noActive: boolean
    emptyPassword: boolean
    dae: boolean
  }
}

export interface BrowserSyncMeta {
  target: string
  settingsCount: number
  backendsCount: number
  activeLabel: string
  legacyImages: string[]
  warnings: BrowserSyncPreview['warnings']
}

interface PendingSyncIntent {
  target: string
  at: number
  returnTo: string
}

const isHttpUrl = (value: string) => /^https?:\/\//i.test(value)

const parseBackendsRaw = (raw: string | null): Backend[] => {
  if (!raw) return []
  try {
    const parsed = JSON.parse(raw) as unknown
    return Array.isArray(parsed) ? (parsed as Backend[]) : []
  } catch {
    return []
  }
}

export const readBrowserConfigSnapshot = () => {
  const settings: Record<string, string> = {}
  const storage = window.localStorage

  for (const key of Object.keys(storage)) {
    if (!key.startsWith('config/')) continue
    const value = storage.getItem(key)
    if (typeof value === 'string') settings[key] = value
  }

  const backends = parseBackendsRaw(storage.getItem('setup/api-list'))
  const activeUuid = storage.getItem('setup/active-uuid') ?? ''

  return { settings, backends, activeUuid }
}

export const findLegacyImageEntries = (settings: Record<string, string>): string[] => {
  const entries: string[] = []
  const background = settings['config/custom-background-image']
  if (background) {
    const trimmed = background.trim()
    if (trimmed && !isHttpUrl(trimmed)) entries.push('customBackgroundURL')
  }

  const rawIcons = settings['config/icon-reflect-list']
  if (rawIcons) {
    try {
      const icons = JSON.parse(rawIcons) as unknown
      if (Array.isArray(icons)) {
        for (const item of icons) {
          if (!item || typeof item !== 'object') continue
          const icon = (item as { icon?: unknown }).icon
          const name = (item as { name?: unknown }).name
          if (typeof icon === 'string' && icon.trim() && !isHttpUrl(icon.trim())) {
            entries.push(typeof name === 'string' && name ? `icon:${name}` : 'icon')
          }
        }
      }
    } catch {
      entries.push('iconReflectList')
    }
  }

  return entries
}

export const buildBrowserSyncPreview = (rawTarget?: string): BrowserSyncPreview => {
  const target =
    normalizeApiTarget(rawTarget ?? getEffectiveBrowserTarget()) ?? getEffectiveBrowserTarget()
  const { settings, backends, activeUuid } = readBrowserConfigSnapshot()
  const validActive = backends.find((backend) => backend.uuid === activeUuid) ?? null
  const activeBackend = validActive ?? backends[0] ?? null
  const legacyImages = findLegacyImageEntries(settings)

  return {
    target,
    settingsCount: Object.keys(settings).length,
    backends,
    activeUuid: activeBackend?.uuid ?? '',
    activeBackend,
    activeLabel: activeBackend
      ? activeBackend.label || `${activeBackend.host}:${activeBackend.port}`
      : '',
    legacyImages,
    warnings: {
      noBackend: backends.length === 0,
      noActive: backends.length > 0 && !validActive,
      emptyPassword: !!activeBackend && !activeBackend.password,
      dae: backends.some((backend) => backend.type === 'dae'),
    },
  }
}

export const buildBrowserSyncPayload = (): {
  payload: Record<string, unknown>
  preview: BrowserSyncPreview
} => {
  const preview = buildBrowserSyncPreview()
  const { settings, backends } = readBrowserConfigSnapshot()
  const serializedBackends = backends.map((backend) =>
    serializeBackendForPut(backend, 'set', backend.password ?? ''),
  )

  return {
    preview,
    payload: {
      schemaVersion: CONFIG_SCHEMA_VERSION,
      settings,
      backends: serializedBackends,
      activeUuid: preview.activeUuid,
    },
  }
}

const withSyncMarker = (url: string) => {
  try {
    const next = new URL(url)
    next.searchParams.set(SYNC_RETURN_MARKER, '1')
    return next.toString()
  } catch {
    return url
  }
}

export const stripSyncMarkerFromLocation = () => {
  try {
    const next = new URL(window.location.href)
    if (!next.searchParams.has(SYNC_RETURN_MARKER)) return false
    next.searchParams.delete(SYNC_RETURN_MARKER)
    window.history.replaceState(window.history.state, document.title, next.toString())
    return true
  } catch {
    return false
  }
}

const storePendingSyncIntent = (intent: PendingSyncIntent) => {
  try {
    window.sessionStorage.setItem(PENDING_SYNC_KEY, JSON.stringify(intent))
  } catch {
    // ignore
  }
}

export const readPendingSyncIntent = (): PendingSyncIntent | null => {
  try {
    const raw = window.sessionStorage.getItem(PENDING_SYNC_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object') return null
    const { target, at, returnTo } = parsed as Partial<PendingSyncIntent>
    if (typeof target !== 'string' || typeof at !== 'number' || typeof returnTo !== 'string') {
      return null
    }
    const normalized = normalizeApiTarget(target)
    if (!normalized) return null
    if (Date.now() - at > PENDING_SYNC_TTL_MS) return null
    return { target: normalized, at, returnTo }
  } catch {
    return null
  }
}

export const consumePendingSyncIntent = (): PendingSyncIntent | null => {
  const intent = readPendingSyncIntent()
  clearPendingSyncIntent()
  return intent
}

const failSync = (result: SyncResult): SyncResult => {
  lastSyncResult.value = result
  return result
}

const isWriteDenied = () => {
  const current = session.value
  if (!current) return true
  return !current.capabilities.writeConfig
}

const redirectForAuthAndKeepIntent = (target: string): SyncResult => {
  const returnTo = withSyncMarker(window.location.href)
  storePendingSyncIntent({ target, at: Date.now(), returnTo })
  const redirected = redirectToLogin({ target, returnTo, force: false })
  if (!redirected) {
    clearPendingSyncIntent()
    return failSync({ ok: false, target, code: 'auth_loop' })
  }
  return { ok: false, target, code: 'redirecting' }
}

const putBrowserSnapshot = async (target: string): Promise<SyncResult> => {
  const current = session.value
  if (!current) return failSync({ ok: false, target, code: 'unauthenticated', status: 401 })

  const { payload, preview } = buildBrowserSyncPayload()

  if (preview.legacyImages.length) {
    return failSync({
      ok: false,
      target,
      code: 'legacy_images',
      legacyImages: preview.legacyImages,
    })
  }

  try {
    const response = await putConfigRequest(target, payload, {
      csrf: current.csrfToken,
      ifMatch: null,
    })
    let revision = response.revision ?? 0
    try {
      revision = parseRemoteConfig(response.data, revision).revision
    } catch {
      // Response shape is not strictly needed for the browser sync result.
    }
    return failSync({ ok: true, target, revision })
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.status === 401) {
        return redirectForAuthAndKeepIntent(target)
      }
      if (error.status === 403) {
        if (error.code === 'read_only' || error.code === 'csrf_failed') {
          await requestSession(target).catch(() => null)
        }
        return failSync({
          ok: false,
          target,
          code: error.code || 'forbidden',
          status: error.status,
          message: error.message,
        })
      }
      return failSync({
        ok: false,
        target,
        code: error.code,
        status: error.status,
        message: error.message,
      })
    }
    return failSync({ ok: false, target, code: 'network_error' })
  }
}

/** Manual "Sync Configuration" flow from the browser-mode dialog. */
export const syncBrowserConfig = async (rawTarget: string): Promise<SyncResult> => {
  if (isRemoteMode.value) {
    return failSync({ ok: false, code: 'remote_mode' })
  }

  const target = normalizeApiTarget(rawTarget)
  if (!target) {
    clearPendingSyncIntent()
    return failSync({ ok: false, code: 'invalid_target' })
  }

  saveSyncTarget(target)

  const preview = buildBrowserSyncPreview(target)
  if (preview.legacyImages.length) {
    clearPendingSyncIntent()
    return failSync({
      ok: false,
      target,
      code: 'legacy_images',
      legacyImages: preview.legacyImages,
    })
  }

  let result
  try {
    result = await requestSession(target)
  } catch (error) {
    if (error instanceof ZashdError) {
      return failSync({
        ok: false,
        target,
        code: error.code,
        status: error.status,
        message: error.message,
      })
    }
    return failSync({ ok: false, target, code: 'network_error' })
  }

  if (!result.ok) {
    if (result.reason === 'unauthorized') {
      return redirectForAuthAndKeepIntent(target)
    }
    return failSync({
      ok: false,
      target,
      code: result.code || 'forbidden',
      status: 403,
      message: result.message,
    })
  }

  if (isWriteDenied()) {
    clearPendingSyncIntent()
    return failSync({ ok: false, target, code: 'read_only', status: 403 })
  }

  const putResult = await putBrowserSnapshot(target)
  if (putResult.code !== 'redirecting') clearPendingSyncIntent()
  return putResult
}

/**
 * Resume an interrupted browser-mode sync after returning from the IdP. Called once
 * after the app shell mounts. One-shot; never redirects when the session is still
 * missing to avoid redirect loops, except for a single PUT-time 401 retry.
 */
export const resumePendingSync = async (): Promise<SyncResult | null> => {
  const hadMarker = stripSyncMarkerFromLocation()
  if (isRemoteMode.value) {
    clearPendingSyncIntent()
    return null
  }

  const intent = readPendingSyncIntent()
  if (!intent) {
    if (hadMarker) clearPendingSyncIntent()
    return null
  }

  const currentTarget = getSavedSyncTarget() ?? getEffectiveBrowserTarget()
  if (intent.target !== currentTarget) {
    clearPendingSyncIntent()
    return failSync({ ok: false, target: intent.target, code: 'target_mismatch' })
  }

  const preview = buildBrowserSyncPreview(intent.target)
  if (preview.legacyImages.length) {
    clearPendingSyncIntent()
    return failSync({
      ok: false,
      target: intent.target,
      code: 'legacy_images',
      legacyImages: preview.legacyImages,
    })
  }

  let result
  try {
    result = await requestSession(intent.target)
  } catch (error) {
    clearPendingSyncIntent()
    return failSync({
      ok: false,
      target: intent.target,
      code: error instanceof ZashdError ? error.code : 'network_error',
      status: error instanceof ZashdError ? error.status : 0,
    })
  }

  if (!result.ok) {
    clearPendingSyncIntent()
    return failSync({
      ok: false,
      target: intent.target,
      code: result.reason === 'unauthorized' ? 'unauthenticated' : result.code || 'forbidden',
      status: result.reason === 'unauthorized' ? 401 : 403,
    })
  }

  if (isWriteDenied()) {
    clearPendingSyncIntent()
    return failSync({ ok: false, target: intent.target, code: 'read_only', status: 403 })
  }

  const putResult = await putBrowserSnapshot(intent.target)
  if (putResult.code !== 'redirecting') clearPendingSyncIntent()
  return putResult
}

export { authError, sessionTarget }
