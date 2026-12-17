<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import type {
  KnowledgeCardView,
  MonitorEventView,
  MonitorTaskView,
  PageStatusView,
} from '../api/types'
import { isWebUrl } from '../utils/format'
import { reportError } from '../utils/ui'

const props = defineProps<{ resourceId: number }>()

const HEALTH_LABELS: Record<string, string> = {
  healthy: '健康',
  not_found: '404 未找到',
  suspected_dead: '疑似失效',
  rate_limited: '触发限流',
  timeout: '请求超时',
  access_denied: '访问受限',
  error: '抓取异常',
  unknown: '未检查',
}

const enabled = ref(false)
const loading = ref(false)
const busy = ref(false)
const pageStatus = ref<PageStatusView | null>(null)
const cardList = ref<KnowledgeCardView[]>([])
// A fetch or monitor run can advance the snapshot before the next cards request.
const cards = computed(() => cardList.value.filter((card) => card.snapshot_id === pageStatus.value?.snapshot?.id))
const monitor = ref<MonitorTaskView | null>(null)
const events = ref<MonitorEventView[]>([])
const monitorKeyword = ref('')
let loadSeq = 0

function formatUnix(ts: number | null): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function healthLabel(state: string | undefined): string {
  const key = state || 'unknown'
  return HEALTH_LABELS[key] ?? key
}

function healthPillClass(state: string | undefined): string {
  const s = state || 'unknown'
  if (s === 'healthy') return 'bf-pill--ok'
  if (s === 'rate_limited' || s === 'timeout' || s === 'not_found') return 'bf-pill--warn'
  if (s === 'suspected_dead' || s === 'access_denied' || s === 'error') return 'bf-pill--err'
  return 'bf-pill--muted'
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
      cardList.value = []
      monitor.value = null
      events.value = []
      return
    }
    const [page, loadedCards, monitorList] = await Promise.all([
      api.insights.getPage(resourceId),
      api.insights.getCards(resourceId),
      api.insights.listMonitors(),
    ])
    if (seq !== loadSeq) return
    pageStatus.value = page
    cardList.value = loadedCards
    const matched = monitorList.find((m) => m.resource_id === resourceId) ?? null
    monitor.value = matched
    monitorKeyword.value = matched?.keyword ?? ''
    const loadedEvents = matched ? await api.insights.listMonitorEvents(matched.id) : []
    if (seq === loadSeq) events.value = loadedEvents
  } catch (error) {
    if (seq === loadSeq) reportError(error)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function updateSnapshot(page: PageStatusView | null): Promise<void> {
  const previous = pageStatus.value?.snapshot?.id
  pageStatus.value = page
  if (page?.snapshot && page.snapshot.id !== previous) {
    cardList.value = await api.insights.getCards(page.resource_id)
  }
}

async function fetchNow(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    const out = await api.insights.fetchPage(props.resourceId, true)
    await updateSnapshot(out.status)
    if (out.stale_discarded) {
      ElMessage.warning('页面状态已变化，本次抓取结果已丢弃')
    } else if (out.status.error) {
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
    if (out.stale_discarded) {
      ElMessage.warning('页面快照已变化，请重新生成摘录')
      await updateSnapshot(await api.insights.getPage(props.resourceId))
    } else if (out.card) {
      cardList.value = await api.insights.getCards(props.resourceId)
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
  if (Array.from(monitorKeyword.value).length > 200) {
    ElMessage.warning('监控过滤词最多 200 个字符')
    return
  }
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
    await updateSnapshot(await api.insights.getPage(props.resourceId))
    if (monitor.value) {
      events.value = await api.insights.listMonitorEvents(monitor.value.id)
    }
    if (out.stale_discarded) {
      ElMessage.warning('任务已变化，本次检查结果已丢弃')
    } else if (out.skipped_paused) {
      ElMessage.warning('任务已暂停，已跳过检查')
    } else if (out.error) {
      ElMessage.warning(`检查失败：${out.error}`)
    } else if (out.empty_preserved_baseline) {
      ElMessage.warning('未提取到链接，已保留原基线')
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
    <!-- Section 1: Page snapshot & health -->
    <div class="insights-section-head">
      <span class="insights-heading">页面快照与健康</span>
      <div class="insights-inline-actions">
        <el-button size="small" :disabled="busy" @click="fetchNow">抓取页面</el-button>
        <el-button
          size="small"
          :disabled="busy || !pageStatus?.snapshot"
          @click="createOfflineCard"
        >
          生成离线摘录
        </el-button>
      </div>
    </div>

    <div class="insights-health-strip">
      <span class="bf-pill" :class="healthPillClass(pageStatus?.health_state)">
        <span class="bf-pill-dot" aria-hidden="true"></span>
        {{ healthLabel(pageStatus?.health_state) }}
      </span>
      <span class="insights-meta">缓存：{{ formatUnix(pageStatus?.success_at ?? null) }}</span>
      <span class="insights-meta">检查：{{ formatUnix(pageStatus?.checked_at ?? null) }}</span>
    </div>

    <div v-if="pageStatus?.error" class="insights-error">
      错误原因：{{ pageStatus.error }}（书签已保留，不会自动删除）
    </div>

    <!-- Section 2: Knowledge cards & verified quotes -->
    <div class="insights-section-head">
      <span class="insights-heading">知识卡片与原文证据 ({{ cards.length }})</span>
    </div>

    <div v-if="!cards.length" class="insights-muted">
      暂无卡片，抓取有效正文快照后可生成离线摘录
    </div>

    <div v-for="card in cards" :key="card.id" class="insights-card">
      <div class="insights-card-head">
        <span
          class="bf-pill"
          :class="card.is_offline_excerpt ? 'bf-pill--info' : 'bf-pill--brand'"
        >
          {{ card.is_offline_excerpt ? '离线摘录 · 非 AI 生成' : `模型分析 · ${card.method}` }} ·
          {{ card.version }}
        </span>
        <span class="insights-meta">{{ formatUnix(card.created_at) }}</span>
      </div>

      <p class="insights-summary">{{ card.summary }}</p>

      <div v-if="card.tags.length" class="insights-tags">
        <span v-for="tag in card.tags" :key="tag" class="insights-tag">{{ tag }}</span>
      </div>

      <div v-if="card.evidence.length" class="insights-evidence-wrap">
        <div class="insights-evidence-label">已核验原文证据（正文精确子串）</div>
        <div v-for="(quote, idx) in card.evidence" :key="idx" class="insights-quote">
          「{{ quote }}」
        </div>
      </div>
    </div>

    <!-- Section 3: Continuous monitoring -->
    <div class="insights-section-head">
      <span class="insights-heading">持续监控与变化</span>
      <span
        v-if="monitor"
        class="bf-pill"
        :class="monitor.paused ? 'bf-pill--warn' : 'bf-pill--ok'"
      >
        <span class="bf-pill-dot" aria-hidden="true"></span>
        {{ monitor.paused ? '已暂停' : '已启用' }}
      </span>
    </div>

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
      <div class="insights-monitor-bar">
        <span class="insights-meta">上次检查：{{ formatUnix(monitor.last_run) }}</span>
        <div class="insights-inline-actions">
          <el-button size="small" :disabled="busy" @click="toggleMonitorPause">
            {{ monitor.paused ? '恢复' : '暂停' }}
          </el-button>
          <el-button size="small" :disabled="busy || monitor.paused" @click="runMonitorNow">
            立即检查
          </el-button>
        </div>
      </div>
      <div v-if="monitor.last_error" class="insights-error">监控错误：{{ monitor.last_error }}</div>

      <div v-if="events.length" class="insights-events">
        <div v-for="ev in events" :key="ev.id" class="insights-event">
          <span class="bf-pill bf-pill--ok insights-event-badge">新增</span>
          <a
            v-if="isWebUrl(ev.url)"
            class="insights-event-title insights-event-link"
            :href="ev.url"
            target="_blank"
            rel="noopener noreferrer"
            :title="ev.title"
          >
            {{ ev.title }}
          </a>
          <span v-else class="insights-event-title" :title="ev.title">{{ ev.title }}</span>
          <span class="insights-meta insights-event-time">{{ formatUnix(ev.created_at) }}</span>
        </div>
      </div>
      <div v-else class="insights-muted">暂无新增变化（首轮运行仅建基线）</div>
    </div>
    <div v-else class="insights-muted">尚未启用监控；启用后按基线对比新增条目</div>
  </div>
</template>

<style scoped>
.insights-panel {
  overflow-wrap: anywhere;
  margin-top: var(--space-5);
  padding-top: var(--space-4);
  border-top: 1px solid var(--border);
}

.insights-section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin: var(--space-4) 0 var(--space-2);
}

.insights-section-head:first-child {
  margin-top: 0;
}

.insights-heading {
  color: var(--text-2);
  font-size: var(--text-12);
  font-weight: 600;
}

.insights-inline-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.insights-health-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.insights-meta {
  color: var(--text-3);
  font-size: var(--text-11);
  font-variant-numeric: tabular-nums;
}

.insights-error {
  margin-top: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-md);
  background: var(--err-bg);
  color: var(--err);
  font-size: var(--text-12);
  line-height: 1.5;
}

.insights-muted {
  margin-top: var(--space-1);
  color: var(--text-3);
  font-size: var(--text-12);
}

.insights-card {
  margin-top: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.insights-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}

.insights-summary {
  margin: var(--space-2) 0;
  color: var(--text);
  font-size: var(--text-12);
  line-height: 1.6;
}

.insights-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: var(--space-2);
}

.insights-tag {
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--text-11);
}

.insights-evidence-wrap {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: var(--space-2);
}

.insights-evidence-label {
  color: var(--text-3);
  font-size: var(--text-11);
}

.insights-quote {
  padding: 6px 10px;
  border-left: 2px solid var(--brand);
  border-radius: 0 var(--radius-xs) var(--radius-xs) 0;
  background: var(--bg-elev);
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

.insights-monitor-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}

.insights-events {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: var(--space-2);
}

.insights-event {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg);
  font-size: var(--text-12);
}

.insights-event-badge {
  flex: none;
  padding: 0 6px;
}

.insights-event-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--text);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insights-event-link {
  text-decoration: none;
}

.insights-event-link:hover {
  color: var(--brand);
  text-decoration: underline;
}

.insights-event-time {
  flex: none;
}
</style>
