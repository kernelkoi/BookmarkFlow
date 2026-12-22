<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { MonitorMode, MonitorPreview, MonitorTaskView, ResourceRow } from '../api/types'
import { reportError } from '../utils/ui'

const props = defineProps<{
  modelValue: boolean
  editingTask: MonitorTaskView | null
  prefill?: { url?: string; name?: string } | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'saved', task: MonitorTaskView): void
  (e: 'authorize', url: string): void
}>()

const MODE_OPTIONS: Array<{ value: MonitorMode; label: string; desc: string }> = [
  { value: 'links', label: '新增链接 / 文章', desc: '对比页面链接集合，发现新增条目（支持关键词过滤）' },
  { value: 'availability', label: '可用性 / HTTP 状态', desc: '检查站点是否可达及 HTTP 状态码变化' },
  { value: 'keyword', label: '关键词监控', desc: '监控页面正文与标题中指定关键词的新增命中' },
  { value: 'page_text', label: '全页正文变化', desc: '监控网页主体正文内容变化并展示前后对比' },
  { value: 'selector', label: '指定区域（CSS 选择器）', desc: '仅监控匹配 CSS 选择器的元素文本变化' },
  { value: 'json_api', label: 'API / JSON 字段', desc: '监控 JSON 接口指定字段路径的值变化' },
  { value: 'rss', label: 'RSS / Atom 更新', desc: '监控 RSS 2.0 或 Atom 订阅源的新增条目' },
]

const INTERVAL_PRESETS = [
  { label: '1 分钟', value: 60 },
  { label: '5 分钟', value: 300 },
  { label: '15 分钟', value: 900 },
  { label: '30 分钟', value: 1800 },
  { label: '1 小时', value: 3600 },
  { label: '6 小时', value: 21600 },
  { label: '24 小时', value: 86400 },
]

const saving = ref(false)
const loadingResources = ref(false)
const resourceOptions = ref<ResourceRow[]>([])
const selectedBookmarkUrl = ref('')

function selectBookmark(id: number): void {
  selectedBookmarkUrl.value = resourceOptions.value.find((item) => item.id === id)?.url ?? ''
}
const targetSource = ref<'url' | 'bookmark'>('url')
const urlCleanNote = ref('')

const TRACKING_PARAMS = new Set(['fbclid', 'gclid', 'spm', 'ref'])

function normalizeDirectUrl(): void {
  const raw = form.url.trim()
  urlCleanNote.value = ''
  if (!raw) return
  let candidate = raw
  const notes: string[] = []
  if (!/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(candidate)) {
    candidate = `https://${candidate}`
    notes.push('已自动补全 https://')
  }
  try {
    const parsed = new URL(candidate)
    if (parsed.hash) {
      parsed.hash = ''
      notes.push('已移除页内锚点')
    }
    let strippedTracking = false
    for (const key of [...parsed.searchParams.keys()]) {
      if (key.toLowerCase().startsWith('utm_') || TRACKING_PARAMS.has(key.toLowerCase())) {
        parsed.searchParams.delete(key)
        strippedTracking = true
      }
    }
    if (strippedTracking) notes.push('已清理追踪参数')
    form.url = parsed.toString()
    urlCleanNote.value = notes.join('，')
  } catch {
    form.url = raw
  }
}

const form = reactive({
  resource_id: undefined as number | undefined,
  url: '',
  name: '',
  mode: 'links' as MonitorMode,
  keyword: '',
  selector: '',
  json_path: '',
  expected_status: 200,
  interval_seconds: 300,
  max_retries: 5,
  authorize_url: true,
})

const isEdit = computed(() => props.editingTask !== null)
const dialogTitle = computed(() => (isEdit.value ? '编辑监控任务' : '新建网站监控'))
const currentModeDesc = computed(
  () => MODE_OPTIONS.find((m) => m.value === form.mode)?.desc ?? '',
)

let searchSeq = 0

async function searchBookmarks(q = ''): Promise<void> {
  const seq = ++searchSeq
  loadingResources.value = true
  try {
    const page = await api.resources.list({ q: q.trim() || undefined, limit: 40, offset: 0 })
    if (seq !== searchSeq) return
    resourceOptions.value = page.items.filter((item) => item.url.startsWith('https://'))
  } catch (err) {
    if (seq === searchSeq) reportError(err)
  } finally {
    if (seq === searchSeq) loadingResources.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    selectedBookmarkUrl.value = ''
    const task = props.editingTask
    if (task) {
      targetSource.value = 'bookmark'
      form.resource_id = task.resource_id
      form.url = task.url
      form.name = task.name || task.resource_title
      form.mode = task.mode
      form.keyword = task.keyword
      form.selector = String(task.config?.selector ?? '')
      form.json_path = String(task.config?.json_path ?? '')
      form.expected_status = Number(task.config?.expected_status ?? 200)
      form.interval_seconds = task.interval_seconds
      form.max_retries = task.max_retries
      form.authorize_url = false
    } else {
      targetSource.value = 'url'
      form.resource_id = undefined
      form.url = props.prefill?.url ?? ''
      form.name = props.prefill?.name ?? ''
      form.mode = 'links'
      form.keyword = ''
      form.selector = ''
      form.json_path = ''
      form.expected_status = 200
      form.interval_seconds = 300
      form.max_retries = 5
      form.authorize_url = true
      urlCleanNote.value = ''
      if (form.url) normalizeDirectUrl()
      searchBookmarks('')
    }
  },
)

function buildConfig(): Record<string, unknown> {
  if (form.mode === 'selector') return { selector: form.selector.trim() }
  if (form.mode === 'json_api') return { json_path: form.json_path.trim() }
  if (form.mode === 'availability') return { expected_status: form.expected_status }
  return {}
}

const preview = ref<MonitorPreview | null>(null)
const previewError = ref('')
const previewing = ref(false)
const needsGrant = ref(false)
let previewSequence = 0

function clearPreview(): void {
  previewSequence++
  preview.value = null
  previewError.value = ''
  previewing.value = false
  needsGrant.value = false
}

watch(
  () => [props.modelValue, props.editingTask, targetSource.value, form.resource_id,
    form.url, selectedBookmarkUrl.value, form.mode, form.keyword,
    form.selector, form.json_path, form.expected_status],
  clearPreview,
  { flush: 'sync' },
)

const previewUrl = computed(() => targetSource.value === 'url' || isEdit.value
  ? form.url.trim()
  : selectedBookmarkUrl.value)

function authorize(): void {
  clearPreview()
  emit('authorize', previewUrl.value)
}

function validateDraft(): boolean {
  if (form.mode === 'selector' && !form.selector.trim()) {
    ElMessage.warning('请填写 CSS 选择器')
    return false
  }
  if (form.mode === 'keyword' && !form.keyword.trim()) {
    ElMessage.warning('关键词监控必须填写关键词')
    return false
  }
  if (targetSource.value === 'url') {
    normalizeDirectUrl()
    if (!form.url.trim()) {
      ElMessage.warning('请输入目标公开 HTTPS 网址')
      return false
    }
  } else if (!form.resource_id || !previewUrl.value) {
    ElMessage.warning('请选择一个收藏资源并确认网址')
    return false
  }
  return true
}

const selectorNeedsPreview = computed(() => {
  if (form.mode !== 'selector') return false
  if (!isEdit.value || !props.editingTask) return true
  return form.selector.trim() !== String(props.editingTask.config?.selector ?? '')
})

async function runPreview(): Promise<void> {
  if (previewing.value || saving.value || !validateDraft()) return
  clearPreview()
  const seq = previewSequence
  previewing.value = true
  try {
    const result = await api.insights.previewMonitor({
      url: previewUrl.value,
      ...(targetSource.value === 'bookmark' ? { resource_id: form.resource_id } : {}),
      mode: form.mode,
      keyword: form.keyword.trim(),
      config: buildConfig(),
    })
    if (seq === previewSequence) preview.value = result
  } catch (err) {
    if (seq !== previewSequence) return
    needsGrant.value = err instanceof ApiError && ['network_disabled', 'url_not_allowed'].includes(err.code)
    previewError.value = needsGrant.value
      ? '请先授权目标网址及跳转地址，再重新试抓。授权会保留在本机。'
      : err instanceof ApiError ? err.message : '试抓失败，请稍后重试'
  } finally {
    if (seq === previewSequence) previewing.value = false
  }
}

async function submit(): Promise<void> {
  if (saving.value || previewing.value || !validateDraft()) return
  if (selectorNeedsPreview.value && (!preview.value || !preview.value.matched)) {
    ElMessage.warning('请先试抓并确认 CSS 区域能匹配到内容')
    return
  }

  saving.value = true
  try {
    let saved: MonitorTaskView
    if (isEdit.value && props.editingTask) {
      saved = await api.insights.updateMonitor(props.editingTask.id, {
        name: form.name.trim(),
        mode: form.mode,
        keyword: form.keyword.trim(),
        config: buildConfig(),
        interval_seconds: form.interval_seconds,
        max_retries: form.max_retries,
      })
      ElMessage.success('监控任务已更新')
    } else {
      saved = await api.insights.createMonitor({
        url: previewUrl.value,
        ...(targetSource.value === 'bookmark' ? { resource_id: form.resource_id } : {}),
        name: form.name.trim(),
        mode: form.mode,
        keyword: form.keyword.trim(),
        config: buildConfig(),
        interval_seconds: form.interval_seconds,
        max_retries: form.max_retries,
        authorize_url: form.authorize_url,
      })
      ElMessage.success('监控任务已创建')
    }
    emit('saved', saved)
    emit('update:modelValue', false)
  } catch (err) {
    reportError(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    width="540px"
    top="5vh"
    class="mf-dialog"
    destroy-on-close
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <el-form label-position="top" size="default" class="mf-form" @submit.prevent="submit">
      <template v-if="!isEdit">
        <el-form-item label="目标来源">
          <el-radio-group v-model="targetSource" size="small">
            <el-radio-button value="url">直接输入网址</el-radio-button>
            <el-radio-button value="bookmark">从已有收藏选择</el-radio-button>
          </el-radio-group>
        </el-form-item>

        <el-form-item v-if="targetSource === 'url'" label="目标网址（公开 HTTPS）" required>
          <el-input
            v-model="form.url"
            placeholder="https://example.com/releases"
            clearable
            @blur="normalizeDirectUrl"
          />
          <div class="mf-hint">
            仅支持标准 443 端口、无查询参数与凭据的公开 HTTPS 地址（粘贴时会自动补全协议并清理锚点/追踪参数）
          </div>
          <div class="mf-clean-note" role="status">{{ urlCleanNote }}</div>
        </el-form-item>

        <el-form-item v-else label="选择已有收藏（仅显示 HTTPS 资源）" required>
          <el-select
            v-model="form.resource_id"
            @change="selectBookmark"
            filterable
            remote
            reserve-keyword
            placeholder="搜索收藏标题或网址…"
            :remote-method="searchBookmarks"
            :loading="loadingResources"
            style="width: 100%"
          >
            <el-option
              v-for="item in resourceOptions"
              :key="item.id"
              :label="item.display_title"
              :value="item.id"
            >
              <div class="mf-res-opt">
                <span class="mf-res-title">{{ item.display_title }}</span>
                <span class="mf-res-url">{{ item.url }}</span>
              </div>
            </el-option>
          </el-select>
          <div v-if="selectedBookmarkUrl" class="mf-hint mf-target">{{ selectedBookmarkUrl }}</div>
        </el-form-item>
      </template>

      <el-form-item v-else label="目标网址">
        <el-input :model-value="form.url" disabled />
      </el-form-item>

      <div class="mf-row">
        <el-form-item label="任务名称（可选）" class="mf-col">
          <el-input v-model="form.name" placeholder="留空则使用网站标题" maxlength="120" />
        </el-form-item>

        <el-form-item label="检查频率" class="mf-col-narrow">
          <el-select v-model="form.interval_seconds" style="width: 100%">
            <el-option
              v-for="preset in INTERVAL_PRESETS"
              :key="preset.value"
              :label="preset.label"
              :value="preset.value"
            />
          </el-select>
        </el-form-item>
      </div>

      <el-form-item label="监控模式" required>
        <el-select v-model="form.mode" style="width: 100%">
          <el-option
            v-for="opt in MODE_OPTIONS"
            :key="opt.value"
            :label="opt.label"
            :value="opt.value"
          />
        </el-select>
        <div class="mf-hint">{{ currentModeDesc }}</div>
      </el-form-item>

      <el-form-item
        v-if="form.mode === 'links' || form.mode === 'keyword' || form.mode === 'rss'"
        :label="form.mode === 'keyword' ? '监控关键词（必填）' : '关键词过滤（可选）'"
        :required="form.mode === 'keyword'"
      >
        <el-input
          v-model="form.keyword"
          placeholder="如：release、安全更新、CVE"
          maxlength="200"
          clearable
        />
      </el-form-item>

      <el-form-item v-if="form.mode === 'selector'" label="CSS 选择器" required>
        <el-input
          v-model="form.selector"
          placeholder="如：main .release-item, #status, ul > li.active"
          maxlength="200"
          clearable
        />
        <div class="mf-hint">支持标签、#id、.class、[attr=val]、后代空格、子代 &gt; 与逗号组合</div>
        <div class="mf-hint">只解析网站返回的 HTML，不执行 JavaScript。动态渲染区域可能无法监控。</div>
      </el-form-item>

      <el-form-item v-if="form.mode === 'json_api'" label="JSON 字段路径（可选）">
        <el-input
          v-model="form.json_path"
          placeholder="如：latest.version 或 items[0].tag_name（留空监控整个 JSON）"
          maxlength="200"
          clearable
        />
      </el-form-item>

      <el-form-item v-if="form.mode === 'availability'" label="期望 HTTP 状态码">
        <el-input-number v-model="form.expected_status" :min="100" :max="599" />
      </el-form-item>

      <el-form-item v-if="!isEdit">
        <el-checkbox v-model="form.authorize_url">
          创建时将该网址加入本机授权白名单（允许后台定时抓取）
        </el-checkbox>
      </el-form-item>

      <div class="mf-preview-card" role="status" aria-live="polite">
        <div class="mf-preview-head">
          <span class="mf-preview-title">试抓预览</span>
          <el-button size="small" :loading="previewing" :disabled="saving" @click="runPreview">
            立即试抓
          </el-button>
        </div>
        <div class="mf-preview">
          <template v-if="preview">
            <strong :class="{ 'mf-warning': !preview.matched }">HTTP {{ preview.http_status }} · {{ preview.summary }}</strong>
            <pre v-if="preview.sample">{{ preview.sample }}</pre>
          </template>
          <template v-else-if="previewError">
            <span class="mf-warning">{{ previewError }}</span>
            <el-button v-if="needsGrant" link type="primary" @click="authorize">授权网站</el-button>
          </template>
          <span v-else class="mf-preview-muted">
            {{ previewing ? '正在抓取并解析…' : '试抓仅访问已授权网址，不保存结果。' }}
          </span>
        </div>
      </div>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="saving" :disabled="previewing" @click="submit">
        {{ isEdit ? '保存修改' : '创建监控' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
:global(.mf-dialog.el-dialog) {
  display: flex;
  flex-direction: column;
  max-height: 90vh;
  max-width: 96vw;
}

:global(.mf-dialog .el-dialog__body) {
  overflow-y: auto;
}

.mf-preview-card {
  margin-top: var(--space-2);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
}

.mf-preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-2);
}

.mf-preview-title {
  font-size: var(--text-12);
  font-weight: 600;
  color: var(--text-2);
}

.mf-preview {
  text-align: left;
  font-size: var(--text-12);
  color: var(--text-2);
  overflow-wrap: anywhere;
}

.mf-preview-muted {
  color: var(--text-3);
}

.mf-warning {
  color: var(--el-color-warning-dark-2);
}

.mf-preview pre {
  margin: 6px 0 0;
  max-height: 15vh;
  overflow-y: auto;
  white-space: pre-wrap;
  font-family: var(--font-mono);
}

.mf-form :deep(.el-form-item) {
  margin-bottom: var(--space-5);
}

.mf-row {
  display: flex;
  gap: var(--space-4);
}

.mf-col {
  flex: 1;
}

.mf-col-narrow {
  width: 150px;
  flex: none;
}

.mf-hint {
  margin-top: 4px;
  color: var(--text-3);
  font-size: var(--text-12);
  line-height: 1.4;
}

.mf-target {
  overflow-wrap: anywhere;
}

.mf-clean-note {
  width: 100%;
  min-height: 1.4em;
  margin-top: 4px;
  color: var(--brand);
  font-size: var(--text-12);
  line-height: 1.4;
}

.mf-res-opt {
  display: flex;
  flex-direction: column;
  line-height: 1.3;
  padding: 2px 0;
}

.mf-res-title {
  color: var(--text);
  font-size: var(--text-13);
}

.mf-res-url {
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--text-11);
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
