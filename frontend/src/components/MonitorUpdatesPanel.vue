<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import { Check, Delete, Link, Refresh, Setting } from '@element-plus/icons-vue'
import { api } from '../api'
import type { NotificationView } from '../api/types'
import { useUnreadNotifications } from '../composables/notifications'
import NotificationSettingsDialog from './NotificationSettingsDialog.vue'
import { computeDiffLines, formatUnixExact, formatUnixRelative, isWebUrl } from '../utils/format'
import { reportError } from '../utils/ui'

const emit = defineEmits<{
  selectTask: [taskId: number | null]
}>()

const KIND_LABELS: Record<string, string> = {
  new_link: '新增链接',
  keyword_match: '关键词命中',
  text_changed: '正文变化',
  selector_changed: '区域变化',
  json_changed: '字段变化',
  rss_item: 'RSS 更新',
  status_changed: '状态变化',
}

const { setUnreadCount } = useUnreadNotifications()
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

async function loadAll(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  try {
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
      selectedId.value = null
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
      if (idx !== -1) {
        items.value[idx] = updated
        if (readFilter.value === 'unread') {
          total.value = Math.max(0, total.value - 1)
          if (selectedId.value !== item.id) items.value.splice(idx, 1)
        }
      }
      unreadCount.value = Math.max(0, unreadCount.value - 1)
      setUnreadCount(unreadCount.value)
    } catch (err) {
      reportError(err)
    } finally {
      markingIds.delete(item.id)
    }
  }
}

function backToList(): void {
  selectedId.value = null
  if (readFilter.value === 'unread') items.value = items.value.filter((item) => !item.is_read)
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
    ElMessage.success(count > 0 ? `已将 ${count} 条动态标为已读` : '当前没有未读动态')
    await loadAll()
  } catch (err) {
    reportError(err)
  }
}

async function clearRead(): Promise<void> {
  try {
    await ElMessageBox.confirm('确定清空所有已读历史动态？监控事件记录仍会保留在监控任务中。', '清理已读动态', {
      type: 'warning',
      confirmButtonText: '清理',
      cancelButtonText: '取消',
    })
    const deleted = await api.insights.clearReadNotifications()
    ElMessage.success(`已清理 ${deleted} 条已读动态`)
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
  void loadAll()
})

defineExpose({ reload: loadAll })
</script>

<template>
  <div class="nc-panel">
    <div v-if="!selectedItem" class="nc-filters">
      <el-radio-group v-model="readFilter" @change="loadAll">
        <el-radio-button value="all">全部消息</el-radio-button>
        <el-radio-button value="unread">未读（{{ unreadCount }}）</el-radio-button>
      </el-radio-group>

      <el-select v-model="kindFilter" style="width: 150px" @change="loadAll">
        <el-option label="全部变化类型" value="all" />
        <el-option v-for="(label, key) in KIND_LABELS" :key="key" :label="label" :value="key" />
      </el-select>

      <span class="nc-metrics">共 {{ total }} 条历史</span>

      <div class="nc-actions">
        <el-button :icon="Check" :disabled="unreadCount === 0" @click="markAllRead">
          全部标为已读
        </el-button>
        <el-button :icon="Delete" @click="clearRead">清理已读</el-button>
        <el-button :icon="Setting" @click="settingsOpen = true">通知设置</el-button>
        <el-button :icon="Refresh" :loading="loading" @click="loadAll">刷新</el-button>
      </div>
    </div>

    <div class="nc-body">
      <section v-if="!selectedItem" class="nc-list" v-loading="loading">
        <div v-if="items.length === 0 && !loading" class="nc-empty">
          <p class="nc-empty-title">暂无更新消息</p>
          <p class="nc-empty-sub">当监控任务检测到新变化并满足通知规则时，更新会自动汇总于此。</p>
        </div>

        <div
          v-for="item in items"
          :key="item.id"
          class="nc-row"
          :class="{ 'is-unread': !item.is_read }"
          @click="selectNotification(item)"
        >
          <span class="nc-dot" :class="{ 'is-unread': !item.is_read }" />
          <div class="nc-row-main">
            <div class="nc-row-top">
              <span class="bf-pill" :class="severityPillClass(item.severity)">
                {{ kindLabel(item.kind) }}
              </span>
              <span class="nc-row-task">{{ item.task_name }}</span>
              <span class="nc-row-time" :title="formatUnixExact(item.created_at)">
                {{ formatUnixRelative(item.created_at) }}
              </span>
            </div>
            <button type="button" class="nc-row-title">{{ item.title }}</button>
            <div v-if="item.body" class="nc-row-body">{{ item.body }}</div>
          </div>
          <div class="nc-row-actions" @click.stop>
            <el-button link @click="toggleRead(item)">
              {{ item.is_read ? '标为未读' : '标为已读' }}
            </el-button>
            <el-button link type="danger" aria-label="删除消息" :icon="Delete" @click="removeOne(item)" />
          </div>
        </div>
      </section>

      <section v-else class="nc-detail">
        <el-button text @click="backToList">‹ 返回消息列表</el-button>
        <div class="nc-detail-head">
          <div class="nc-detail-badges">
            <span class="bf-pill" :class="severityPillClass(selectedItem.severity)">
              {{ kindLabel(selectedItem.kind) }}
            </span>
            <span class="bf-pill bf-pill--muted">{{ selectedItem.task_name }}</span>
            <span class="nc-row-time" :title="formatUnixExact(selectedItem.created_at)">
              {{ formatUnixRelative(selectedItem.created_at) }}
            </span>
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
            <el-button
              link
              @click="emit('selectTask', selectedItem.task_id ?? null)"
            >
              查看监控任务
            </el-button>
          </div>
        </div>

        <div class="nc-detail-body">
          <div v-if="selectedItem.before_text || selectedItem.after_text" class="nc-diff-unified">
            <div
              v-for="(line, idx) in computeDiffLines(selectedItem.before_text, selectedItem.after_text)"
              :key="idx"
              class="nc-diff-line"
              :class="`is-${line.kind}`"
            >
              <span class="nc-diff-sign">{{ line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : ' ' }}</span>
              <span class="nc-diff-text">{{ line.text || ' ' }}</span>
            </div>
          </div>
          <p v-else class="nc-empty-sub">该条目无附加前后文本差异。</p>
        </div>
      </section>
    </div>

    <NotificationSettingsDialog v-model="settingsOpen" @saved="loadAll" />
  </div>
</template>

<style scoped>
.nc-panel {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.nc-filters {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3);
  padding-bottom: var(--space-6);
  border-bottom: 1px solid var(--border);
}

.nc-metrics {
  font-size: var(--text-12);
  color: var(--text-3);
}

.nc-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-left: auto;
}

.nc-row {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  padding: var(--space-6) var(--space-3);
  border-bottom: 1px solid var(--border);
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease);
}

.nc-row:hover {
  background: var(--hover);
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
  font-family: inherit;
  border: none;
  background: none;
  padding: 0;
  cursor: pointer;
  text-align: left;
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
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-5) var(--space-6);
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

.nc-diff-unified {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
  max-height: 360px;
  overflow-y: auto;
  font-family: var(--font-mono);
  font-size: var(--text-12);
  line-height: 1.55;
}

.nc-diff-line {
  display: flex;
  gap: var(--space-2);
  padding: 2px var(--space-3);
  border-left: 3px solid transparent;
  white-space: pre-wrap;
  word-break: break-word;
}

.nc-diff-line.is-add {
  background: var(--diff-add);
  border-left-color: var(--diff-add-line);
}

.nc-diff-line.is-del {
  background: var(--diff-del);
  border-left-color: var(--diff-del-line);
}

.nc-diff-sign {
  flex: none;
  width: 12px;
  color: var(--text-3);
  user-select: none;
}

.nc-diff-line.is-add .nc-diff-sign {
  color: var(--diff-add-line);
  font-weight: 600;
}

.nc-diff-line.is-del .nc-diff-sign {
  color: var(--diff-del-line);
  font-weight: 600;
}

.nc-diff-text {
  min-width: 0;
  color: var(--text);
}
.nc-actions, .nc-row-top, .nc-detail-badges, .nc-detail-links {
  flex-wrap: wrap;
}
.nc-actions .el-button {
  margin-left: 0;
}
.nc-detail-badges .bf-pill {
  max-width: 100%;
  white-space: normal;
}
@media (max-width: 720px) {
  .nc-row {
    flex-wrap: wrap;
  }
  .nc-row-actions {
    width: 100%;
    justify-content: flex-end;
  }
}
</style>
