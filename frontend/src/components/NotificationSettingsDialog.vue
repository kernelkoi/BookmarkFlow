<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { Delete, Plus } from '@element-plus/icons-vue'
import { api } from '../api'
import type { NotificationChannelView } from '../api/types'
import {
  type DesktopConfig,
  getDesktopConfig,
  isDesktopApp,
  sendTestNativeNotification,
  setDesktopConfig,
} from '../utils/desktop'
import { reportError } from '../utils/ui'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'saved'): void
}>()

const EVENT_KIND_OPTIONS = [
  { value: 'new_link', label: '新增链接' },
  { value: 'keyword_match', label: '关键词命中' },
  { value: 'text_changed', label: '全页正文变化' },
  { value: 'selector_changed', label: 'CSS 区域变化' },
  { value: 'json_changed', label: 'JSON 字段变化' },
  { value: 'rss_item', label: 'RSS 订阅更新' },
  { value: 'status_changed', label: '可用性状态变化' },
]

const CHANNEL_TYPE_LABELS: Record<string, string> = {
  in_app: '应用内消息中心',
  windows_toast: 'Windows 原生通知',
  webhook: 'Webhook（即将支持）',
  feishu: '飞书机器人（即将支持）',
}

const desktopMode = isDesktopApp()
const desktopConfig = ref<DesktopConfig | null>(null)
const activeTab = ref<'rules' | 'channels'>('rules')
const loading = ref(false)
const savingRule = ref(false)
const savingChannel = ref(false)
const channels = ref<NotificationChannelView[]>([])

const ruleForm = reactive({
  enabled: true,
  kinds: [] as string[],
  keyword_filter: '',
  quietEnabled: false,
  quiet_start_hour: 23,
  quiet_end_hour: 7,
})

const newChannel = reactive({
  channel_type: 'webhook' as 'windows_toast' | 'webhook' | 'feishu',
  name: '',
  webhook_url: '',
  secret: '',
})

async function loadAll(): Promise<void> {
  loading.value = true
  try {
    const [rule, chList, dtCfg] = await Promise.all([
      api.insights.getNotificationRule(0),
      api.insights.listNotificationChannels(),
      desktopMode ? getDesktopConfig().catch(() => null) : Promise.resolve(null),
    ])
    ruleForm.enabled = rule.enabled
    ruleForm.kinds = [...rule.kinds]
    ruleForm.keyword_filter = rule.keyword_filter
    ruleForm.quietEnabled = rule.quiet_start_hour !== null && rule.quiet_end_hour !== null
    ruleForm.quiet_start_hour = rule.quiet_start_hour ?? 23
    ruleForm.quiet_end_hour = rule.quiet_end_hour ?? 7
    channels.value = chList
    desktopConfig.value = dtCfg
  } catch (err) {
    reportError(err)
  } finally {
    loading.value = false
  }
}

async function toggleDesktopNativeToast(enabled: boolean): Promise<void> {
  if (!desktopConfig.value) return
  try {
    const saved = await setDesktopConfig({
      ...desktopConfig.value,
      native_notifications: enabled,
    })
    if (saved) desktopConfig.value = saved
    ElMessage.success(enabled ? '已开启 Windows 原生桌面通知' : '已关闭 Windows 原生桌面通知')
  } catch (err) {
    reportError(err)
  }
}

async function testDesktopToast(): Promise<void> {
  try {
    await sendTestNativeNotification()
  } catch (err) {
    reportError(err)
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) loadAll()
  },
)

async function saveRule(): Promise<void> {
  if (savingRule.value) return
  savingRule.value = true
  try {
    await api.insights.saveNotificationRule({
      task_id: 0,
      enabled: ruleForm.enabled,
      kinds: ruleForm.kinds,
      keyword_filter: ruleForm.keyword_filter.trim(),
      quiet_start_hour: ruleForm.quietEnabled ? ruleForm.quiet_start_hour : null,
      quiet_end_hour: ruleForm.quietEnabled ? ruleForm.quiet_end_hour : null,
    })
    ElMessage.success('全局通知规则已保存')
    emit('saved')
  } catch (err) {
    reportError(err)
  } finally {
    savingRule.value = false
  }
}

async function addChannel(): Promise<void> {
  if (savingChannel.value) return
  if (!newChannel.name.trim()) {
    ElMessage.warning('请填写渠道名称')
    return
  }
  savingChannel.value = true
  try {
    const config: Record<string, unknown> = {}
    if (newChannel.channel_type === 'webhook' || newChannel.channel_type === 'feishu') {
      if (newChannel.webhook_url.trim()) config.webhook_url = newChannel.webhook_url.trim()
      if (newChannel.secret.trim()) config.secret = newChannel.secret.trim()
    }
    await api.insights.saveNotificationChannel({
      channel_type: newChannel.channel_type,
      name: newChannel.name.trim(),
      enabled: false,
      config,
    })
    newChannel.name = ''
    newChannel.webhook_url = ''
    newChannel.secret = ''
    channels.value = await api.insights.listNotificationChannels()
    ElMessage.success('已保存扩展渠道配置')
  } catch (err) {
    reportError(err)
  } finally {
    savingChannel.value = false
  }
}

async function deleteChannel(id: number): Promise<void> {
  try {
    await api.insights.deleteNotificationChannel(id)
    channels.value = await api.insights.listNotificationChannels()
    ElMessage.success('已删除渠道配置')
  } catch (err) {
    reportError(err)
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="通知规则与渠道设置"
    width="620px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-tabs v-model="activeTab" v-loading="loading">
      <el-tab-pane label="通知条件规则" name="rules">
        <el-form label-position="top" size="default">
          <el-form-item label="启用应用内监控通知">
            <el-switch v-model="ruleForm.enabled" />
          </el-form-item>

          <el-form-item label="仅通知指定事件类型（留空表示全部类型）">
            <el-checkbox-group v-model="ruleForm.kinds">
              <el-checkbox
                v-for="opt in EVENT_KIND_OPTIONS"
                :key="opt.value"
                :value="opt.value"
              >
                {{ opt.label }}
              </el-checkbox>
            </el-checkbox-group>
          </el-form-item>

          <el-form-item label="全局关键词过滤（可选，仅包含关键词的变化才通知）">
            <el-input
              v-model="ruleForm.keyword_filter"
              placeholder="如：安全、release、降价"
              maxlength="200"
              clearable
            />
          </el-form-item>

          <el-form-item label="免打扰时段（本机时间）">
            <div class="ns-quiet">
              <el-switch v-model="ruleForm.quietEnabled" />
              <template v-if="ruleForm.quietEnabled">
                <el-input-number
                  v-model="ruleForm.quiet_start_hour"
                  :min="0"
                  :max="23"
                  size="small"
                />
                <span>点 至</span>
                <el-input-number
                  v-model="ruleForm.quiet_end_hour"
                  :min="0"
                  :max="23"
                  size="small"
                />
                <span>点</span>
              </template>
            </div>
          </el-form-item>

          <el-button type="primary" :loading="savingRule" @click="saveRule">保存规则</el-button>
        </el-form>
      </el-tab-pane>

      <el-tab-pane label="通知渠道扩展" name="channels">
        <div v-if="desktopMode && desktopConfig" class="ns-desktop-box">
          <div class="ns-desktop-info">
            <div class="ns-desktop-title">Windows 原生桌面通知</div>
            <div class="ns-desktop-desc">监控发现新变化时直接推送系统通知横幅（已接入桌面端）</div>
          </div>
          <div class="ns-desktop-actions">
            <el-button size="small" @click="testDesktopToast">测试通知</el-button>
            <el-switch
              :model-value="desktopConfig.native_notifications"
              @change="(v: string | number | boolean) => toggleDesktopNativeToast(Boolean(v))"
            />
          </div>
        </div>

        <p class="ns-intro">
          应用内消息中心默认启用并始终可用。
        </p>

        <details class="ns-reserved" :open="channels.length > 0">
          <summary>预留外部渠道（Webhook / 飞书机器人 · 暂未启用自动外发）</summary>
          <p class="ns-reserved-note">
            当前仅支持预先保存配置，敏感凭据展示时自动打码，且从备份恢复时自动禁用外部渠道。
          </p>
          <div class="ns-ch-form">
            <div class="ns-ch-row">
              <el-select v-model="newChannel.channel_type" size="small" style="width: 190px">
                <el-option v-if="!desktopMode" label="Windows 原生通知（仅桌面端）" value="windows_toast" />
                <el-option label="Webhook（预留）" value="webhook" />
                <el-option label="飞书机器人（预留）" value="feishu" />
              </el-select>
              <el-input
                v-model="newChannel.name"
                size="small"
                placeholder="渠道名称（如：飞书技术群）"
                style="flex: 1"
              />
              <el-button
                size="small"
                type="primary"
                :icon="Plus"
                :loading="savingChannel"
                @click="addChannel"
              >
                保存配置
              </el-button>
            </div>
            <div
              v-if="newChannel.channel_type === 'webhook' || newChannel.channel_type === 'feishu'"
              class="ns-ch-row"
            >
              <el-input
                v-model="newChannel.webhook_url"
                size="small"
                :placeholder="
                  newChannel.channel_type === 'feishu'
                    ? 'https://open.feishu.cn/open-apis/bot/v2/hook/...'
                    : 'https://hooks.example.com/...'
                "
                style="flex: 1"
              />
              <el-input
                v-model="newChannel.secret"
                size="small"
                type="password"
                show-password
                placeholder="签名密钥（可选）"
                style="width: 180px"
              />
            </div>
          </div>

          <el-table v-if="channels.length > 0" :data="channels" size="small" max-height="220">
            <el-table-column prop="name" label="名称" min-width="140" />
            <el-table-column label="渠道类型" width="170">
              <template #default="{ row }">
                {{ CHANNEL_TYPE_LABELS[row.channel_type] ?? row.channel_type }}
              </template>
            </el-table-column>
            <el-table-column label="状态" width="110">
              <template #default="{ row }">
                <span class="bf-pill" :class="row.implemented ? 'bf-pill--ok' : 'bf-pill--muted'">
                  {{ row.implemented ? '已接入' : '接口已预留' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="68" align="center">
              <template #default="{ row }">
                <el-button
                  link
                  type="danger"
                  :icon="Delete"
                  @click="deleteChannel(row.id)"
                />
              </template>
            </el-table-column>
          </el-table>
        </details>
      </el-tab-pane>
    </el-tabs>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.ns-quiet {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  font-size: var(--text-13);
  color: var(--text-2);
}

.ns-intro {
  margin: 0 0 var(--space-3);
  font-size: var(--text-12);
  color: var(--text-2);
  line-height: 1.5;
}

.ns-reserved {
  margin-top: var(--space-2);
  padding: var(--space-3) var(--space-4);
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.ns-reserved summary {
  cursor: pointer;
  color: var(--text-2);
  font-size: var(--text-12);
  font-weight: 500;
}

.ns-reserved-note {
  margin: var(--space-2) 0 var(--space-3);
  font-size: var(--text-12);
  color: var(--text-3);
  line-height: 1.5;
}

.ns-desktop-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  margin-bottom: var(--space-4);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-elev);
}

.ns-desktop-title {
  font-size: var(--text-13);
  font-weight: 600;
  color: var(--text);
}

.ns-desktop-desc {
  font-size: var(--text-12);
  color: var(--text-2);
}

.ns-desktop-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-3);
}

.ns-ch-form {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}

.ns-ch-row {
  display: flex;
  gap: var(--space-2);
  align-items: center;
}
</style>
