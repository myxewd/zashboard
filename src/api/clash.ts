import { handleForbiddenError, redirectToLogin } from '@/assembly/runtime/auth'
import {
  handleRemoteProxyFailure,
  handleRemoteWsClose,
  isFatalWsCloseCode,
  noteRemoteProxySuccess,
  revalidateRemoteConnection,
} from '@/assembly/runtime/remote'
import { apiBase, isRemoteMode, remoteClashBase, setRemoteError } from '@/assembly/runtime/state'
import { ZashdError, probeClashVersionRequest } from '@/assembly/runtime/zashd-client'
import type { ProbeResult } from '@/helper/connectivity'
import { getUrlFromBackend } from '@/helper/utils'
import { activeBackend } from '@/store/setup'
import type {
  Backend,
  Config,
  DNSQuery,
  HonkStats,
  NodeRank,
  Proxy,
  ProxyProvider,
  Rule,
  RuleProvider,
} from '@/types'
import axios from 'axios'
import { debounce } from 'lodash'
import ReconnectingWebSocket from 'reconnectingwebsocket'
import { shallowRef } from 'vue'
import './http'

export const fetchClashVersion = () => axios.get<{ version: string }>('/version')

export const fetchProxiesAPI = () => {
  return axios.get<{ proxies: Record<string, Proxy> }>('/proxies')
}

export const selectProxyAPI = (proxyGroup: string, name: string) => {
  return axios.put(`/proxies/${encodeURIComponent(proxyGroup)}`, { name })
}

export const deleteFixedProxyAPI = (proxyGroup: string) => {
  return axios.delete(`/proxies/${encodeURIComponent(proxyGroup)}`)
}

export const fetchProxyLatencyAPI = (proxyName: string, url: string, timeout: number) => {
  return axios.get<{ delay: number }>(`/proxies/${encodeURIComponent(proxyName)}/delay`, {
    params: {
      url,
      timeout,
    },
  })
}

export const fetchProxyProviderLatencyAPI = (
  providerName: string,
  proxyName: string,
  url: string,
  timeout: number,
) => {
  return axios.get<{ delay: number }>(
    `/providers/proxies/${encodeURIComponent(providerName)}/${encodeURIComponent(proxyName)}/healthcheck`,
    {
      params: {
        url,
        timeout,
      },
    },
  )
}

export const fetchProxyGroupLatencyAPI = (proxyName: string, url: string, timeout: number) => {
  return axios.get<Record<string, number>>(`/group/${encodeURIComponent(proxyName)}/delay`, {
    params: {
      url,
      timeout,
    },
  })
}

export const fetchProxyProviderAPI = () => {
  return axios.get<{ providers: Record<string, ProxyProvider> }>('/providers/proxies')
}

export const updateProxyProviderAPI = (name: string) => {
  return axios.put(`/providers/proxies/${encodeURIComponent(name)}`)
}

export const proxyProviderHealthCheckAPI = (name: string) => {
  return axios.get<Record<string, number>>(
    `/providers/proxies/${encodeURIComponent(name)}/healthcheck`,
    {
      timeout: 15000,
    },
  )
}

export const fetchRulesAPI = () => {
  return axios.get<{ rules: Rule[] }>('/rules')
}

export const fetchRuleProvidersAPI = () => {
  return axios.get<{ providers: Record<string, RuleProvider> }>('/providers/rules')
}

export const updateRuleProviderAPI = (name: string) => {
  return axios.put(`/providers/rules/${encodeURIComponent(name)}`)
}

export const disconnectClashByIdAPI = (id: string) => {
  return axios.delete(`/connections/${id}`)
}

export const disconnectAllClashAPI = () => {
  return axios.delete('/connections')
}

export const getConfigsAPI = () => {
  return axios.get<Config>('/configs')
}

export const patchConfigsAPI = (configs: Record<string, string | boolean | object | number>) => {
  return axios.patch('/configs', configs)
}

export const flushFakeIPAPI = () => {
  return axios.post('/cache/fakeip/flush')
}

export const flushDNSCacheAPI = () => {
  return axios.post('/cache/dns/flush')
}

export const queryDNSAPI = (params: { name: string; type: string }) => {
  return axios.get<DNSQuery>('/dns/query', {
    params,
  })
}

let lastWsRevalidateAt = 0

const scheduleWsRevalidate = () => {
  const now = Date.now()
  if (now - lastWsRevalidateAt < 3000) return
  lastWsRevalidateAt = now
  void revalidateRemoteConnection()
}

export const createClashWebSocket = <T>(url: string, searchParams?: Record<string, string>) => {
  const remote = isRemoteMode.value
  const backend = activeBackend.value
  const base = remote
    ? (remoteClashBase.value ?? getUrlFromBackend({ protocol: 'http', host: '', port: '' }))
    : getUrlFromBackend(backend!)
  const wsBase = remote ? base.replace(/^http/, 'ws') : base.replace('http', 'ws')
  const resurl = new URL(`${wsBase}/${url}`)

  // URL mode: zashd injects the mihomo token server-side and strips ?token=; never send one.
  if (!remote) {
    resurl.searchParams.append('token', backend?.password || '')
  }

  if (searchParams) {
    Object.entries(searchParams).forEach(([key, value]) => {
      resurl.searchParams.append(key, value)
    })
  }

  const data = shallowRef<T>()
  const websocket = new ReconnectingWebSocket(
    resurl.toString(),
    undefined,
    remote
      ? {
          // zashd only accepts the browser socket after its upstream mihomo WS
          // handshake succeeds (bounded by proxy.ws-open-timeout-seconds, default 10s).
          // The library default of 2s aborts slow-but-valid handshakes and caused a
          // reconnect/revalidate loop in URL mode.
          timeoutInterval: 15000,
          reconnectInterval: 1000,
          maxReconnectInterval: 15000,
        }
      : undefined,
  )

  if (remote) {
    websocket.addEventListener('connecting', (event) => {
      const code = event.code ?? 0
      if (!isFatalWsCloseCode(code)) return

      // Fatal close codes (session expired / mihomo proxy unavailable): stop the
      // ReconnectingWebSocket loop and revalidate through the zashd control plane.
      websocket.maxReconnectAttempts = -1
      websocket.close()
      handleRemoteWsClose(code, event.reason)
    })

    websocket.addEventListener('error', () => {
      // Browser WS API hides the handshake HTTP status (401/503 denials surface as a
      // generic error/1006 close). Probe the control plane instead of blindly retrying.
      scheduleWsRevalidate()
    })
  }

  const close = () => {
    websocket.close()
  }

  const messageHandler = ({ data: message }: { data: string }) => {
    data.value = JSON.parse(message)
  }

  websocket.onmessage = url === 'logs' ? messageHandler : debounce(messageHandler, 100)

  return {
    data,
    close,
  }
}

const probeRemoteClashChannel = async (
  timeout: number,
  signal?: AbortSignal,
): Promise<ProbeResult> => {
  const target = apiBase.value
  const startAt = Date.now()
  const latency = () => Date.now() - startAt

  if (!target) {
    return { ok: false, latency: 0, kind: 'network', message: 'No remote API base configured' }
  }

  try {
    await probeClashVersionRequest(target, { timeoutMs: timeout, signal })
    clearRemoteErrorQuietly()
    return { ok: true, latency: latency() }
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.status === 401) {
        const redirected = redirectToLogin({ target, returnTo: window.location.href })
        if (!redirected) {
          setRemoteError({ kind: 'auth', code: 'unauthenticated', status: 401 })
        }
        return {
          ok: false,
          latency: latency(),
          kind: 'unauthorized',
          message: 'HTTP 401',
          status: 401,
          code: 'unauthenticated',
        }
      }
      if (error.status === 403) {
        await handleForbiddenError(error, target)
        return {
          ok: false,
          latency: latency(),
          kind: 'forbidden',
          message: error.message,
          status: 403,
          code: error.code,
        }
      }
      if (error.status === 502 || error.status === 503 || error.status === 504) {
        await handleRemoteProxyFailure(error.status, error.body)
        return {
          ok: false,
          latency: latency(),
          kind: 'unavailable',
          message: error.message,
          status: error.status,
          code: error.code,
        }
      }
      if (error.code === 'network_error' || error.status === 0) {
        if (signal?.aborted) {
          return { ok: false, latency: latency(), kind: 'timeout', message: 'Probe aborted' }
        }
        setRemoteError({ kind: 'network', code: 'zashd_unreachable', message: error.message })
        return { ok: false, latency: latency(), kind: 'network', message: error.message }
      }
      if (error.code === 'invalid_version' || error.code === 'invalid_response') {
        return {
          ok: false,
          latency: latency(),
          kind: 'http',
          message: 'Invalid Clash API version response',
          status: error.status,
          code: error.code,
        }
      }
      return {
        ok: false,
        latency: latency(),
        kind: 'http',
        message: error.message,
        status: error.status,
        code: error.code,
      }
    }
    return {
      ok: false,
      latency: latency(),
      kind: 'network',
      message: error instanceof Error ? error.message : String(error),
    }
  }
}

// Avoid importing extra state helpers solely for clearing the overlay here.
const clearRemoteErrorQuietly = () => {
  noteRemoteProxySuccess()
}

export const probeClashChannel = async (
  backend: Backend,
  timeout: number,
  signal?: AbortSignal,
): Promise<ProbeResult> => {
  if (isRemoteMode.value) {
    return probeRemoteClashChannel(timeout, signal)
  }

  const controller = new AbortController()
  const timeoutId = setTimeout(() => controller.abort(), timeout)
  const onAbort = () => controller.abort()

  signal?.addEventListener('abort', onAbort, { once: true })

  const startAt = Date.now()
  const latency = () => Date.now() - startAt

  try {
    const res = await fetch(`${getUrlFromBackend(backend)}/version`, {
      method: 'GET',
      headers: {
        Authorization: `Bearer ${backend.password}`,
      },
      signal: controller.signal,
    })

    if (res.ok) {
      const data = await res.json().catch((error) => {
        if (controller.signal.aborted) throw error
        return null
      })

      if (typeof data?.version === 'string' && data.version.length > 0) {
        return { ok: true, latency: latency() }
      }

      return {
        ok: false,
        latency: latency(),
        kind: 'http',
        message: 'Invalid Clash API version response',
      }
    }

    return {
      ok: false,
      latency: latency(),
      kind: res.status === 401 ? 'unauthorized' : 'http',
      message: `HTTP ${res.status}`,
    }
  } catch (e) {
    return {
      ok: false,
      latency: latency(),
      kind: controller.signal.aborted ? 'timeout' : 'network',
      message: e instanceof Error ? e.message : String(e),
    }
  } finally {
    clearTimeout(timeoutId)
    signal?.removeEventListener('abort', onAbort)
  }
}

export const toggleRuleDisabledAPI = (data: Record<number, boolean>) => {
  return axios.patch(`/rules/disable`, data)
}

export const reloadConfigsAPI = () => {
  return axios.put('/configs?reload=true', { path: '', payload: '' })
}

export const updateConfigsAPI = (
  config: { path?: string; payload?: string },
  force: boolean = false,
) => {
  return axios.put(`/configs${force ? '?force=true' : ''}`, {
    path: config.path || '',
    payload: config.payload || '',
  })
}

export const updateGeoDataAPI = () => {
  return axios.post('/configs/geo')
}

export const upgradeCoreAPI = (type: 'release' | 'alpha' | 'auto') => {
  const url = type === 'auto' ? '/upgrade' : `/upgrade?channel=${type}`

  return axios.post(url)
}

export const restartCoreAPI = () => {
  return axios.post('/restart')
}

export const upgradeUIAPI = () => {
  return axios.post('/upgrade/ui')
}

export const getStorageAPI = () => {
  return axios.get<Record<string, unknown>>(`/storage/zashboard`)
}

export const setStorageAPI = (value: Record<string, string>) => {
  return axios.put(`/storage/zashboard`, value)
}

export const deleteStorageAPI = () => {
  return axios.delete(`/storage/zashboard`)
}

export const fetchSmartWeightsAPI = () => {
  return axios.get<{
    message: string
    weights: Record<string, NodeRank[]>
  }>(`/group/weights`)
}

export const flushSmartGroupWeightsAPI = () => {
  return axios.post(`/cache/smart/flush`)
}

export const blockConnectionByIdAPI = (id: string) => {
  return axios.delete(`/connections/smart/${id}`)
}

export const fetchHonkStatsAPI = () => axios.get<HonkStats>('/stats')

export const toggleRuleDisabledRefindAPI = (uuid: string) => {
  return axios.put(`/rules/${encodeURIComponent(uuid)}`)
}
