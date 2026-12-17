import { can } from '@/assembly/backend'
import { driver } from '@/assembly/driver'
import { IPV6_TEST_URL, NOT_CONNECTED, PROXY_TYPE, SPEEDTEST_MODE } from '@/constant'
import { isProxyGroup } from '@/helper'
import { showNotification } from '@/helper/notification'
import { notifyRequestError } from '@/helper/request-error'
import { i18n } from '@/i18n'
import { independentLatencyTest, IPv6test, speedtestMode, speedtestTimeout } from '@/store/settings'
import pLimit from 'p-limit'
import { fetchProxies } from './actions'
import {
  getLatencyByName,
  getNowProxyNodeName,
  getProviderNameByProxy,
  getTestUrl,
  IPv6Map,
  isLatencyTestable,
  proxyGroupList,
  proxyMap,
  recordLatency,
  speedtestUrlWithDefault,
} from './state'

const testNodeLatency = (proxyName: string, url: string, timeout: number) => {
  const providerName = getProviderNameByProxy(proxyName)

  if (providerName) {
    return driver().proxies.testProviderNode(providerName, proxyName, url, timeout)
  }

  return driver().proxies.testNode(proxyName, url, timeout)
}

const latencyTestForSingle = async (proxyName: string, url: string, timeout: number) => {
  const now = getNowProxyNodeName(proxyName)

  if (IPv6test.value) {
    try {
      IPv6Map.value[now] = (await testNodeLatency(now, IPV6_TEST_URL, 2000)) > NOT_CONNECTED
    } catch {
      IPv6Map.value[now] = false
    }
  }

  return await testNodeLatency(independentLatencyTest.value ? proxyName : now, url, timeout)
}

const getNameForNotification = (name: string, url: string) => {
  if (independentLatencyTest.value) {
    return `${name}\n@${url}`
  }

  return name
}

const normalizeDelay = (delay: unknown) => {
  if (typeof delay !== 'number' || !Number.isFinite(delay)) return undefined

  return Math.max(NOT_CONNECTED, Math.round(delay))
}

const applyLatencies = (latencies: Record<string, number>, groupName?: string) => {
  if (!latencies || typeof latencies !== 'object' || Array.isArray(latencies)) return

  for (const [name, delay] of Object.entries(latencies)) {
    if (!proxyMap.value[name]) continue

    const value = normalizeDelay(delay)

    if (value === undefined) continue

    recordLatency(name, value, groupName)
  }
}

const applyGroupLatencies = (
  proxyGroupName: string,
  members: string[],
  latencies: Record<string, number>,
) => {
  if (!latencies || typeof latencies !== 'object' || Array.isArray(latencies)) return

  const entries = Object.entries(latencies)
  const returned = new Set(entries.map(([name]) => name))
  const memberSet = new Set(members)
  const isMemberMap = entries.length
    ? entries.some(([name]) => memberSet.has(name))
    : !('delay' in latencies)

  applyLatencies(latencies, proxyGroupName)

  if (!isMemberMap) return

  for (const name of members) {
    if (returned.has(name)) continue

    const proxyNode = proxyMap.value[name]

    if (!proxyNode || proxyNode.all?.length) continue

    recordLatency(name, NOT_CONNECTED, proxyGroupName)
  }
}

export const proxyLatencyTest = async (
  proxyName: string,
  url = speedtestUrlWithDefault.value,
  timeout = speedtestTimeout.value,
  groupName?: string,
) => {
  if (!can('latencyTest')) return

  let delay: number | undefined

  try {
    delay = normalizeDelay(await latencyTestForSingle(proxyName, url, timeout))
  } catch {
    showNotification({
      content: 'testFailedTip',
      params: {
        name: getNameForNotification(proxyName, url),
      },
      type: 'alert-error',
    })
  } finally {
    await fetchProxies().catch(() => {})
  }

  if (delay !== undefined) {
    applyLatencies({ [proxyName]: delay }, groupName)
  }
}

const TIP_KEY = 'testLatencyOneByOneWithTip'
const limiter = pLimit(5)

const testLatencyOneByOneWithTip = async (
  tipName: string,
  nodes: string[],
  url = speedtestUrlWithDefault.value,
  groupName?: string,
) => {
  const total = nodes.length
  let testDone = 0
  const measured: Record<string, number> = {}

  await Promise.allSettled(
    nodes.map((name) =>
      limiter(async () => {
        try {
          const delay = normalizeDelay(
            await latencyTestForSingle(name, url, Math.min(2000, speedtestTimeout.value)),
          )

          if (delay !== undefined) {
            measured[name] = delay
            recordLatency(name, delay, groupName)
          }
        } catch {
          measured[name] = NOT_CONNECTED
          recordLatency(name, NOT_CONNECTED, groupName)
        } finally {
          testDone++
          showNotification({
            content: 'testFinishedTip',
            key: TIP_KEY + tipName,
            params: {
              name: getNameForNotification(tipName, url),
              total: total.toString(),
              number: testDone.toString(),
            },
            type: 'alert-info',
            timeout: 0,
          })
        }
      }),
    ),
  )

  await fetchProxies().catch(() => {})
  applyLatencies(measured, groupName)

  const testFailed = nodes.filter(
    (name) => getLatencyByName(name, groupName) === NOT_CONNECTED,
  ).length

  showNotification({
    content: 'testFinishedResultTip',
    key: TIP_KEY + tipName,
    params: {
      name: getNameForNotification(tipName, url),
      total: total.toString(),
      success: `${total - testFailed}`,
      failed: `${testFailed}`,
    },
    type: testFailed ? 'alert-warning' : 'alert-success',
    timeout: 3000,
  })
}

export const proxyGroupLatencyTest = async (proxyGroupName: string) => {
  if (!can('latencyTest')) return

  const proxyNode = proxyMap.value[proxyGroupName]
  const all = (proxyNode.all ?? []).filter(isLatencyTestable)
  const url = getTestUrl(proxyGroupName)

  if (
    speedtestMode.value === SPEEDTEST_MODE.DASHBOARD &&
    can('nodeLatencyTest') &&
    [PROXY_TYPE.Selector, PROXY_TYPE.LoadBalance, PROXY_TYPE.Smart].includes(
      proxyNode.type.toLowerCase() as PROXY_TYPE,
    )
  ) {
    if (proxyNode.fixed) {
      driver()
        .proxies.clearFixed(proxyGroupName)
        .catch(() => {})
    }
    return testLatencyOneByOneWithTip(proxyGroupName, all, url, proxyGroupName)
  }

  const timeout = Math.max(5000, speedtestTimeout.value)

  if (IPv6test.value) {
    try {
      const ipv6LatencyResult = await driver().proxies.testGroup(
        proxyGroupName,
        IPV6_TEST_URL,
        timeout,
      )

      all?.forEach((name) => {
        IPv6Map.value[getNowProxyNodeName(name)] = ipv6LatencyResult[name] > NOT_CONNECTED
      })
    } catch {
      all?.forEach((name) => {
        IPv6Map.value[getNowProxyNodeName(name)] = false
      })
    }
  }
  let groupLatencies: Record<string, number> | undefined

  try {
    groupLatencies = await driver().proxies.testGroup(proxyGroupName, url, timeout)
  } catch (e) {
    notifyRequestError(e)
    return
  } finally {
    await fetchProxies().catch(() => {})
  }

  applyGroupLatencies(proxyGroupName, all, groupLatencies ?? {})

  const total = all.length
  const testFailed = all.filter(
    (name) => getLatencyByName(name, proxyGroupName) === NOT_CONNECTED,
  ).length

  showNotification({
    content: 'testFinishedResultTip',
    key: TIP_KEY + proxyGroupName,
    params: {
      name: getNameForNotification(proxyGroupName, url),
      total: total.toString(),
      success: `${total - testFailed}`,
      failed: `${testFailed}`,
    },
    type: testFailed ? 'alert-warning' : 'alert-success',
    timeout: 3000,
  })
}

export const allProxiesLatencyTest = async () => {
  if (!can('latencyTest')) return

  if (independentLatencyTest.value || !can('nodeLatencyTest')) {
    const limit = pLimit(3)

    return await Promise.all(
      proxyGroupList.value.map((proxyGroupName) =>
        limit(async () => {
          await proxyGroupLatencyTest(proxyGroupName)
        }),
      ),
    )
  }

  const proxyNode = Object.keys(proxyMap.value).filter(
    (proxy) => !isProxyGroup(proxy) && isLatencyTestable(proxy),
  )

  return testLatencyOneByOneWithTip(i18n.global.t('all'), proxyNode)
}
