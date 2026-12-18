<template>
  <div class="flex flex-col gap-5 text-sm">
    <SettingItem
      :setting-key="k.profile"
      class="py-1"
    >
      <div class="flex w-full flex-col gap-4">
        <div
          class="bg-base-100 border-base-content/10 flex items-center gap-3 rounded-xl border p-4"
        >
          <div
            class="bg-primary/15 text-primary flex size-12 shrink-0 items-center justify-center rounded-full text-lg font-semibold"
          >
            {{ avatarText }}
          </div>
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="truncate text-base font-semibold">{{ displayName }}</span>
              <span
                v-if="session"
                class="badge badge-sm"
                :class="roleClass"
                data-testid="account-role"
              >
                {{ roleText }}
              </span>
            </div>
            <div
              v-if="session?.user.username"
              class="text-base-content/60 truncate text-xs"
            >
              @{{ session.user.username }}
            </div>
            <div
              v-else-if="!session"
              class="text-base-content/60 text-xs"
            >
              {{ $t('notSignedIn') }}
            </div>
          </div>
        </div>

        <div
          v-if="session"
          class="settings-grid"
        >
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('displayName') }}</div>
            <div class="min-w-0 truncate">{{ session.user.name || '—' }}</div>
          </div>
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('username') }}</div>
            <div class="min-w-0 truncate">{{ session.user.username || '—' }}</div>
          </div>
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('email') }}</div>
            <div class="min-w-0 truncate">{{ session.user.email || '—' }}</div>
          </div>
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('role') }}</div>
            <div>{{ roleText }}</div>
          </div>
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('devmode') }}</div>
            <div>{{ session.devmode ? $t('devmodeOn') : $t('devmodeOff') }}</div>
          </div>
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('userId') }}</div>
            <div class="min-w-0 truncate font-mono text-xs">{{ session.user.sub || '—' }}</div>
          </div>
        </div>

        <div
          v-if="session"
          class="flex flex-col gap-2"
        >
          <div class="setting-item-label">{{ $t('groups') }}</div>
          <div class="flex flex-wrap gap-1.5">
            <span
              v-for="group in session.user.groups"
              :key="group"
              class="badge badge-outline badge-sm max-w-full truncate font-mono"
            >
              {{ group }}
            </span>
            <span
              v-if="!session.user.groups.length"
              class="text-base-content/50 text-xs"
            >
              {{ $t('noGroups') }}
            </span>
          </div>
        </div>

        <div
          v-if="readOnlyNotice"
          class="border-warning/40 bg-warning/10 rounded-lg border px-3 py-2 text-xs leading-5"
          data-testid="account-readonly-notice"
        >
          {{ readOnlyNotice }}
        </div>

        <div class="settings-grid">
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('zashdTarget') }}</div>
            <div class="min-w-0 truncate font-mono text-xs">{{ effectiveTarget }}</div>
          </div>
          <div class="setting-item">
            <div class="setting-item-label">{{ $t('zashdStatus') }}</div>
            <div class="flex items-center gap-1.5">
              <span
                class="inline-block size-2 rounded-full"
                :class="session ? 'bg-success' : 'bg-base-content/30'"
              />
              <span>{{ session ? $t('signedIn') : $t('notSignedIn') }}</span>
            </div>
          </div>
        </div>

        <div
          v-if="isBrowserMode"
          class="flex flex-col gap-2"
        >
          <label class="text-xs font-medium">{{ $t('zashdTarget') }}</label>
          <div class="flex flex-wrap items-center gap-2">
            <input
              v-model="targetInput"
              type="url"
              class="input input-sm min-w-48 flex-1"
              data-testid="account-target-input"
              :placeholder="defaultTarget"
              autocomplete="off"
              spellcheck="false"
            />
            <button
              type="button"
              class="btn btn-sm"
              data-testid="account-save-target"
              :disabled="busy"
              @click="saveTarget"
            >
              {{ $t('save') }}
            </button>
            <button
              v-if="!session"
              type="button"
              class="btn btn-primary btn-sm"
              data-testid="account-login"
              :disabled="busy"
              @click="login"
            >
              {{ $t('login') }}
            </button>
          </div>
          <span class="text-base-content/50 text-xs leading-5">{{ $t('zashdTargetHint') }}</span>
          <span
            v-if="targetMessage"
            class="text-warning text-xs"
            >{{ targetMessage }}</span
          >
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <button
            v-if="isBrowserMode"
            type="button"
            class="btn btn-sm"
            data-testid="account-open-sync"
            @click="openSyncDialog"
          >
            {{ $t('syncConfig') }}
          </button>
          <button
            v-if="session"
            type="button"
            class="btn btn-error btn-soft btn-sm"
            data-testid="account-logout"
            :disabled="busy"
            @click="handleLogout"
          >
            {{ $t('logout') }}
          </button>
          <button
            v-else-if="isRemoteMode"
            type="button"
            class="btn btn-primary btn-sm"
            @click="relogin"
          >
            {{ $t('login') }}
          </button>
        </div>
      </div>
    </SettingItem>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingItem from '@/components/settings/SettingItem.vue'
import { ACCOUNT_ITEM_KEYS } from '@/config/settings-items'
import { showConfirmDialog } from '@/helper/confirm-dialog'
import { showNotification } from '@/helper/notification'
import {
  apiBase,
  browserSyncTarget,
  isAuthenticated,
  isReader,
  isRemoteMode,
  session,
  sessionTarget,
  syncDialogOpen,
} from '@/assembly/runtime/state'
import { logout, refreshSession, startLogin } from '@/assembly/runtime/auth'
import {
  getDefaultSyncTarget,
  getEffectiveBrowserTarget,
  saveSyncTarget,
} from '@/assembly/runtime/targets'
import { normalizeApiTarget } from '@/assembly/runtime/zashd-client'
import { configReadOnly } from '@/assembly/runtime/state'

const { t } = useI18n()
const k = ACCOUNT_ITEM_KEYS

const isBrowserMode = computed(() => !isRemoteMode.value)
const defaultTarget = getDefaultSyncTarget()
const targetInput = ref(getEffectiveBrowserTarget())
const busy = ref(false)
const targetMessage = ref('')

watch(
  () => [sessionTarget.value, browserSyncTarget.value, isRemoteMode.value] as const,
  () => {
    if (isRemoteMode.value) return
    const next = getEffectiveBrowserTarget()
    targetInput.value = next
  },
  { immediate: true },
)

const displayName = computed(() => {
  const user = session.value?.user
  return user?.name || user?.username || user?.email || t('notSignedIn')
})

const avatarText = computed(() => {
  const name = displayName.value.trim()
  if (!isAuthenticated.value) return '?'
  return (name[0] ?? '?').toUpperCase()
})

const roleText = computed(() => {
  if (!session.value) return t('notSignedIn')
  return session.value.role === 'writer' ? t('roleWriter') : t('roleReader')
})

const roleClass = computed(() =>
  session.value?.role === 'writer' ? 'badge-success' : 'badge-warning',
)

const effectiveTarget = computed(
  () =>
    apiBase.value ?? sessionTarget.value ?? (isRemoteMode.value ? '' : getEffectiveBrowserTarget()),
)

const readOnlyNotice = computed(() => {
  if (!isRemoteMode.value || !configReadOnly.value) return ''
  return isReader.value ? t('readOnlyUser') : t('readOnlyConfig')
})

const openSyncDialog = () => {
  syncDialogOpen.value = true
}

const saveTarget = async () => {
  const normalized = normalizeApiTarget(targetInput.value)
  targetMessage.value = ''
  if (!normalized) {
    targetMessage.value = t('syncConfigInvalidTarget')
    return
  }
  saveSyncTarget(normalized)
  targetInput.value = normalized
  busy.value = true
  try {
    const result = await refreshSession(normalized)
    if (result && !result.ok) {
      targetMessage.value =
        result.reason === 'unauthorized'
          ? t('notSignedIn')
          : result.code === 'role_conflict'
            ? t('remoteRoleConflict')
            : t('remoteForbidden')
    } else if (result?.ok) {
      showNotification({ content: 'syncConfigTargetSaved', type: 'alert-success' })
    }
  } catch {
    targetMessage.value = t('syncConfigNetwork')
  } finally {
    busy.value = false
  }
}

const login = () => {
  const normalized = normalizeApiTarget(targetInput.value)
  targetMessage.value = ''
  if (!normalized) {
    targetMessage.value = t('syncConfigInvalidTarget')
    return
  }
  saveSyncTarget(normalized)
  startLogin({ target: normalized })
}

const relogin = () => {
  startLogin({ prompt: 'login' })
}

const handleLogout = async () => {
  const { confirmed } = await showConfirmDialog({
    title: t('logout'),
    message: t('logoutConfirm'),
  })
  if (!confirmed) return
  busy.value = true
  try {
    const { redirected } = await logout()
    if (!redirected) {
      showNotification({ content: 'signedOut', type: 'alert-success' })
    }
  } finally {
    busy.value = false
  }
}
</script>
