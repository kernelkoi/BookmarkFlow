<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { RefreshRight } from '@element-plus/icons-vue'
import {
  type DesktopBackendStatus,
  type DesktopConfig,
  getBackendStatus,
  getDefaultExportDir,
  getDesktopConfig,
  isDesktopApp,
  pickExportDir,
  restartBackend,
  setDesktopConfig,
} from '../utils/desktop'
import { copyText, reportError } from '../utils/ui'

withDefaults(defineProps<{ flat?: boolean }>(), { flat: false })

const visible = isDesktopApp()
const backend = ref<DesktopBackendStatus | null>(null)
const config = ref<DesktopConfig>({
  close_to_tray: true,
  autostart: false,
  native_notifications: true,
  fetch_proxy_url: '',
  export_dir: '',
})
const proxyDraft = ref('')
const savingProxy = ref(false)
const pickingExportDir = ref(false)
const defaultExportDir = ref('')
const restarting = ref(false)
let pollTimer: number | null = null
let restartRefreshTimer: number | null = null

const STATE_LABELS: Record<string, { label: string; cls: string }> = {
  running: { label: '后端运行中', cls: 'bf-pill--ok' },
  starting: { label: '正在启动', cls: 'bf-pill--warn' },
  restarting: { label: '后端重启中', cls: 'bf-pill--warn' },
  crashed: { label: '后端已异常退出', cls: 'bf-pill--err' },
  stopped: { label: '已停止', cls: 'bf-pill--muted' },
}

async function refreshStatus(): Promise<void> {
  if (!visible) return
  try {
    backend.value = await getBackendStatus()
  } catch {
    // Ignore transient IPC errors while shell is initializing.
  }
}

async function loadConfig(): Promise<void> {
  if (!visible) return
  try {
    const cfg = await getDesktopConfig()
    if (cfg) {
      config.value = cfg
      proxyDraft.value = cfg.fetch_proxy_url ?? ''
    }
  } catch {
    // Ignore transient IPC errors while shell is initializing.
  }
}

async function loadDefaultExportDir(): Promise<void> {
  if (!visible) return
  try {
    defaultExportDir.value = await getDefaultExportDir()
  } catch {
    // The card still explains the default in plain words if the path is unavailable.
  }
}

async function updateConfig(
  patch: Partial<DesktopConfig>,
  successMessage = '桌面端设置已保存',
): Promise<void> {
  const next: DesktopConfig = { ...config.value, ...patch }
  try {
    const saved = await setDesktopConfig(next)
    if (saved) config.value = saved
    ElMessage.success(successMessage)
  } catch (err) {
    reportError(err)
  }
}

async function chooseExportDir(): Promise<void> {
  pickingExportDir.value = true
  try {
    const picked = await pickExportDir()
    if (!picked) return
    await updateConfig({ export_dir: picked }, `导出默认文件夹已设为：${picked}`)
  } catch (err) {
    reportError(err)
  } finally {
    pickingExportDir.value = false
  }
}

async function clearExportDir(): Promise<void> {
  await updateConfig({ export_dir: '' }, '已恢复默认导出位置（系统下载文件夹）')
}

async function saveProxyAndRestart(): Promise<void> {
  savingProxy.value = true
  try {
    const next: DesktopConfig = { ...config.value, fetch_proxy_url: proxyDraft.value.trim() }
    const saved = await setDesktopConfig(next)
    if (saved) {
      config.value = saved
      proxyDraft.value = saved.fetch_proxy_url ?? ''
    }
    backend.value = await restartBackend()
    ElMessage.success(
      saved?.fetch_proxy_url ? '本机代理已保存并正在重启后端生效' : '已清除本机代理并正在重启后端恢复直连',
    )
    if (restartRefreshTimer !== null) window.clearTimeout(restartRefreshTimer)
    restartRefreshTimer = window.setTimeout(() => {
      restartRefreshTimer = null
      void refreshStatus()
    }, 1500)
  } catch (err) {
    reportError(err)
  } finally {
    savingProxy.value = false
  }
}

async function onRestart(): Promise<void> {
  restarting.value = true
  try {
    backend.value = await restartBackend()
    ElMessage.success('已触发后端重启')
    if (restartRefreshTimer !== null) window.clearTimeout(restartRefreshTimer)
    restartRefreshTimer = window.setTimeout(() => {
      restartRefreshTimer = null
      void refreshStatus()
    }, 1500)
  } catch (err) {
    reportError(err)
  } finally {
    restarting.value = false
  }
}

async function copyDataDir(): Promise<void> {
  const path = backend.value?.data_dir
  if (!path) return
  try {
    if (await copyText(path)) {
      ElMessage.success('已复制数据目录，可粘贴到文件资源管理器地址栏')
      return
    }
  } catch {
    // The WebView can deny clipboard access. The path remains selectable.
  }
  ElMessage.warning('复制失败，请手动选取目录路径')
}

onMounted(() => {
  if (!visible) return
  void loadConfig()
  void loadDefaultExportDir()
  void refreshStatus()
  pollTimer = window.setInterval(refreshStatus, 5000)
})

onBeforeUnmount(() => {
  if (pollTimer !== null) window.clearInterval(pollTimer)
  if (restartRefreshTimer !== null) window.clearTimeout(restartRefreshTimer)
})
</script>

<template>
  <section v-if="visible" class="dt-card" :class="{ 'is-flat': flat }">
    <div class="dt-head">
      <div class="dt-title">桌面端后台运行</div>
      <div v-if="backend" class="dt-badges">
        <span v-if="backend.port > 0" class="dt-port">127.0.0.1:{{ backend.port }}</span>
        <span class="bf-pill" :class="STATE_LABELS[backend.state]?.cls ?? 'bf-pill--muted'">
          {{ STATE_LABELS[backend.state]?.label ?? backend.state }}
        </span>
      </div>
    </div>

    <div v-if="backend?.last_error" class="dt-error">
      {{ backend.last_error }}
    </div>

    <div class="dt-switches">
      <label class="dt-row">
        <span>关闭窗口时最小化到系统托盘后台运行</span>
        <el-switch
          :model-value="config.close_to_tray"
          size="small"
          @change="(v: string | number | boolean) => updateConfig({ close_to_tray: Boolean(v) })"
        />
      </label>
      <label class="dt-row">
        <span>开机自动启动 BookmarkFlow</span>
        <el-switch
          :model-value="config.autostart"
          size="small"
          @change="(v: string | number | boolean) => updateConfig({ autostart: Boolean(v) })"
        />
      </label>
    </div>

    <div class="dt-proxy">
      <div class="dt-proxy-label">本机抓取代理（可选，解决 TUN/Fake-IP 下监控外网受阻）</div>
      <div class="dt-proxy-row">
        <el-input
          v-model="proxyDraft"
          size="small"
          clearable
          placeholder="例如 http://127.0.0.1:7897（留空默认直连）"
          @keyup.enter="saveProxyAndRestart"
        />
        <el-button size="small" type="primary" plain :loading="savingProxy" @click="saveProxyAndRestart">
          保存并重启
        </el-button>
      </div>
    </div>

    <div class="dt-proxy">
      <div class="dt-proxy-label">默认导出文件夹（导出文件自动保存到此，留空则保存到系统下载文件夹）</div>
      <div class="dt-proxy-row">
        <el-input
          :model-value="config.export_dir"
          size="small"
          readonly
          :placeholder="defaultExportDir ? `系统下载文件夹：${defaultExportDir}` : '系统下载文件夹'"
        />
        <el-button size="small" :loading="pickingExportDir" @click="chooseExportDir">
          选择文件夹
        </el-button>
        <el-button v-if="config.export_dir" size="small" plain @click="clearExportDir">
          恢复默认
        </el-button>
      </div>
    </div>

    <div v-if="backend?.data_dir" class="dt-path">
      <span>{{ backend.data_dir }}</span>
      <el-button size="small" link type="primary" @click="copyDataDir">复制数据目录</el-button>
    </div>
    <div class="dt-actions">
      <el-button size="small" :icon="RefreshRight" :loading="restarting" @click="onRestart">
        重启后端服务
      </el-button>
    </div>
  </section>
</template>

<style scoped>
.dt-path {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  font-size: var(--text-12);
  color: var(--text-2);
}

.dt-path span {
  overflow-wrap: anywhere;
  user-select: text;
}

.dt-card {
  padding: var(--space-5);
  border: 1px solid var(--border);
  border-radius: var(--radius-xl);
  background: var(--bg-elev);
}

.dt-card.is-flat {
  padding: 0;
  border: none;
  border-radius: 0;
  background: transparent;
}

.dt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-3);
}

.dt-title {
  font-size: var(--text-14);
  font-weight: 600;
  color: var(--text);
}

.dt-badges {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.dt-port {
  font-family: var(--font-mono, monospace);
  font-size: var(--text-12);
  color: var(--text-2);
}

.dt-error {
  margin-bottom: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-sm);
  background: var(--err-bg);
  color: var(--err);
  font-size: var(--text-12);
}

.dt-switches {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}

.dt-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: var(--text-13);
  color: var(--text-2);
}

.dt-actions {
  display: flex;
  gap: var(--space-2);
}

.dt-proxy {
  margin-bottom: var(--space-3);
}

.dt-proxy-label {
  margin-bottom: var(--space-1);
  font-size: var(--text-12);
  color: var(--text-2);
}

.dt-proxy-row {
  display: flex;
  gap: var(--space-2);
  align-items: center;
}
</style>
