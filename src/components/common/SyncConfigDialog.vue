<template>
  <DialogWrapper
    v-model="isOpen"
    :title="$t('syncConfigTitle')"
    box-class="max-w-lg"
    data-testid="sync-config-dialog"
  >
    <div
      class="flex flex-col gap-4 text-sm"
      data-testid="sync-config-dialog"
    >
      <p class="text-base-content/60 text-xs leading-5">{{ $t('syncConfigDesc') }}</p>

      <div class="flex flex-col gap-1">
        <label class="text-xs font-medium">{{ $t('syncConfigTarget') }}</label>
        <input
          v-model="target"
          type="url"
          class="input input-sm w-full"
          data-testid="sync-target-input"
          :placeholder="defaultTarget"
          autocomplete="off"
          spellcheck="false"
        />
        <span class="text-base-content/50 text-xs leading-5">{{ $t('syncConfigTargetHint') }}</span>
      </div>

      <div
        v-if="preview"
        class="bg-base-200/60 flex flex-col gap-1 rounded-lg p-3 text-xs leading-5"
      >
        <div class="flex justify-between gap-3">
          <span class="text-base-content/60">{{ $t('syncConfigSettingsCount') }}</span>
          <span>{{ preview.settingsCount }}</span>
        </div>
        <div class="flex justify-between gap-3">
          <span class="text-base-content/60">{{ $t('syncConfigBackends') }}</span>
          <span>{{ preview.backends.length }}</span>
        </div>
        <div class="flex justify-between gap-3">
          <span class="text-base-content/60">{{ $t('syncConfigActiveBackend') }}</span>
          <span class="truncate">{{ preview.activeLabel || '—' }}</span>
        </div>
      </div>

      <p class="text-base-content/60 text-xs leading-5">{{ $t('syncConfigScopeNote') }}</p>

      <div
        v-if="preview && hasWarnings"
        class="border-warning/40 bg-warning/10 flex flex-col gap-1 rounded-lg border p-3 text-xs leading-5"
      >
        <div
          v-if="preview.warnings.noBackend"
          data-testid="sync-warning-no-backend"
        >
          {{ $t('syncConfigWarningNoBackend') }}
        </div>
        <div
          v-if="preview.warnings.noActive"
          data-testid="sync-warning-no-active"
        >
          {{ $t('syncConfigWarningNoActive') }}
        </div>
        <div
          v-if="preview.warnings.emptyPassword"
          data-testid="sync-warning-empty-password"
        >
          {{ $t('syncConfigWarningNoPassword') }}
        </div>
        <div
          v-if="preview.warnings.dae"
          data-testid="sync-warning-dae"
        >
          {{ $t('syncConfigWarningDae') }}
        </div>
      </div>

      <div
        v-if="preview && preview.legacyImages.length"
        class="border-error/40 bg-error/10 flex flex-col gap-1 rounded-lg border p-3 text-xs leading-5"
        data-testid="sync-legacy-images"
      >
        <div class="text-error font-medium">{{ $t('syncConfigLegacyImages') }}</div>
        <div class="text-base-content/70">{{ $t('syncConfigLegacyImagesHint') }}</div>
        <ul class="list-disc pl-4">
          <li
            v-for="entry in preview.legacyImages"
            :key="entry"
          >
            {{ entry }}
          </li>
        </ul>
      </div>

      <div
        v-if="errorText"
        class="border-error/40 bg-error/10 text-error rounded-lg border p-3 text-xs leading-5 break-words"
        data-testid="sync-error"
      >
        {{ errorText }}
      </div>

      <div class="flex justify-end gap-2">
        <button
          type="button"
          class="btn btn-sm"
          data-testid="sync-cancel"
          :disabled="running"
          @click="cancel"
        >
          {{ $t('cancel') }}
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          data-testid="sync-confirm"
          :disabled="!canSubmit"
          @click="confirm"
        >
          <span
            v-if="running"
            class="loading loading-spinner loading-xs"
          ></span>
          {{ running ? $t('checking') : $t('syncConfig') }}
        </button>
      </div>
    </div>
  </DialogWrapper>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import DialogWrapper from './DialogWrapper.vue'
import {
  buildBrowserSyncPreview,
  syncBrowserConfig,
  type BrowserSyncPreview,
} from '@/assembly/runtime/sync'
import type { SyncResult } from '@/assembly/runtime/state'
import { clearPendingSyncIntent } from '@/assembly/runtime/auth'
import { getEffectiveBrowserTarget } from '@/assembly/runtime/targets'
import { normalizeApiTarget } from '@/assembly/runtime/zashd-client'

const { t } = useI18n()
const isOpen = defineModel<boolean>({ default: false })

const target = ref(getEffectiveBrowserTarget())
const defaultTarget = getEffectiveBrowserTarget()
const preview = ref<BrowserSyncPreview | null>(null)
const running = ref(false)
const result = ref<SyncResult | null>(null)

watch(
  isOpen,
  (open) => {
    if (!open) return
    target.value = getEffectiveBrowserTarget()
    preview.value = buildBrowserSyncPreview(target.value)
    result.value = null
    running.value = false
  },
  { immediate: true },
)

watch(target, () => {
  preview.value = buildBrowserSyncPreview(target.value)
})

const hasWarnings = computed(() => {
  const warnings = preview.value?.warnings
  if (!warnings) return false
  return warnings.noBackend || warnings.noActive || warnings.emptyPassword || warnings.dae
})

const canSubmit = computed(
  () => !running.value && !!preview.value && preview.value.legacyImages.length === 0,
)

const errorText = computed(() => {
  const current = result.value
  if (!current || current.ok) return ''
  switch (current.code) {
    case 'legacy_images':
      return t('syncConfigLegacyImages')
    case 'read_only':
      return t('syncConfigReadOnly')
    case 'invalid_target':
      return t('syncConfigInvalidTarget')
    case 'network_error':
    case 'timeout':
      return t('syncConfigNetwork')
    case 'conflict':
      return t('configConflict')
    case 'unauthenticated':
    case 'auth_loop':
      return t('sessionExpired')
    case 'forbidden':
    case 'role_conflict':
      return t('remoteForbidden')
    case 'remote_mode':
      return t('syncConfigFailed')
    default:
      if (current.status === 400 || current.status === 413 || current.status === 422) {
        return t('syncConfigRejected')
      }
      return t('syncConfigFailed')
  }
})

const cancel = () => {
  clearPendingSyncIntent()
  isOpen.value = false
}

const confirm = async () => {
  if (running.value) return
  const normalized = normalizeApiTarget(target.value)
  if (!normalized) {
    result.value = { ok: false, code: 'invalid_target' }
    return
  }
  target.value = normalized
  const currentPreview = buildBrowserSyncPreview(normalized)
  preview.value = currentPreview
  if (currentPreview.legacyImages.length) {
    result.value = { ok: false, code: 'legacy_images', legacyImages: currentPreview.legacyImages }
    return
  }

  running.value = true
  result.value = null
  try {
    const next = await syncBrowserConfig(normalized)
    result.value = next
    if (next.ok || next.code === 'redirecting') {
      isOpen.value = false
    }
  } finally {
    running.value = false
  }
}
</script>
