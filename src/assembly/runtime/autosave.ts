import { handleForbiddenError, redirectToLogin } from './auth'
import { buildConfigPayload, getRuntimeSettingsSnapshot, writeRemoteConfig } from './config'
import {
  apiBase,
  autoSaveState,
  bootPhase,
  configWritable,
  isRemoteMode,
  pushRuntimeNotice,
  remoteRevision,
  session,
} from './state'
import { setConfigWriteListener } from './storage'
import { ZashdError } from './zashd-client'

const DEBOUNCE_MS = 500
const RETRY_DELAYS = [2000, 5000, 10000, 15000]
const MAX_RETRY_DELAY = 15000

let queue: Promise<unknown> = Promise.resolve()
let timer: number | undefined
let retryTimer: number | undefined
let retryAttempt = 0
let dirty = false
let conflict = false
let suspended = true
let enabled = false
let lastError: unknown = null

const enqueue = <T>(task: () => Promise<T>): Promise<T> => {
  const next = queue.then(task, task)
  queue = next.then(
    () => undefined,
    () => undefined,
  )
  return next
}

const clearTimer = () => {
  if (timer !== undefined) {
    window.clearTimeout(timer)
    timer = undefined
  }
}

const clearRetryTimer = () => {
  if (retryTimer !== undefined) {
    window.clearTimeout(retryTimer)
    retryTimer = undefined
  }
}

const canAutoSave = () => isRemoteMode.value && configWritable.value && enabled && !conflict

const schedule = (delay = DEBOUNCE_MS) => {
  if (!canAutoSave()) return
  clearTimer()
  timer = window.setTimeout(() => {
    timer = undefined
    void enqueue(performSave)
  }, delay)
}

const scheduleRetry = () => {
  if (!canAutoSave()) return
  clearRetryTimer()
  const delay = RETRY_DELAYS[Math.min(retryAttempt, RETRY_DELAYS.length - 1)] ?? MAX_RETRY_DELAY
  retryAttempt += 1
  retryTimer = window.setTimeout(() => {
    retryTimer = undefined
    if (!canAutoSave()) return
    void enqueue(performSave)
  }, delay)
}

const markError = (error: unknown) => {
  lastError = error
  if (error instanceof ZashdError) {
    autoSaveState.value = {
      status: 'error',
      code: error.code,
      statusCode: error.status,
      message: error.message,
    }
  } else {
    autoSaveState.value = { status: 'error', code: 'network_error', message: String(error) }
  }
}

const performSave = async (): Promise<boolean> => {
  if (!isRemoteMode.value) return true
  if (!dirty) return true
  if (!configWritable.value) {
    dirty = false
    lastError = null
    autoSaveState.value = { status: 'idle' }
    return false
  }
  if (conflict) return false

  const target = apiBase.value
  if (!target) return false

  const settings = getRuntimeSettingsSnapshot()
  const currentSession = session.value
  dirty = false
  lastError = null
  autoSaveState.value = { status: 'saving' }

  try {
    await writeRemoteConfig(buildConfigPayload({ settings }), {
      csrf: currentSession?.csrfToken,
      ifMatch: remoteRevision.value,
    })
    retryAttempt = 0
    clearRetryTimer()
    autoSaveState.value = { status: 'saved' }

    if (dirty) schedule(DEBOUNCE_MS)
    return true
  } catch (error) {
    if (error instanceof ZashdError) {
      if (error.status === 401) {
        dirty = true
        markError(error)
        redirectToLogin({ target, returnTo: window.location.href })
        return false
      }
      if (error.status === 403) {
        dirty = true
        markError(error)
        await handleForbiddenError(error, target)
        if (error.code === 'read_only' || error.code === 'csrf_failed') {
          // For csrf_failed, refreshSession has a fresh token; retry once via the queue.
          if (error.code === 'csrf_failed' && configWritable.value) {
            dirty = true
            schedule(0)
          }
        }
        return false
      }
      if (error.status === 409) {
        conflict = true
        dirty = true
        markError(error)
        autoSaveState.value = {
          status: 'conflict',
          code: error.code,
          statusCode: 409,
          message: error.message,
        }
        pushRuntimeNotice('configConflict', { type: 'alert-warning', timeout: 0 })
        return false
      }
      if (error.status >= 500 || error.code === 'network_error' || error.code === 'timeout') {
        dirty = true
        markError(error)
        pushRuntimeNotice('configSaveFailed', { type: 'alert-error' })
        scheduleRetry()
        return false
      }
      dirty = true
      markError(error)
      pushRuntimeNotice('configSaveRejected', { type: 'alert-error' })
      return false
    }

    dirty = true
    markError(error)
    pushRuntimeNotice('configSaveFailed', { type: 'alert-error' })
    scheduleRetry()
    return false
  }
}

const onConfigWritten = () => {
  if (bootPhase.value || suspended) return
  if (!canAutoSave()) return
  dirty = true
  if (autoSaveState.value.status !== 'error' && autoSaveState.value.status !== 'conflict') {
    autoSaveState.value = { status: 'pending' }
  }
  clearRetryTimer()
  schedule(DEBOUNCE_MS)
}

setConfigWriteListener(onConfigWritten)

/** Enable auto-save after the app shell has mounted (so boot/migration writes are suppressed). */
export const activateAutoSave = () => {
  suspended = false
  enabled = isRemoteMode.value
}

/** Shared serial queue: flush pending settings saves, then run an exclusive config write. */
export const runExclusiveConfigWrite = async <T>(task: () => Promise<T>): Promise<T> => {
  return enqueue(async () => {
    clearTimer()
    if (dirty && configWritable.value && !conflict) {
      const saved = await performSave()
      if (!saved) {
        throw lastError instanceof Error ? lastError : new Error('auto-save failed')
      }
    }
    clearTimer()
    return task()
  })
}

/** Flush pending auto-save writes. Returns false when the last attempt failed/conflicted. */
export const flushAutoSave = async (): Promise<boolean> => {
  clearTimer()
  await enqueue(async () => {
    if (dirty && configWritable.value && !conflict) {
      await performSave()
    }
  })
  return !dirty || (!conflict && autoSaveState.value.status !== 'error')
}

export const retryAutoSave = async (): Promise<boolean> => {
  if (!isRemoteMode.value || conflict || !configWritable.value) return false
  clearRetryTimer()
  retryAttempt = 0
  dirty = true
  await enqueue(performSave)
  return !dirty && !conflict && autoSaveState.value.status !== 'error'
}

export const resetAutoSave = () => {
  clearTimer()
  clearRetryTimer()
  dirty = false
  conflict = false
  retryAttempt = 0
  lastError = null
  autoSaveState.value = { status: 'idle' }
}

export const hasAutoSaveConflict = () => conflict

export const handleConfigConflictReload = () => {
  window.location.reload()
}
