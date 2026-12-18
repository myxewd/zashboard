import { handleForbiddenError, redirectToLogin } from '@/assembly/runtime/auth'
import {
  extractProxyError,
  handleRemoteProxyFailure,
  noteRemoteProxySuccess,
} from '@/assembly/runtime/remote'
import {
  apiBase,
  isRemoteMode,
  remoteClashBase,
  session,
  setRemoteError,
} from '@/assembly/runtime/state'
import { ZashdError } from '@/assembly/runtime/zashd-client'
import { showNotification } from '@/helper/notification'
import { getUrlFromBackend } from '@/helper/utils'
import { activeBackend, activeUuid, backendManagerView, openBackendManager } from '@/store/setup'
import axios, { AxiosError } from 'axios'
import { nextTick } from 'vue'
import { daeBearer, dropDaeSession, ensureDaeSession, isDaePasswordMode } from './dae-auth'

declare module 'axios' {
  interface AxiosRequestConfig {
    daeReauth?: boolean
  }
}

const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

axios.interceptors.request.use(async (config) => {
  if (isRemoteMode.value) {
    // URL mode: mihomo traffic always goes through the zashd proxy. The browser never
    // sends the mihomo token or a mihomo Authorization header; zashd injects it.
    config.baseURL = remoteClashBase.value ?? undefined
    config.withCredentials = true
    delete config.headers['Authorization']

    const method = (config.method ?? 'get').toUpperCase()
    const csrf = session.value?.csrfToken
    if (UNSAFE_METHODS.has(method) && csrf) {
      config.headers['X-Zashd-CSRF'] = csrf
    } else {
      delete config.headers['X-Zashd-CSRF']
    }

    return config
  }

  const backend = activeBackend.value

  if (backend) {
    config.baseURL = getUrlFromBackend(backend)

    const token = isDaePasswordMode(backend)
      ? await ensureDaeSession(backend).catch(() => '')
      : backend.password

    if (token) {
      config.headers['Authorization'] = 'Bearer ' + token
    } else {
      delete config.headers['Authorization']
    }
  }
  return config
})

axios.interceptors.response.use(
  (response) => {
    if (isRemoteMode.value) noteRemoteProxySuccess()
    return response
  },
  async (
    error: AxiosError<{
      message: string
    }>,
  ) => {
    const backend = activeBackend.value
    const config = error.config

    if (isRemoteMode.value) {
      const status = error.response?.status ?? 0
      const data = error.response?.data

      if (status === 401) {
        const redirected = redirectToLogin({
          target: apiBase.value,
          returnTo: window.location.href,
        })
        if (!redirected) {
          setRemoteError({ kind: 'auth', code: 'unauthenticated', status: 401 })
        }
        return Promise.reject(error)
      }

      if (status === 403) {
        const { code, message } = extractProxyError(status, data)
        await handleForbiddenError(
          new ZashdError(code ?? 'forbidden', status, message),
          apiBase.value ?? undefined,
        )
        return Promise.reject(error)
      }

      if (status === 502 || status === 503 || status === 504) {
        await handleRemoteProxyFailure(status, data)
        return Promise.reject(error)
      }

      if (status === 0) {
        // Network failure while talking to zashd: keep the UI in remote mode and show
        // a retryable error instead of falling back to browser setup.
        setRemoteError({ kind: 'network', code: 'zashd_unreachable' })
      }

      return Promise.reject(error)
    }

    if (
      error.status === 401 &&
      backend &&
      isDaePasswordMode(backend) &&
      config &&
      !config.daeReauth
    ) {
      const current = daeBearer(backend)

      if (!current || config.headers?.Authorization === `Bearer ${current}`) {
        dropDaeSession(backend)
      }

      try {
        await ensureDaeSession(backend)

        return await axios.request({ ...config, daeReauth: true })
      } catch (retryError) {
        if (axios.isAxiosError(retryError)) throw retryError
      }
    }

    if (error.status === 401 && activeUuid.value) {
      const uuid = activeUuid.value
      const alreadyEditing =
        backendManagerView.value?.mode === 'edit' && backendManagerView.value.uuid === uuid

      if (!alreadyEditing) {
        openBackendManager({ mode: 'edit', uuid })
        nextTick(() => {
          showNotification({ content: 'unauthorizedTip' })
        })
      }
    }

    return Promise.reject(error)
  },
)
