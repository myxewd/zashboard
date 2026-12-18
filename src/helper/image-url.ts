import { shallowRef } from 'vue'

export interface ImageProxyState {
  /** Absolute API base when the image proxy is available; null disables proxying. */
  baseUrl: string | null
}

const normalizeProxyBase = (baseUrl: string | null): string | null => {
  if (baseUrl == null) return null

  const trimmed = baseUrl.trim()

  if (!trimmed) return null

  // Keep the root base case ("/" -> "") intact: it yields "/image?url=...".
  return trimmed.replace(/\/+$/, '')
}

// Reactive so background/icon previews switch to the proxy as soon as the
// runtime reports an authenticated same-origin session.
const imageProxyBase = shallowRef<string | null>(null)

export const setImageProxyState = (state: ImageProxyState): void => {
  imageProxyBase.value = normalizeProxyBase(state.baseUrl)
}

export const isHttpImageUrl = (raw: string): boolean => {
  const value = raw.trim()

  if (!/^https?:\/\//i.test(value)) return false

  try {
    const parsed = new URL(value)

    return (
      (parsed.protocol === 'http:' || parsed.protocol === 'https:') && parsed.hostname.length > 0
    )
  } catch {
    return false
  }
}

/**
 * Resolves a user-provided image URL for display.
 *
 * - data: URLs, legacy local-image markers and non-http(s) values are kept as-is.
 * - http(s) URLs are routed through the zashd image proxy when one is available.
 */
export const resolveImageUrl = (raw: string): string => {
  if (!raw) return raw
  if (/^data:/i.test(raw)) return raw
  if (raw.startsWith('local-image')) return raw
  if (!/^https?:\/\//i.test(raw)) return raw

  const base = imageProxyBase.value

  if (base === null) return raw

  return `${base}/image?url=${encodeURIComponent(raw)}`
}
