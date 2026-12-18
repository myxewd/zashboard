import { browserSyncTarget } from './state'
import { normalizeApiTarget } from './zashd-client'

export const SYNC_TARGET_KEY = 'zashd/sync-target'
export const PENDING_SYNC_KEY = 'zashd/pending-sync'
export const PENDING_SYNC_TTL_MS = 5 * 60 * 1000
export const SYNC_RETURN_MARKER = 'zashd_sync'

export const getDefaultSyncTarget = (): string => {
  if (typeof window === 'undefined') return '/api'
  return normalizeApiTarget('/api', window.location.origin) ?? '/api'
}

export const getSavedSyncTarget = (): string | null => {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(SYNC_TARGET_KEY)
    if (!raw) return null
    return normalizeApiTarget(raw)
  } catch {
    return null
  }
}

export const initBrowserSyncTarget = (): string | null => {
  const saved = getSavedSyncTarget()
  browserSyncTarget.value = saved
  return saved
}

export const saveSyncTarget = (raw: string): string | null => {
  const normalized = normalizeApiTarget(raw)
  if (!normalized) return null
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(SYNC_TARGET_KEY, normalized)
    } catch {
      // ignore storage quota/privacy failures; the in-memory value is still usable
    }
  }
  browserSyncTarget.value = normalized
  return normalized
}

export const getEffectiveBrowserTarget = (): string =>
  getSavedSyncTarget() ?? browserSyncTarget.value ?? getDefaultSyncTarget()

export const removeSavedSyncTarget = () => {
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.removeItem(SYNC_TARGET_KEY)
    } catch {
      // ignore
    }
  }
  browserSyncTarget.value = null
}
