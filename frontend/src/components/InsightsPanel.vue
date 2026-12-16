<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import type {
  KnowledgeCardView,
  MonitorEventView,
  MonitorTaskView,
  PageStatusView,
} from '../api/types'
import { reportError } from '../utils/ui'

const props = defineProps<{ resourceId: number }>()

const enabled = ref(false)
const loading = ref(false)
const busy = ref(false)
const pageStatus = ref<PageStatusView | null>(null)
const cards = ref<KnowledgeCardView[]>([])
const monitor = ref<MonitorTaskView | null>(null)
const events = ref<MonitorEventView[]>([])
const monitorKeyword = ref('')
let loadSeq = 0

function formatUnix(ts: number | null): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function healthTagType(state: string): 'success' | 'warning' | 'danger' | 'info' {
  if (state === 'healthy') return 'success'
  if (state === 'rate_limited' || state === 'timeout' || state === 'not_found') return 'warning'
  if (state === 'suspected_dead' || state === 'access_denied' || state === 'error') return 'danger'
  return 'info'
}

async function loadAll(resourceId: number): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  try {
    const status = await api.insights.status()
    if (seq !== loadSeq) return
    enabled.value = status.enabled
    if (!status.enabled) {
      pageStatus.value = null
      cards.value = []
      monitor.value = null
      events.value = []
      return
    }
    const [page, cardList, monitorList] = await Promise.all([
      api.insights.getPage(resourceId),
      api.insights.getCards(resourceId),
      api.insights.listMonitors(),
    ])
    if (seq !== loadSeq) return
    pageStatus.value = page
    cards.value = cardList
    const matched = monitorList.find((m) => m.resource_id === resourceId) ?? null
    monitor.value = matched
    monitorKeyword.value = matched?.keyword ?? ''
    events.value = matched ? await api.insights.listMonitorEvents(matched.id) : []
  } catch (error) {
    if (seq === loadSeq) reportError(error)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function fetchNow(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    const out = await api.insights.fetchPage(props.resourceId, true)
    pageStatus.value = out.status
    if (out.status.error) {
      ElMessage.warning(`抓取状态：${out.status.error}`)
    } else {
      ElMessage.success(out.from_cache ? '已命中缓存快照' : '已更新页面快照')
    }
  } catch (error) {
    reportError(error)
  } finally {
    busy.value = false
  }
}

async function createOfflineCard(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    const out = await api.insights.generateCard(props.resourceId, false)
    if (out.card) {
      cards.value = await api.insights.getCards(props.resourceId)
      ElMessage.success(out.from_cache ? '已加载缓存摘录卡片' : '已生成离线摘录卡片')
    }
  } catch (error) {
    reportError(error)
  } finally {
    busy.value = false
  }
}

async function saveMonitor(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    monitor.value = await api.insights.upsertMonitor(props.resourceId, monitorKeyword.value, 300)
    ElMessage.success('监控任务已保存')
  } catch (error) {
    reportError(error)
  } finally {
    busy.value = false
  }
}

async function toggleMonitorPause(): Promise<void> {
  if (!monitor.value || busy.value) return
  busy.value = true
  try {
    monitor.value = monitor.value.paused
      ? await api.insights.resumeMonitor(monitor.value.id)
      : await api.insights.pauseMonitor(monitor.value.id)
    ElMessage.success(monitor.value.paused ? '已暂停监控' : '已恢复监控')
  } catch (error) {
    reportError(error)
  } finally {
    busy.value = false
  }
}

async function runMonitorNow(): Promise<void> {
  if (!monitor.value || busy.value) return
  busy.value = true
  try {
    const out = await api.insights.runMonitor(monitor.value.id)
    monitor.value = out.task
    if (monitor.value) {
      events.value = await api.insights.listMonitorEvents(monitor.value.id)
    }
    pageStatus.value = await api.insights.getPage(props.resourceId)
    if (out.error) {
      ElMessage.warning(`检查失败：${out.error}`)
    } else if (out.baseline_initialized) {
      ElMessage.success('首轮基线已建立')
    } else {
      ElMessage.success(`检查完成，新增 ${out.added_events.length} 条变化`)
    }
  } catch (error) {
    reportError(error)
  } finally {
    busy.value = false
  }
}

watch(
  () => props.resourceId,
  (id) => {
    if (id) void loadAll(id)
  },
  { immediate: true },
)
</script>

<template>
  <div v-if="enabled" v-loading="loading" class="insights-panel">
    <div class="insights-heading">页面快照与健康</div>
    <div class="insights-row">
      <el-tag
        size="small"
        :type="healthTagType(pageStatus?.health_state ?? 'unknown')"
        effect="plain"
      >
        {{ pageStatus?.health_state ?? 'unknown' }}
      </el-tag>
      <span class="insights-meta">缓存时间：{{ formatUnix(pageStatus?.success_at ?? null) }}</span>
      <span class="insights-meta">最近检查：{{ formatUnix(pageStatus?.checked_at ?? null) }}</span>
    </div>
    <div v-if="pageStatus?.error" class="insights-error">错误：{{ pageStatus.error }}</div>
    <div class="insights-actions">
      <el-button size="small" :disabled="busy" @click="fetchNow">抓取页面</el-button>
      <el-button
        size="small"
        :disabled="busy || !pageStatus?.snapshot"
        @click="createOfflineCard"
      >
        生成离线摘录
      </el-button>
    </div>

    <div class="insights-heading">知识卡片与原文证据 ({{ cards.length }})</div>
    <div v-if="!cards.length" class="insights-muted">暂无卡片，抓取页面后可生成离线摘录</div>
    <div v-for="card in cards" :key="card.id" class="insights-card">
      <div class="insights-card-head">
        <el-tag size="small" effect="plain">
          {{ card.is_offline_excerpt ? '离线摘录' : card.method }} · {{ card.version }}
        </el-tag>
        <span class="insights-meta">{{ formatUnix(card.created_at) }}</span>
      </div>
      <p class="insights-summary">{{ card.summary }}</p>
      <div v-if="card.tags.length" class="insights-tags">
        <el-tag v-for="tag in card.tags" :key="tag" size="small" type="info" effect="plain">
          {{ tag }}
        </el-tag>
      </div>
      <ul class="insights-evidence">
        <li v-for="(quote, idx) in card.evidence" :key="idx">「{{ quote }}」</li>
      </ul>
    </div>

    <div class="insights-heading">持续监控与变化</div>
    <div class="insights-monitor-form">
      <el-input
        v-model="monitorKeyword"
        size="small"
        placeholder="可选过滤词（留空监控全部新增）"
      />
      <el-button size="small" :disabled="busy" @click="saveMonitor">
        {{ monitor ? '更新监控' : '启用监控' }}
      </el-button>
    </div>
    <div v-if="monitor" class="insights-monitor-state">
      <div class="insights-row">
        <el-tag size="small" :type="monitor.paused ? 'warning' : 'success'" effect="plain">
          {{ monitor.paused ? '已暂停' : '运行中' }}
        </el-tag>
        <span class="insights-meta">上次检查：{{ formatUnix(monitor.last_run) }}</span>
        <span v-if="monitor.last_error" class="insights-error">错误：{{ monitor.last_error }}</span>
      </div>
      <div class="insights-actions">
        <el-button size="small" :disabled="busy" @click="toggleMonitorPause">
          {{ monitor.paused ? '恢复' : '暂停' }}
        </el-button>
        <el-button size="small" :disabled="busy || monitor.paused" @click="runMonitorNow">
          立即检查
        </el-button>
      </div>
      <div v-if="events.length" class="insights-events">
        <div v-for="ev in events" :key="ev.id" class="insights-event">
          <span class="insights-event-title">{{ ev.title }}</span>
          <span class="insights-meta">{{ formatUnix(ev.created_at) }}</span>
        </div>
      </div>
      <div v-else class="insights-muted">暂无新增变化</div>
    </div>
  </div>
</template>

<style scoped>
.insights-panel {
  margin-top: var(--space-6);
  padding-top: var(--space-4);
  border-top: 1px solid var(--border);
}
.insights-heading {
  margin: var(--space-4) 0 var(--space-2);
  color: var(--text);
  font-size: var(--text-13);
  font-weight: 600;
}
.insights-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.insights-meta {
  color: var(--text-3);
  font-size: var(--text-12);
}
.insights-error {
  margin-top: var(--space-1);
  color: var(--el-color-danger);
  font-size: var(--text-12);
}
.insights-muted {
  color: var(--text-3);
  font-size: var(--text-12);
}
.insights-actions {
  display: flex;
  gap: var(--space-2);
  margin-top: var(--space-2);
}
.insights-card {
  margin-top: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: 6px;
}
.insights-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.insights-summary {
  margin: var(--space-2) 0;
  font-size: var(--text-13);
  line-height: 1.5;
}
.insights-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: var(--space-2);
}
.insights-evidence {
  margin: 0;
  padding-left: 16px;
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.5;
}
.insights-monitor-form {
  display: flex;
  gap: var(--space-2);
}
.insights-monitor-state {
  margin-top: var(--space-2);
}
.insights-events {
  margin-top: var(--space-2);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.insights-event {
  display: flex;
  justify-content: space-between;
  gap: var(--space-2);
  font-size: var(--text-12);
}
.insights-event-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
