<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { Bell, CopyDocument, Key, Refresh } from '@element-plus/icons-vue'
import { compact, collapsed } from '../composables/sidebar'
import { useTheme } from '../composables/theme'
import { api } from '../api'
import type { BackupInfo } from '../api/types'
import { useInsightsStatus } from '../composables/insights'
import { desktopMcpUrl, isDesktopApp } from '../utils/desktop'
import { formatTime } from '../utils/format'
import { copyText, reportError } from '../utils/ui'
import AllowlistDialog from './AllowlistDialog.vue'
import DesktopRuntimeCard from './DesktopRuntimeCard.vue'
import NotificationSettingsDialog from './NotificationSettingsDialog.vue'

const props = defineProps<{
  modelValue: boolean
  initialTab?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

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

const isDesktop = isDesktopApp()
const activeTab = ref('appearance')
const { dark, toggle } = useTheme()
const { insightsEnabled, ensureInsightsStatus } = useInsightsStatus()
const showMcpConfig = ref(false)

const backupsLoading = ref(false)
const backupsFailed = ref(false)
const backups = ref<BackupInfo[]>([])

const allowlistOpen = ref(false)
const notifSettingsOpen = ref(false)

const mcpUrl = computed(() => {
  if (isDesktop) return desktopMcpUrl.value
  return import.meta.env.DEV ? 'http://127.0.0.1:8000/agent/mcp' : `${window.location.origin}/agent/mcp`
})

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

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

async function loadBackups(): Promise<void> {
  if (backupsLoading.value) return
  backupsFailed.value = false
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

async function loadStatus(): Promise<void> {
  await ensureInsightsStatus()
}

async function copyMcpUrl(): Promise<void> {
  if (await copyText(mcpUrl.value)) ElMessage.success('已复制接入地址')
  else ElMessage.error('复制失败')
}

async function copyMcpConfig(): Promise<void> {
  if (await copyText(mcpConfigSnippet.value)) ElMessage.success('已复制客户端配置 JSON')
  else ElMessage.error('复制失败')
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    if (props.initialTab) {
      activeTab.value = props.initialTab
    } else if (!isDesktop && activeTab.value === 'desktop') {
      activeTab.value = 'backups'
    }
    void loadStatus()
    void loadBackups()
  },
)
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="应用设置"
    width="min(720px, 94vw)"
    top="7vh"
    class="st-dialog"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-tabs v-model="activeTab" class="st-tabs">
      <el-tab-pane label="外观与显示" name="appearance">
        <div class="appearance">
          <label>深色模式 <el-switch :model-value="dark" @change="toggle" /></label>
          <label>紧凑书签列表 <el-switch v-model="compact" /></label>
          <label>折叠侧边栏 <el-switch v-model="collapsed" /></label>
        </div>
      </el-tab-pane>
      <el-tab-pane v-if="isDesktop" label="桌面运行" name="desktop">
        <DesktopRuntimeCard flat />
      </el-tab-pane>

      <el-tab-pane label="备份与恢复" name="backups">
        <div class="st-head-row">
          <p class="st-desc">
            每次移除或替换书签来源前会自动创建轮换备份；升级前的固定备份保存在 backups-migration 目录。
          </p>
          <el-button size="small" :icon="Refresh" :loading="backupsLoading" @click="loadBackups">
            刷新
          </el-button>
        </div>
        <el-table
          v-loading="backupsLoading"
          :data="backups"
          size="small"
          max-height="260"
          :empty-text="backupsFailed ? '备份列表加载失败' : '还没有自动备份记录'"
        >
          <el-table-column prop="filename" label="备份文件" min-width="220" show-overflow-tooltip />
          <el-table-column label="大小" width="90" align="right">
            <template #default="{ row }: { row: BackupInfo }">{{ formatBytes(row.size_bytes) }}</template>
          </el-table-column>
          <el-table-column label="创建时间" width="150">
            <template #default="{ row }: { row: BackupInfo }">
              <span class="st-time">{{ formatTime(row.created_at) }}</span>
            </template>
          </el-table-column>
        </el-table>
        <details class="st-restore">
          <summary>如何安全恢复备份</summary>
          <ol>
            <li>核对文件名、时间和大小。列表仅显示文件信息，未校验备份完整性。</li>
            <li>完全退出桌面端（含托盘），停止服务，关闭数据库工具，再另存当前数据目录。</li>
            <li>按用户手册第六节，使用相同库版本和数据目录执行 --restore，传入备份绝对路径。请勿直接覆盖数据库文件。</li>
            <li>恢复后先核对授权网站和通知渠道，再手动恢复监控任务。</li>
          </ol>
        </details>
      </el-tab-pane>

      <el-tab-pane v-if="insightsEnabled" label="监控与安全" name="security">
        <div class="st-card-list">
          <div class="st-action-card">
            <div>
              <div class="st-action-title">授权网站白名单</div>
              <div class="st-action-desc">
                管理允许本机后台抓取的公开 HTTPS 网站，所有监控和网页摘录均受此白名单约束。
              </div>
            </div>
            <el-button size="small" :icon="Key" @click="allowlistOpen = true">管理白名单</el-button>
          </div>
        </div>
      </el-tab-pane>
      <el-tab-pane v-if="insightsEnabled" label="通知设置" name="notifications">
        <div class="st-card-list">
          <div class="st-action-card">
            <div>
              <div class="st-action-title">通知规则与提醒渠道</div>
              <div class="st-action-desc">
                配置应用内消息过滤条件、免打扰时段，以及 Windows 原生桌面通知开关。
              </div>
            </div>
            <el-button size="small" :icon="Bell" @click="notifSettingsOpen = true">通知设置</el-button>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="开发者 (MCP)" name="mcp">
        <div class="st-mcp-head">
          <span class="st-action-title">MCP 接入</span>
          <span class="bf-pill" :class="insightsEnabled ? 'bf-pill--brand' : 'bf-pill--muted'">
            <template v-if="insightsEnabled === null">检测中</template>
            <template v-else>{{ insightsEnabled ? '完整模式' : '基础模式' }} · {{ exposedTools.length }} 个只读工具</template>
          </span>
        </div>
        <p class="st-desc">
          默认只读。若已启用工作区写入，客户端还可整理或删除工作区内容。实际权限以服务端配置为准。
        </p>
        <div class="st-mcp-row">
          <el-input :model-value="mcpUrl" placeholder="等待本地服务就绪" readonly class="st-mcp-input" />
          <el-button :icon="CopyDocument" :disabled="!mcpUrl" @click="copyMcpUrl">复制地址</el-button>
        </div>
        <div v-if="insightsEnabled !== null" class="st-tools">
          <span v-for="tool in exposedTools" :key="tool" class="st-tool-chip">{{ tool }}</span>
        </div>
        <div v-if="mcpUrl" class="st-mcp-footer">
          <el-button link type="primary" size="small" @click="showMcpConfig = !showMcpConfig">
            {{ showMcpConfig ? '收起客户端配置片段' : '查看客户端配置片段 (JSON)' }}
          </el-button>
          <el-button v-if="showMcpConfig" link size="small" @click="copyMcpConfig">
            复制 JSON
          </el-button>
        </div>
        <pre v-if="mcpUrl && showMcpConfig" class="st-mcp-code">{{ mcpConfigSnippet }}</pre>
      </el-tab-pane>
    </el-tabs>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>

  <AllowlistDialog v-model="allowlistOpen" />
  <NotificationSettingsDialog v-model="notifSettingsOpen" />
</template>

<style scoped>
.appearance label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 4px;
  border-bottom: 1px solid var(--border);
}
.st-head-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-3);
  margin-bottom: var(--space-3);
}

.st-desc {
  margin: 0 0 var(--space-3);
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.55;
}

.st-time {
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

.st-restore {
  margin-top: var(--space-4);
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.6;
}

.st-restore summary {
  cursor: pointer;
  color: var(--brand);
  font-weight: 500;
}

.st-card-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}

.st-action-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  padding: var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg);
}

.st-action-title {
  font-size: var(--text-13);
  font-weight: 600;
  color: var(--text);
}

.st-action-desc {
  margin-top: 2px;
  font-size: var(--text-12);
  color: var(--text-2);
  line-height: 1.5;
}

.st-mcp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.st-mcp-row {
  display: flex;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}

.st-mcp-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-size: var(--text-12);
}

.st-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: var(--space-3);
}

.st-tool-chip {
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: var(--text-11);
}

.st-mcp-footer {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.st-mcp-code {
  margin: var(--space-2) 0 0;
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
  color: var(--text-2);
  font-family: var(--font-mono);
  font-size: var(--text-12);
  overflow: auto;
}
</style>
