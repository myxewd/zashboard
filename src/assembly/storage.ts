import { isRemoteMode } from '@/assembly/runtime/state'
import { can } from './backend'
import { driver } from './driver'
import { coreReady } from './version'

export const getSyncedSettings = async () => {
  if (isRemoteMode.value) return Promise.reject<Record<string, unknown>>('unsupported')

  await coreReady()

  if (!can('syncSettings')) return Promise.reject<Record<string, unknown>>('unsupported')

  return driver().system.getStorage()
}

export const setSyncedSettings = async (value: Record<string, string>) => {
  if (isRemoteMode.value) return undefined

  await coreReady()

  return can('syncSettings') ? driver().system.setStorage(value) : undefined
}

export const deleteSyncedSettings = async () => {
  if (isRemoteMode.value) return undefined

  await coreReady()

  return can('syncSettings') ? driver().system.deleteStorage() : undefined
}
