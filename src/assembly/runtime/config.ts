import type { Backend } from '@/types'
import {
  apiBase,
  remoteConfigured,
  remoteRevision,
  remoteUpdatedAt,
  remoteUpdatedBy,
} from './state'
import { getRuntimeConfigEntries, getRuntimeStorage, seedRemoteStorage } from './storage'
import { ZashdError, getConfigRequest, putConfigRequest } from './zashd-client'

export const CONFIG_SCHEMA_VERSION = 1

export type RemoteBackend = Backend & { hasPassword?: boolean }

export interface RemoteConfig {
  schemaVersion: number
  revision: number
  configured: boolean
  settings: Record<string, string>
  backends: RemoteBackend[]
  activeUuid: string
  updatedAt: string
  updatedBy: { sub?: string; name?: string } | null
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value)

export const parseRemoteConfig = (raw: unknown, fallbackRevision = 0): RemoteConfig => {
  if (!isRecord(raw)) {
    throw new ZashdError('invalid_config', 0, 'Invalid config response')
  }

  const schemaVersion = raw.schemaVersion
  if (schemaVersion !== undefined && typeof schemaVersion !== 'number') {
    throw new ZashdError('invalid_config', 0, 'Invalid schemaVersion')
  }

  const revision =
    typeof raw.revision === 'number' && Number.isFinite(raw.revision)
      ? raw.revision
      : fallbackRevision

  const rawSettings = raw.settings
  if (rawSettings !== undefined && !isRecord(rawSettings)) {
    throw new ZashdError('invalid_config', 0, 'Invalid settings payload')
  }

  const settings: Record<string, string> = {}
  if (isRecord(rawSettings)) {
    for (const [key, value] of Object.entries(rawSettings)) {
      if (!key.startsWith('config/') || typeof value !== 'string') {
        throw new ZashdError('invalid_config', 0, `Invalid setting ${key}`)
      }
      settings[key] = value
    }
  }

  const rawBackends = raw.backends
  if (rawBackends !== undefined && !Array.isArray(rawBackends)) {
    throw new ZashdError('invalid_config', 0, 'Invalid backends payload')
  }

  const backends: RemoteBackend[] = (Array.isArray(rawBackends) ? rawBackends : []).map((entry) => {
    if (!isRecord(entry)) {
      throw new ZashdError('invalid_config', 0, 'Invalid backend entry')
    }
    const str = (key: string) => {
      const value = entry[key]
      if (typeof value !== 'string') {
        throw new ZashdError('invalid_config', 0, `Invalid backend field ${key}`)
      }
      return value
    }
    const optionalStr = (key: string) =>
      typeof entry[key] === 'string' ? (entry[key] as string) : undefined
    const optionalBool = (key: string) =>
      typeof entry[key] === 'boolean' ? (entry[key] as boolean) : undefined

    const type = entry.type === 'dae' ? 'dae' : 'clash'
    const backend: RemoteBackend = {
      type,
      protocol: str('protocol'),
      host: str('host'),
      port: str('port'),
      secondaryPath: typeof entry.secondaryPath === 'string' ? entry.secondaryPath : '',
      password: '',
      uuid: str('uuid'),
      hasPassword: entry.hasPassword === true,
    }

    const username = optionalStr('username')
    const label = optionalStr('label')
    const disableUpgradeCore = optionalBool('disableUpgradeCore')
    const disableTunMode = optionalBool('disableTunMode')

    if (username !== undefined) backend.username = username
    if (label !== undefined) backend.label = label
    if (disableUpgradeCore !== undefined) backend.disableUpgradeCore = disableUpgradeCore
    if (disableTunMode !== undefined) backend.disableTunMode = disableTunMode

    return backend
  })

  const activeUuid = typeof raw.activeUuid === 'string' ? raw.activeUuid : ''
  const configured = backends.length > 0

  if (backends.length === 0 && activeUuid !== '') {
    throw new ZashdError('invalid_config', 0, 'activeUuid must be empty when no backends exist')
  }
  if (backends.length > 0 && !backends.some((backend) => backend.uuid === activeUuid)) {
    throw new ZashdError('invalid_config', 0, 'activeUuid does not match any backend')
  }
  const seen = new Set<string>()
  for (const backend of backends) {
    if (seen.has(backend.uuid)) {
      throw new ZashdError('invalid_config', 0, 'Duplicate backend uuid')
    }
    seen.add(backend.uuid)
  }

  const updatedByRaw = raw.updatedBy
  let updatedBy: RemoteConfig['updatedBy'] = null
  if (isRecord(updatedByRaw)) {
    updatedBy = {
      sub: typeof updatedByRaw.sub === 'string' ? updatedByRaw.sub : undefined,
      name: typeof updatedByRaw.name === 'string' ? updatedByRaw.name : undefined,
    }
  }

  return {
    schemaVersion: typeof schemaVersion === 'number' ? schemaVersion : CONFIG_SCHEMA_VERSION,
    revision,
    configured,
    settings,
    backends,
    activeUuid,
    updatedAt: typeof raw.updatedAt === 'string' ? raw.updatedAt : '',
    updatedBy,
  }
}

export const applyRemoteConfig = (config: RemoteConfig) => {
  seedRemoteStorage({
    settings: config.settings,
    backends: config.backends,
    activeUuid: config.activeUuid,
  })
  remoteRevision.value = config.revision
  remoteConfigured.value = config.configured
  remoteUpdatedAt.value = config.updatedAt
  remoteUpdatedBy.value = config.updatedBy
}

export const applyRemoteConfigMeta = (config: RemoteConfig) => {
  remoteRevision.value = config.revision
  remoteConfigured.value = config.configured
  remoteUpdatedAt.value = config.updatedAt
  remoteUpdatedBy.value = config.updatedBy
}

export const loadRemoteConfig = async (
  target: string,
  options: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<RemoteConfig> => {
  const response = await getConfigRequest(target, options.signal)
  return parseRemoteConfig(response.data, response.revision ?? 0)
}

export const writeRemoteConfig = async (
  payload: Record<string, unknown>,
  options: { csrf?: string | null; ifMatch?: number | string | null; signal?: AbortSignal } = {},
): Promise<RemoteConfig> => {
  const target = apiBase.value
  if (!target) throw new ZashdError('not_configured', 0, 'No remote API base configured')
  const response = await putConfigRequest(target, payload, options)
  const config = parseRemoteConfig(response.data, response.revision ?? 0)
  applyRemoteConfigMeta(config)
  return config
}

export const getRuntimeSettingsSnapshot = (): Record<string, string> => getRuntimeConfigEntries()

export const readRuntimeBackends = (): Backend[] => {
  const raw = getRuntimeStorage().getItem('setup/api-list')
  if (!raw) return []
  try {
    const parsed = JSON.parse(raw) as unknown
    if (!Array.isArray(parsed)) return []
    return parsed as Backend[]
  } catch {
    return []
  }
}

export const readRuntimeActiveUuid = (): string =>
  getRuntimeStorage().getItem('setup/active-uuid') ?? ''

export type PasswordMode = 'preserve' | 'set' | 'clear'

/** Strip read-only fields and apply password write-only semantics for a PUT /config payload. */
export const serializeBackendForPut = (
  backend: Backend & { hasPassword?: boolean },
  passwordMode: PasswordMode = 'preserve',
  newPassword = '',
): Record<string, unknown> => {
  const result: Record<string, unknown> = { ...backend }
  delete result.hasPassword
  delete result.password

  if (passwordMode === 'set') result.password = newPassword
  else if (passwordMode === 'clear') result.password = ''

  // Drop undefined optionals so strict server validation only sees real fields.
  for (const key of Object.keys(result)) {
    if (result[key] === undefined) delete result[key]
  }

  return result
}

export const serializeBackendsForPut = (
  backends: (Backend & { hasPassword?: boolean })[],
  passwordModes: Record<string, { mode: PasswordMode; password?: string }> = {},
): Record<string, unknown>[] =>
  backends.map((backend) => {
    const mode = passwordModes[backend.uuid] ?? { mode: 'preserve' as PasswordMode }
    return serializeBackendForPut(backend, mode.mode, mode.password ?? '')
  })

export const buildConfigPayload = (input: {
  settings?: Record<string, string>
  backends?: Record<string, unknown>[]
  activeUuid?: string
}): Record<string, unknown> => {
  const payload: Record<string, unknown> = { schemaVersion: CONFIG_SCHEMA_VERSION }
  if (input.settings !== undefined) payload.settings = input.settings
  if (input.backends !== undefined) payload.backends = input.backends
  if (input.activeUuid !== undefined) payload.activeUuid = input.activeUuid
  return payload
}
