import { computed, ref } from 'vue'

export type TruthMode = 'browser' | 'remote'
export type ZashdRole = 'writer' | 'reader'

export interface ZashdUser {
  sub: string
  name?: string
  username?: string
  email?: string
  groups: string[]
}

export interface ZashdCapabilities {
  writeConfig: boolean
  writeMihomo: boolean
}

export interface ZashdSession {
  user: ZashdUser
  role: ZashdRole
  csrfToken: string
  devmode: boolean
  capabilities: ZashdCapabilities
}

export interface RemoteErrorState {
  kind: 'proxy' | 'unsupported' | 'network' | 'auth'
  code?: string
  status?: number
  message?: string
}

export interface AuthErrorState {
  code: 'role_conflict' | 'forbidden' | 'unauthenticated' | 'csrf_failed' | string
  message?: string
}

export interface RuntimeNotice {
  id: number
  content: string
  params?: Record<string, string>
  type?: 'alert-warning' | 'alert-success' | 'alert-error' | 'alert-info'
  timeout?: number
}

export interface AutoSaveState {
  status: 'idle' | 'pending' | 'saving' | 'saved' | 'error' | 'conflict'
  code?: string
  statusCode?: number
  message?: string
}

export interface SyncResult {
  ok: boolean
  target?: string
  revision?: number
  code?: string
  status?: number
  message?: string
  legacyImages?: string[]
}

export const truthMode = ref<TruthMode>('browser')
/** Normalized absolute truth URL (no trailing slash) in remote mode. */
export const apiBase = ref<string | null>(null)
export const bootPhase = ref(true)
export const remoteConfigured = ref(false)
export const remoteRevision = ref(0)
export const remoteUpdatedAt = ref('')
export const remoteUpdatedBy = ref<{ sub?: string; name?: string } | null>(null)

/** Session for the active zashd target (remote truth URL in URL mode, saved target in browser mode). */
export const session = ref<ZashdSession | null>(null)
/** API base the current session belongs to. */
export const sessionTarget = ref<string | null>(null)
export const authError = ref<AuthErrorState | null>(null)
export const remoteError = ref<RemoteErrorState | null>(null)
export const autoSaveState = ref<AutoSaveState>({ status: 'idle' })
export const lastSyncResult = ref<SyncResult | null>(null)

/** Saved browser-mode zashd sync target (local-only preference), mirrored reactively. */
export const browserSyncTarget = ref<string | null>(null)
export const syncDialogOpen = ref(false)

let noticeSeq = 0
export const runtimeNotices = ref<RuntimeNotice[]>([])

export const pushRuntimeNotice = (
  content: string,
  options: Omit<RuntimeNotice, 'id' | 'content'> = {},
) => {
  runtimeNotices.value = [...runtimeNotices.value, { id: ++noticeSeq, content, ...options }]
}

export const consumeRuntimeNotices = () => {
  const notices = runtimeNotices.value
  // Only replace the ref when there is something to consume: the App watcher calls this
  // and assigning a fresh array on every call would re-trigger the watcher forever.
  if (notices.length > 0) runtimeNotices.value = []
  return notices
}

export const isRemoteMode = computed(() => truthMode.value === 'remote')
export const isBrowserMode = computed(() => truthMode.value === 'browser')
export const role = computed<ZashdRole | null>(() => session.value?.role ?? null)
export const devmode = computed(() => session.value?.devmode === true)
export const isAuthenticated = computed(() => session.value !== null)

export const writeConfigCapability = computed(() => {
  const current = session.value
  if (!current) return false
  return current.capabilities.writeConfig === true
})
export const writeMihomoCapability = computed(() => {
  const current = session.value
  if (!current) return false
  return current.capabilities.writeMihomo === true
})

/** URL mode applies zashd role/devmode gating; browser mode keeps local editability. */
export const configWritable = computed(() =>
  isRemoteMode.value ? writeConfigCapability.value : true,
)
export const mihomoWritable = computed(() =>
  isRemoteMode.value ? writeMihomoCapability.value : true,
)
export const configReadOnly = computed(() => isRemoteMode.value && !configWritable.value)
export const mihomoReadOnly = computed(() => isRemoteMode.value && !mihomoWritable.value)
export const isReader = computed(() => isRemoteMode.value && role.value === 'reader')

export const remoteClashBase = computed(() =>
  isRemoteMode.value && apiBase.value ? `${apiBase.value}/clash` : null,
)

export const clearRemoteError = () => {
  if (remoteError.value) remoteError.value = null
}

export const setRemoteError = (error: RemoteErrorState) => {
  remoteError.value = error
}

export const clearAuthError = () => {
  if (authError.value) authError.value = null
}

export const isSameOrigin = (target: string | null | undefined) => {
  if (!target || typeof window === 'undefined') return false
  try {
    return new URL(target, window.location.origin).origin === window.location.origin
  } catch {
    return false
  }
}
