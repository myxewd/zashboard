<template>
  <DialogWrapper
    v-model="dialogVisible"
    :title="$t('customIcon')"
  >
    <div class="flex flex-col gap-2 overflow-hidden text-sm">
      <div
        class="border-base-300 mt-2 flex items-center gap-3 rounded-lg border-2 border-dashed p-3 transition-colors"
      >
        <div
          class="bg-base-200 flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-md"
        >
          <ProxyIcon
            v-if="isNewIconValid"
            :icon="resolvedNewIcon"
            :size="32"
            :margin="0"
          />
          <PhotoIcon
            v-else
            class="h-5 w-5 opacity-40"
          />
        </div>
        <div class="flex min-w-0 flex-1 flex-col gap-1">
          <TextInput
            v-model="newIconReflect.name"
            class="max-w-42"
            :placeholder="$t('groupName')"
            :menus="
              proxyGroupList.filter((group) => !iconReflectList.some((item) => item.name === group))
            "
            @keydown.enter="() => addIconReflect()"
            @click.stop
          />
          <TextInput
            v-model="newIconReflect.icon"
            class="w-full"
            :class="isNewIconInvalid ? 'input-error' : ''"
            placeholder="Icon URL"
            :clearable="true"
            @keydown.enter="() => addIconReflect()"
            @click.stop
          />
          <span
            v-if="isNewIconInvalid"
            class="text-error text-xs"
          >
            Enter a valid http(s) image URL.
          </span>
        </div>
        <button
          class="btn btn-sm btn-circle"
          :disabled="!canAddIcon"
          @click.stop="() => addIconReflect()"
        >
          <PlusIcon class="h-4 w-4 shrink-0" />
        </button>
      </div>
      <div class="grid flex-1 grid-cols-1 gap-2">
        <template v-if="dialogVisible">
          <div
            v-for="iconReflect in iconReflectList"
            :key="iconReflect.uuid"
            class="border-base-300 flex items-center gap-2 rounded-lg border p-2 transition-colors"
          >
            <div
              class="bg-base-200 flex h-10 w-10 shrink-0 items-center justify-center overflow-hidden rounded-md"
            >
              <ProxyIcon
                v-if="iconReflect.icon"
                :icon="resolvedIcon(iconReflect.icon)"
                :size="28"
                :margin="0"
              />
              <PhotoIcon
                v-else
                class="h-5 w-5 opacity-30"
              />
            </div>
            <div class="flex min-w-0 flex-1 flex-col gap-1">
              <TextInput
                v-model="iconReflect.name"
                class="max-w-42"
                :placeholder="$t('groupName')"
              />
              <TextInput
                class="w-full"
                :class="getRowError(iconReflect) ? 'input-error' : ''"
                :model-value="getIconDraft(iconReflect)"
                placeholder="Icon URL"
                :clearable="true"
                @update:model-value="updateIconDraft(iconReflect, $event)"
              />
              <span
                v-if="getRowError(iconReflect)"
                class="text-error text-xs"
              >
                {{ getRowError(iconReflect) }}
              </span>
              <span
                v-else-if="isLegacyDataIcon(iconReflect.icon)"
                class="text-base-content/60 text-xs"
              >
                Legacy embedded icon (browser only). Enter an http(s) URL to replace it.
              </span>
            </div>
            <button
              class="btn btn-sm btn-circle"
              @click="removeIconReflect(iconReflect.uuid)"
            >
              <TrashIcon class="h-4 w-4 shrink-0" />
            </button>
          </div>
        </template>
      </div>
    </div>
  </DialogWrapper>

  <SettingItem :setting-key="PROXIES_ITEM_KEYS.icon">
    <div class="setting-item-label">
      {{ $t('customIcon') }}
      <template v-if="iconReflectList.length"> ({{ iconReflectList.length }}) </template>
    </div>
    <button
      class="btn btn-sm"
      @click="dialogVisible = true"
    >
      <PencilSquareIcon class="h-4 w-4" />
    </button>
  </SettingItem>
</template>

<script setup lang="ts">
import { proxyGroupList } from '@/assembly/proxies'
import ProxyIcon from '@/components/proxies/ProxyIcon.vue'
import SettingItem from '@/components/settings/SettingItem.vue'
import { PROXIES_ITEM_KEYS } from '@/config/settings-items'
import { isHttpImageUrl, resolveImageUrl } from '@/helper/image-url'
import { iconReflectList } from '@/store/settings'
import { PencilSquareIcon, PhotoIcon, PlusIcon, TrashIcon } from '@heroicons/vue/24/outline'
import { useSessionStorage } from '@vueuse/core'
import { v4 as uuid } from 'uuid'
import { computed, reactive, watch } from 'vue'
import DialogWrapper from '../../common/DialogWrapper.vue'
import TextInput from '../../common/TextInput.vue'

type IconReflect = { icon: string; name: string; uuid: string }

const dialogVisible = useSessionStorage('cache/icon-dialog-visible', false)
const newIconReflect = reactive({
  name: '',
  icon: '',
})

const iconDrafts = reactive<Record<string, string>>({})

const isLegacyDataIcon = (icon: string) => /^data:/i.test(icon.trim())

const resolvedIcon = (icon: string) => resolveImageUrl(icon.trim())
const resolvedNewIcon = computed(() => resolveImageUrl(newIconReflect.icon.trim()))

const isNewIconValid = computed(() => isHttpImageUrl(newIconReflect.icon))
const isNewIconInvalid = computed(
  () => newIconReflect.icon.trim().length > 0 && !isNewIconValid.value,
)
const canAddIcon = computed(() => !!newIconReflect.name && isNewIconValid.value)

const getIconDraft = (item: IconReflect) => {
  const draft = iconDrafts[item.uuid]

  if (draft !== undefined) return draft

  // Legacy embedded icons are previewed but not exposed as an editable URL.
  return isLegacyDataIcon(item.icon) ? '' : item.icon
}

const getRowError = (item: IconReflect) => {
  const value = getIconDraft(item).trim()

  if (!value || isHttpImageUrl(value)) return ''

  return 'Enter a valid http(s) image URL.'
}

const updateIconDraft = (item: IconReflect, value: string | undefined) => {
  const next = value ?? ''
  iconDrafts[item.uuid] = next
  const trimmed = next.trim()

  if (!trimmed) {
    // Keep a legacy icon until the user replaces it; other rows can be cleared.
    if (!isLegacyDataIcon(item.icon)) item.icon = ''
    return
  }

  if (isHttpImageUrl(trimmed)) {
    item.icon = trimmed
  }
}

const resetNewIconReflect = () => {
  newIconReflect.name = ''
  newIconReflect.icon = ''
}

const addIconReflect = (keepDialogOpen = true) => {
  const icon = newIconReflect.icon.trim()

  if (!newIconReflect.name || !isHttpImageUrl(icon)) return

  dialogVisible.value = keepDialogOpen
  iconReflectList.value.push({ ...newIconReflect, icon, uuid: uuid() })
  resetNewIconReflect()
}

const removeIconReflect = (uuid: string) => {
  const index = iconReflectList.value.findIndex((item) => item.uuid === uuid)

  if (index === -1) return

  delete iconDrafts[uuid]
  iconReflectList.value.splice(index, 1)
}

watch(dialogVisible, (visible, wasVisible) => {
  if (!visible && wasVisible) {
    addIconReflect(false)
    resetNewIconReflect()

    // Discard unsaved/invalid URL drafts so reopening shows the stored icons.
    for (const key of Object.keys(iconDrafts)) delete iconDrafts[key]
  }
})
</script>
