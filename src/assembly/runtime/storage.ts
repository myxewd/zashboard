import type { StorageLike } from '@vueuse/core'
import { bootPhase, configWritable, isRemoteMode } from './state'

export const DURABLE_CONFIG_PREFIX = 'config/'
export const SETUP_PREFIX = 'setup/'

class MemoryStorage implements StorageLike {
  private readonly map = new Map<string, string>()

  getItem(key: string): string | null {
    return this.map.has(key) ? (this.map.get(key) as string) : null
  }

  setItem(key: string, value: string): void {
    if (isRemoteMode.value) {
      if (key.startsWith(SETUP_PREFIX)) {
        // Backend instances and activeUuid are changed only through the control-plane flow.
        return
      }

      if (key.startsWith(DURABLE_CONFIG_PREFIX) && !configWritable.value) {
        return
      }

      const next = String(value)

      if (this.map.get(key) === next) return

      this.map.set(key, next)

      if (key.startsWith(DURABLE_CONFIG_PREFIX)) {
        notifyConfigWritten(key)
      }
      return
    }

    this.map.set(key, String(value))
  }

  removeItem(key: string): void {
    if (isRemoteMode.value) {
      if (key.startsWith(SETUP_PREFIX)) return
      if (key.startsWith(DURABLE_CONFIG_PREFIX) && !configWritable.value) return
      if (!this.map.has(key)) return

      this.map.delete(key)

      if (key.startsWith(DURABLE_CONFIG_PREFIX)) {
        notifyConfigWritten(key)
      }
      return
    }

    this.map.delete(key)
  }

  clear(): void {
    this.map.clear()
  }

  keys(): string[] {
    return Array.from(this.map.keys())
  }

  entries(): [string, string][] {
    return Array.from(this.map.entries())
  }

  rawSet(key: string, value: string): void {
    this.map.set(key, value)
  }

  rawEntries(): [string, string][] {
    return Array.from(this.map.entries())
  }
}

const memoryStorage = new MemoryStorage()
let currentStorage: StorageLike | null = null
let configWriteListener: ((key: string) => void) | null = null

export const setConfigWriteListener = (listener: ((key: string) => void) | null) => {
  configWriteListener = listener
}

const notifyConfigWritten = (key: string) => {
  if (bootPhase.value || !isRemoteMode.value) return
  configWriteListener?.(key)
}

export const setRuntimeStorage = (storage: StorageLike) => {
  currentStorage = storage
}

export const getRuntimeStorage = (): StorageLike => {
  if (currentStorage) return currentStorage
  if (typeof window !== 'undefined') return window.localStorage
  return memoryStorage
}

export const useMemoryRuntimeStorage = () => {
  currentStorage = memoryStorage
  return memoryStorage
}

export const useBrowserRuntimeStorage = () => {
  currentStorage = window.localStorage
  return window.localStorage
}

export const isMemoryRuntimeStorage = () => currentStorage === memoryStorage

export const listRuntimeKeys = (): string[] => {
  const storage = getRuntimeStorage()
  if (storage === memoryStorage) return memoryStorage.keys()
  if (typeof window !== 'undefined' && storage === window.localStorage) {
    return Object.keys(window.localStorage)
  }
  return Object.keys(storage)
}

export const getRuntimeConfigEntries = (): Record<string, string> => {
  const storage = getRuntimeStorage()
  const result: Record<string, string> = {}

  if (storage === memoryStorage) {
    for (const [key, value] of memoryStorage.entries()) {
      if (key.startsWith(DURABLE_CONFIG_PREFIX)) result[key] = value
    }
    return result
  }

  for (const key of listRuntimeKeys()) {
    if (!key.startsWith(DURABLE_CONFIG_PREFIX)) continue
    const value = storage.getItem(key)
    if (value !== null) result[key] = value
  }

  return result
}

/**
 * Replace remote in-memory storage with the server snapshot. Used only during boot;
 * bypasses the role guard and never triggers auto-save.
 */
export const seedRemoteStorage = (input: {
  settings: Record<string, string>
  backends: unknown[]
  activeUuid: string
}) => {
  currentStorage = memoryStorage
  memoryStorage.clear()

  for (const [key, value] of Object.entries(input.settings)) {
    if (!key.startsWith(DURABLE_CONFIG_PREFIX)) continue
    if (typeof value !== 'string') continue
    memoryStorage.rawSet(key, value)
  }

  memoryStorage.rawSet('setup/api-list', JSON.stringify(input.backends))
  memoryStorage.rawSet('setup/active-uuid', input.activeUuid)
}

export const clearMemoryRuntimeStorage = () => {
  memoryStorage.clear()
}

export const getRuntimeStorageSnapshot = () => memoryStorage.rawEntries()
