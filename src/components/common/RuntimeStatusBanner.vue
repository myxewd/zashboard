<template>
  <div
    v-if="show"
    class="pointer-events-none fixed inset-x-0 top-0 z-[99990] flex flex-col items-center gap-2 px-3 pt-2"
  >
    <div
      v-if="configReadOnly"
      data-testid="readonly-banner"
      class="border-warning/40 bg-base-100/95 text-base-content pointer-events-auto flex max-w-2xl items-center gap-2 rounded-xl border px-3 py-1.5 text-xs shadow-lg backdrop-blur"
      role="status"
    >
      <span class="bg-warning inline-block size-2 shrink-0 rounded-full" />
      <span>{{ isReader ? $t('readOnlyBannerReader') : $t('readOnlyBannerConfig') }}</span>
    </div>

    <div
      v-if="conflict"
      data-testid="autosave-conflict"
      class="border-error/40 bg-base-100/95 pointer-events-auto flex max-w-2xl items-center gap-2 rounded-xl border px-3 py-1.5 text-xs shadow-lg backdrop-blur"
      role="alert"
    >
      <span class="text-error">{{ $t('configConflict') }}</span>
      <button
        type="button"
        class="btn btn-xs"
        @click="reload"
      >
        {{ $t('refresh') }}
      </button>
    </div>

    <div
      v-else-if="saveError"
      data-testid="autosave-error"
      class="border-error/40 bg-base-100/95 pointer-events-auto flex max-w-2xl items-center gap-2 rounded-xl border px-3 py-1.5 text-xs shadow-lg backdrop-blur"
      role="alert"
    >
      <span class="text-error">{{ saveErrorText }}</span>
      <button
        type="button"
        class="btn btn-xs"
        :disabled="retrying"
        @click="retry"
      >
        {{ retrying ? $t('checking') : $t('retry') }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { autoSaveState, configReadOnly, isReader, isRemoteMode } from '@/assembly/runtime/state'
import { handleConfigConflictReload, retryAutoSave } from '@/assembly/runtime/autosave'

const { t } = useI18n()
const retrying = ref(false)

const conflict = computed(() => isRemoteMode.value && autoSaveState.value.status === 'conflict')
const saveError = computed(() => isRemoteMode.value && autoSaveState.value.status === 'error')
const saveErrorText = computed(() => {
  const status = autoSaveState.value.statusCode ?? 0
  if (status === 400 || status === 413 || status === 422) return t('configSaveRejected')
  return t('configSaveFailed')
})
const show = computed(() => configReadOnly.value || conflict.value || saveError.value)

const reload = () => handleConfigConflictReload()

const retry = async () => {
  if (retrying.value) return
  retrying.value = true
  try {
    await retryAutoSave()
  } finally {
    retrying.value = false
  }
}
</script>
