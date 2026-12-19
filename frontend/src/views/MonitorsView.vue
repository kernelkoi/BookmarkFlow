<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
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
import { isWebUrl } from '../utils/format'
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

const insightsEnabled = ref<boolean | null>(null)
const loading = ref(false)
const scheduler = ref<SchedulerStatusView | null>(null)
const tasks = ref<MonitorTaskView[]>([])
const selectedTaskId = ref<number | null>(null)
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

// Dialogs
const route = useRoute()
const router = useRouter()
const formOpen = ref(false)
const editingTask = ref<MonitorTaskView | null>(null)
const prefillTask = ref<{ url?: string; name?: string } | null>(null)
const allowlistOpen = ref(false)
const grantUrl = ref('')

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
  const active = tasks.value.filter((t) => !t.paused).length
  const failing = tasks.value.filter((t) => t.failures > 0).length
  const events = tasks.value.reduce((acc, t) => acc + t.event_count, 0)
  return { total, active, failing, events }
})

async function loadAll(silent = false): Promise<void> {
  const seq = ++listSeq
  if (!silent) loading.value = true
  try {
    const st = await api.insights.status()
    if (seq !== listSeq) return
    insightsEnabled.value = st.enabled
    if (!st.enabled) {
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
    scheduler.value = sched

    if (selectedTaskId.value !== null && !monList.some((t) => t.id === selectedTaskId.value)) {
      selectedTaskId.value = monList[0]?.id ?? null
    } else if (selectedTaskId.value === null && monList.length > 0) {
      selectedTaskId.value = monList[0].id
    }
    if (selectedTaskId.value !== null) {
      await loadDetail(selectedTaskId.value, silent)
    } else {
      taskEvents.value = []
      taskRuns.value = []
    }
  } catch (err) {
    if (seq === listSeq && !silent) reportError(err)
  } finally {
    if (seq === listSeq && !silent) loading.value = false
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
    if (seq === detailSeq && !silent) detailLoading.value = false
  }
}

function selectTask(task: MonitorTaskView): void {
  if (selectedTaskId.value === task.id) return
  selectedTaskId.value = task.id
  loadDetail(task.id)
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
  selectedTaskId.value = task.id
  await loadAll()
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
    selectedTaskId.value = task.id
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
    if (insightsEnabled.value && !formOpen.value && !allowlistOpen.value) {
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
        <h2>网站监控需要启用 v4 智能模式</h2>
        <p>
          当前服务运行在默认收藏管理模式（v3 独立库）。为确保现有书签库不受影响，网站监控与后台调度运行在隔离的
          v4 数据目录中。
        </p>
        <pre class="mc-code">$env:BOOKMARKFLOW_INSIGHTS_ENABLED = "true"
$env:BOOKMARKFLOW_DATA_DIR = ".\data-v4"
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1</pre>
      </div>
    </div>

    <!-- Main Monitor Center workbench -->
    <template v-else-if="insightsEnabled === true">
      <header class="mc-bar">
        <div class="mc-bar-left">
          <h1 class="mc-title">网站监控</h1>
          <span
            v-if="scheduler"
            class="bf-pill"
            :class="scheduler.running ? 'bf-pill--ok' : 'bf-pill--warn'"
            :title="`轮询间隔 ${scheduler.poll_interval_seconds}s · 累计巡检 ${scheduler.tick_count} 次`"
          >
            {{ scheduler.running ? '后台调度运行中' : '调度器未运行' }}
          </span>
          <span class="mc-metrics">
            共 {{ summaryStats.total }} 项 · 启用 {{ summaryStats.active }} · 变化
            {{ summaryStats.events }}
            <template v-if="summaryStats.failing > 0">
              · <strong class="mc-err-num">异常 {{ summaryStats.failing }}</strong>
            </template>
          </span>
        </div>

        <div class="mc-bar-actions">
          <el-button size="small" :icon="Key" @click="openAllowlist()">授权网站</el-button>
          <el-button size="small" :icon="Refresh" :loading="loading" @click="loadAll()">
            刷新
          </el-button>
          <el-button size="small" type="primary" :icon="Plus" @click="openCreate">
            新建监控
          </el-button>
        </div>
      </header>

      <div class="mc-filters">
        <el-input
          v-model="searchQuery"
          size="small"
          clearable
          placeholder="搜索网站名称、网址或关键词…"
          :prefix-icon="Search"
          class="mc-search"
        />
        <el-select v-model="modeFilter" size="small" class="mc-select">
          <el-option label="全部模式" value="all" />
          <el-option v-for="(label, key) in MODE_LABELS" :key="key" :label="label" :value="key" />
        </el-select>
        <el-select v-model="statusFilter" size="small" class="mc-select">
          <el-option label="全部状态" value="all" />
          <el-option label="运行中" value="active" />
          <el-option label="已暂停" value="paused" />
          <el-option label="失败重试中" value="failing" />
        </el-select>
        <el-select v-model="sortBy" size="small" class="mc-select">
          <el-option label="按变化数排序" value="events" />
          <el-option label="按下次检查" value="next_run" />
          <el-option label="按上次检查" value="last_run" />
          <el-option label="按失败次数" value="failures" />
          <el-option label="按名称" value="name" />
        </el-select>
      </div>

      <div class="mc-body">
        <!-- Left: task list -->
        <section class="mc-list" v-loading="loading">
          <div v-if="filteredTasks.length === 0 && !loading" class="mc-empty">
            <p class="mc-empty-title">暂无符合条件的监控任务</p>
            <p class="mc-empty-sub">点击右上角「新建监控」添加目标网站，或从已有收藏夹创建。</p>
          </div>

          <div
            v-for="task in filteredTasks"
            :key="task.id"
            class="mc-row"
            :class="{ 'is-selected': task.id === selectedTaskId }"
            @click="selectTask(task)"
          >
            <div class="mc-row-main">
              <div class="mc-row-top">
                <span class="mc-row-name">{{ displayName(task) }}</span>
                <span class="bf-pill" :class="taskStatusInfo(task).cls">
                  {{ taskStatusInfo(task).label }}
                </span>
                <span class="bf-pill bf-pill--muted">{{ modeLabel(task.mode) }}</span>
                <span v-if="task.event_count > 0" class="bf-pill bf-pill--brand">
                  {{ task.event_count }} 变化
                </span>
              </div>

              <div class="mc-row-url">{{ task.url }}</div>

              <div class="mc-row-meta">
                <span>{{ formatInterval(task.interval_seconds) }}</span>
                <span>上次：{{ formatUnix(task.last_run) }}</span>
                <span>下次：{{ task.paused ? '已暂停' : formatUnix(task.next_run) }}</span>
                <span v-if="task.http_status">HTTP {{ task.http_status }}</span>
              </div>

              <div v-if="task.last_error" class="mc-row-err">
                最近错误：{{ task.last_error }}
              </div>
            </div>

            <div class="mc-row-actions" @click.stop>
              <el-button
                size="small"
                :loading="runningIds.has(task.id)"
                :disabled="task.paused"
                @click="runNow(task)"
              >
                检查
              </el-button>
              <el-button
                size="small"
                circle
                :icon="task.paused ? VideoPlay : VideoPause"
                :title="task.paused ? '恢复' : '暂停'"
                @click="togglePause(task)"
              />
              <el-button
                size="small"
                circle
                :icon="Edit"
                title="编辑"
                @click="openEdit(task)"
              />
              <el-button
                size="small"
                circle
                type="danger"
                plain
                :icon="Delete"
                title="删除"
                @click="removeTask(task)"
              />
            </div>
          </div>
        </section>

        <!-- Right: detail inspector -->
        <aside class="mc-detail">
          <div v-if="!selectedTask" class="mc-empty">
            <p class="mc-empty-title">选择一个监控任务查看详情</p>
            <p class="mc-empty-sub">这里将展示变化前后对比、运行日志与失败退避状态。</p>
          </div>

          <template v-else>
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
                    <span class="mc-event-time">{{ formatUnix(ev.created_at) }}</span>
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

                  <div v-if="ev.before_text || ev.after_text" class="mc-diff">
                    <div v-if="ev.before_text" class="mc-diff-box mc-diff-before">
                      <div class="mc-diff-label">变化前</div>
                      <pre class="mc-diff-pre">{{ ev.before_text }}</pre>
                    </div>
                    <div v-if="ev.after_text" class="mc-diff-box mc-diff-after">
                      <div class="mc-diff-label">变化后</div>
                      <pre class="mc-diff-pre">{{ ev.after_text }}</pre>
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
          </template>
        </aside>
      </div>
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
  height: 100%;
  min-height: 0;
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
  padding: var(--space-4) var(--space-6);
  border-bottom: 1px solid var(--border);
  background: var(--bg);
}

.mc-bar-left {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  min-width: 0;
}

.mc-title {
  margin: 0;
  font-family: var(--font-serif);
  font-size: var(--text-18);
  font-weight: 600;
  color: var(--text);
}

.mc-metrics {
  color: var(--text-3);
  font-size: var(--text-12);
}

.mc-err-num {
  color: var(--err);
  font-weight: 600;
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
  padding: var(--space-3) var(--space-6);
  border-bottom: 1px solid var(--border);
  background: var(--bg-subtle);
}

.mc-search {
  width: 260px;
}

.mc-select {
  width: 140px;
}

.mc-body {
  display: flex;
  flex: 1 1 0;
  min-height: 0;
  overflow: hidden;
}

.mc-list {
  flex: 1 1 56%;
  min-width: 0;
  overflow-y: auto;
  border-right: 1px solid var(--border);
}

.mc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding: var(--space-4) var(--space-6);
  border-bottom: 1px solid var(--border);
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease);
}

.mc-row:hover {
  background: var(--hover);
}

.mc-row.is-selected {
  background: var(--selected);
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

.mc-detail {
  display: flex;
  flex: 0 0 44%;
  flex-direction: column;
  min-width: 340px;
  min-height: 0;
  background: var(--bg-elev);
}

.mc-detail-head {
  flex: none;
  padding: var(--space-5) var(--space-6);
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
  padding: var(--space-2) var(--space-6);
  border-bottom: 1px solid var(--border);
  background: var(--bg-subtle);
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
  background: var(--bg-elev);
  color: var(--text);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.05);
}

.mc-detail-body {
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-5) var(--space-6);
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

@media (max-width: 1100px) {
  .mc-body {
    flex-direction: column;
  }

  .mc-list {
    flex: 1 1 50%;
    border-right: none;
    border-bottom: 1px solid var(--border);
  }

  .mc-detail {
    flex: 1 1 50%;
    min-width: 0;
  }
}
</style>
