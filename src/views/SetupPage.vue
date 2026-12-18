<template>
  <div
    class="bg-base-200/50 h-full w-full items-center justify-center overflow-auto sm:flex"
    @keydown.enter="handleEnter"
  >
    <div
      v-if="!isRemoteMode"
      class="absolute top-4 right-4 max-sm:hidden"
    >
      <DashboardSettings />
    </div>
    <div
      v-if="!isRemoteMode || configWritable"
      class="absolute right-4 bottom-4 max-sm:hidden"
    >
      <LanguageSelect />
    </div>

    <div
      class="border-base-border bg-base-100 mx-auto flex w-96 max-w-[90%] flex-col gap-3 rounded-xl border px-6 py-5 shadow-none max-sm:my-4"
    >
      <template v-if="isRemoteMode">
        <h1 class="mb-1 text-lg">{{ $t('setup') }}</h1>
        <p class="text-base-content/60 text-xs leading-5">{{ $t('remoteSetupIntro') }}</p>

        <div
          v-if="session"
          class="bg-base-200/60 flex items-center gap-2 rounded-lg p-2.5 text-xs"
          data-testid="remote-setup-account"
        >
          <div
            class="bg-primary/15 text-primary flex size-8 shrink-0 items-center justify-center rounded-full text-sm font-semibold"
          >
            {{ accountInitial }}
          </div>
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5">
              <span class="truncate font-medium">{{ accountName }}</span>
              <span
                class="badge badge-xs"
                :class="session.role === 'writer' ? 'badge-success' : 'badge-warning'"
              >
                {{ session.role === 'writer' ? $t('roleWriter') : $t('roleReader') }}
              </span>
            </div>
            <div class="text-base-content/50 truncate font-mono">{{ apiBase }}</div>
          </div>
        </div>

        <div
          v-if="remoteUnsupported"
          class="border-error/40 bg-error/10 text-error rounded-lg border px-3 py-2 text-xs leading-5"
          data-testid="remote-setup-unsupported"
        >
          {{ $t('remoteBackendUnsupportedDetail') }}
        </div>

        <div
          v-if="!configWritable"
          class="border-warning/40 bg-warning/10 rounded-lg border px-3 py-2 text-xs leading-5"
          data-testid="remote-setup-readonly"
        >
          {{ isReader ? $t('remoteSetupReadOnlyReader') : $t('remoteSetupReadOnly') }}
        </div>

        <template v-if="configWritable">
          <div class="flex gap-2">
            <div class="flex w-24 flex-none flex-col gap-1">
              <label class="text-xs">{{ $t('protocol') }}</label>
              <SelectInput
                v-model="remoteForm.protocol"
                class="select select-sm w-full"
                :options="remoteProtocolOptions"
              />
            </div>
            <div class="flex min-w-0 flex-1 flex-col gap-1">
              <label class="text-xs">{{ $t('host') }}</label>
              <TextInput
                v-model="remoteForm.host"
                class="w-full"
                placeholder="127.0.0.1"
                data-testid="remote-setup-host"
              />
            </div>
            <div class="flex w-20 flex-none flex-col gap-1">
              <label class="text-xs">{{ $t('port') }}</label>
              <TextInput
                v-model="remoteForm.port"
                class="w-full"
                placeholder="9090"
                data-testid="remote-setup-port"
              />
            </div>
          </div>
          <p class="text-base-content/50 text-xs leading-5">{{ $t('remoteSetupHostHint') }}</p>

          <div class="flex flex-col gap-1">
            <label class="text-xs">{{ $t('secondaryPath') }} ({{ $t('optional') }})</label>
            <TextInput
              v-model="remoteForm.secondaryPath"
              class="w-full"
              data-testid="remote-setup-path"
            />
          </div>
          <div class="flex flex-col gap-1">
            <label class="text-xs">{{ $t('label') }}</label>
            <TextInput
              v-model="remoteForm.label"
              class="w-full"
              data-testid="remote-setup-label"
            />
          </div>
          <div class="flex flex-col gap-1">
            <label class="text-xs">{{ $t('token') }}</label>
            <input
              v-model="remoteForm.password"
              type="password"
              class="input input-sm w-full"
              autocomplete="new-password"
              data-testid="remote-setup-token"
              :placeholder="savedUuid ? $t('remoteBackendKeepTokenPlaceholder') : $t('token')"
            />
            <p class="text-base-content/50 text-xs leading-5">{{ $t('remoteSetupTokenHint') }}</p>
            <p
              v-if="!savedUuid && !remoteForm.password"
              class="text-warning text-xs leading-5"
              data-testid="remote-setup-token-required"
            >
              {{ $t('remoteSetupTokenRequired') }}
            </p>
          </div>

          <div
            v-if="setupError"
            class="border-error/40 bg-error/10 text-error rounded-lg border px-3 py-2 text-xs leading-5 break-words"
            data-testid="remote-setup-error"
          >
            {{ setupError }}
          </div>

          <button
            type="button"
            class="btn btn-primary btn-sm w-full"
            data-testid="remote-setup-submit"
            :disabled="!canSubmitRemote || isSubmitting"
            @click="handleRemoteSubmit"
          >
            <span
              v-if="isSubmitting"
              class="loading loading-spinner loading-xs"
            ></span>
            {{ isSubmitting ? $t('backendConnecting') : $t('submit') }}
          </button>

          <button
            v-if="savedUuid && setupSaved"
            type="button"
            class="btn btn-ghost btn-sm w-full"
            data-testid="remote-setup-enter-anyway"
            @click="enterPanelAnyway"
          >
            {{ $t('remoteSetupStillEnter') }}
          </button>
        </template>

        <div class="mt-1 flex flex-wrap items-center gap-2">
          <button
            type="button"
            class="btn btn-error btn-soft btn-sm flex-1"
            data-testid="remote-setup-logout"
            :disabled="isSubmitting"
            @click="handleLogout"
          >
            {{ $t('logout') }}
          </button>
        </div>
      </template>

      <template v-else>
        <h1 class="mb-1 text-lg">{{ $t('setup') }}</h1>

        <BackendForm v-model="form" />

        <ReachabilityIndicator
          class="min-h-5"
          :status="reachability.status.value"
          :latency="reachability.latency.value"
          :message="reachability.message.value"
          @retry="reachability.retry"
        />

        <button
          class="btn btn-primary btn-sm w-full"
          :disabled="!canSubmit"
          @click="handleSubmit(form)"
        >
          <span
            v-if="isSubmitting"
            class="loading loading-spinner loading-xs"
          ></span>
          {{ isSubmitting ? $t('backendConnecting') : $t('submit') }}
        </button>

        <button
          v-if="backendList.length"
          class="btn btn-ghost btn-sm w-full"
          @click="openBackendManager()"
        >
          {{ $t('manageBackends') }}
        </button>

        <div class="mt-4 sm:hidden">
          <LanguageSelect />
        </div>
        <div class="absolute top-2 right-2 sm:hidden">
          <DashboardSettings />
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { probeBackend } from '@/assembly/probe'
import DashboardSettings from '@/components/common/DashboardSettings.vue'
import ReachabilityIndicator from '@/components/common/ReachabilityIndicator.vue'
import BackendForm from '@/components/settings/backend/BackendForm.vue'
import LanguageSelect from '@/components/settings/general/LanguageSelect.vue'
import SelectInput, { type SelectOption } from '@/components/common/SelectInput.vue'
import TextInput from '@/components/common/TextInput.vue'
import { ROUTE_NAME } from '@/constant'
import { syncSettingsFromCore } from '@/helper/auto-import-settings'
import { useBackendReachability } from '@/composables/use-backend-reachability'
import { describeProbeFailure } from '@/helper/connectivity'
import { showNotification } from '@/helper/notification'
import { showConfirmDialog } from '@/helper/confirm-dialog'
import { getBackendFromUrl, getBackendProbeUrl, getOriginBackend } from '@/helper/utils'
import router from '@/router'
import { activeUuid, addBackend, backendList, openBackendManager } from '@/store/setup'
import {
  apiBase,
  configWritable,
  isReader,
  isRemoteMode,
  remoteRevision,
  session,
} from '@/assembly/runtime/state'
import {
  buildConfigPayload,
  getRuntimeSettingsSnapshot,
  serializeBackendForPut,
  writeRemoteConfig,
} from '@/assembly/runtime/config'
import { runExclusiveConfigWrite } from '@/assembly/runtime/autosave'
import { handleForbiddenError, logout, redirectToLogin } from '@/assembly/runtime/auth'
import { classifyControlError } from '@/assembly/runtime/remote'
import { ZashdError, probeClashVersionRequest } from '@/assembly/runtime/zashd-client'
import type { Backend, BackendType } from '@/types'
import { v4 as uuidv4 } from 'uuid'
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

type SetupForm = Omit<Backend, 'uuid'>

const { t } = useI18n()
const isRemote = isRemoteMode.value

const defaultForm: SetupForm = {
  type: 'clash' as BackendType,
  protocol: 'http',
  host: '127.0.0.1',
  port: '9090',
  secondaryPath: '',
  password: '',
  label: '',
}

const urlBackend = !isRemote ? getBackendFromUrl() : null
const originBackend =
  !isRemote && !urlBackend && backendList.value.length === 0 ? getOriginBackend() : null
const form = ref<SetupForm>({ ...(originBackend ?? defaultForm) })

const reachability = useBackendReachability(form)

const isSubmitting = ref(false)
const canSubmit = computed(() => reachability.status.value === 'online' && !isSubmitting.value)

let detectController: AbortController | null = null

// --- browser mode ---
const login = async (backend: SetupForm) => {
  addBackend(backend)
  await router.push({ name: ROUTE_NAME.proxies })

  try {
    await syncSettingsFromCore()
  } catch (error) {
    console.error('Failed to sync settings after login:', error)
  }
}

const handleSubmit = async (setupForm: SetupForm) => {
  if (isRemote) return

  const { protocol, host, port } = setupForm

  if (!protocol || !host || !port) return
  if (isSubmitting.value) return

  detectController?.abort()

  if (
    window.location.protocol === 'https:' &&
    protocol === 'http' &&
    !['::1', '0.0.0.0', '127.0.0.1', 'localhost'].includes(host)
  ) {
    showNotification({ content: 'protocolTips' })
  }

  isSubmitting.value = true

  try {
    const result = await probeBackend({ uuid: '', ...setupForm }, undefined, undefined, true)

    if (!result.ok) {
      if (result.kind !== 'unauthorized' && setupForm === form.value) {
        reachability.retry()
      } else {
        showNotification({
          content: await describeProbeFailure(result, getBackendProbeUrl(setupForm)),
          type: 'alert-error',
        })
      }
      return
    }

    await login(setupForm)
  } finally {
    isSubmitting.value = false
  }
}

const detectBackend = async (candidates: SetupForm[], signal: AbortSignal) => {
  const probes = candidates.map((candidate) =>
    probeBackend({ uuid: '', ...candidate }, undefined, signal, true),
  )

  for (const [index, probe] of probes.entries()) {
    const result = await probe

    if (result.ok || result.kind === 'unauthorized') {
      return { backend: candidates[index], ok: result.ok }
    }
  }

  return null
}

const autoDetect = async (candidates: SetupForm[]) => {
  const controller = new AbortController()
  const stopOnEdit = watch(form, () => controller.abort(), { deep: true })

  detectController = controller

  const detected = await detectBackend(candidates, controller.signal)

  stopOnEdit()
  if (controller.signal.aborted) return
  controller.abort()

  form.value = { ...(detected?.backend ?? defaultForm) }
  if (detected?.ok) await login(detected.backend)
}

if (!isRemote) {
  if (urlBackend) {
    handleSubmit(urlBackend)
  } else if (backendList.value.length === 0) {
    autoDetect(originBackend ? [originBackend, defaultForm] : [defaultForm])
  }
}

// --- URL (remote truth) mode: zashd-side initial setup ---
interface RemoteSetupForm {
  protocol: string
  host: string
  port: string
  secondaryPath: string
  label: string
  password: string
}

const remoteProtocolOptions: SelectOption<string>[] = [
  { value: 'http', label: 'HTTP' },
  { value: 'https', label: 'HTTPS' },
]

const remoteForm = reactive<RemoteSetupForm>({
  protocol: 'http',
  host: '127.0.0.1',
  port: '9090',
  secondaryPath: '',
  label: '',
  password: '',
})

const savedUuid = ref<string | null>(null)
const setupSaved = ref(false)
const setupError = ref('')

const remoteUnsupported = computed(
  () => backendList.value.find((backend) => backend.uuid === activeUuid.value)?.type === 'dae',
)

const canSubmitRemote = computed(() => {
  if (!configWritable.value) return false
  if (!remoteForm.host.trim() || !remoteForm.port.trim()) return false
  if (!savedUuid.value && !remoteForm.password) return false
  return true
})

const accountName = computed(
  () =>
    session.value?.user.name ||
    session.value?.user.username ||
    session.value?.user.email ||
    t('signedIn'),
)
const accountInitial = computed(() => (accountName.value.trim()[0] ?? '?').toUpperCase())

const handleEnter = () => {
  if (isRemote) {
    if (canSubmitRemote.value) void handleRemoteSubmit()
    return
  }
  void handleSubmit(form.value)
}

const setSetupError = (key: string) => {
  setupError.value = t(key)
}

const handleRemoteControlError = async (error: unknown, target: string) => {
  const info = classifyControlError(error)
  if (info.kind === 'unauthenticated') {
    const redirected = redirectToLogin({ target, returnTo: window.location.href })
    if (!redirected) setSetupError('sessionExpired')
    return
  }
  if (info.kind === 'read_only') {
    if (error instanceof ZashdError) await handleForbiddenError(error, target)
    setSetupError('remoteSetupReadOnly')
    return
  }
  if (info.kind === 'forbidden' || info.kind === 'csrf_failed') {
    if (error instanceof ZashdError) await handleForbiddenError(error, target)
    setSetupError(info.kind === 'csrf_failed' ? 'sessionExpired' : 'remoteForbidden')
    return
  }
  if (info.kind === 'conflict') {
    setSetupError('configConflict')
    // Another client initialized/updated the config: reload so boot can pick up the
    // latest revision (panel or setup, depending on what is now configured).
    window.setTimeout(() => window.location.reload(), 1200)
    return
  }
  if (info.kind === 'network') {
    setSetupError('syncConfigNetwork')
    return
  }
  if (info.status === 400 || info.status === 413 || info.status === 422) {
    setSetupError('remoteSetupInvalidConfig')
    return
  }
  setSetupError('remoteSetupFailed')
}

const mapProbeError = (error: ZashdError): string => {
  switch (error.code) {
    case 'proxy_token_missing':
      return t('remoteTokenMissingDetail')
    case 'proxy_token_rejected':
      return t('remoteTokenRejectedDetail')
    case 'proxy_not_configured':
      return t('remoteBackendNotConfiguredDetail')
    case 'proxy_backend_unsupported':
      return t('remoteBackendUnsupportedDetail')
    case 'proxy_upstream_unreachable':
      return t('remoteUpstreamUnreachableDetail')
    case 'proxy_upstream_timeout':
      return t('remoteUpstreamTimeoutDetail')
    default:
      return error.message || t('remoteConnectionErrorDetail')
  }
}

const handleRemoteSubmit = async () => {
  if (!isRemote || !configWritable.value || isSubmitting.value || !canSubmitRemote.value) return
  const target = apiBase.value
  if (!target) return

  isSubmitting.value = true
  setupError.value = ''

  try {
    const uuid = savedUuid.value ?? uuidv4()
    const backend: Backend & { hasPassword?: boolean } = {
      uuid,
      type: 'clash',
      protocol: remoteForm.protocol,
      host: remoteForm.host.trim(),
      port: remoteForm.port.trim(),
      secondaryPath: remoteForm.secondaryPath,
      label: remoteForm.label,
      password: '',
      hasPassword: false,
    }

    // First save always writes the token; retries after a failed probe keep the saved
    // token when the field is left blank, and overwrite it when a new value is entered.
    const mode = savedUuid.value && remoteForm.password === '' ? 'preserve' : 'set'
    const serialized = serializeBackendForPut(backend, mode, remoteForm.password)
    const settings = getRuntimeSettingsSnapshot()

    try {
      await runExclusiveConfigWrite(async () => {
        await writeRemoteConfig(
          buildConfigPayload({
            settings,
            backends: [serialized],
            activeUuid: uuid,
          }),
          {
            csrf: session.value?.csrfToken,
            ifMatch: remoteRevision.value,
          },
        )
      })
    } catch (error) {
      await handleRemoteControlError(error, target)
      return
    }

    savedUuid.value = uuid
    setupSaved.value = true

    // Validate the saved config through the zashd mihomo proxy.
    try {
      await probeClashVersionRequest(target, { timeoutMs: 8000 })
      window.location.reload()
    } catch (error) {
      if (error instanceof ZashdError) {
        if (error.status === 401) {
          const redirected = redirectToLogin({ target, returnTo: window.location.href })
          if (!redirected) setSetupError('sessionExpired')
          return
        }
        if (error.status === 403) {
          await handleForbiddenError(error, target)
          setSetupError('remoteForbidden')
          return
        }
        const code = error.code || ''
        const remoteDetail = mapProbeError(error)
        setupError.value = remoteDetail
        // Keep the remote error layer in sync for the "still enter" case.
        if (error.status === 502 || error.status === 503 || error.status === 504) {
          const { setRemoteError } = await import('@/assembly/runtime/state')
          setRemoteError({
            kind:
              code === 'proxy_backend_unsupported' || code === 'proxy_not_configured'
                ? 'unsupported'
                : error.status === 503
                  ? 'proxy'
                  : 'network',
            code: code || `http_${error.status}`,
            status: error.status,
            message: error.message,
          })
        }
      } else {
        setSetupError('remoteSetupFailed')
      }
    }
  } finally {
    isSubmitting.value = false
  }
}

const enterPanelAnyway = () => {
  window.location.reload()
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
