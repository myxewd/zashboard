import {
  browserSyncTarget,
  configReadOnly,
  isReader,
  isRemoteMode,
  session,
} from '@/assembly/runtime/state'
import { DEFAULT_SETTINGS_MENU_ORDER, SETTINGS_CATEGORIES } from '@/config/settings-items'
import { SETTINGS_MENU_KEY } from '@/constant'
import { isSettingVisible } from '@/helper/settings'
import { settingsMenuOrder } from '@/store/settings'
import { computed } from 'vue'

export const isAccountCategoryVisible = computed(() => {
  if (isRemoteMode.value) return true
  return !!browserSyncTarget.value || !!session.value
})

export const isCategoryAllowedByRuntime = (key: SETTINGS_MENU_KEY): boolean => {
  if (isRemoteMode.value) {
    if (key === SETTINGS_MENU_KEY.account) return true
    // writer + devmode=false keeps the Backend category for mihomo runtime actions;
    // reader is fully read-only so only the Account category remains.
    if (key === SETTINGS_MENU_KEY.backend) return !isReader.value
    // General/Overview/Proxies/Connections are pure dashboard config categories.
    return !configReadOnly.value
  }

  if (key === SETTINGS_MENU_KEY.account) return isAccountCategoryVisible.value
  return true
}

export const visibleSectionKeys = computed(() => {
  const order = [
    ...settingsMenuOrder.value,
    ...DEFAULT_SETTINGS_MENU_ORDER.filter((key) => !settingsMenuOrder.value.includes(key)),
  ]

  return order.filter(
    (key) =>
      SETTINGS_CATEGORIES.some((category) => category.key === key) &&
      // The Account category is always reachable in URL mode so readers can see their
      // identity and sign out even if a previous customization hid the category.
      (isSettingVisible(key) || (isRemoteMode.value && key === SETTINGS_MENU_KEY.account)) &&
      isCategoryAllowedByRuntime(key),
  )
})
