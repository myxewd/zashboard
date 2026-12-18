<template>
  <div class="flex flex-col gap-3 text-sm">
    <template v-if="view?.mode === 'list'">
      <div
        v-if="!canWrite"
        class="border-warning/40 bg-warning/10 rounded-lg border px-3 py-2 text-xs leading-5"
        data-testid="remote-backend-readonly"
      >
        {{ $t('remoteBackendReadOnly') }}
      </div>

      <div
        v-if="activeDae"
        class="border-warning/40 bg-warning/10 rounded-lg border px-3 py-2 text-xs leading-5"
        data-testid="remote-dae-active-notice"
      >
        {{ $t('remoteBackendDaeUnsupported') }}
      </div>

      <div
        v-if="!backendList.length"
        class="text-base-content/50 py-6 text-center text-sm"
      >
        {{ $t('noBackendYet') }}
      </div>

      <div
        v-else
        class="-mr-2 flex max-h-[50dvh] flex-col gap-1 overflow-y-auto pr-2"
      >
        <div
          v-for="backend in backendList"
          :key="backend.uuid"
          class="group hover:bg-base-200 flex items-center gap-1 rounded-lg pr-1 transition-colors"
          :class="backend.uuid === activeUuid ? 'bg-primary/10' : ''"
        >
          <button
            type="button"
            class="flex min-w-0 flex-1 items-center gap-2 py-2 pl-2 text-left disabled:cursor-default"
            :disabled="!canSwitch(backend)"
            :data-testid="`remote-backend-switch-${backend.uuid}`"
            @click="switchTo(backend)"
          >
            <BackendStatusDot
              :status="stateOf(backend.uuid).status"
              :show-latency="false"
            />
            <span class="flex min-w-0 flex-1 flex-col">
              <span class="flex min-w-0 items-center gap-1.5">
                <span class="truncate">{{ getLabelFromBackend(backend) }}</span>
                <span
                  v-if="backend.type === 'dae'"
                  class="badge badge-warning badge-xs shrink-0"
                >
                  {{ $t('remoteBackendDaeUnsupportedTag') }}
                </span>
                <span
                  v-if="backend.uuid === activeUuid"
                  class="badge badge-primary badge-xs shrink-0"
                >
                  {{ $t('active') }}
                </span>
              </span>
              <span class="text-base-content/50 flex min-w-0 items-center gap-1.5 text-xs">
                <span class="truncate">{{ getHostFromBackend(backend) }}</span>
                <span
                  v-if="!backend.hasPassword"
                  class="text-warning shrink-0"
                  >· {{ $t('remoteBackendNoToken') }}</span
                >
              </span>
            </span>
          </button>
          <button
            v-if="canWrite && backend.type !== 'dae'"
            type="button"
            class="btn btn-circle btn-ghost btn-xs text-base-content/40 hover:text-base-content"
            :aria-label="$t('editBackend')"
            :data-testid="`remote-backend-edit-${backend.uuid}`"
            :disabled="busy"
            @click="openEdit(backend.uuid)"
          >
            <PencilSquareIcon class="h-4 w-4" />
          </button>
          <button
            v-if="canWrite"
            type="button"
            class="btn btn-circle btn-ghost btn-xs text-base-content/40 hover:text-error"
            :aria-label="$t('delete')"
            :data-testid="`remote-backend-delete-${backend.uuid}`"
            :disabled="busy"
            @click="removeBackendRemote(backend)"
          >
            <TrashIcon class="h-4 w-4" />
          </button>
        </div>
      </div>

      <button
        v-if="canWrite"
        type="button"
        class="btn btn-primary btn-sm w-full"
        data-testid="remote-add-backend"
        :disabled="busy"
        @click="openCreate"
      >
        <PlusIcon class="h-4 w-4" />
        {{ $t('addBackend') }}
      </button>
    </template>

    <div
      v-else-if="form"
      class="flex flex-col gap-3"
    >
      <p class="text-base-content/60 text-xs leading-5">
        {{ $t('remoteBackendFormHint') }}
      </p>

      <div class="flex gap-2">
        <div class="flex w-24 flex-none flex-col gap-1">
          <label class="text-xs">{{ $t('protocol') }}</label>
          <SelectInput
            v-model="form.protocol"
            class="select select-sm w-full"
            :options="protocolOptions"
          />
        </div>
        <div class="flex min-w-0 flex-1 flex-col gap-1">
          <label class="text-xs">{{ $t('host') }}</label>
          <TextInput
            v-model="form.host"
            class="w-full"
            placeholder="127.0.0.1"
            data-testid="remote-backend-host"
          />
        </div>
        <div class="flex w-20 flex-none flex-col gap-1">
          <label class="text-xs">{{ $t('port') }}</label>
          <TextInput
            v-model="form.port"
            class="w-full"
            placeholder="9090"
            data-testid="remote-backend-port"
          />
        </div>
      </div>

      <div class="flex flex-col gap-1">
        <label class="text-xs">{{ $t('secondaryPath') }} ({{ $t('optional') }})</label>
        <TextInput
          v-model="form.secondaryPath"
          class="w-full"
          data-testid="remote-backend-path"
        />
      </div>

      <div class="flex flex-col gap-1">
        <label class="text-xs">{{ $t('label') }}</label>
        <TextInput
          v-model="form.label"
          class="w-full"
          data-testid="remote-backend-label"
        />
      </div>

      <div class="flex flex-col gap-1">
        <label class="text-xs">{{
          editingBackend?.hasPassword ? $t('remoteBackendChangeToken') : $t('token')
        }}</label>
        <input
          v-model="form.password"
          type="password"
          class="input input-sm w-full"
          autocomplete="new-password"
          data-testid="remote-backend-token"
          :disabled="form.clearPassword"
          :placeholder="
            editingBackend?.hasPassword ? $t('remoteBackendKeepTokenPlaceholder') : $t('token')
          "
        />
        <div
          v-if="editingBackend?.hasPassword"
          class="text-base-content/60 text-xs leading-5"
        >
          {{ $t('remoteBackendHasToken') }}
        </div>
        <label
          v-if="editingBackend"
          class="mt-1 flex items-center gap-2 text-xs"
        >
          <input
            v-model="form.clearPassword"
            type="checkbox"
            class="checkbox checkbox-xs"
            data-testid="remote-backend-clear-token"
          />
          <span>{{ $t('remoteBackendClearToken') }}</span>
          <span class="text-base-content/50">{{ $t('remoteBackendKeepTokenHint') }}</span>
        </label>
        <div
          v-if="!editingBackend && !form.password"
          class="text-warning text-xs leading-5"
          data-testid="remote-backend-empty-token-warning"
        >
          {{ $t('remoteBackendNewTokenWarning') }}
        </div>
        <div
          v-if="editingBackend"
          class="text-base-content/50 text-xs leading-5"
        >
          {{ $t('remoteBackendTokenWriteOnlyHint') }}
        </div>
      </div>

      <div
        v-if="formError"
        class="border-error/40 bg-error/10 text-error rounded-lg border px-3 py-2 text-xs leading-5 break-words"
        data-testid="remote-backend-error"
      >
        {{ formError }}
      </div>

      <div class="flex justify-end gap-2">
        <button
          type="button"
          class="btn btn-sm"
          data-testid="remote-backend-cancel"
          :disabled="busy"
          @click="cancel"
        >
          {{ $t('cancel') }}
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          data-testid="remote-backend-save"
          :disabled="busy || !canWrite || !canSubmitForm"
          @click="save"
        >
          <span
            v-if="busy"
            class="loading loading-spinner loading-xs"
          ></span>
          {{ busy ? $t('checking') : $t('save') }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { v4 as uuid } from 'uuid'
import { PencilSquareIcon, PlusIcon, TrashIcon } from '@heroicons/vue/24/outline'
import BackendStatusDot from '@/components/common/BackendStatusDot.vue'
import SelectInput, { type SelectOption } from '@/components/common/SelectInput.vue'
import TextInput from '@/components/common/TextInput.vue'
import { useBackendListProbe } from '@/composables/use-backend-list-probe'
import { showNotification } from '@/helper/notification'
import { getHostFromBackend, getLabelFromBackend } from '@/helper/utils'
import { activeUuid, backendList, backendManagerView, openBackendManager } from '@/store/setup'
import {
  apiBase,
  clearRemoteError,
  configWritable,
  remoteRevision,
  session,
} from '@/assembly/runtime/state'
import {
  buildConfigPayload,
  serializeBackendsForPut,
  writeRemoteConfig,
  type PasswordMode,
} from '@/assembly/runtime/config'
import { runExclusiveConfigWrite } from '@/assembly/runtime/autosave'
import { handleForbiddenError, redirectToLogin, refreshSession } from '@/assembly/runtime/auth'
import { classifyControlError } from '@/assembly/runtime/remote'
import { ZashdError } from '@/assembly/runtime/zashd-client'
import type { Backend } from '@/types'

const { t } = useI18n()

const view = computed(() => backendManagerView.value)
const isListVisible = computed(() => view.value?.mode === 'list')
const { stateOf } = useBackendListProbe(isListVisible)

const canWrite = computed(() => configWritable.value)
const busy = ref(false)
const formError = ref('')
const editingUuid = ref<string | null>(null)

interface RemoteForm {
  protocol: string
  host: string
  port: string
  secondaryPath: string
  label: string
  password: string
  clearPassword: boolean
}

const form = ref<RemoteForm | null>(null)

const protocolOptions: SelectOption<string>[] = [
  { value: 'http', label: 'HTTP' },
  { value: 'https', label: 'HTTPS' },
]

const editingBackend = computed(() => {
  if (!editingUuid.value) return null
  return backendList.value.find((backend) => backend.uuid === editingUuid.value) ?? null
})

const activeDae = computed(() => {
  const active = backendList.value.find((backend) => backend.uuid === activeUuid.value)
  return active?.type === 'dae'
})

const canSubmitForm = computed(() => {
  if (!form.value) return false
  if (editingBackend.value?.type === 'dae') return false
  return !!form.value.host.trim() && !!form.value.port.trim()
})

const canSwitch = (backend: Backend) =>
  canWrite.value && backend.type !== 'dae' && backend.uuid !== activeUuid.value && !busy.value

const resetForm = () => {
  form.value = null
  editingUuid.value = null
  formError.value = ''
}

const openCreate = () => {
  editingUuid.value = null
  formError.value = ''
  form.value = {
    protocol: 'http',
    host: '127.0.0.1',
    port: '9090',
    secondaryPath: '',
    label: '',
    password: '',
    clearPassword: false,
  }
  openBackendManager({ mode: 'create' })
}

const openEdit = (uuid: string) => {
  const backend = backendList.value.find((item) => item.uuid === uuid)
  if (!backend || backend.type === 'dae') return
  editingUuid.value = uuid
  formError.value = ''
  form.value = {
    protocol: backend.protocol || 'http',
    host: backend.host || '',
    port: backend.port || '',
    secondaryPath: backend.secondaryPath || '',
    label: backend.label || '',
    password: '',
    clearPassword: false,
  }
  openBackendManager({ mode: 'edit', uuid })
}

const cancel = () => {
  resetForm()
  openBackendManager({ mode: 'list' })
}

watch(
  view,
  (current) => {
    if (!current || current.mode === 'list') {
      resetForm()
      return
    }
    if (current.mode === 'create') {
      editingUuid.value = null
      if (!form.value) {
        form.value = {
          protocol: 'http',
          host: '127.0.0.1',
          port: '9090',
          secondaryPath: '',
          label: '',
          password: '',
          clearPassword: false,
        }
      }
      return
    }

    const backend = backendList.value.find((item) => item.uuid === current.uuid)
    if (!backend || backend.type === 'dae') {
      resetForm()
      openBackendManager({ mode: 'list' })
      return
    }
    editingUuid.value = current.uuid
    form.value = {
      protocol: backend.protocol || 'http',
      host: backend.host || '',
      port: backend.port || '',
      secondaryPath: backend.secondaryPath || '',
      label: backend.label || '',
      password: '',
      clearPassword: false,
    }
  },
  { immediate: true },
)

const passwordModes = (targetUuid: string, mode: PasswordMode, password = '') => ({
  [targetUuid]: { mode, password },
})

const handleWriteError = async (error: unknown, inline: boolean) => {
  const info = classifyControlError(error)
  const target = apiBase.value ?? undefined

  if (info.kind === 'unauthenticated') {
    redirectToLogin({ target, returnTo: window.location.href })
    return
  }
  if (info.kind === 'read_only') {
    await refreshSession(target)
    showNotification({ content: 'readOnlyActionDenied', type: 'alert-warning' })
    if (inline) formError.value = t('readOnlyActionDenied')
    return
  }
  if (info.kind === 'forbidden' || info.kind === 'csrf_failed') {
    if (error instanceof ZashdError) await handleForbiddenError(error, target)
    if (info.kind === 'csrf_failed') {
      showNotification({ content: 'sessionExpired', type: 'alert-warning' })
    } else {
      showNotification({ content: 'remoteForbidden', type: 'alert-error' })
    }
    return
  }
  if (info.kind === 'conflict') {
    showNotification({ content: 'configConflict', type: 'alert-warning', timeout: 0 })
    if (inline) formError.value = t('configConflict')
    window.setTimeout(() => window.location.reload(), 1200)
    return
  }
  if (info.kind === 'network') {
    if (inline) formError.value = t('syncConfigNetwork')
    else showNotification({ content: 'syncConfigNetwork', type: 'alert-error' })
    return
  }
  if (info.status === 400 || info.status === 413 || info.status === 422) {
    const message = `${t('syncConfigRejected')} (${info.status})`
    if (inline) formError.value = message
    else showNotification({ content: 'syncConfigRejected', type: 'alert-error' })
    return
  }
  if (inline) formError.value = t('remoteBackendWriteFailed')
  else showNotification({ content: 'remoteBackendWriteFailed', type: 'alert-error' })
}

const runWrite = async (task: () => Promise<void>, inline: boolean): Promise<boolean> => {
  if (busy.value) return false
  busy.value = true
  formError.value = ''
  try {
    await runExclusiveConfigWrite(task)
    return true
  } catch (error) {
    await handleWriteError(error, inline)
    return false
  } finally {
    busy.value = false
  }
}

const switchTo = async (backend: Backend) => {
  if (!canSwitch(backend)) return
  clearRemoteError()
  const ok = await runWrite(async () => {
    await writeRemoteConfig(buildConfigPayload({ activeUuid: backend.uuid }), {
      csrf: session.value?.csrfToken,
      ifMatch: remoteRevision.value,
    })
  }, false)
  if (ok) window.location.reload()
}

const save = async () => {
  if (!form.value || busy.value || !canSubmitForm.value) return
  const current = form.value
  const existing = editingBackend.value

  if (existing) {
    const updated: Backend & { hasPassword?: boolean } = {
      ...existing,
      protocol: current.protocol,
      host: current.host.trim(),
      port: current.port.trim(),
      secondaryPath: current.secondaryPath,
      label: current.label,
    }
    const mode: PasswordMode = current.clearPassword
      ? 'clear'
      : current.password
        ? 'set'
        : 'preserve'
    const modes = passwordModes(existing.uuid, mode, current.password)
    const backends = backendList.value.map((backend) =>
      backend.uuid === existing.uuid ? updated : backend,
    )
    const ok = await runWrite(async () => {
      await writeRemoteConfig(
        buildConfigPayload({
          backends: serializeBackendsForPut(backends, modes),
          activeUuid: activeUuid.value,
        }),
        {
          csrf: session.value?.csrfToken,
          ifMatch: remoteRevision.value,
        },
      )
    }, true)
    if (ok) window.location.reload()
    return
  }

  const newUuid = uuid()
  const newBackend: Backend & { hasPassword?: boolean } = {
    type: 'clash',
    protocol: current.protocol,
    host: current.host.trim(),
    port: current.port.trim(),
    secondaryPath: current.secondaryPath,
    password: '',
    uuid: newUuid,
    label: current.label,
    hasPassword: false,
  }
  const backends: (Backend & { hasPassword?: boolean })[] = [...backendList.value, newBackend]
  const modes = passwordModes(newUuid, 'set', current.password)
  const ok = await runWrite(async () => {
    await writeRemoteConfig(
      buildConfigPayload({
        backends: serializeBackendsForPut(backends, modes),
        activeUuid: newUuid,
      }),
      {
        csrf: session.value?.csrfToken,
        ifMatch: remoteRevision.value,
      },
    )
  }, true)
  if (ok) window.location.reload()
}

const removeBackendRemote = async (backend: Backend) => {
  if (!canWrite.value || busy.value) return
  const remaining = backendList.value.filter((item) => item.uuid !== backend.uuid)
  let nextActive = activeUuid.value
  if (backend.uuid === activeUuid.value) {
    const nextClash = remaining.find((item) => item.type !== 'dae')
    nextActive = nextClash?.uuid ?? remaining[0]?.uuid ?? ''
  }
  if (nextActive && !remaining.some((item) => item.uuid === nextActive)) {
    nextActive = remaining[0]?.uuid ?? ''
  }
  const ok = await runWrite(async () => {
    await writeRemoteConfig(
      buildConfigPayload({
        backends: serializeBackendsForPut(remaining, {}),
        activeUuid: nextActive,
      }),
      {
        csrf: session.value?.csrfToken,
        ifMatch: remoteRevision.value,
      },
    )
  }, false)
  if (ok) window.location.reload()
}

const handleEnter = () => {
  if (view.value?.mode === 'list') return
  if (canSubmitForm.value) void save()
}

defineExpose({ handleEnter })
</script>
