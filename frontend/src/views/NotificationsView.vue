<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Check, Delete, Link, Refresh, Setting } from '@element-plus/icons-vue'
import { api } from '../api'
import type { NotificationView } from '../api/types'
import { useUnreadNotifications } from '../composables/notifications'
import NotificationSettingsDialog from '../components/NotificationSettingsDialog.vue'
import { isWebUrl } from '../utils/format'
import { reportError } from '../utils/ui'

const KIND_LABELS: Record<string, string> = {
  new_link: '新增链接',
  keyword_match: '关键词命中',
  text_changed: '正文变化',
  selector_changed: '区域变化',
  json_changed: '字段变化',
  rss_item: 'RSS 更新',
  status_changed: '状态变化',
}

const router = useRouter()
const { setUnreadCount } = useUnreadNotifications()
const insightsEnabled = ref<boolean | null>(null)
const loading = ref(false)
const items = ref<NotificationView[]>([])
const total = ref(0)
const unreadCount = ref(0)
const selectedId = ref<number | null>(null)

const readFilter = ref<'all' | 'unread'>('all')
const kindFilter = ref<string>('all')
const settingsOpen = ref(false)
const markingIds = new Set<number>()
let loadSeq = 0

const selectedItem = computed(
  () => items.value.find((item) => item.id === selectedId.value) ?? null,
)

function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind
}

function severityPillClass(severity: string): string {
  if (severity === 'critical') return 'bf-pill--err'
  if (severity === 'warning') return 'bf-pill--warn'
  return 'bf-pill--brand'
}

function formatUnix(ts: number): string {
  return new Date(ts * 1000).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

async function loadAll(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  try {
    const st = await api.insights.status()
    if (seq !== loadSeq) return
    insightsEnabled.value = st.enabled
    if (!st.enabled) {
      items.value = []
      total.value = 0
      unreadCount.value = 0
      setUnreadCount(0)
      return
    }
    const page = await api.insights.listNotifications({
      unread_only: readFilter.value === 'unread',
      kind: kindFilter.value === 'all' ? undefined : kindFilter.value,
      limit: 100,
      offset: 0,
    })
    if (seq !== loadSeq) return
    items.value = page.items
    total.value = page.total
    unreadCount.value = page.unread_count
    setUnreadCount(page.unread_count)
    if (selectedId.value !== null && !page.items.some((i) => i.id === selectedId.value)) {
      selectedId.value = page.items[0]?.id ?? null
    } else if (selectedId.value === null && page.items.length > 0) {
      selectedId.value = page.items[0].id
    }
  } catch (err) {
    if (seq === loadSeq) reportError(err)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function selectNotification(item: NotificationView): Promise<void> {
  selectedId.value = item.id
  if (!item.is_read && !markingIds.has(item.id)) {
    markingIds.add(item.id)
    try {
      const updated = await api.insights.markNotificationRead(item.id, true)
      const idx = items.value.findIndex((i) => i.id === item.id)
      if (idx !== -1) items.value[idx] = updated
      unreadCount.value = Math.max(0, unreadCount.value - 1)
      setUnreadCount(unreadCount.value)
    } catch (err) {
      reportError(err)
    } finally {
      markingIds.delete(item.id)
    }
  }
}

async function toggleRead(item: NotificationView): Promise<void> {
  try {
    const updated = await api.insights.markNotificationRead(item.id, !item.is_read)
    const idx = items.value.findIndex((i) => i.id === item.id)
    if (idx !== -1) items.value[idx] = updated
    await loadAll()
  } catch (err) {
    reportError(err)
  }
}

async function markAllRead(): Promise<void> {
  try {
    const count = await api.insights.markAllNotificationsRead()
    ElMessage.success(count > 0 ? `已将 ${count} 条消息标为已读` : '当前没有未读消息')
    await loadAll()
  } catch (err) {
    reportError(err)
  }
}

async function clearRead(): Promise<void> {
  try {
    await ElMessageBox.confirm('确定清空所有已读历史消息？监控事件记录仍会保留在监控中心。', '清理已读消息', {
      type: 'warning',
      confirmButtonText: '清理',
      cancelButtonText: '取消',
    })
    const deleted = await api.insights.clearReadNotifications()
    ElMessage.success(`已清理 ${deleted} 条已读消息`)
    await loadAll()
  } catch (err) {
    if (err !== 'cancel' && err !== 'close') reportError(err)
  }
}

async function removeOne(item: NotificationView): Promise<void> {
  try {
    await api.insights.deleteNotification(item.id)
    await loadAll()
  } catch (err) {
    reportError(err)
  }
}

onMounted(() => {
  loadAll()
})
</script>

<template>
  <div class="nc">
    <div v-if="insightsEnabled === false" class="nc-disabled">
      <div class="nc-disabled-card">
        <h2>消息中心需要启用 v4 智能模式</h2>
        <p>
          当前服务运行在默认收藏管理模式（v3 独立库）。请启用隔离 v4 模式后使用网站监控与消息中心。
        </p>
      </div>
    </div>

    <template v-else-if="insightsEnabled === true">
      <header class="nc-bar">
        <div class="nc-bar-left">
          <h1 class="nc-title">消息中心</h1>
          <span class="bf-pill" :class="unreadCount > 0 ? 'bf-pill--brand' : 'bf-pill--muted'">
            未读 {{ unreadCount }}
          </span>
          <span class="nc-metrics">共 {{ total }} 条通知历史</span>
        </div>

        <div class="nc-bar-actions">
          <el-button size="small" :icon="Check" :disabled="unreadCount === 0" @click="markAllRead">
            全部已读
          </el-button>
          <el-button size="small" :icon="Delete" @click="clearRead">清理已读</el-button>
          <el-button size="small" :icon="Setting" @click="settingsOpen = true">通知设置</el-button>
          <el-button size="small" :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
        </div>
      </header>

      <div class="nc-filters">
        <el-radio-group v-model="readFilter" size="small" @change="loadAll">
          <el-radio-button value="all">全部消息</el-radio-button>
          <el-radio-button value="unread">仅看未读</el-radio-button>
        </el-radio-group>

        <el-select v-model="kindFilter" size="small" style="width: 150px" @change="loadAll">
          <el-option label="全部变化类型" value="all" />
          <el-option v-for="(label, key) in KIND_LABELS" :key="key" :label="label" :value="key" />
        </el-select>
      </div>

      <div class="nc-body">
        <section class="nc-list" v-loading="loading">
          <div v-if="items.length === 0 && !loading" class="nc-empty">
            <p class="nc-empty-title">暂无通知消息</p>
            <p class="nc-empty-sub">当监控任务检测到新变化并满足通知规则时，消息会自动汇总于此。</p>
          </div>

          <div
            v-for="item in items"
            :key="item.id"
            class="nc-row"
            :class="{ 'is-selected': item.id === selectedId, 'is-unread': !item.is_read }"
            @click="selectNotification(item)"
          >
            <span class="nc-dot" :class="{ 'is-unread': !item.is_read }" />
            <div class="nc-row-main">
              <div class="nc-row-top">
                <span class="bf-pill" :class="severityPillClass(item.severity)">
                  {{ kindLabel(item.kind) }}
                </span>
                <span class="nc-row-task">{{ item.task_name }}</span>
                <span class="nc-row-time">{{ formatUnix(item.created_at) }}</span>
              </div>
              <div class="nc-row-title">{{ item.title }}</div>
              <div v-if="item.body" class="nc-row-body">{{ item.body }}</div>
            </div>
            <div class="nc-row-actions" @click.stop>
              <el-button size="small" link @click="toggleRead(item)">
                {{ item.is_read ? '标为未读' : '标为已读' }}
              </el-button>
              <el-button size="small" link type="danger" :icon="Delete" @click="removeOne(item)" />
            </div>
          </div>
        </section>

        <aside class="nc-detail">
          <div v-if="!selectedItem" class="nc-empty">
            <p class="nc-empty-title">选择一条通知查看变化详情</p>
            <p class="nc-empty-sub">支持查看变化前后对比，并快速跳转原始网站或监控中心。</p>
          </div>

          <template v-else>
            <div class="nc-detail-head">
              <div class="nc-detail-badges">
                <span class="bf-pill" :class="severityPillClass(selectedItem.severity)">
                  {{ kindLabel(selectedItem.kind) }}
                </span>
                <span class="bf-pill bf-pill--muted">{{ selectedItem.task_name }}</span>
                <span class="nc-row-time">{{ formatUnix(selectedItem.created_at) }}</span>
              </div>
              <h2 class="nc-detail-title">{{ selectedItem.title }}</h2>
              <p v-if="selectedItem.body" class="nc-detail-summary">{{ selectedItem.body }}</p>
              <div class="nc-detail-links">
                <a
                  v-if="isWebUrl(selectedItem.url)"
                  :href="selectedItem.url"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="nc-ext-link"
                >
                  <el-icon><Link /></el-icon>
                  跳转原始网站
                </a>
                <el-button size="small" link @click="router.push('/monitors')">
                  前往网站监控中心
                </el-button>
              </div>
            </div>

            <div class="nc-detail-body">
              <div v-if="selectedItem.before_text || selectedItem.after_text" class="nc-diff">
                <div v-if="selectedItem.before_text" class="nc-diff-box nc-diff-before">
                  <div class="nc-diff-label">变化前</div>
                  <pre class="nc-diff-pre">{{ selectedItem.before_text }}</pre>
                </div>
                <div v-if="selectedItem.after_text" class="nc-diff-box nc-diff-after">
                  <div class="nc-diff-label">变化后</div>
                  <pre class="nc-diff-pre">{{ selectedItem.after_text }}</pre>
                </div>
              </div>
              <p v-else class="nc-empty-sub">该条目无附加前后文本差异。</p>
            </div>
          </template>
        </aside>
      </div>
    </template>

    <NotificationSettingsDialog v-model="settingsOpen" @saved="loadAll" />
  </div>
</template>

<style scoped>
.nc {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--bg);
}

.nc-disabled {
  display: grid;
  flex: 1;
  place-items: center;
  padding: var(--space-8);
}

.nc-disabled-card {
  max-width: 520px;
  padding: var(--space-8);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-elev);
}

.nc-disabled-card h2 {
  margin: 0 0 var(--space-3);
  font-size: var(--text-18);
  color: var(--text);
}

.nc-disabled-card p {
  margin: 0;
  color: var(--text-2);
  font-size: var(--text-13);
  line-height: 1.6;
}

.nc-bar {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding: var(--space-4) var(--space-6);
  border-bottom: 1px solid var(--border);
  background: var(--bg);
}

.nc-bar-left {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.nc-title {
  margin: 0;
  font-family: var(--font-serif);
  font-size: var(--text-18);
  font-weight: 600;
  color: var(--text);
}

.nc-metrics {
  font-size: var(--text-12);
  color: var(--text-3);
}

.nc-bar-actions {
  display: flex;
  gap: var(--space-2);
}

.nc-filters {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-3) var(--space-6);
  border-bottom: 1px solid var(--border);
  background: var(--bg-subtle);
}

.nc-body {
  display: flex;
  flex: 1 1 0;
  min-height: 0;
  overflow: hidden;
}

.nc-list {
  flex: 1 1 54%;
  min-width: 0;
  overflow-y: auto;
  border-right: 1px solid var(--border);
}

.nc-row {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  padding: var(--space-4) var(--space-6);
  border-bottom: 1px solid var(--border);
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease);
}

.nc-row:hover {
  background: var(--hover);
}

.nc-row.is-selected {
  background: var(--selected);
}

.nc-dot {
  width: 7px;
  height: 7px;
  margin-top: 7px;
  border-radius: 50%;
  flex: none;
  background: transparent;
}

.nc-dot.is-unread {
  background: var(--brand);
}

.nc-row-main {
  flex: 1;
  min-width: 0;
}

.nc-row-top {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: 4px;
}

.nc-row-task {
  font-size: var(--text-12);
  color: var(--text-2);
}

.nc-row-time {
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: var(--text-11);
  color: var(--text-3);
}

.nc-row-title {
  font-size: var(--text-14);
  color: var(--text);
  margin-bottom: 2px;
}

.nc-row.is-unread .nc-row-title {
  font-weight: 600;
}

.nc-row-body {
  font-size: var(--text-12);
  color: var(--text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nc-row-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 2px;
}

.nc-detail {
  display: flex;
  flex: 0 0 46%;
  flex-direction: column;
  min-width: 340px;
  min-height: 0;
  background: var(--bg-elev);
}

.nc-detail-head {
  flex: none;
  padding: var(--space-5) var(--space-6);
  border-bottom: 1px solid var(--border);
}

.nc-detail-badges {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.nc-detail-title {
  margin: 0 0 var(--space-2);
  font-size: var(--text-16);
  font-weight: 600;
  color: var(--text);
}

.nc-detail-summary {
  margin: 0 0 var(--space-3);
  font-size: var(--text-13);
  color: var(--text-2);
  line-height: 1.5;
}

.nc-detail-links {
  display: flex;
  align-items: center;
  gap: var(--space-4);
}

.nc-ext-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: var(--text-12);
  color: var(--brand);
  text-decoration: none;
}

.nc-ext-link:hover {
  text-decoration: underline;
}

.nc-detail-body {
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-5) var(--space-6);
}

.nc-diff {
  display: grid;
  gap: var(--space-3);
}

.nc-diff-box {
  border-radius: var(--radius-sm);
  padding: var(--space-3) var(--space-4);
  border-left: 3px solid transparent;
}

.nc-diff-before {
  background: var(--diff-del);
  border-left-color: var(--diff-del-line);
}

.nc-diff-after {
  background: var(--diff-add);
  border-left-color: var(--diff-add-line);
}

.nc-diff-label {
  font-size: var(--text-11);
  font-weight: 600;
  color: var(--text-2);
  margin-bottom: 4px;
}

.nc-diff-pre {
  margin: 0;
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 240px;
  overflow-y: auto;
}

.nc-empty {
  padding: var(--space-10) var(--space-6);
  text-align: center;
}

.nc-empty-title {
  margin: 0 0 6px;
  font-size: var(--text-14);
  font-weight: 600;
  color: var(--text-2);
}

.nc-empty-sub {
  margin: 0;
  font-size: var(--text-12);
  color: var(--text-3);
}
</style>
