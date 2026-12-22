<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import {
  Delete,
  Edit,
  Key,
  Link,
  Plus,
  Refresh,
  Search,
  VideoPause,
  VideoPlay,
} from '@element-plus/icons-vue'
import { api } from '../api'
import type {
  MonitorEventView,
  MonitorMode,
  MonitorRunView,
  MonitorTaskView,
  SchedulerStatusView,
} from '../api/types'
import AllowlistDialog from '../components/AllowlistDialog.vue'
import MonitorFormDialog from '../components/MonitorFormDialog.vue'
import MonitorUpdatesPanel from '../components/MonitorUpdatesPanel.vue'
import { monitorCount } from '../composables/sidebar'
import { useInsightsStatus } from '../composables/insights'
import {
  computeDiffLines,
  formatShortUrl,
  formatUnixExact,
  formatUnixRelative,
  isWebUrl,
} from '../utils/format'
import { reportError } from '../utils/ui'

const MODE_LABELS: Record<MonitorMode, string> = {
  availability: '可用性',
  links: '新增链接',
  keyword: '关键词',
  page_text: '全页正文',
  selector: 'CSS 区域',
  json_api: 'JSON API',
  rss: 'RSS 订阅',
}

const EVENT_KIND_LABELS: Record<string, string> = {
  new_link: '新增链接',
  keyword_match: '关键词命中',
  text_changed: '正文变化',
  selector_changed: '区域变化',
  json_changed: '字段变化',
  rss_item: 'RSS 更新',
  status_changed: '状态变化',
}

const { insightsEnabled, ensureInsightsStatus } = useInsightsStatus()
const loading = ref(false)
const scheduler = ref<SchedulerStatusView | null>(null)
const tasks = ref<MonitorTaskView[]>([])
const detailTab = ref<'events' | 'runs'>('events')
const detailLoading = ref(false)
const taskEvents = ref<MonitorEventView[]>([])
const taskRuns = ref<MonitorRunView[]>([])
const runningIds = ref<Set<number>>(new Set())

// Search, filter, sort state
const searchQuery = ref('')
const modeFilter = ref<string>('all')
const statusFilter = ref<'all' | 'active' | 'paused' | 'failing'>('all')
const sortBy = ref<'events' | 'next_run' | 'last_run' | 'name' | 'failures'>('events')

// Dialogs & active panel
const route = useRoute()
const router = useRouter()
const activePanel = computed(() => route.query.tab === 'updates' ? 'updates' : 'tasks')
const selectedTaskId = computed(() => {
  if (activePanel.value !== 'tasks' || typeof route.query.taskId !== 'string') return null
  const id = Number(route.query.taskId)
  return Number.isSafeInteger(id) && id > 0 ? id : null
})
const formOpen = ref(false)
const editingTask = ref<MonitorTaskView | null>(null)
const prefillTask = ref<{ url?: string; name?: string } | null>(null)
const allowlistOpen = ref(false)
const grantUrl = ref('')

function onSelectTaskFromUpdate(taskId: number | null): void {
  void router.push({ path: '/monitors', query: taskId ? { taskId } : {} })
}

function openAllowlist(url = ''): void {
  grantUrl.value = url
  allowlistOpen.value = true
}

let pollTimer: number | null = null
let listSeq = 0
let detailSeq = 0

function displayName(task: MonitorTaskView): string {
  return task.name || task.resource_title || task.url
}

function modeLabel(mode: MonitorMode): string {
  return MODE_LABELS[mode] ?? mode
}

function eventKindLabel(kind: string): string {
  return EVENT_KIND_LABELS[kind] ?? kind
}

function formatInterval(seconds: number): string {
  if (seconds < 3600) return `每 ${Math.round(seconds / 60)} 分钟`
  const hours = seconds / 3600
  return Number.isInteger(hours) ? `每 ${hours} 小时` : `每 ${hours.toFixed(1)} 小时`
}

function formatUnix(ts: number | null): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

function taskStatusInfo(task: MonitorTaskView): { label: string; cls: string } {
  if (task.paused) return { label: '已暂停', cls: 'bf-pill--muted' }
  if (task.failures > 0) return { label: `重试中 (${task.failures})`, cls: 'bf-pill--err' }
  if (task.last_run === null) return { label: '待首次检查', cls: 'bf-pill--warn' }
  return { label: '运行中', cls: 'bf-pill--ok' }
}

const filteredTasks = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const list = tasks.value.filter((t) => {
    if (modeFilter.value !== 'all' && t.mode !== modeFilter.value) return false
    if (statusFilter.value === 'active' && (t.paused || t.failures > 0)) return false
    if (statusFilter.value === 'paused' && !t.paused) return false
    if (statusFilter.value === 'failing' && t.failures === 0) return false
    if (q) {
      const hay = `${displayName(t)} ${t.url} ${t.keyword}`.toLowerCase()
      if (!hay.includes(q)) return false
    }
    return true
  })

  return [...list].sort((a, b) => {
    if (sortBy.value === 'events') return b.event_count - a.event_count || b.id - a.id
    if (sortBy.value === 'next_run') return a.next_run - b.next_run
    if (sortBy.value === 'last_run') return (b.last_run ?? 0) - (a.last_run ?? 0)
    if (sortBy.value === 'failures') return b.failures - a.failures || b.id - a.id
    return displayName(a).localeCompare(displayName(b), 'zh-CN')
  })
})

const selectedTask = computed(
  () => tasks.value.find((t) => t.id === selectedTaskId.value) ?? null,
)

const summaryStats = computed(() => {
  const total = tasks.value.length
  const active = tasks.value.filter((t) => !t.paused && !t.failures).length
  const paused = tasks.value.filter((t) => t.paused).length
  const failing = tasks.value.filter((t) => t.failures > 0).length
  const events = tasks.value.reduce((acc, t) => acc + t.event_count, 0)
  return { total, active, paused, failing, events }
})

async function loadAll(silent = false): Promise<void> {
  const seq = ++listSeq
  if (!silent) loading.value = true
  try {
    const enabled = await ensureInsightsStatus()
    if (seq !== listSeq) return
    if (!enabled) {
      tasks.value = []
      scheduler.value = null
      return
    }
    const [monList, sched] = await Promise.all([
      api.insights.listMonitors(),
      api.insights.schedulerStatus(),
    ])
    if (seq !== listSeq) return
    tasks.value = monList
    monitorCount.value = tasks.value.length
    scheduler.value = sched

    if (selectedTaskId.value !== null && !selectedTask.value) {
      ElMessage.warning('监控任务已不存在')
      void router.replace('/monitors')
    } else if (selectedTask.value) {
      await loadDetail(selectedTask.value.id, silent)
    }
  } catch (err) {
    if (seq === listSeq && !silent) reportError(err)
  } finally {
    if (seq === listSeq) loading.value = false
  }
}

async function loadDetail(taskId: number, silent = false): Promise<void> {
  const seq = ++detailSeq
  if (!silent) detailLoading.value = true
  try {
    const [events, runs] = await Promise.all([
      api.insights.listMonitorEvents(taskId),
      api.insights.listMonitorRuns(taskId, 50),
    ])
    if (seq !== detailSeq) return
    taskEvents.value = events
    taskRuns.value = runs
  } catch (err) {
    if (seq === detailSeq && !silent) reportError(err)
  } finally {
    if (seq === detailSeq) detailLoading.value = false
  }
}

watch(selectedTaskId, (id) => {
  detailSeq++
  detailTab.value = 'events'
  detailLoading.value = false
  taskEvents.value = []
  taskRuns.value = []
  if (id !== null && selectedTask.value) void loadDetail(id)
  else if (id !== null && !loading.value) void loadAll()
})

function selectTask(task: MonitorTaskView): void {
  void router.push({ path: '/monitors', query: { taskId: task.id } })
}

function openCreate(): void {
  editingTask.value = null
  prefillTask.value = null
  formOpen.value = true
}

function consumePrefillQuery(): void {
  if (route.query.new !== '1' || typeof route.query.url !== 'string' || !route.query.url.trim()) return
  editingTask.value = null
  prefillTask.value = {
    url: route.query.url.trim(),
    name: typeof route.query.title === 'string' ? route.query.title.trim() : '',
  }
  formOpen.value = true
  void router.replace({ path: '/monitors' })
}

function openEdit(task: MonitorTaskView): void {
  editingTask.value = task
  formOpen.value = true
}

async function onSaved(task: MonitorTaskView): Promise<void> {
  if (selectedTaskId.value !== task.id) {
    tasks.value = [task, ...tasks.value.filter((t) => t.id !== task.id)]
    monitorCount.value = tasks.value.length
    selectTask(task)
  } else {
    await loadAll()
  }
}

async function runNow(task: MonitorTaskView): Promise<void> {
  if (runningIds.value.has(task.id)) return
  runningIds.value = new Set([...runningIds.value, task.id])
  try {
    const out = await api.insights.runMonitor(task.id)
    if (out.error) {
      ElMessage.warning(`检查结束：${out.error}`)
    } else if (out.baseline_initialized) {
      ElMessage.success('已建立监控基线')
    } else if (out.empty_preserved_baseline) {
      ElMessage.warning('目标内容为空，已保留旧基线')
    } else if (out.added_events.length > 0) {
      ElMessage.success(`发现 ${out.added_events.length} 条新变化`)
    } else {
      ElMessage.success('检查完成，暂无新变化')
    }
    await loadAll(true)
  } catch (err) {
    reportError(err)
  } finally {
    const next = new Set(runningIds.value)
    next.delete(task.id)
    runningIds.value = next
  }
}

async function togglePause(task: MonitorTaskView): Promise<void> {
  try {
    if (task.paused) {
      await api.insights.resumeMonitor(task.id)
      ElMessage.success('监控已恢复并排入调度队列')
    } else {
      await api.insights.pauseMonitor(task.id)
      ElMessage.success('监控已暂停')
    }
    await loadAll(true)
  } catch (err) {
    reportError(err)
  }
}

async function removeTask(task: MonitorTaskView): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确定删除监控任务「${displayName(task)}」及其历史运行记录？对应的收藏书签不会被删除。`,
      '删除监控任务',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
    await api.insights.deleteMonitor(task.id)
    if (selectedTaskId.value === task.id) await router.replace('/monitors')
    ElMessage.success('监控任务已删除')
    await loadAll()
  } catch (err) {
    if (err !== 'cancel' && err !== 'close') reportError(err)
  }
}

onMounted(() => {
  void loadAll().then(() => {
    if (insightsEnabled.value) consumePrefillQuery()
  })
  pollTimer = window.setInterval(() => {
    if (insightsEnabled.value && !formOpen.value && !allowlistOpen.value && !loading.value && !detailLoading.value) {
      loadAll(true)
    }
  }, 15_000)
})

onBeforeUnmount(() => {
  if (pollTimer !== null) window.clearInterval(pollTimer)
})
</script>

<template>
  <div class="mc">
    <!-- v3 disabled notice -->
    <div v-if="insightsEnabled === false" class="mc-disabled">
      <div class="mc-disabled-card">
        <h2>网站监控未开启</h2>
        <p>
          当前运行在轻量书签管理模式，默认不联网。如需定时监测网页更新并接收变化提醒，请在智能模式下启动应用（桌面客户端默认已启用）。
        </p>
        <details class="mc-disabled-details">
          <summary>开发者启动方式</summary>
          <pre class="mc-code">$env:BOOKMARKFLOW_INSIGHTS_ENABLED = "true"
$env:BOOKMARKFLOW_DATA_DIR = ".\data-v4"
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1</pre>
        </details>
        <div style="margin-top: var(--space-4)">
          <el-button @click="router.push('/resources?view=all')">返回全部书签</el-button>
        </div>
      </div>
    </div>

    <!-- Main Monitor Center workbench -->
    <template v-else-if="insightsEnabled === true">
      <header v-if="!selectedTask" class="mc-bar">
        <div class="mc-bar-left">
          <h1 class="mc-title">{{ activePanel === 'updates' ? '更新消息' : '网站监控' }}</h1>
          <span
            v-if="scheduler && activePanel === 'tasks'"
            class="bf-pill"
            :class="scheduler.running ? 'bf-pill--ok' : 'bf-pill--warn'"
            :title="`轮询间隔 ${scheduler.poll_interval_seconds}s · 累计巡检 ${scheduler.tick_count} 次`"
          >
            {{ scheduler.running ? '后台调度运行中' : '调度器未运行' }}
          </span>
          <span v-if="activePanel === 'tasks'" class="mc-metrics">
            累计 {{ summaryStats.events }} 次变化
          </span>
        </div>

        <div v-if="activePanel === 'tasks'" class="mc-bar-actions">
          <el-button :icon="Key" @click="openAllowlist()">授权网站</el-button>
          <el-button :icon="Refresh" :loading="loading" @click="loadAll()">
            刷新
          </el-button>
          <el-button type="primary" :icon="Plus" @click="openCreate">
            新建监控
          </el-button>
        </div>
      </header>

      <MonitorUpdatesPanel
        v-if="activePanel === 'updates'"
        @select-task="onSelectTaskFromUpdate"
      />

      <template v-else>
        <div v-if="!selectedTask" class="mc-filters">
          <el-input
            v-model="searchQuery"
            size="large"
            clearable
            placeholder="搜索网站名称、网址或关键词…"
            :prefix-icon="Search"
            class="mc-search"
          />
          <el-select v-model="modeFilter" class="mc-select">
            <el-option label="全部模式" value="all" />
            <el-option v-for="(label, key) in MODE_LABELS" :key="key" :label="label" :value="key" />
          </el-select>
          <el-select v-model="sortBy" class="mc-select">
            <el-option label="按变化数排序" value="events" />
            <el-option label="按下次检查" value="next_run" />
            <el-option label="按上次检查" value="last_run" />
            <el-option label="按失败次数" value="failures" />
            <el-option label="按名称" value="name" />
          </el-select>
        </div>

        <div v-if="!selectedTask" class="mc-tabs" aria-label="按状态筛选">
          <button
            v-for="(label, status) in { all: '全部', active: '运行中', paused: '已暂停', failing: '异常' }"
            :key="status"
            type="button"
            class="mc-tab"
            :class="{ 'is-active': statusFilter === status }"
            :aria-pressed="statusFilter === status"
            @click="statusFilter = status"
          >
            {{ label }} {{ summaryStats[status === 'all' ? 'total' : status] }}
          </button>
        </div>
        <div class="mc-body">
          <section v-if="!selectedTask" class="mc-list" v-loading="loading">
            <div v-if="filteredTasks.length === 0 && !loading" class="mc-empty">
              <p class="mc-empty-title">暂无符合条件的监控任务</p>
              <p class="mc-empty-sub">{{ tasks.length ? '试试其他关键词，或切换到全部模式与状态。' : '点击「新建监控」添加目标网站，或从书签详情创建。' }}</p>
            </div>

            <div
              v-for="task in filteredTasks"
              :key="task.id"
              class="mc-row"
              @click="selectTask(task)"
            >
              <span
                class="mc-status-dot"
                :class="task.paused ? 'is-muted' : task.failures > 0 ? 'is-err' : task.last_run === null ? 'is-warn' : 'is-ok'"
                :title="taskStatusInfo(task).label"
              />
              <div class="mc-row-main">
                <div class="mc-row-top">
                  <button type="button" class="mc-row-name">{{ displayName(task) }}</button>
                  <span class="bf-pill" :class="taskStatusInfo(task).cls">{{ taskStatusInfo(task).label }}</span>
                  <span v-if="task.event_count > 0" class="bf-pill bf-pill--brand">
                    {{ task.event_count }} 变化
                  </span>
                </div>

                <div class="mc-row-url" :title="task.url">{{ formatShortUrl(task.url) }}</div>

                <div class="mc-row-meta">
                  <span>{{ modeLabel(task.mode) }}</span>
                  <span>{{ formatInterval(task.interval_seconds) }}</span>
                  <span :title="`上次检查：${formatUnixExact(task.last_run)}`">
                    {{ task.last_run ? `检查于 ${formatUnixRelative(task.last_run)}` : '待首次检查' }}
                  </span>
                </div>

                <div v-if="task.last_error" class="mc-row-err">
                  最近错误：{{ task.last_error }}
                </div>
              </div>

              <div class="mc-row-actions" @click.stop>
                <el-button
                  :loading="runningIds.has(task.id)"
                  :disabled="task.paused"
                  @click="runNow(task)"
                >
                  检查
                </el-button>
                <el-button
                  circle
                  :aria-label="task.paused ? '恢复' : '暂停'"
                  :icon="task.paused ? VideoPlay : VideoPause"
                  :title="task.paused ? '恢复' : '暂停'"
                  @click="togglePause(task)"
                />
                <el-button
                  circle
                  :icon="Edit"
                  aria-label="编辑"
                  title="编辑"
                  @click="openEdit(task)"
                />
                <el-button
                  circle
                  type="danger"
                  plain
                  :icon="Delete"
                  aria-label="删除"
                  title="删除"
                  @click="removeTask(task)"
                />
              </div>
            </div>
          </section>

          <section v-else class="mc-detail">
            <header class="mc-bar">
              <el-button text @click="router.push('/monitors')">‹ 返回网站监控</el-button>
              <div class="mc-bar-actions">
                <el-button type="primary" :loading="runningIds.has(selectedTask.id)" :disabled="selectedTask.paused" @click="runNow(selectedTask)">立即检查</el-button>
                <el-button @click="openEdit(selectedTask)">编辑</el-button>
                <el-button @click="togglePause(selectedTask)">{{ selectedTask.paused ? '恢复' : '暂停' }}</el-button>
                <el-button @click="loadAll()" :loading="loading">刷新</el-button>
                <el-button type="danger" plain @click="removeTask(selectedTask)">删除</el-button>
              </div>
            </header>
            <div class="mc-detail-head">
              <div class="mc-detail-title-row">
                <h2 class="mc-detail-title">{{ displayName(selectedTask) }}</h2>
                <a
                  v-if="isWebUrl(selectedTask.url)"
                  :href="selectedTask.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="mc-ext-link"
                >
                  <el-icon><Link /></el-icon>
                  打开原站
                </a>
              </div>
              <div class="mc-detail-url">{{ selectedTask.url }}</div>
              <div class="mc-detail-tags">
                <span class="bf-pill" :class="taskStatusInfo(selectedTask).cls">{{ taskStatusInfo(selectedTask).label }}</span>
                <span class="bf-pill bf-pill--muted">上次检查 {{ formatUnix(selectedTask.last_run) }}</span>
                <span v-if="!selectedTask.paused" class="bf-pill bf-pill--muted">下次检查 {{ formatUnix(selectedTask.next_run) }}</span>
                <span class="bf-pill bf-pill--muted">{{ modeLabel(selectedTask.mode) }}</span>
                <span class="bf-pill bf-pill--muted">
                  {{ formatInterval(selectedTask.interval_seconds) }}
                </span>
                <span v-if="selectedTask.keyword" class="bf-pill bf-pill--muted">
                  关键词：{{ selectedTask.keyword }}
                </span>
                <span v-if="selectedTask.config?.selector" class="bf-pill bf-pill--muted">
                  选择器：{{ selectedTask.config.selector }}
                </span>
                <span v-if="selectedTask.config?.json_path" class="bf-pill bf-pill--muted">
                  路径：{{ selectedTask.config.json_path }}
                </span>
              </div>

              <div v-if="selectedTask.failures > 0" class="mc-alert">
                <strong>连续失败 {{ selectedTask.failures }} 次</strong>
                <span>错误码：{{ selectedTask.last_error || '未知' }}</span>
                <span>下次退避重试：{{ formatUnix(selectedTask.next_run) }}</span>
              </div>
            </div>

            <div class="mc-tabs">
              <button
                type="button"
                class="mc-tab"
                :class="{ 'is-active': detailTab === 'events' }"
                @click="detailTab = 'events'"
              >
                变化详情 ({{ taskEvents.length }})
              </button>
              <button
                type="button"
                class="mc-tab"
                :class="{ 'is-active': detailTab === 'runs' }"
                @click="detailTab = 'runs'"
              >
                历史运行记录 ({{ taskRuns.length }})
              </button>
            </div>

            <div class="mc-detail-body" v-loading="detailLoading">
              <!-- Tab 1: Change Events & Diff -->
              <template v-if="detailTab === 'events'">
                <div v-if="taskEvents.length === 0" class="mc-empty">
                  <p class="mc-empty-title">暂无变化记录</p>
                  <p class="mc-empty-sub">首次检查仅建立基线；后续检测到变化时将在此展示前后对比。</p>
                </div>

                <article v-for="ev in taskEvents" :key="ev.id" class="mc-event">
                  <div class="mc-event-head">
                    <span class="bf-pill bf-pill--brand">{{ eventKindLabel(ev.kind) }}</span>
                    <span class="mc-event-time" :title="formatUnixExact(ev.created_at)">
                      {{ formatUnixRelative(ev.created_at) }}
                    </span>
                  </div>
                  <div class="mc-event-title">
                    <a
                      v-if="isWebUrl(ev.url)"
                      :href="ev.url"
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {{ ev.title }}
                    </a>
                    <span v-else>{{ ev.title }}</span>
                  </div>
                  <div v-if="ev.summary" class="mc-event-summary">{{ ev.summary }}</div>

                  <div v-if="ev.before_text || ev.after_text" class="mc-diff-unified">
                    <div
                      v-for="(line, idx) in computeDiffLines(ev.before_text, ev.after_text)"
                      :key="idx"
                      class="mc-diff-line"
                      :class="`is-${line.kind}`"
                    >
                      <span class="mc-diff-sign">{{ line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : ' ' }}</span>
                      <span class="mc-diff-text">{{ line.text || ' ' }}</span>
                    </div>
                  </div>
                </article>
              </template>

              <!-- Tab 2: Run History -->
              <template v-else>
                <div v-if="taskRuns.length === 0" class="mc-empty">
                  <p class="mc-empty-title">尚无运行记录</p>
                </div>
                <div v-else class="mc-runs">
                  <div v-for="run in taskRuns" :key="run.id" class="mc-run-row">
                    <div class="mc-run-top">
                      <span
                        class="bf-pill"
                        :class="run.error ? 'bf-pill--err' : 'bf-pill--ok'"
                      >
                        {{ run.error ? '失败' : '成功' }}
                      </span>
                      <span class="mc-run-time">{{ formatUnix(run.checked_at) }}</span>
                      <span v-if="run.http_status" class="mc-run-chip">
                        HTTP {{ run.http_status }}
                      </span>
                      <span class="mc-run-chip">{{ run.duration_ms }} ms</span>
                      <span v-if="run.added > 0" class="mc-run-added">+{{ run.added }} 变化</span>
                    </div>
                    <div class="mc-run-summary">
                      {{ run.summary || run.error || '已完成检查' }}
                    </div>
                  </div>
                </div>
              </template>
            </div>
          </section>
        </div>
      </template>
    </template>

    <MonitorFormDialog
      v-model="formOpen"
      :editing-task="editingTask"
      :prefill="prefillTask"
      @authorize="openAllowlist"
      @saved="onSaved"
    />
    <AllowlistDialog v-model="allowlistOpen" :prefill-url="grantUrl" @changed="loadAll(true)" />
  </div>
</template>

<style scoped>
.mc {
  display: flex;
  flex-direction: column;
  width: 100%;
  min-height: 100%;
  padding: var(--space-7) clamp(16px, 3vw, 48px);
  overflow-wrap: anywhere;
  background: var(--bg);
}

.mc-disabled {
  display: grid;
  flex: 1;
  place-items: center;
  padding: var(--space-8);
}

.mc-disabled-card {
  max-width: 560px;
  padding: var(--space-8);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-elev);
}

.mc-disabled-card h2 {
  margin: 0 0 var(--space-3);
  font-size: var(--text-18);
  color: var(--text);
}

.mc-disabled-card p {
  margin: 0 0 var(--space-5);
  color: var(--text-2);
  font-size: var(--text-13);
  line-height: 1.6;
}

.mc-code {
  margin: 0;
  padding: var(--space-4);
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text);
  overflow-x: auto;
}

.mc-bar {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding-bottom: var(--space-7);
}

.mc-bar-left {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}

.mc-title {
  margin: 0;
  font-size: var(--text-26);
  font-weight: 600;
  color: var(--text);
}

.mc-metrics {
  color: var(--text-3);
  font-size: var(--text-12);
}

.mc-bar-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.mc-filters {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3);
  margin-bottom: var(--space-5);
}

.mc-search {
  flex: 1 1 240px;
  min-width: 0;
}

.mc-select {
  flex: 0 1 150px;
}

.mc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding: var(--space-6) var(--space-3);
  border-bottom: 1px solid var(--border);
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease);
}

.mc-row:hover {
  background: var(--hover);
}

.mc-row-main {
  min-width: 0;
  flex: 1;
}

.mc-row-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: 4px;
}

.mc-row-name {
  font-family: inherit;
  border: none;
  background: none;
  padding: 0;
  cursor: pointer;
  text-align: left;
  font-size: var(--text-14);
  font-weight: 600;
  color: var(--text);
}

.mc-row-url {
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-bottom: 6px;
}

.mc-row-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-4);
  font-size: var(--text-12);
  color: var(--text-2);
}

.mc-row-err {
  margin-top: 4px;
  font-size: var(--text-12);
  color: var(--err);
}

.mc-row-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-1);
}

.mc-detail-head {
  flex: none;
  padding-block: var(--space-5);
  border-bottom: 1px solid var(--border);
}

.mc-detail-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}

.mc-detail-title {
  margin: 0;
  font-size: var(--text-16);
  font-weight: 600;
  color: var(--text);
}

.mc-ext-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--text-12);
  color: var(--brand);
  text-decoration: none;
}

.mc-ext-link:hover {
  text-decoration: underline;
}

.mc-detail-url {
  margin-top: 4px;
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text-3);
  word-break: break-all;
}

.mc-detail-tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-top: var(--space-3);
}

.mc-alert {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin-top: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border-radius: var(--radius-sm);
  background: var(--err-bg);
  color: var(--err);
  font-size: var(--text-12);
}

.mc-tabs {
  display: flex;
  flex: none;
  gap: var(--space-2);
  flex-wrap: wrap;
  padding-bottom: var(--space-3);
  border-bottom: 1px solid var(--border);
}

.mc-tab {
  padding: 6px 12px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font-size: var(--text-13);
  cursor: pointer;
}

.mc-tab.is-active {
  background: var(--selected);
  color: var(--brand);
  font-weight: 600;
}

.mc-detail-body {
  padding-block: var(--space-5);
}

.mc-event {
  padding: var(--space-4);
  margin-bottom: var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.mc-event-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

.mc-event-time {
  font-size: var(--text-11);
  color: var(--text-3);
  font-family: var(--font-mono);
}

.mc-event-title {
  font-size: var(--text-14);
  font-weight: 600;
  color: var(--text);
  margin-bottom: 4px;
}

.mc-event-title a {
  color: var(--text);
  text-decoration: none;
}

.mc-event-title a:hover {
  color: var(--brand);
  text-decoration: underline;
}

.mc-event-summary {
  font-size: var(--text-12);
  color: var(--text-2);
  margin-bottom: var(--space-3);
}

.mc-diff {
  display: grid;
  gap: var(--space-2);
}

.mc-diff-box {
  border-radius: var(--radius-sm);
  padding: var(--space-2) var(--space-3);
  border-left: 3px solid transparent;
}

.mc-diff-before {
  background: var(--diff-del);
  border-left-color: var(--diff-del-line);
}

.mc-diff-after {
  background: var(--diff-add);
  border-left-color: var(--diff-add-line);
}

.mc-diff-label {
  font-size: var(--text-11);
  font-weight: 600;
  color: var(--text-2);
  margin-bottom: 4px;
}

.mc-diff-pre {
  margin: 0;
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 180px;
  overflow-y: auto;
}

.mc-runs {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.mc-run-row {
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
}

.mc-run-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: 4px;
}

.mc-run-time {
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text-2);
}

.mc-run-chip {
  font-family: var(--font-mono);
  font-size: var(--text-11);
  color: var(--text-3);
}

.mc-run-added {
  font-size: var(--text-12);
  font-weight: 600;
  color: var(--ok);
}

.mc-run-summary {
  font-size: var(--text-12);
  color: var(--text-2);
}

.mc-empty {
  padding: var(--space-10) var(--space-6);
  text-align: center;
}

.mc-empty-title {
  margin: 0 0 6px;
  font-size: var(--text-14);
  font-weight: 600;
  color: var(--text-2);
}

.mc-empty-sub {
  margin: 0;
  font-size: var(--text-12);
  color: var(--text-3);
}

.mc-disabled-details {
  margin-top: var(--space-4);
  font-size: var(--text-12);
  color: var(--text-2);
}

.mc-disabled-details summary {
  cursor: pointer;
  color: var(--brand);
  font-weight: 500;
}

.mc-status-dot {
  flex: none;
  width: 8px;
  height: 8px;
  margin-top: 7px;
  border-radius: 50%;
  background: var(--text-4);
}

.mc-status-dot.is-ok {
  background: var(--ok);
}

.mc-status-dot.is-warn {
  background: var(--warn);
}

.mc-status-dot.is-err {
  background: var(--err);
}

.mc-status-dot.is-muted {
  background: var(--text-4);
}

.mc-row .mc-row-actions {
  opacity: 0;
  transition: opacity var(--motion-fast) var(--ease);
}

.mc-row:hover .mc-row-actions,
.mc-row.is-selected .mc-row-actions,
.mc-row:focus-within .mc-row-actions {
  opacity: 1;
}

.mc-diff-unified {
  margin-top: var(--space-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
  max-height: 260px;
  overflow-y: auto;
  font-family: var(--font-mono);
  font-size: var(--text-12);
  line-height: 1.55;
}

.mc-diff-line {
  display: flex;
  gap: var(--space-2);
  padding: 2px var(--space-3);
  border-left: 3px solid transparent;
  white-space: pre-wrap;
  word-break: break-word;
}

.mc-diff-line.is-add {
  background: var(--diff-add);
  border-left-color: var(--diff-add-line);
}

.mc-diff-line.is-del {
  background: var(--diff-del);
  border-left-color: var(--diff-del-line);
}

.mc-diff-sign {
  flex: none;
  width: 12px;
  color: var(--text-3);
  user-select: none;
}

.mc-diff-line.is-add .mc-diff-sign {
  color: var(--diff-add-line);
  font-weight: 600;
}

.mc-diff-line.is-del .mc-diff-sign {
  color: var(--diff-del-line);
  font-weight: 600;
}

.mc-diff-text {
  min-width: 0;
  color: var(--text);
}

.mc-bar, .mc-bar-left, .mc-bar-actions, .mc-detail-title-row, .mc-run-top {
  flex-wrap: wrap;
}
.mc-bar-actions .el-button, .mc-row-actions .el-button {
  margin-left: 0;
}
.mc-detail-tags .bf-pill {
  white-space: normal;
  max-width: 100%;
}
.mc-disabled-card {
  min-width: 0;
}
@media (max-width: 720px) {
  .mc-row {
    flex-wrap: wrap;
  }
  .mc-row-actions {
    width: 100%;
    justify-content: flex-end;
  }
  .mc-select {
    flex: 1 1 120px;
  }
}
</style>
