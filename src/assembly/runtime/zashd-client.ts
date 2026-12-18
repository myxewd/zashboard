export type JsonValue =
  null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue }

export class ZashdError extends Error {
  readonly status: number
  readonly code: string
  readonly body: unknown

  constructor(code: string, status: number, message?: string, body?: unknown) {
    super(message || code)
    this.name = 'ZashdError'
    this.code = code
    this.status = status
    this.body = body
  }
}

export interface ZashdRequestOptions {
  method?: string
  body?: unknown
  csrf?: string | null
  ifMatch?: number | string | null
  signal?: AbortSignal
  timeoutMs?: number
}

export interface ZashdResponse<T> {
  data: T
  status: number
  revision: number | null
  etag: string | null
}

const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])
const DEFAULT_TIMEOUT = 15000

const stripTrailingSlash = (value: string) => value.replace(/\/+$/, '')

const stripEtagQuotes = (value: string) =>
  value
    .trim()
    .replace(/^W\//i, '')
    .replace(/^"+|"+$/g, '')

export const joinApiUrl = (base: string, path: string) =>
  `${stripTrailingSlash(base)}${path.startsWith('/') ? path : `/${path}`}`

export const normalizeApiTarget = (
  raw: string,
  origin: string = typeof window !== 'undefined' ? window.location.origin : '',
): string | null => {
  const value = raw.trim()
  if (!value) return null
  if (value.startsWith('//')) return null

  let url: URL
  try {
    if (value.startsWith('/')) {
      if (!origin || origin === 'null') return null
      url = new URL(value, origin)
    } else {
      url = new URL(value)
    }
  } catch {
    return null
  }

  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
  if (url.username || url.password || url.search || url.hash) return null

  return `${url.origin}${stripTrailingSlash(url.pathname)}`
}

export const buildLoginUrl = (
  target: string,
  options: { returnTo?: string; prompt?: string } = {},
) => {
  const url = new URL(joinApiUrl(target, '/auth/login'))
  const returnTo = options.returnTo ?? (typeof window !== 'undefined' ? window.location.href : '/')
  url.searchParams.set('return_to', returnTo)
  if (options.prompt) url.searchParams.set('prompt', options.prompt)
  return url.toString()
}

const readErrorBody = async (response: Response): Promise<unknown> => {
  const text = await response.text().catch(() => '')
  if (!text) return undefined
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

const extractError = (body: unknown, status: number): { code: string; message?: string } => {
  if (body && typeof body === 'object') {
    const error = (body as { error?: unknown }).error
    if (error && typeof error === 'object') {
      const code = (error as { code?: unknown }).code
      const message = (error as { message?: unknown }).message
      return {
        code: typeof code === 'string' && code ? code : `http_${status}`,
        message: typeof message === 'string' ? message : undefined,
      }
    }
    const message = (body as { message?: unknown }).message
    if (typeof message === 'string') {
      return { code: `http_${status}`, message }
    }
  }
  if (typeof body === 'string' && body) {
    return { code: `http_${status}`, message: undefined }
  }
  return { code: `http_${status}` }
}

const parseRevision = (response: Response, body: unknown): number | null => {
  if (body && typeof body === 'object') {
    const revision = (body as { revision?: unknown }).revision
    if (typeof revision === 'number' && Number.isFinite(revision)) return revision
  }
  const etag = response.headers.get('etag') ?? response.headers.get('ETag')
  if (!etag) return null
  const parsed = Number(stripEtagQuotes(etag))
  return Number.isFinite(parsed) ? parsed : null
}

const createAbortController = (signal?: AbortSignal, timeoutMs = DEFAULT_TIMEOUT) => {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), timeoutMs)
  const onAbort = () => controller.abort()

  if (signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', onAbort, { once: true })
  }

  return {
    signal: controller.signal,
    cleanup: () => {
      window.clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
    },
    wasTimedOut: () => controller.signal.aborted && !signal?.aborted,
  }
}

/**
 * Request against a zashd control-plane endpoint (auth/session, config, logout).
 * Never uses the global axios instance and never sends a mihomo Authorization header.
 */
export const zashdRequest = async <T = unknown>(
  target: string,
  path: string,
  options: ZashdRequestOptions = {},
): Promise<ZashdResponse<T>> => {
  const method = (options.method ?? 'GET').toUpperCase()
  const headers: Record<string, string> = {
    Accept: 'application/json',
  }
  const unsafe = UNSAFE_METHODS.has(method)

  if (unsafe && options.csrf) {
    headers['X-Zashd-CSRF'] = options.csrf
  }

  if (options.ifMatch !== undefined && options.ifMatch !== null) {
    headers['If-Match'] = `"${String(options.ifMatch).replace(/^"+|"+$/g, '')}"`
  }

  let body: string | undefined
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(options.body)
  }

  const abort = createAbortController(options.signal, options.timeoutMs)
  let response: Response

  try {
    response = await fetch(joinApiUrl(target, path), {
      method,
      headers,
      body,
      credentials: 'include',
      cache: 'no-store',
      redirect: 'manual',
      signal: abort.signal,
    })
  } catch (error) {
    abort.cleanup()
    if (abort.wasTimedOut()) {
      throw new ZashdError('timeout', 0, 'Request timed out')
    }
    throw new ZashdError('network_error', 0, error instanceof Error ? error.message : String(error))
  }
  abort.cleanup()

  if (response.type === 'opaqueredirect' || response.status === 0) {
    throw new ZashdError('unexpected_redirect', 0, 'Unexpected redirect from zashd API')
  }

  if (response.status === 204) {
    return { data: undefined as T, status: 204, revision: null, etag: null }
  }

  const contentType = (response.headers.get('content-type') ?? '').toLowerCase()
  const bodyIsJson = contentType.includes('application/json')
  const rawBody = await readErrorBody(response)
  const etag = response.headers.get('etag') ?? response.headers.get('ETag') ?? null

  if (!response.ok) {
    const { code, message } = extractError(rawBody, response.status)
    throw new ZashdError(code, response.status, message, rawBody)
  }

  if (rawBody === undefined || rawBody === '') {
    return { data: undefined as T, status: response.status, revision: null, etag }
  }

  if (typeof rawBody === 'string') {
    // A successful non-JSON response means we probably hit a static SPA or the wrong target.
    if (!bodyIsJson || rawBody.trimStart().startsWith('<')) {
      throw new ZashdError('invalid_response', response.status, 'Expected a zashd JSON response')
    }
    throw new ZashdError('invalid_response', response.status, 'Invalid JSON response')
  }

  return {
    data: rawBody as T,
    status: response.status,
    revision: parseRevision(response, rawBody),
    etag,
  }
}

export interface RawSessionResponse {
  user?: {
    sub?: unknown
    name?: unknown
    username?: unknown
    email?: unknown
    groups?: unknown
  }
  role?: unknown
  csrfToken?: unknown
  csrf_token?: unknown
  devmode?: unknown
  capabilities?: { writeConfig?: unknown; writeMihomo?: unknown }
}

export const getSessionRequest = (target: string, signal?: AbortSignal) =>
  zashdRequest<RawSessionResponse>(target, '/auth/session', { signal, timeoutMs: 8000 })

export const getConfigRequest = (target: string, signal?: AbortSignal) =>
  zashdRequest<Record<string, unknown>>(target, '/config', { signal, timeoutMs: 15000 })

export const putConfigRequest = (
  target: string,
  payload: unknown,
  options: { csrf?: string | null; ifMatch?: number | string | null; signal?: AbortSignal } = {},
) =>
  zashdRequest<Record<string, unknown>>(target, '/config', {
    method: 'PUT',
    body: payload,
    csrf: options.csrf,
    ifMatch: options.ifMatch,
    signal: options.signal,
    timeoutMs: 30000,
  })

export const logoutRequest = (target: string, csrf?: string | null, signal?: AbortSignal) =>
  zashdRequest<unknown>(target, '/auth/logout', {
    method: 'POST',
    csrf,
    signal,
    timeoutMs: 10000,
  })

/**
 * GET {target}/clash/version via the zashd proxy. Throws ZashdError for 401/403/502/503/504
 * and for invalid version bodies; includes cookies (credentials) and never sends Authorization.
 */
export const probeClashVersionRequest = async (
  target: string,
  options: { timeoutMs?: number; signal?: AbortSignal } = {},
) => {
  const startedAt = Date.now()
  const response = await zashdRequest<{ version?: unknown }>(target, '/clash/version', {
    signal: options.signal,
    timeoutMs: options.timeoutMs ?? 8000,
  })
  const version = response.data?.version

  if (typeof version !== 'string' || version.length === 0) {
    throw new ZashdError('invalid_version', response.status, 'Invalid Clash API version response')
  }

  return { version, latency: Date.now() - startedAt, status: response.status }
}
