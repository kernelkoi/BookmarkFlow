<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument, FolderOpened, Upload } from '@element-plus/icons-vue'
import { api } from '../api'
import type { AuditEntry, BackupInfo, SourceInfo, StatsOut } from '../api/types'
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
const mcpExpanded = ref(false)
const showMcpConfig = ref(false)
const backupsOpen = ref(false)
const backupsLoading = ref(false)
const backupsFailed = ref(false)
const backups = ref<BackupInfo[]>([])
const importRef = ref<InstanceType<typeof ImportDialog>>()

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

async function openBackups(): Promise<void> {
  backupsOpen.value = true
  if (backupsLoading.value) return
  backupsFailed.value = false
  backups.value = []
  backupsLoading.value = true
  try {
    backups.value = await api.system.backups()
  } catch (error) {
    backupsFailed.value = true
    reportError(error)
  } finally {
    backupsLoading.value = false
  }
}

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
        <p class="ws-sub">本地书签中枢 · 聚合多浏览器书签、整理工作区与自动监控网页变化</p>
      </div>
      <div class="ws-head-actions">
        <el-button :icon="FolderOpened" @click="openBackups">本地备份</el-button>
        <router-link to="/resources" class="ws-link-btn">进入资源管理</router-link>
        <el-button type="primary" :icon="Upload" @click="importRef?.open()">导入书签</el-button>
      </div>
    </header>

    <section v-if="stats && stats.sources.length === 0" class="ws-onboard">
      <div class="ws-onboard-head">
        <strong>快速开始</strong>
        <span>所有数据仅保存在本机，导入过程只读，不会修改你的浏览器书签。</span>
      </div>
      <div class="ws-onboard-steps">
        <button type="button" class="ws-step" @click="importRef?.open()">
          <span class="ws-step-num">1</span>
          <div>
            <div class="ws-step-title">导入书签来源</div>
            <div class="ws-step-desc">一键扫描本机 Chrome / Edge 书签，或拖入导出的 HTML 文件</div>
          </div>
        </button>
        <router-link to="/resources" class="ws-step">
          <span class="ws-step-num">2</span>
          <div>
            <div class="ws-step-title">整理工作区与去重</div>
            <div class="ws-step-desc">跨来源统一检索、按目录归档，支持随时撤销</div>
          </div>
        </router-link>
        <router-link :to="insightsEnabled ? '/monitors' : '/search'" class="ws-step">
          <span class="ws-step-num">3</span>
          <div>
            <div class="ws-step-title">{{ insightsEnabled ? '开启网站变化监控' : '快速检索收藏' }}</div>
            <div class="ws-step-desc">
              {{
                insightsEnabled
                  ? '关注更新页、RSS 或关键词变化，自动推送桌面与消息提醒'
                  : '按 Ctrl+K 随时检索全部已导入的书签标题与网址'
              }}
            </div>
          </div>
        </router-link>
      </div>
    </section>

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
            <div class="ws-block-title">MCP 只读接入（开发者）</div>
            <div class="ws-mcp-head-right">
              <span class="bf-pill" :class="insightsEnabled ? 'bf-pill--brand' : 'bf-pill--muted'">
                <template v-if="insightsEnabled === null">模式未确认</template>
                <template v-else>{{ insightsEnabled ? '完整模式' : '基础模式' }} · {{ exposedTools.length }} 工具</template>
              </span>
              <el-button link type="primary" size="small" @click="mcpExpanded = !mcpExpanded">
                {{ mcpExpanded ? '收起' : '展开配置' }}
              </el-button>
            </div>
          </div>
          <p v-if="!mcpExpanded" class="ws-mcp-desc ws-mcp-desc--compact">
            支持 Claude Desktop / Cursor 只读连接本地书签库，点击「展开配置」获取地址与 JSON。
          </p>
          <template v-else>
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
          </template>
        </section>

        <DesktopRuntimeCard />
      </div>
    </div>

    <el-dialog v-model="backupsOpen" title="本地自动备份" width="580px">
      <p class="ws-backup-hint">
        这里仅列出数据目录中 backups 文件夹的轮换备份。升级前的固定备份单独保存在 backups-migration 文件夹。
      </p>
      <el-table
        v-loading="backupsLoading"
        :data="backups"
        size="small"
        max-height="320"
        :empty-text="backupsFailed ? '备份列表加载失败' : '还没有轮换备份记录'"
      >
        <el-table-column prop="filename" label="备份文件" min-width="220" show-overflow-tooltip />
        <el-table-column label="大小" width="96" align="right">
          <template #default="{ row }: { row: BackupInfo }">{{ formatBytes(row.size_bytes) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="150">
          <template #default="{ row }: { row: BackupInfo }">
            <span class="ws-time">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
      </el-table>
      <details class="ws-restore">
        <summary>如何安全恢复备份</summary>
        <ol>
          <li>核对文件名、时间和大小。列表仅显示文件信息，未校验备份完整性。</li>
          <li>完全退出桌面端（含托盘），停止服务，关闭数据库工具，再另存当前数据目录。</li>
          <li>按用户手册第六节，使用相同库版本和数据目录执行 --restore，传入备份绝对路径。请勿直接覆盖数据库文件。</li>
          <li>恢复 v4 后，先核对授权网站和通知渠道，再手动恢复监控任务。</li>
        </ol>
      </details>
      <template #footer>
        <el-button v-if="backupsFailed" @click="openBackups">重试</el-button>
        <el-button @click="backupsOpen = false">关闭</el-button>
      </template>
    </el-dialog>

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

.ws-onboard {
  padding: var(--space-5);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-elev);
}

.ws-onboard-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-3);
  margin-bottom: var(--space-4);
  font-size: var(--text-13);
  color: var(--text-2);
}

.ws-onboard-head strong {
  font-size: var(--text-14);
  color: var(--text);
}

.ws-onboard-steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--space-4);
}

.ws-step {
  display: flex;
  align-items: flex-start;
  gap: var(--space-3);
  padding: var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: inherit;
  text-align: left;
  text-decoration: none;
  cursor: pointer;
  transition: border-color 0.15s ease;
}

.ws-step:hover {
  border-color: var(--brand);
}

.ws-step-num {
  display: grid;
  flex: none;
  width: 22px;
  height: 22px;
  place-items: center;
  border-radius: 999px;
  background: var(--brand);
  color: #fff;
  font-size: var(--text-12);
  font-weight: 600;
}

.ws-step-title {
  font-size: var(--text-13);
  font-weight: 600;
  color: var(--text);
  margin-bottom: 2px;
}

.ws-step-desc {
  font-size: var(--text-12);
  color: var(--text-2);
  line-height: 1.45;
}

.ws-mcp-head-right {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.ws-mcp-desc--compact {
  margin-bottom: 0;
}

.ws-restore {
  margin-top: var(--space-4);
  color: var(--text-2);
  font-size: var(--text-13);
  line-height: 1.6;
}

.ws-restore summary {
  cursor: pointer;
  color: var(--brand);
}

.ws-backup-hint {
  margin: 0 0 var(--space-4);
  font-size: var(--text-13);
  color: var(--text-2);
  line-height: 1.5;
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
