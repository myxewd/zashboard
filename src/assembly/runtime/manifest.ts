export type TruthResolution = { mode: 'browser' } | { mode: 'remote'; apiBase: string }

export type ManifestErrorCode =
  'invalid_manifest' | 'invalid_truth' | 'manifest_unavailable_remote' | 'invalid_relative_truth'

export class ManifestError extends Error {
  constructor(
    readonly code: ManifestErrorCode,
    message?: string,
    readonly status?: number,
  ) {
    super(message || code)
    this.name = 'ManifestError'
  }
}

export const LAST_KNOWN_TRUTH_KEY = 'zashd/last-truth'
export const DEFAULT_MANIFEST_TIMEOUT = 3000

export const isHtmlLike = (text: string) => {
  const trimmed = text.trimStart().toLowerCase()
  return (
    trimmed.startsWith('<!doctype html') || trimmed.startsWith('<html') || trimmed.startsWith('<')
  )
}

/**
 * Normalize and validate the manifest truth value. Only "browser" or an http(s) URL /
 * site-absolute path is accepted. Credentials, query, fragment and protocol-relative
 * forms are rejected. Trailing slashes are removed.
 */
export const normalizeTruthValue = (
  raw: unknown,
  origin: string = typeof window !== 'undefined' ? window.location.origin : '',
): TruthResolution | null => {
  if (typeof raw !== 'string') return null

  const value = raw.trim()
  if (!value) return null
  if (value === 'browser') return { mode: 'browser' }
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

  const pathname = url.pathname.replace(/\/+$/, '')
  const apiBase = `${url.origin}${pathname === '/' ? '' : pathname}`

  return { mode: 'remote', apiBase }
}

export const parseManifestJson = (text: string): TruthResolution => {
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new ManifestError('invalid_manifest')
  }

  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new ManifestError('invalid_manifest')
  }

  const truth = (parsed as Record<string, unknown>).truth
  if (typeof truth !== 'string') throw new ManifestError('invalid_truth')

  const normalized = normalizeTruthValue(truth)
  if (!normalized) throw new ManifestError('invalid_truth')

  return normalized
}

export const readLastKnownTruth = (): TruthResolution | null => {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(LAST_KNOWN_TRUTH_KEY)
    if (!raw) return null
    return normalizeTruthValue(raw)
  } catch {
    return null
  }
}

const writeLastKnownTruth = (value: TruthResolution) => {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(
      LAST_KNOWN_TRUTH_KEY,
      value.mode === 'browser' ? 'browser' : value.apiBase,
    )
  } catch {
    // Non-fatal: the next boot simply falls back to the manifest result again.
  }
}

const resolveFallback = (lastKnown: TruthResolution | null): TruthResolution => {
  if (lastKnown?.mode === 'remote') {
    throw new ManifestError('manifest_unavailable_remote')
  }
  return { mode: 'browser' }
}

export interface ResolveManifestOptions {
  timeoutMs?: number
  fetchImpl?: typeof fetch
}

export const resolveTruth = async (
  options: ResolveManifestOptions = {},
): Promise<TruthResolution> => {
  const lastKnown = readLastKnownTruth()
  const origin = window.location.origin
  const manifestUrl = new URL('/manifest.json', origin)
  const controller = new AbortController()
  const timeoutMs = options.timeoutMs ?? DEFAULT_MANIFEST_TIMEOUT
  const timer = window.setTimeout(() => controller.abort(), timeoutMs)
  const fetchImpl = options.fetchImpl ?? fetch

  let response: Response
  try {
    response = await fetchImpl(manifestUrl, {
      method: 'GET',
      cache: 'no-store',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
      signal: controller.signal,
    })
  } catch {
    return resolveFallback(lastKnown)
  } finally {
    window.clearTimeout(timer)
  }

  if (!response.ok) {
    return resolveFallback(lastKnown)
  }

  let text: string
  let contentType: string
  try {
    contentType = response.headers.get('content-type') ?? ''
    text = await response.text()
  } catch {
    return resolveFallback(lastKnown)
  }

  // Caddy / SPA fallback may return index.html with status 200 for a missing manifest.
  if (contentType.toLowerCase().includes('text/html') || isHtmlLike(text)) {
    return resolveFallback(lastKnown)
  }

  // Some proxies/mock servers answer unknown paths (including a missing manifest) with
  // an empty JSON object. Treat an object without a usable `truth` as "no manifest",
  // not as a hard misconfiguration; explicit malformed truth values still fail closed.
  try {
    const parsed: unknown = JSON.parse(text)
    if (
      parsed &&
      typeof parsed === 'object' &&
      !Array.isArray(parsed) &&
      ((parsed as Record<string, unknown>).truth === undefined ||
        (typeof (parsed as Record<string, unknown>).truth === 'string' &&
          ((parsed as Record<string, unknown>).truth as string).trim() === ''))
    ) {
      return resolveFallback(lastKnown)
    }
  } catch {
    // Let parseManifestJson below produce the canonical invalid_manifest error.
  }

  const resolution = parseManifestJson(text)
  writeLastKnownTruth(resolution)
  return resolution
}
