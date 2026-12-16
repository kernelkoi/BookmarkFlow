<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { CopyDocument, Upload } from '@element-plus/icons-vue'
import { api } from '../api'
import type { AuditEntry, SourceInfo, StatsOut } from '../api/types'
import { useHistory } from '../composables/history'
import { useBasket } from '../composables/basket'
import ImportDialog from '../components/ImportDialog.vue'
import { formatReport, formatTime } from '../utils/format'
import { importWithConfirmation } from '../utils/importConfirmation'
import { copyText, reportError } from '../utils/ui'

const { items: historyItems, undoTopId, undoing, undo, revision, invalidate } = useHistory()
const basket = useBasket()

// Vite serves the app from another port in development, so the backend address is fixed there;
// in production the backend serving this page is the MCP host.
const MCP_URL = import.meta.env.DEV ? 'http://127.0.0.1:8000/agent/mcp' : `${window.location.origin}/agent/mcp`

const stats = ref<StatsOut | null>(null)
const loading = ref(false)
const busySourceId = ref<number | null>(null)
const importRef = ref<InstanceType<typeof ImportDialog>>()

const cards = computed(() => [
  { label: '资源总数', value: stats.value?.resources },
  { label: '工作区条目', value: stats.value?.workspace_items },
  { label: '来源数', value: stats.value?.sources.length },
  { label: '跨来源重复', value: stats.value?.duplicates_cross_source },
])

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
  if (await copyText(MCP_URL)) ElMessage.success('已复制接入地址')
  else ElMessage.error('复制失败')
}

function historyRowClass({ row }: { row: AuditEntry }): string {
  return row.undone_at ? 'is-undone' : ''
}

onMounted(() => {
  void loadStats()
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
        <p class="ws-sub">本地书签中枢 · 多来源镜像与工作区状态</p>
      </div>
      <el-button type="primary" :icon="Upload" @click="importRef?.open()">导入书签</el-button>
    </header>

    <div class="ws-stats">
      <div v-for="card in cards" :key="card.label" class="ws-stat">
        <div class="ws-stat-label">{{ card.label }}</div>
        <div class="ws-stat-value">{{ card.value ?? '—' }}</div>
      </div>
    </div>

    <div class="ws-columns">
      <section class="ws-block">
        <div class="ws-block-title">来源 ({{ stats?.sources.length ?? 0 }})</div>
        <el-table v-loading="loading" :data="stats?.sources ?? []" empty-text="还没有来源，请到「资源管理」导入书签">
          <el-table-column label="名称" min-width="160" show-overflow-tooltip>
            <template #default="{ row }: { row: SourceInfo }">{{ row.name }}</template>
          </el-table-column>
          <el-table-column label="条目数" width="90" prop="item_count" />
          <el-table-column label="导入时间" width="150">
            <template #default="{ row }: { row: SourceInfo }">{{ formatTime(row.imported_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="160">
            <template #default="{ row }: { row: SourceInfo }">
              <el-button link type="primary" :disabled="busySourceId !== null" :loading="busySourceId === row.id" @click="reimport(row)">重新导入</el-button>
              <el-button link type="danger" :disabled="busySourceId !== null" @click="removeSource(row)">移除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </section>

      <div class="ws-side">
        <section class="ws-block">
          <div class="ws-block-title">最近操作</div>
          <el-table
            :data="historyItems"
            :show-header="false"
            empty-text="还没有操作"
            :row-class-name="historyRowClass"
          >
            <el-table-column width="150">
              <template #default="{ row }: { row: AuditEntry }">{{ formatTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column min-width="140" show-overflow-tooltip>
              <template #default="{ row }: { row: AuditEntry }">{{ row.label || row.action }}</template>
            </el-table-column>
            <el-table-column width="80" align="right">
              <template #default="{ row }: { row: AuditEntry }">
                <el-button v-if="row.id === undoTopId" link type="primary" :loading="undoing" @click="undo">撤销</el-button>
                <span v-else-if="row.undone_at" class="ws-undone">已撤销</span>
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section class="ws-block">
          <div class="ws-block-title">MCP 服务</div>
          <div class="ws-mcp">
            <el-input :model-value="MCP_URL" readonly />
            <el-button :icon="CopyDocument" @click="copyMcpUrl">复制</el-button>
          </div>
        </section>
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
  gap: var(--space-6);
  min-height: 0;
  padding-bottom: var(--space-1);
  overflow: auto;
}

.ws-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-6);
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

.ws-stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--space-3);
}

.ws-stat {
  padding: var(--space-4) var(--space-6);
  border: 1px solid var(--border);
  border-radius: var(--radius-xl);
  background: var(--bg-elev);
}

.ws-stat-label {
  color: var(--text-3);
  font-size: var(--text-12);
}

.ws-stat-value {
  margin-top: var(--space-1);
  font-size: var(--text-26);
  font-weight: 600;
  line-height: 1.15;
  font-variant-numeric: tabular-nums;
}

.ws-columns {
  display: grid;
  grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
  gap: var(--space-4);
  align-items: start;
}

.ws-side {
  display: grid;
  gap: var(--space-4);
}

.ws-block {
  padding: var(--space-4) var(--space-6) var(--space-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-xl);
  background: var(--bg-elev);
}

.ws-block-title {
  margin-bottom: var(--space-2);
  font-size: var(--text-15);
  font-weight: 600;
}

.ws-mcp {
  display: flex;
  gap: var(--space-3);
  padding-bottom: var(--space-3);
}

.ws-block :deep(.is-undone) {
  color: var(--text-4);
}

.ws-undone {
  color: var(--text-3);
  font-size: var(--text-12);
}

@media (max-width: 1100px) {
  .ws-stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .ws-columns {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
