<template>
  <Transition name="connection-error">
    <div
      v-if="visible"
      class="bg-base-200/80 fixed inset-0 z-[100000] flex items-center justify-center overflow-auto p-4 backdrop-blur-sm"
      data-testid="remote-error-layer"
    >
      <div
        class="border-base-border bg-base-100 flex w-[26rem] max-w-full flex-col gap-3 rounded-xl border px-6 py-5 shadow-lg"
      >
        <div class="flex items-start gap-3">
          <span
            class="bg-error/10 text-error flex h-10 w-10 flex-none items-center justify-center rounded-lg"
          >
            <ExclamationTriangleIcon class="h-5 w-5" />
          </span>
          <div class="min-w-0 flex-1">
            <h1 class="text-base font-medium">{{ info.title }}</h1>
            <div
              v-if="activeLabel"
              class="text-base-content/60 truncate text-sm"
            >
              {{ activeLabel }}
            </div>
            <div
              v-if="info.code"
              class="text-base-content/40 truncate text-xs"
            >
              {{ info.code }}
            </div>
          </div>
        </div>

        <div class="bg-error/10 text-error rounded-lg px-3 py-2 text-xs leading-5 break-words">
          {{ info.detail }}
        </div>

        <div class="flex flex-wrap gap-2">
          <button
            v-if="!authError"
            type="button"
            class="btn btn-primary btn-sm flex-1"
            data-testid="remote-retry"
            :disabled="retrying"
            @click="retry"
          >
            <span
              v-if="retrying"
              class="loading loading-spinner loading-xs"
            ></span>
            {{ retrying ? $t('checking') : $t('retry') }}
          </button>
          <button
            v-if="authError"
            type="button"
            class="btn btn-primary btn-sm flex-1"
            data-testid="remote-relogin"
            @click="relogin"
          >
            {{ $t('remoteReLogin') }}
          </button>
          <button
            v-if="canOpenBackend"
            type="button"
            class="btn btn-sm flex-1"
            data-testid="remote-open-backend"
            @click="openBackend"
          >
            {{ $t('remoteOpenBackendSettings') }}
          </button>
        </div>

        <button
          type="button"
          class="btn btn-ghost btn-sm"
          data-testid="remote-logout"
          @click="handleLogout"
        >
          {{ $t('logout') }}
        </button>
      </div>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ExclamationTriangleIcon } from '@heroicons/vue/24/outline'
import { ROUTE_NAME } from '@/constant'
import { showConfirmDialog } from '@/helper/confirm-dialog'
import { getLabelFromBackend } from '@/helper/utils'
import { activeBackend, backendManagerView } from '@/store/setup'
import { openBackendManager } from '@/store/setup'
import {
  authError,
  configWritable,
  isRemoteMode,
  remoteError,
  session,
} from '@/assembly/runtime/state'
import { logout, startLogin } from '@/assembly/runtime/auth'
import { retryRemoteConnection } from '@/assembly/runtime/remote'
import { startBackendSession } from '@/assembly/session'

const { t } = useI18n()
const route = useRoute()
const retrying = ref(false)

const visible = computed(
  () =>
    isRemoteMode.value &&
    route.name !== ROUTE_NAME.setup &&
    backendManagerView.value === null &&
    (authError.value !== null || remoteError.value !== null),
)

const activeLabel = computed(() =>
  activeBackend.value ? getLabelFromBackend(activeBackend.value) : '',
)

const info = computed<{ title: string; detail: string; code: string }>(() => {
  const auth = authError.value
  if (auth) {
    if (auth.code === 'role_conflict') {
      return {
        title: t('remoteRoleConflict'),
        detail: t('remoteRoleConflictDetail'),
        code: auth.code,
      }
    }
    if (auth.code === 'forbidden') {
      return {
        title: t('remoteForbidden'),
        detail: t('remoteForbiddenDetail'),
        code: auth.code,
      }
    }
    if (auth.code === 'unauthenticated') {
      return {
        title: t('remoteAuthRequired'),
        detail: t('remoteAuthRequiredDetail'),
        code: auth.code,
      }
    }
    return {
      title: t('remoteConnectionError'),
      detail: auth.message || t('sessionExpired'),
      code: auth.code,
    }
  }

  const error = remoteError.value
  if (!error) return { title: t('remoteConnectionError'), detail: '', code: '' }

  const map: Record<string, { title: string; detail: string }> = {
    proxy_backend_unsupported: {
      title: t('remoteBackendUnsupported'),
      detail: t('remoteBackendUnsupportedDetail'),
    },
    proxy_not_configured: {
      title: t('remoteBackendNotConfigured'),
      detail: t('remoteBackendNotConfiguredDetail'),
    },
    proxy_token_missing: {
      title: t('remoteTokenMissing'),
      detail: t('remoteTokenMissingDetail'),
    },
    proxy_token_rejected: {
      title: t('remoteTokenRejected'),
      detail: t('remoteTokenRejectedDetail'),
    },
    proxy_upstream_unreachable: {
      title: t('remoteUpstreamUnreachable'),
      detail: t('remoteUpstreamUnreachableDetail'),
    },
    proxy_upstream_timeout: {
      title: t('remoteUpstreamTimeout'),
      detail: t('remoteUpstreamTimeoutDetail'),
    },
    zashd_unreachable: {
      title: t('remoteZashdUnreachable'),
      detail: t('remoteZashdUnreachableDetail'),
    },
    proxy_upstream_unavailable: {
      title: t('remoteUpstreamUnreachable'),
      detail: t('remoteUpstreamUnreachableDetail'),
    },
  }

  const matched = error.code ? map[error.code] : undefined
  const title = matched?.title ?? t('remoteConnectionError')
  const detail = matched?.detail ?? error.message ?? t('remoteConnectionErrorDetail')
  const code = [error.code, error.status].filter(Boolean).join(' · ')
  return { title, detail, code }
})

const canOpenBackend = computed(() => !authError.value && configWritable.value && !!session.value)

const retry = async () => {
  if (retrying.value) return
  retrying.value = true
  try {
    await retryRemoteConnection()
    await startBackendSession()
  } finally {
    retrying.value = false
  }
}

const relogin = () => {
  startLogin({ prompt: 'login' })
}

const openBackend = () => {
  openBackendManager({ mode: 'list' })
}

const handleLogout = async () => {
  const { confirmed } = await showConfirmDialog({
    title: t('logout'),
    message: t('logoutConfirm'),
  })
  if (!confirmed) return
  await logout()
}
</script>

<style scoped>
.connection-error-enter-active,
.connection-error-leave-active {
  transition: opacity 0.2s ease;
}
.connection-error-enter-from,
.connection-error-leave-to {
  opacity: 0;
}
</style>
