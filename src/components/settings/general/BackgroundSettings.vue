<template>
  <SettingItem
    :setting-key="k.customBackgroundURL"
    class="max-sm:flex-wrap max-sm:py-3"
  >
    <div class="setting-item-label max-sm:w-full max-sm:flex-none">
      {{ $t('customBackgroundURL') }}
    </div>
    <div class="flex min-w-0 flex-1 flex-col items-end gap-1 max-sm:items-stretch">
      <TextInput
        class="w-full sm:w-64"
        :class="validationState === 'invalid' ? 'input-error' : ''"
        v-model="draft"
        :clearable="true"
        :input-class="validationState === 'invalid' ? 'text-error' : ''"
        @focusin="handleFocus"
        @focusout="handleBlur"
      />
      <span
        v-if="validationState === 'invalid'"
        class="text-error w-full text-xs sm:text-right"
      >
        Enter a valid http(s) image URL.
      </span>
      <span
        v-else-if="validationState === 'legacy'"
        class="text-base-content/60 w-full text-xs sm:text-right"
      >
        Legacy local image (browser only). Replace it with an http(s) URL.
      </span>
    </div>
  </SettingItem>
  <SettingItem
    :setting-key="k.transparent"
    :when="!!customBackgroundURL"
    class="settings-dependent-item"
  >
    <div class="setting-item-label shrink-0">
      {{ $t('transparent') }}
    </div>
    <input
      type="range"
      min="0"
      max="100"
      v-model="dashboardTransparent"
      class="range w-48 max-w-full min-w-0"
    />
  </SettingItem>
  <SettingItem
    :setting-key="k.blurIntensity"
    :when="!!customBackgroundURL"
    class="settings-dependent-item"
  >
    <div class="setting-item-label shrink-0">
      {{ $t('blurIntensity') }}
    </div>
    <input
      type="range"
      min="0"
      max="40"
      v-model="blurIntensity"
      class="range w-48 max-w-full min-w-0"
    />
  </SettingItem>
</template>

<script setup lang="ts">
import { isHttpImageUrl } from '@/helper/image-url'
import { LOCAL_IMAGE } from '@/helper/indexeddb'
import SettingItem from '@/components/settings/SettingItem.vue'
import { GENERAL_ITEM_KEYS } from '@/config/settings-items'
import { blurIntensity, customBackgroundURL, dashboardTransparent } from '@/store/settings'
import { computed, ref, watch } from 'vue'
import TextInput from '../../common/TextInput.vue'

const k = GENERAL_ITEM_KEYS

const draft = ref(customBackgroundURL.value)
const isFocused = ref(false)

type BackgroundValidation = 'empty' | 'valid' | 'legacy' | 'invalid'

const isLegacyLocalImage = (value: string) => value.startsWith(LOCAL_IMAGE)

const validationState = computed<BackgroundValidation>(() => {
  const value = draft.value.trim()

  if (!value) return 'empty'
  if (isLegacyLocalImage(value)) return 'legacy'

  return isHttpImageUrl(value) ? 'valid' : 'invalid'
})

const commitDraft = () => {
  const value = draft.value.trim()

  if (!value) {
    if (customBackgroundURL.value !== '') customBackgroundURL.value = ''
    return
  }

  // Legacy local uploads stay untouched until the user replaces them with a URL.
  if (isLegacyLocalImage(value)) return

  if (isHttpImageUrl(value) && customBackgroundURL.value !== value) {
    customBackgroundURL.value = value
  }
}

watch(draft, commitDraft)

// Reflect changes made elsewhere (import, sync, reset) unless the user is typing.
watch(customBackgroundURL, (value) => {
  if (!isFocused.value) draft.value = value
})

const handleFocus = () => {
  isFocused.value = true
}

const handleBlur = () => {
  isFocused.value = false

  if (validationState.value === 'valid') draft.value = draft.value.trim()
  else if (validationState.value === 'empty') draft.value = ''
}
</script>
