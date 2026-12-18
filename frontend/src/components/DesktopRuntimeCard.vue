<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Bell, RefreshRight } from '@element-plus/icons-vue'
import {
  type DesktopBackendStatus,
  type DesktopConfig,
  getBackendStatus,
  getDesktopConfig,
  isDesktopApp,
  restartBackend,
  sendTestNativeNotification,
  setDesktopConfig,
} from '../utils/desktop'
import { reportError } from '../utils/ui'

const visible = isDesktopApp()
const backend = ref<DesktopBackendStatus | null>(null)
const config = ref<DesktopConfig>({
  close_to_tray: true,
  autostart: false,
  native_notifications: true,
})
const restarting = ref(false)
let pollTimer: number | null = null

const STATE_LABELS: Record<string, { label: string; cls: string }> = {
  running: { label: '后端运行中', cls: 'bf-pill--ok' },
  starting: { label: '正在启动', cls: 'bf-pill--warn' },
  restarting: { label: '异常自动重启中', cls: 'bf-pill--warn' },
  crashed: { label: '后端已异常退出', cls: 'bf-pill--err' },
  stopped: { label: '已停止', cls: 'bf-pill--muted' },
}

async function refresh(): Promise<void> {
  if (!visible) return
  try {
    backend.value = await getBackendStatus()
    const cfg = await getDesktopConfig()
    if (cfg) config.value = cfg
  } catch {
    // Ignore transient IPC errors while shell is initializing.
  }
}

async function updateConfig(patch: Partial<DesktopConfig>): Promise<void> {
  const next: DesktopConfig = { ...config.value, ...patch }
  try {
    const saved = await setDesktopConfig(next)
    if (saved) config.value = saved
    ElMessage.success('桌面端设置已保存')
  } catch (err) {
    reportError(err)
  }
}

async function onRestart(): Promise<void> {
  restarting.value = true
  try {
    backend.value = await restartBackend()
    ElMessage.success('已触发后端重启')
  } catch (err) {
    reportError(err)
  } finally {
    restarting.value = false
  }
}

async function onTestToast(): Promise<void> {
  try {
    await sendTestNativeNotification()
  } catch (err) {
    reportError(err)
  }
}

onMounted(() => {
  if (!visible) return
  void refresh()
  pollTimer = window.setInterval(refresh, 5000)
})

onBeforeUnmount(() => {
  if (pollTimer !== null) window.clearInterval(pollTimer)
})
</script>

<template>
  <section v-if="visible" class="dt-card">
    <div class="dt-head">
      <div class="dt-title">桌面端后台运行</div>
      <span
        v-if="backend"
        class="bf-pill"
        :class="STATE_LABELS[backend.state]?.cls ?? 'bf-pill--muted'"
      >
        {{ STATE_LABELS[backend.state]?.label ?? backend.state }}
      </span>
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
      <label class="dt-row">
        <span>监控变化推送 Windows 原生桌面通知</span>
        <el-switch
          :model-value="config.native_notifications"
          size="small"
          @change="
            (v: string | number | boolean) => updateConfig({ native_notifications: Boolean(v) })
          "
        />
      </label>
    </div>

    <div class="dt-actions">
      <el-button size="small" :icon="RefreshRight" :loading="restarting" @click="onRestart">
        重启后端服务
      </el-button>
      <el-button size="small" :icon="Bell" @click="onTestToast">测试原生通知</el-button>
    </div>
  </section>
</template>

<style scoped>
.dt-card {
  padding: var(--space-5);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-elev);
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
</style>
