import { clearSessionState, handleForbiddenError, redirectToLogin, requestSession } from './auth'
import {
  apiBase,
  clearRemoteError,
  isRemoteMode,
  pushRuntimeNotice,
  remoteError,
  setRemoteError,
  type RemoteErrorState,
} from './state'
import { ZashdError, probeClashVersionRequest } from './zashd-client'

export const getRemoteClashBase = (): string | null =>
  isRemoteMode.value && apiBase.value ? `${apiBase.value}/clash` : null

export const isFatalWsCloseCode = (code: number) => code === 4401 || code === 4403 || code === 4503

const PROXY_CODES = new Set([
  'proxy_token_missing',
  'proxy_token_rejected',
  'proxy_not_configured',
  'proxy_backend_unsupported',
  'proxy_upstream_unreachable',
  'proxy_upstream_timeout',
])

export const mapProxyError = (
  status: number,
  code: string | undefined,
  message?: string,
): RemoteErrorState => {
  const resolvedCode = code || `http_${status}`

  if (resolvedCode === 'proxy_backend_unsupported' || resolvedCode === 'proxy_not_configured') {
    return {
      kind: 'unsupported',
      code: resolvedCode,
      status,
      message,
    }
  }

  if (resolvedCode === 'proxy_upstream_unreachable' || resolvedCode === 'proxy_upstream_timeout') {
    return {
      kind: 'network',
      code: resolvedCode,
      status,
      message,
    }
  }

  if (status === 502 || status === 504) {
    return {
      kind: 'network',
      code: resolvedCode,
      status,
      message,
    }
  }

  if (status === 503 || PROXY_CODES.has(resolvedCode)) {
    return {
      kind: 'proxy',
      code: resolvedCode,
      status,
      message,
    }
  }

  return {
    kind: 'proxy',
    code: resolvedCode,
    status,
    message,
  }
}

export const extractProxyError = (
  status: number,
  data: unknown,
): { code?: string; message?: string } => {
  if (data && typeof data === 'object') {
    const error = (data as { error?: unknown }).error
    if (error && typeof error === 'object') {
      const code = (error as { code?: unknown }).code
      const message = (error as { message?: unknown }).message
      return {
        code: typeof code === 'string' && code ? code : undefined,
        message: typeof message === 'string' ? message : undefined,
      }
    }
    const message = (data as { message?: unknown }).message
    if (typeof message === 'string') return { message }
  }
  return {}
}

/** Handle an axios/fetch error from a zashd-proxied mihomo request (URL mode). */
export const handleRemoteProxyFailure = async (status: number, data: unknown): Promise<void> => {
  if (!isRemoteMode.value) return
  const { code, message } = extractProxyError(status, data)
  const target = apiBase.value

  if (status === 401) {
    redirectToLogin({ target, returnTo: window.location.href })
    return
  }

  if (status === 403) {
    await handleForbiddenError(
      new ZashdError(code ?? 'forbidden', status, message),
      target ?? undefined,
    )
    return
  }

  if (status === 502 || status === 503 || status === 504) {
    setRemoteError(mapProxyError(status, code, message))
  }
}

export const handleRemoteZashdError = async (error: ZashdError, target?: string): Promise<void> => {
  if (!isRemoteMode.value) return

  if (error.status === 401) {
    redirectToLogin({ target: target ?? apiBase.value, returnTo: window.location.href })
    return
  }

  if (error.status === 403) {
    await handleForbiddenError(error, target)
    return
  }

  if (error.status === 502 || error.status === 503 || error.status === 504) {
    setRemoteError(mapProxyError(error.status, error.code, error.message))
    return
  }

  if (error.code === 'network_error' || error.code === 'timeout') {
    setRemoteError({
      kind: 'network',
      code: error.code === 'timeout' ? 'proxy_upstream_timeout' : 'zashd_unreachable',
      status: error.status,
      message: error.message,
    })
  }
}

/** Clear a proxy error after a successful mihomo request. */
export const noteRemoteProxySuccess = () => {
  if (!isRemoteMode.value) return
  if (remoteError.value) clearRemoteError()
}

export const handleRemoteWsClose = (code: number, reason?: string) => {
  if (!isRemoteMode.value || !isFatalWsCloseCode(code)) return false

  if (code === 4503) {
    setRemoteError({
      kind: 'proxy',
      code: 'proxy_upstream_unavailable',
      message: reason || undefined,
    })
  }

  void revalidateRemoteConnection()
  return true
}

/**
 * Called after a fatal WS close or transient proxy errors. Re-checks the zashd session
 * (401 -> IdP redirect), then probes /clash/version to classify mihomo availability.
 */
export const revalidateRemoteConnection = async () => {
  if (!isRemoteMode.value || !apiBase.value) return
  const target = apiBase.value

  let sessionResult
  try {
    sessionResult = await requestSession(target)
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.code === 'network_error' || error.code === 'timeout') {
        setRemoteError({ kind: 'network', code: 'zashd_unreachable', message: error.message })
      } else {
        setRemoteError(mapProxyError(error.status, error.code, error.message))
      }
    }
    return
  }

  if (!sessionResult.ok) {
    if (sessionResult.reason === 'unauthorized') {
      redirectToLogin({ target, returnTo: window.location.href })
    }
    // forbidden/role_conflict already set authError via requestSession
    return
  }

  try {
    await probeClashVersionRequest(target, { timeoutMs: 8000 })
    clearRemoteError()
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.status === 401) {
        redirectToLogin({ target, returnTo: window.location.href })
        return
      }
      if (error.status === 403) {
        await handleForbiddenError(error, target)
        return
      }
      if (error.code === 'network_error' || error.code === 'timeout' || error.status === 0) {
        setRemoteError({
          kind: 'network',
          code: error.code === 'timeout' ? 'proxy_upstream_timeout' : 'zashd_unreachable',
          message: error.message,
        })
        return
      }
      setRemoteError(mapProxyError(error.status, error.code, error.message))
    } else {
      setRemoteError({ kind: 'network', code: 'zashd_unreachable' })
    }
  }
}

export const retryRemoteConnection = async () => {
  if (!isRemoteMode.value) return
  clearRemoteError()
  await revalidateRemoteConnection()
}

export const clearRemoteAuth = () => {
  clearSessionState()
  clearRemoteError()
}

/** 403/401/CSRF helper used by browser sync / Account UI. */
export const classifyControlError = (
  error: unknown,
): {
  kind:
    | 'network'
    | 'unauthenticated'
    | 'forbidden'
    | 'read_only'
    | 'csrf_failed'
    | 'conflict'
    | 'invalid'
    | 'other'
  status: number
  code?: string
  message?: string
} => {
  if (error instanceof ZashdError) {
    if (error.code === 'network_error' || error.code === 'timeout') {
      return { kind: 'network', status: error.status, code: error.code, message: error.message }
    }
    if (error.status === 401) {
      return { kind: 'unauthenticated', status: 401, code: error.code, message: error.message }
    }
    if (error.status === 403) {
      if (error.code === 'read_only') {
        return { kind: 'read_only', status: 403, code: error.code, message: error.message }
      }
      if (error.code === 'csrf_failed') {
        return { kind: 'csrf_failed', status: 403, code: error.code, message: error.message }
      }
      return { kind: 'forbidden', status: 403, code: error.code, message: error.message }
    }
    if (error.status === 409) {
      return { kind: 'conflict', status: 409, code: error.code, message: error.message }
    }
    if (error.code === 'invalid_response' || error.code === 'unexpected_redirect') {
      return { kind: 'invalid', status: error.status, code: error.code, message: error.message }
    }
    return { kind: 'other', status: error.status, code: error.code, message: error.message }
  }
  return { kind: 'other', status: 0 }
}

export const notifyReadOnly = () => {
  pushRuntimeNotice('readOnlyActionDenied', { type: 'alert-warning' })
}
