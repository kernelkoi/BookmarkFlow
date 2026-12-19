<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument, Upload } from '@element-plus/icons-vue'
import { api } from '../api'
import type { AuditEntry, SourceInfo, StatsOut } from '../api/types'
import { useHistory } from '../composables/history'
import { useBasket } from '../composables/basket'
import ImportDialog from '../components/ImportDialog.vue'
import DesktopRuntimeCard from '../components/DesktopRuntimeCard.vue'
import { desktopMcpUrl, isDesktopApp } from '../utils/desktop'
import { formatReport, formatTime } from '../utils/format'
import { importWithConfirmation } from '../utils/importConfirmation'
import { copyText, reportError } from '../utils/ui'

const { items: historyItems, undoTopId, undoing, undo, revision, invalidate } = useHistory()
const basket = useBasket()

// The packaged WebView serves static files. Its origin is never an MCP endpoint.
const mcpUrl = computed(() => {
  if (isDesktopApp()) return desktopMcpUrl.value
  return import.meta.env.DEV ? 'http://127.0.0.1:8000/agent/mcp' : `${window.location.origin}/agent/mcp`
})

const CORE_MCP_TOOLS = [
  'list_sources',
  'list_folders',
  'list_children',
  'search_bookmarks',
  'get_bookmark',
]

const INSIGHTS_MCP_TOOLS = [
  'get_page_snapshot',
  'get_knowledge_cards',
  'search_page_content',
  'list_monitor_updates',
]

const stats = ref<StatsOut | null>(null)
const loading = ref(false)
const busySourceId = ref<number | null>(null)
const insightsEnabled = ref<boolean | null>(null)
const showMcpConfig = ref(false)
const importRef = ref<InstanceType<typeof ImportDialog>>()

const cards = computed(() => [
  { label: '资源总数', value: stats.value?.resources },
  { label: '工作区条目', value: stats.value?.workspace_items },
  { label: '来源数', value: stats.value?.sources.length },
  { label: '跨来源重复', value: stats.value?.duplicates_cross_source },
])

const exposedTools = computed(() =>
  insightsEnabled.value ? [...CORE_MCP_TOOLS, ...INSIGHTS_MCP_TOOLS] : CORE_MCP_TOOLS,
)

const mcpConfigSnippet = computed(() =>
  JSON.stringify(
    {
      mcpServers: {
        bookmarkflow: {
          url: mcpUrl.value,
        },
      },
    },
    null,
    2,
  ),
)

/** Browser sources carry a profile and can be read again; file sources need the file picked again. */
const isBrowserSource = (source: SourceInfo): boolean => Boolean(source.profile)

let statsSeq = 0
async function loadStats(): Promise<void> {
  const seq = ++statsSeq
  loading.value = true
  try {
    const result = await api.system.stats()
    if (seq === statsSeq) stats.value = result
  } catch (error) {
    if (seq === statsSeq) reportError(error)
  } finally {
    if (seq === statsSeq) loading.value = false
  }
}

async function reimport(source: SourceInfo): Promise<void> {
  if (busySourceId.value !== null) return
  if (isBrowserSource(source)) {
    // Replacing a source keeps a backup but clears the undo stack (design §5.1, §5.4).
    try {
      await ElMessageBox.confirm(
        `重新导入会用浏览器当前的书签替换「${source.name}」的镜像，工作区不受影响。替换不能撤销，之前的操作也不能再撤销；会先自动备份。`,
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
  importRef.value?.open()
}

async function removeSource(source: SourceInfo): Promise<void> {
  // Removing a source keeps a backup but clears the undo stack (design §5.1, §5.4).
  try {
    await ElMessageBox.confirm(
      `移除来源「${source.name}」？它的镜像会被删除，工作区不受影响。移除不能撤销，之前的操作也不能再撤销；会先自动备份。`,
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

async function copyMcpUrl(): Promise<void> {
  if (await copyText(mcpUrl.value)) ElMessage.success('已复制接入地址')
  else ElMessage.error('复制失败')
}

async function copyMcpConfig(): Promise<void> {
  if (await copyText(mcpConfigSnippet.value)) ElMessage.success('已复制客户端配置 JSON')
  else ElMessage.error('复制失败')
}

function historyRowClass({ row }: { row: AuditEntry }): string {
  return row.undone_at ? 'is-undone' : ''
}

onMounted(() => {
  void loadStats()
  api.insights
    .status()
    .then((s) => {
      insightsEnabled.value = s.enabled
    })
    .catch(() => {
      insightsEnabled.value = null
    })
})

watch(revision, () => {
  void loadStats()
})
</script>

<template>
  <div class="ws-page">
    <header class="ws-head">
      <div>
        <h1 class="ws-title">工作台</h1>
        <p class="ws-sub">本地书签中枢 · 多来源只读镜像、可编辑工作区与 MCP 接入配置</p>
      </div>
      <div class="ws-head-actions">
        <router-link to="/resources" class="ws-link-btn">进入资源管理</router-link>
        <el-button type="primary" :icon="Upload" @click="importRef?.open()">导入书签</el-button>
      </div>
    </header>

    <div class="ws-metrics">
      <div v-for="card in cards" :key="card.label" class="ws-metric">
        <div class="ws-metric-label">{{ card.label }}</div>
        <div class="ws-metric-value">{{ card.value ?? '—' }}</div>
      </div>
    </div>

    <div class="ws-columns">
      <section class="ws-block">
        <div class="ws-block-head">
          <div class="ws-block-title">书签来源 ({{ stats?.sources.length ?? 0 }})</div>
          <span class="bf-pill bf-pill--muted">只读镜像 · 不修改浏览器原文件</span>
        </div>
        <el-table
          v-loading="loading"
          :data="stats?.sources ?? []"
          empty-text="还没有来源，点击右上角「导入书签」开始"
        >
          <el-table-column label="名称" min-width="160" show-overflow-tooltip>
            <template #default="{ row }: { row: SourceInfo }">
              <span class="ws-source-name">{{ row.name }}</span>
            </template>
          </el-table-column>
          <el-table-column label="条目数" width="84" prop="item_count" align="right" />
          <el-table-column label="导入时间" width="146">
            <template #default="{ row }: { row: SourceInfo }">
              <span class="ws-time">{{ formatTime(row.imported_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="140" align="right">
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

      <div class="ws-side">
        <section class="ws-block">
          <div class="ws-block-head">
            <div class="ws-block-title">最近操作</div>
            <span class="ws-hint">支持按栈撤销</span>
          </div>
          <el-table
            :data="historyItems"
            :show-header="false"
            empty-text="还没有操作记录"
            :row-class-name="historyRowClass"
          >
            <el-table-column width="136">
              <template #default="{ row }: { row: AuditEntry }">
                <span class="ws-time">{{ formatTime(row.created_at) }}</span>
              </template>
            </el-table-column>
            <el-table-column min-width="140" show-overflow-tooltip>
              <template #default="{ row }: { row: AuditEntry }">{{ row.label || row.action }}</template>
            </el-table-column>
            <el-table-column width="68" align="right">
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
        </section>

        <section class="ws-block">
          <div class="ws-block-head">
            <div class="ws-block-title">MCP 只读接入</div>
            <span class="bf-pill" :class="insightsEnabled ? 'bf-pill--brand' : 'bf-pill--muted'">
              <template v-if="insightsEnabled === null">模式未确认</template>
              <template v-else>{{ insightsEnabled ? '竞赛模式' : '标准模式' }} · {{ exposedTools.length }} 工具</template>
            </span>
          </div>
          <p class="ws-mcp-desc">
            供 Claude Desktop / Cursor 等客户端通过 Streamable HTTP 只读查询本地书签，所有工具均不触发隐式外联抓取。
          </p>
          <div class="ws-mcp">
            <el-input :model-value="mcpUrl" placeholder="等待桌面后端就绪" readonly class="ws-mcp-input" />
            <el-button :icon="CopyDocument" :disabled="!mcpUrl" @click="copyMcpUrl">复制地址</el-button>
          </div>
          <div v-if="insightsEnabled !== null" class="ws-tools">
            <span v-for="tool in exposedTools" :key="tool" class="ws-tool-chip">{{ tool }}</span>
          </div>
          <div v-if="mcpUrl" class="ws-mcp-footer">
            <el-button link type="primary" size="small" @click="showMcpConfig = !showMcpConfig">
              {{ showMcpConfig ? '收起客户端配置片段' : '查看客户端配置片段 (JSON)' }}
            </el-button>
            <el-button v-if="showMcpConfig" link size="small" @click="copyMcpConfig">
              复制 JSON
            </el-button>
          </div>
          <pre v-if="mcpUrl && showMcpConfig" class="ws-mcp-code">{{ mcpConfigSnippet }}</pre>
        </section>

        <DesktopRuntimeCard />
      </div>
    </div>

    <ImportDialog ref="importRef" @imported="invalidate" />
  </div>
</template>

<style scoped>
.ws-page {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-5);
  min-height: 0;
  max-width: 1320px;
  width: 100%;
  margin: 0 auto;
  padding-bottom: var(--space-4);
  overflow: auto;
}

.ws-head {
  display: flex;
  flex: none;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-6);
}

.ws-head-actions {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.ws-link-btn {
  display: inline-flex;
  align-items: center;
  height: 32px;
  padding: 0 var(--space-5);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-elev);
  color: var(--text-2);
  font-size: var(--text-13);
  font-weight: 500;
  text-decoration: none;
  transition: all var(--motion-fast) var(--ease);
}

.ws-link-btn:hover {
  border-color: var(--border-strong);
  background: var(--bg-subtle);
  color: var(--text);
}

.ws-title {
  font-family: var(--font-serif);
  font-size: var(--text-26);
  font-weight: 600;
  line-height: 1.2;
}

.ws-sub {
  margin-top: var(--space-1);
  color: var(--text-3);
  font-size: var(--text-12);
}

/* Compact horizontal metric strip instead of 4 bulky dashboard cards */
.ws-metrics {
  display: grid;
  flex: none;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  border: 1px solid var(--border);
  border-radius: var(--radius-xl);
  background: var(--bg-elev);
  overflow: hidden;
}

.ws-metric {
  padding: var(--space-4) var(--space-6);
  border-right: 1px solid var(--border);
}

.ws-metric:last-child {
  border-right: none;
}

.ws-metric-label {
  color: var(--text-3);
  font-size: var(--text-12);
}

.ws-metric-value {
  margin-top: 2px;
  font-size: 22px;
  font-weight: 600;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
  color: var(--text);
}

.ws-columns {
  display: grid;
  grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
  gap: var(--space-5);
  align-items: start;
}

.ws-side {
  display: grid;
  gap: var(--space-5);
}

.ws-block {
  padding: var(--space-5) var(--space-6);
  border: 1px solid var(--border);
  border-radius: var(--radius-xl);
  background: var(--bg-elev);
}

.ws-block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}

.ws-block-title {
  font-size: var(--text-14);
  font-weight: 600;
  color: var(--text);
}

.ws-hint {
  color: var(--text-3);
  font-size: var(--text-11);
}

.ws-source-name {
  font-weight: 500;
  color: var(--text);
}

.ws-time {
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

.ws-mcp-desc {
  margin-bottom: var(--space-3);
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.55;
}

.ws-mcp {
  display: flex;
  gap: var(--space-2);
}

.ws-mcp-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-size: var(--text-12);
}

.ws-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: var(--space-3);
}

.ws-tool-chip {
  padding: 2px 7px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: var(--text-11);
}

.ws-mcp-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: var(--space-3);
}

.ws-mcp-code {
  margin: var(--space-2) 0 0;
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: var(--text-11);
  line-height: 1.55;
  overflow-x: auto;
}

.ws-block :deep(.is-undone) {
  color: var(--text-4);
}

.ws-undone {
  color: var(--text-3);
  font-size: var(--text-12);
}

@media (max-width: 1100px) {
  .ws-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .ws-metric:nth-child(2) {
    border-right: none;
  }

  .ws-metric:nth-child(1),
  .ws-metric:nth-child(2) {
    border-bottom: 1px solid var(--border);
  }

  .ws-columns {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
