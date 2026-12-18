import { setImageProxyState } from '@/helper/image-url'
import {
  apiBase,
  authError,
  clearAuthError,
  clearRemoteError,
  isRemoteMode,
  isSameOrigin,
  pushRuntimeNotice,
  session,
  sessionTarget,
  type ZashdSession,
} from './state'
import {
  PENDING_SYNC_KEY,
  getEffectiveBrowserTarget,
  getSavedSyncTarget,
  saveSyncTarget,
} from './targets'
import {
  ZashdError,
  buildLoginUrl,
  getSessionRequest,
  logoutRequest,
  type RawSessionResponse,
} from './zashd-client'

const LOGIN_GUARD_KEY = 'zashd/login-attempt'
const LOGIN_GUARD_WINDOW_MS = 12000

let redirectInFlight = false

export interface NormalizedSession {
  user: {
    sub: string
    name?: string
    username?: string
    email?: string
    groups: string[]
  }
  role: 'writer' | 'reader'
  csrfToken: string
  devmode: boolean
  capabilities: { writeConfig: boolean; writeMihomo: boolean }
}

export type SessionRequestResult =
  | { ok: true; session: ZashdSession }
  | { ok: false; reason: 'unauthorized' }
  | { ok: false; reason: 'forbidden'; code: string; message?: string }

export const normalizeSessionResponse = (raw: RawSessionResponse): NormalizedSession => {
  const roleValue = raw?.role
  if (roleValue !== 'writer' && roleValue !== 'reader') {
    throw new ZashdError('invalid_session', 0, 'Invalid session role')
  }

  const role = roleValue
  const devmode = raw.devmode === true
  const csrfToken =
    typeof raw.csrfToken === 'string'
      ? raw.csrfToken
      : typeof raw.csrf_token === 'string'
        ? raw.csrf_token
        : ''
  const rawUser = raw.user ?? {}
  const groups = Array.isArray(rawUser.groups)
    ? rawUser.groups.filter((group): group is string => typeof group === 'string')
    : []

  const str = (value: unknown) => (typeof value === 'string' ? value : undefined)

  return {
    user: {
      sub: str(rawUser.sub) ?? '',
      name: str(rawUser.name),
      username: str(rawUser.username),
      email: str(rawUser.email),
      groups,
    },
    role,
    csrfToken,
    devmode,
    // Always derive from role/devmode so the UI matches the server write rules.
    capabilities: {
      writeConfig: role === 'writer' && devmode,
      writeMihomo: role === 'writer',
    },
  }
}

export const updateImageProxyState = () => {
  let baseUrl: string | null = null
  const currentSession = session.value
  const target = sessionTarget.value

  if (currentSession && target) {
    if (isRemoteMode.value) {
      if (apiBase.value && target === apiBase.value && isSameOrigin(target)) {
        baseUrl = target
      }
    } else if (isSameOrigin(target)) {
      baseUrl = target
    }
  }

  setImageProxyState({ baseUrl })
}

export const clearLoginRedirectGuard = () => {
  try {
    window.sessionStorage.removeItem(LOGIN_GUARD_KEY)
  } catch {
    // ignore
  }
}

export const clearPendingSyncIntent = () => {
  try {
    window.sessionStorage.removeItem(PENDING_SYNC_KEY)
  } catch {
    // ignore
  }
}

export const applySession = (raw: RawSessionResponse, target: string): ZashdSession => {
  const normalized = normalizeSessionResponse(raw)
  session.value = normalized
  sessionTarget.value = target
  clearAuthError()
  clearLoginRedirectGuard()
  updateImageProxyState()
  return normalized
}

export const clearSessionState = () => {
  session.value = null
  sessionTarget.value = null
  updateImageProxyState()
}

export const requestSession = async (
  target: string,
  signal?: AbortSignal,
): Promise<SessionRequestResult> => {
  try {
    const response = await getSessionRequest(target, signal)
    const next = applySession(response.data, target)
    return { ok: true, session: next }
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.status === 401) {
        clearSessionState()
        return { ok: false, reason: 'unauthorized' }
      }
      if (error.status === 403) {
        clearSessionState()
        authError.value = { code: error.code || 'forbidden', message: error.message }
        return { ok: false, reason: 'forbidden', code: error.code, message: error.message }
      }
    }
    throw error
  }
}

export const refreshSession = async (target?: string): Promise<SessionRequestResult | null> => {
  const resolved =
    target ??
    sessionTarget.value ??
    (isRemoteMode.value ? apiBase.value : (getSavedSyncTarget() ?? null))

  if (!resolved) return null

  try {
    return await requestSession(resolved)
  } catch {
    return null
  }
}

export const isLoginRedirectBlocked = (target: string) => {
  try {
    const raw = window.sessionStorage.getItem(LOGIN_GUARD_KEY)
    if (!raw) return false
    const previous = JSON.parse(raw) as { target?: unknown; at?: unknown }
    return (
      previous.target === target &&
      typeof previous.at === 'number' &&
      Date.now() - previous.at < LOGIN_GUARD_WINDOW_MS
    )
  } catch {
    return false
  }
}

export const redirectToLogin = (
  options: {
    target?: string | null
    returnTo?: string
    prompt?: 'login'
    force?: boolean
  } = {},
): boolean => {
  const target =
    options.target ?? (isRemoteMode.value ? apiBase.value : getEffectiveBrowserTarget())
  if (!target) return false
  if (redirectInFlight) return true

  if (!options.force && isLoginRedirectBlocked(target)) {
    return false
  }

  try {
    window.sessionStorage.setItem(
      LOGIN_GUARD_KEY,
      JSON.stringify({
        target,
        returnTo: options.returnTo ?? window.location.href,
        at: Date.now(),
      }),
    )
  } catch {
    // ignore
  }

  redirectInFlight = true
  window.location.replace(
    buildLoginUrl(target, {
      returnTo: options.returnTo ?? window.location.href,
      prompt: options.prompt,
    }),
  )
  return true
}

/** Manual login (Account page / overlay retry). Always allowed to redirect. */
export const startLogin = (
  options: {
    target?: string
    prompt?: 'login'
    returnTo?: string
  } = {},
): boolean => {
  let target = options.target

  if (!target) {
    if (isRemoteMode.value) {
      target = apiBase.value ?? undefined
    } else {
      target = getEffectiveBrowserTarget()
      saveSyncTarget(target)
    }
  }

  if (!target) return false

  target = target.replace(/\/+$/, '')

  if (!isRemoteMode.value) {
    saveSyncTarget(target)
  }

  return redirectToLogin({
    target,
    returnTo: options.returnTo ?? window.location.href,
    prompt: options.prompt,
    force: true,
  })
}

export const logout = async (): Promise<{ redirected: boolean }> => {
  const target =
    sessionTarget.value ?? (isRemoteMode.value ? apiBase.value : (getSavedSyncTarget() ?? null))
  const csrf = session.value?.csrfToken ?? null

  if (target && csrf) {
    try {
      await logoutRequest(target, csrf)
    } catch (error) {
      if (error instanceof ZashdError && error.status === 403 && error.code === 'csrf_failed') {
        const refreshed = await refreshSession(target).catch(() => null)
        if (refreshed && refreshed.ok && refreshed.session.csrfToken) {
          try {
            await logoutRequest(target, refreshed.session.csrfToken)
          } catch {
            // best effort: local state is still cleared below
          }
        }
      }
      // 401/already-expired or network failures still clear local state.
    }
  }

  clearSessionState()
  clearAuthError()
  clearRemoteError()
  clearLoginRedirectGuard()
  clearPendingSyncIntent()

  if (isRemoteMode.value && apiBase.value) {
    redirectToLogin({
      target: apiBase.value,
      returnTo: window.location.href,
      prompt: 'login',
      force: true,
    })
    return { redirected: true }
  }

  return { redirected: false }
}

/**
 * Handle 403 responses from control-plane or proxied mihomo calls. Refreshes the session
 * so UI roles/capabilities follow the server; role_conflict/forbidden become a blocking
 * auth error, read_only/csrf_failed surface a notice and keep working in read-only mode.
 */
export const handleForbiddenError = async (error: ZashdError, target?: string) => {
  if (error.status !== 403) return

  if (error.code === 'role_conflict' || error.code === 'forbidden') {
    clearSessionState()
    authError.value = { code: error.code, message: error.message }
    return
  }

  if (error.code === 'read_only') {
    pushRuntimeNotice('readOnlyActionDenied', { type: 'alert-warning' })
    await refreshSession(target)
    return
  }

  if (error.code === 'csrf_failed') {
    pushRuntimeNotice('sessionExpired', { type: 'alert-warning' })
    await refreshSession(target)
    return
  }

  await refreshSession(target)
}

export const handleUnauthorizedError = (
  error: unknown,
  options: { target?: string; returnTo?: string } = {},
): boolean => {
  if (!(error instanceof ZashdError) || error.status !== 401) return false
  if (!isRemoteMode.value) return false
  return redirectToLogin({
    target: options.target ?? apiBase.value,
    returnTo: options.returnTo ?? window.location.href,
  })
}
