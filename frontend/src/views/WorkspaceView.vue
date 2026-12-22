<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import type { UploadUserFile } from 'element-plus'
import { ArrowRight, Monitor, UploadFilled } from '@element-plus/icons-vue'
import { api } from '../api'
import type { AuditEntry, DiscoveredBrowser, NotificationView, SourceInfo, StatsOut } from '../api/types'
import { useHistory } from '../composables/history'
import { useBasket } from '../composables/basket'
import { useInsightsStatus } from '../composables/insights'
import ImportDialog from '../components/ImportDialog.vue'
import {
  formatRelativeTime,
  formatReport,
  formatTime,
  formatUnixExact,
  formatUnixRelative,
} from '../utils/format'
import { importWithConfirmation } from '../utils/importConfirmation'
import { reportError } from '../utils/ui'

const router = useRouter()
const route = useRoute()
const historyPage = computed(() => route.path === '/history')
const dropped = ref<UploadUserFile[]>([])
const { items: historyItems, undoTopId, undoing, undo, revision, invalidate } = useHistory()
const basket = useBasket()

const stats = ref<StatsOut | null>(null)
const browsers = ref<DiscoveredBrowser[]>([])
const loading = ref(false)
const busySourceId = ref<number | null>(null)
const { insightsEnabled, ensureInsightsStatus } = useInsightsStatus()
const recentUpdates = ref<NotificationView[]>([])
const unreadTotal = ref(0)
const failingMonitors = ref<number>(0)
const importRef = ref<InstanceType<typeof ImportDialog>>()

const cards = computed(() => [
  {
    label: '全部书签',
    value: stats.value?.resources,
    hint: '查看全部去重书签',
    to: { path: '/resources', query: { view: 'all' } } as RouteLocationRaw | null,
  },
  {
    label: '文件夹内条目',
    value: stats.value?.workspace_items,
    hint: '进入可整理目录',
    to: '/resources?view=ws' as RouteLocationRaw | null,
  },
  {
    label: '书签来源',
    value: stats.value?.sources.length,
    hint: '下方管理只读镜像',
    to: null as RouteLocationRaw | null,
  },
  {
    label: '跨来源重复',
    value: stats.value?.duplicates_cross_source,
    hint: '查看跨来源重复书签',
    to: { path: '/resources', query: { view: 'all', filter: 'duplicates' } } as RouteLocationRaw | null,
  },
])

/** Browser sources carry a profile and can be read again; file sources need the file picked again. */
const isBrowserSource = (source: SourceInfo): boolean => Boolean(source.profile)

let statsSeq = 0
async function loadStats(): Promise<void> {
  const seq = ++statsSeq
  loading.value = true
  try {
    const [result, discovered] = await Promise.all([
      api.system.stats(),
      api.sources.discover().catch(() => ({ browsers: [] as DiscoveredBrowser[] })),
    ])
    if (seq === statsSeq) {
      stats.value = result
      browsers.value = (discovered.browsers ?? []).filter((b) => (b.profiles?.length ?? 0) > 0)
    }
  } catch (error) {
    if (seq === statsSeq) reportError(error)
  } finally {
    if (seq === statsSeq) loading.value = false
  }
}

async function loadUpdates(): Promise<void> {
  try {
    const enabled = await ensureInsightsStatus()
    if (!enabled) {
      recentUpdates.value = []
      unreadTotal.value = 0
      failingMonitors.value = 0
      return
    }
    const [page, monitors] = await Promise.all([
      api.insights.listNotifications({ limit: 5, offset: 0 }),
      api.insights.listMonitors().catch(() => []),
    ])
    recentUpdates.value = page.items
    unreadTotal.value = page.unread_count
    failingMonitors.value = monitors.filter((m) => m.failures > 0).length
  } catch {
    recentUpdates.value = []
    failingMonitors.value = 0
  }
}

async function reimport(source: SourceInfo): Promise<void> {
  if (busySourceId.value !== null) return
  if (isBrowserSource(source)) {
    // Replacing a source keeps a backup but clears the undo stack (design §5.1, §5.4).
    try {
      await ElMessageBox.confirm(
        `重新导入会用浏览器当前的书签替换「${source.name}」的镜像，「我的文件夹」不受影响。替换不能撤销，之前的操作也不能再撤销；会先自动备份。`,
        '重新导入',
        { type: 'warning', confirmButtonText: '重新导入' },
      )
    } catch {
      return
    }
    busySourceId.value = source.id
    try {
      const reports = await importWithConfirmation([source.name], (allow) =>
        api.sources.scan([{ kind: source.kind, profile: source.profile }], allow),
      )
      if (!reports) return
      const [report] = reports
      if (!report || report.ok === false) {
        ElMessage.error(report ? `「${source.name}」${formatReport(report)}` : `「${source.name}」没有产生结果`)
        return
      }
      if (report.replaced) basket.removeSource(report.source_id)
      ElMessage.success({
        message: `「${source.name}」${formatReport(report)}`,
        duration: 6000,
      })
      await invalidate()
    } catch (error) {
      reportError(error)
    } finally {
      busySourceId.value = null
    }
    return
  }
  try {
    await ElMessageBox.confirm('HTML 来源要重新选择书签文件导入才能更新。现在去选择？', '重新导入', {
      confirmButtonText: '选择文件',
    })
  } catch {
    return
  }
  void importRef.value?.open('html')
}

async function removeSource(source: SourceInfo): Promise<void> {
  // Removing a source keeps a backup but clears the undo stack (design §5.1, §5.4).
  try {
    await ElMessageBox.confirm(
      `移除来源「${source.name}」？它的镜像会被删除，「我的文件夹」不受影响。移除不能撤销，之前的操作也不能再撤销；会先自动备份。`,
      '移除来源',
      { type: 'warning', confirmButtonText: '移除' },
    )
  } catch {
    return
  }
  busySourceId.value = source.id
  try {
    const result = await api.sources.remove(source.id)
    basket.removeSource(source.id)
    const backup = result.backup ? `，备份：${result.backup}` : ''
    ElMessage.success(`已移除来源「${source.name}」${backup}`)
    await invalidate()
  } catch (error) {
    reportError(error)
  } finally {
    busySourceId.value = null
  }
}

function historyRowClass({ row }: { row: AuditEntry }): string {
  return row.undone_at ? 'is-undone' : ''
}

function onCardClick(to: RouteLocationRaw | null): void {
  if (to) void router.push(to)
}

function onImported(newItems: number | null): void {
  void invalidate()
  if (newItems && route.path === '/import') {
    ElMessage.success(`已导入 ${newItems} 条书签，可在导入页查看最近结果`)
    void router.push('/resources?view=all')
  }
}

watch(dropped, (files) => {
  if (!files.length) return
  dropped.value = []
  void importRef.value?.open('html', files)
})

watch([revision, historyPage], () => {
  if (!historyPage.value) void loadStats()
}, { immediate: true })

watch(historyPage, (active) => {
  if (active) void loadUpdates()
}, { immediate: true })

watch([() => route.query.pick, importRef], ([pick, dialog]) => {
  if (!dialog || historyPage.value || (pick !== 'browser' && pick !== 'html')) return
  void dialog.open(pick)
  const query = { ...route.query }
  delete query.pick
  void router.replace({ path: route.path, query })
}, { flush: 'post' })
</script>

<template>
  <div class="ws-page">
    <template v-if="historyPage">
      <header>
        <h1>操作记录</h1>
        <p>最近 50 条操作。可从最新一条开始，依次撤销支持撤销的修改。</p>
      </header>
      <div v-if="insightsEnabled && (failingMonitors > 0 || unreadTotal > 0)" class="ws-attention">
        <div class="ws-attention-items">
          <router-link v-if="failingMonitors > 0" to="/monitors" class="ws-attention-pill is-err">
            {{ failingMonitors }} 个监控任务连续失败，点击排查 →
          </router-link>
          <router-link
            v-if="unreadTotal > 0"
            :to="{ path: '/monitors', query: { tab: 'updates' } }"
            class="ws-attention-pill is-brand"
          >
            {{ unreadTotal }} 条未读网页变化提醒，点击查看 →
          </router-link>
        </div>
      </div>

      <el-table
        :data="historyItems"
        :show-header="false"
        empty-text="还没有操作记录"
        :row-class-name="historyRowClass"
      >
        <el-table-column width="98">
          <template #default="{ row }: { row: AuditEntry }">
            <span class="ws-time" :title="formatTime(row.created_at)">
              {{ formatRelativeTime(row.created_at) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column min-width="140" show-overflow-tooltip>
          <template #default="{ row }: { row: AuditEntry }">{{ row.label || row.action }}</template>
        </el-table-column>
        <el-table-column width="62" align="right">
          <template #default="{ row }: { row: AuditEntry }">
            <el-button
              v-if="row.id === undoTopId"
              link
              type="primary"
              :loading="undoing"
              @click="undo"
            >
              撤销
            </el-button>
            <span v-else-if="row.undone_at" class="ws-undone">已撤销</span>
          </template>
        </el-table-column>
      </el-table>
      <section v-if="insightsEnabled" class="ws-block">
        <div class="ws-block-head">
          <div class="ws-block-title">
            最新网页动态
            <span v-if="unreadTotal > 0" class="bf-pill bf-pill--brand ws-unread-pill">
              {{ unreadTotal }} 未读
            </span>
          </div>
          <router-link :to="{ path: '/monitors', query: { tab: 'updates' } }" class="ws-more-link">
            查看全部 →
          </router-link>
        </div>
        <div v-if="recentUpdates.length === 0" class="ws-empty-note">
          暂无监控更新动态。<router-link to="/monitors" class="ws-more-link">去配置网站监控</router-link>
        </div>
        <div v-else class="ws-updates">
          <router-link
            v-for="item in recentUpdates"
            :key="item.id"
            :to="{ path: '/monitors', query: { tab: 'updates' } }"
            class="ws-update-row"
            :class="{ 'is-unread': !item.is_read }"
          >
            <div class="ws-update-body">
              <div class="ws-update-title">{{ item.title }}</div>
              <div class="ws-update-meta">
                <span>{{ item.task_name }}</span>
                <span :title="formatUnixExact(item.created_at)">{{ formatUnixRelative(item.created_at) }}</span>
              </div>
            </div>
          </router-link>
        </div>
      </section>

    </template>
    <template v-else>
      <header>
        <h1>导入书签</h1>
        <p>将不同来源的书签保存在本机。导入不会修改浏览器中的原始书签。</p>
      </header>

      <section class="ws-source-picker">
        <div class="ws-picker-head">
          <span class="ws-picker-title">选择书签来源</span>
          <el-button v-if="importRef?.hasReport" link type="primary" @click="importRef.open('report')">
            最近导入结果
          </el-button>
        </div>
        <div class="ws-browser-list">
          <button
            v-for="browser in browsers"
            :key="browser.kind"
            type="button"
            class="ws-browser-row"
            @click="importRef?.open('browser')"
          >
            <el-icon class="ws-browser-icon"><Monitor /></el-icon>
            <span class="ws-browser-name">{{ browser.label }}</span>
            <span class="ws-browser-hint">
              选择浏览器配置（{{ browser.profiles?.length ?? 0 }} 个）
            </span>
            <el-icon class="ws-browser-arrow"><ArrowRight /></el-icon>
          </button>
          <button
            type="button"
            class="ws-browser-row"
            @click="importRef?.open('browser')"
          >
            <el-icon class="ws-browser-icon"><Monitor /></el-icon>
            <span class="ws-browser-name">{{ browsers.length ? '其他支持的浏览器' : '从本机浏览器导入' }}</span>
            <span class="ws-browser-hint">扫描并选择浏览器配置</span>
            <el-icon class="ws-browser-arrow"><ArrowRight /></el-icon>
          </button>
        </div>
      </section>

      <div class="ws-or">或者</div>

      <el-upload
        v-model:file-list="dropped"
        drag
        multiple
        accept=".html,.htm"
        :show-file-list="false"
        :auto-upload="false"
      >
        <el-icon><UploadFilled /></el-icon>
        <span>拖入浏览器导出的 HTML 书签文件，或 <strong>选择文件</strong></span>
      </el-upload>

      <div class="ws-metrics">
        <button
          v-for="card in cards"
          :key="card.label"
          type="button"
          class="ws-metric"
          :disabled="!card.to"
          :title="card.hint"
          @click="onCardClick(card.to)"
        >
          <div class="ws-metric-label">{{ card.label }}</div>
          <div class="ws-metric-value">{{ card.value ?? '—' }}</div>
        </button>
      </div>

      <section class="ws-block">
        <div class="ws-block-head">
          <div class="ws-block-title">已导入的来源</div>
          <span class="bf-pill bf-pill--muted">只读镜像 · 不修改浏览器原文件</span>
        </div>
        <el-table
          v-loading="loading"
          :data="stats?.sources ?? []"
          empty-text="还没有导入来源"
        >
          <el-table-column label="名称" min-width="160" show-overflow-tooltip>
            <template #default="{ row }: { row: SourceInfo }">
              <router-link :to="{ path: '/resources', query: { source: String(row.id) } }" class="ws-source-link">
                {{ row.name }}
              </router-link>
            </template>
          </el-table-column>
          <el-table-column label="条目数" width="84" prop="item_count" align="right" />
          <el-table-column label="导入时间" width="120">
            <template #default="{ row }: { row: SourceInfo }">
              <span class="ws-time" :title="formatTime(row.imported_at)">
                {{ formatRelativeTime(row.imported_at) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="136" align="right">
            <template #default="{ row }: { row: SourceInfo }">
              <el-button
                link
                type="primary"
                :disabled="busySourceId !== null"
                :loading="busySourceId === row.id"
                @click="reimport(row)"
              >
                重新导入
              </el-button>
              <el-button
                link
                type="danger"
                :disabled="busySourceId !== null"
                @click="removeSource(row)"
              >
                移除
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </section>

      <ImportDialog ref="importRef" @imported="onImported" />
    </template>
  </div>
</template>
<style scoped>
.ws-page {
  width: 100%;
  max-width: 1120px;
  min-width: 0;
  margin: 0 auto;
  padding: var(--space-8) clamp(var(--space-6), 3.6vw, var(--space-10)) var(--space-10);
  color: var(--text);
  font-size: var(--text-14);
}
.ws-page h1 {
  margin: 0;
  font-size: var(--text-26);
  font-weight: 600;
}
.ws-page p {
  color: var(--text-2);
  margin: var(--space-3) 0 var(--space-8);
}
.ws-source-picker {
  margin-bottom: var(--space-5);
}
.ws-picker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-3);
}
.ws-picker-title {
  font-size: var(--text-13);
  font-weight: 500;
  color: var(--text-2);
}
.ws-browser-list {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-elev);
  overflow: hidden;
}
.ws-browser-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  width: 100%;
  padding: 14px var(--space-5);
  border: 0;
  border-bottom: 1px solid var(--border);
  background: transparent;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease);
}
.ws-browser-row:last-child {
  border-bottom: 0;
}
.ws-browser-row:hover {
  background: var(--hover);
}
.ws-browser-icon {
  font-size: 18px;
  color: var(--text-2);
  flex: none;
}
.ws-browser-name {
  font-weight: 500;
}
.ws-browser-hint {
  margin-left: auto;
  font-size: var(--text-13);
  color: var(--text-3);
}
.ws-browser-arrow {
  color: var(--text-3);
  flex: none;
}
.ws-or {
  margin: var(--space-4) 0;
  font-size: var(--text-12);
  color: var(--text-3);
  text-align: center;
}
.ws-actions, .ws-attention-items, .ws-block-head, .ws-update-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-4);
  margin-bottom: var(--space-6);
}
.ws-page :deep(.el-upload) {
  width: 100%;
}
.ws-page :deep(.el-upload-dragger) {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-4);
  background: var(--bg);
  padding: var(--space-9) var(--space-6);
  border-radius: var(--radius-lg);
  color: var(--text-2);
}
.ws-page :deep(.el-upload-dragger .el-icon) {
  font-size: var(--text-34);
}
.ws-page strong, .ws-page a, .ws-metric:enabled:hover {
  color: var(--brand);
  text-decoration: none;
}
.ws-page a:hover {
  text-decoration: underline;
}
.ws-metrics {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  margin-top: var(--space-8);
  gap: var(--space-3);
}
.ws-metric {
  padding: var(--space-3) 0;
  border: none;
  background: transparent;
  text-align: left;
  color: var(--text);
  font: inherit;
}
.ws-metric:enabled {
  cursor: pointer;
}
.ws-metric-value {
  font-size: var(--text-18);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.ws-metric-label, .ws-time, .ws-empty-note, .ws-undone,
.ws-page :deep(.is-undone .cell), .ws-update-meta {
  font-size: var(--text-13);
  color: var(--text-2);
}
.ws-block {
  margin-top: var(--space-9);
}
.ws-block-head {
  justify-content: space-between;
}
.ws-block-title {
  font-size: var(--text-16);
  font-weight: 600;
}
.ws-attention-pill.is-err {
  color: var(--err);
}
.ws-page .ws-update-row {
  display: block;
  padding: var(--space-5) 0;
  border-bottom: 1px solid var(--border);
  color: var(--text);
  overflow-wrap: anywhere;
}
.ws-update-meta {
  margin: var(--space-1) 0 0;
}
.ws-update-row.is-unread .ws-update-title {
  font-weight: 600;
  color: var(--brand);
}
@media (max-width: 720px) {
  .ws-metrics { grid-template-columns: repeat(2, 1fr); }
}
</style>
