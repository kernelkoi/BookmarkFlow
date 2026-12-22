import { ref } from 'vue'
import { api } from '../api'
import type { InsightsStatus } from '../api/types'

const insightsEnabled = ref<boolean | null>(null)
const schemaVersion = ref<number | null>(null)
let inflight: Promise<boolean> | null = null
let statusSeq = 0

export function useInsightsStatus(
  fetcher: () => Promise<InsightsStatus> = () => api.insights.status(),
) {
  function ensureInsightsStatus(force = false): Promise<boolean> {
    if (!force && insightsEnabled.value !== null) {
      return Promise.resolve(insightsEnabled.value)
    }
    if (!force && inflight) {
      return inflight
    }
    const seq = ++statusSeq
    const request = fetcher()
      .then((status) => {
        if (seq !== statusSeq) return Boolean(insightsEnabled.value)
        insightsEnabled.value = Boolean(status.enabled)
        schemaVersion.value = status.schema_version ?? null
        return insightsEnabled.value
      })
      .catch(() => {
        if (seq !== statusSeq) return Boolean(insightsEnabled.value)
        insightsEnabled.value = false
        schemaVersion.value = null
        return false
      })
      .finally(() => {
        if (inflight === request) inflight = null
      })
    inflight = request
    return request
  }

  return {
    insightsEnabled,
    schemaVersion,
    ensureInsightsStatus,
  }
}

export function resetInsightsStatus(): void {
  statusSeq += 1
  insightsEnabled.value = null
  schemaVersion.value = null
  inflight = null
}
