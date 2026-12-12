<script setup lang="ts">
import { computed, ref } from 'vue'
import type { UploadUserFile } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'
import { api } from '../api'
import { messageOf } from '../api/client'
import type { BrowserProfile, DiscoveredBrowser, ImportReport, ScanTarget, SourceInfo } from '../api/types'
import { formatReport } from '../utils/format'
import { reportError } from '../utils/ui'

/** One browser profile found by `discover`, with its checkbox state. */
interface ProfileRow extends BrowserProfile {
  kind: string
  label: string
  imported: boolean
  selected: boolean
}

/** Outcome of one import step (browser scan or HTML upload). */
interface StepOutcome {
  name: string
  reports: ImportReport[]
  error: string
}

const emit = defineEmits<{ imported: [] }>()

const visible = ref(false)
const loading = ref(false)
const importing = ref(false)
const loadError = ref('')
const profiles = ref<ProfileRow[]>([])
const fileList = ref<UploadUserFile[]>([])
const outcomes = ref<StepOutcome[]>([])

const files = computed<File[]>(() => fileList.value.flatMap((file) => (file.raw instanceof File ? [file.raw] : [])))
const hasSelection = computed(() => files.value.length > 0 || profiles.value.some((p) => p.selected))

/** A discovered profile is already imported when a source has the same kind and profile (or location). */
function isImported(sources: SourceInfo[], kind: string, profile: string): boolean {
  return sources.some((s) => s.kind === kind && (s.profile === profile || s.location === profile))
}

function toProfiles(browsers: DiscoveredBrowser[], sources: SourceInfo[]): ProfileRow[] {
  return browsers.flatMap((browser) =>
    (browser.profiles ?? []).map((profile) => ({
      ...profile,
      kind: browser.kind,
      label: browser.label,
      imported: isImported(sources, browser.kind, profile.profile),
      selected: false,
    })),
  )
}

async function loadProfiles(): Promise<void> {
  const [discovered, sources] = await Promise.all([api.sources.discover(), api.sources.list()])
  profiles.value = toProfiles(discovered.browsers ?? [], sources)
}

async function open(): Promise<void> {
  visible.value = true
  outcomes.value = []
  fileList.value = []
  profiles.value = []
  loadError.value = ''
  loading.value = true
  try {
    await loadProfiles()
  } catch (error) {
    loadError.value = messageOf(error)
  } finally {
    loading.value = false
  }
}

/** Run one step; its failure is reported as text instead of hiding the other step's result. */
async function runStep(name: string, step: () => Promise<ImportReport[]>): Promise<StepOutcome> {
  try {
    return { name, reports: await step(), error: '' }
  } catch (error) {
    return { name, reports: [], error: messageOf(error) }
  }
}

async function runImport(): Promise<void> {
  if (!hasSelection.value || importing.value) return
  const targets: ScanTarget[] = profiles.value
    .filter((p) => p.selected)
    .map((p) => ({ kind: p.kind, profile: p.profile }))
  const picked = files.value
  importing.value = true
  const results: StepOutcome[] = []
  if (targets.length) results.push(await runStep('本机浏览器', () => api.sources.scan(targets)))
  if (picked.length) results.push(await runStep('书签 HTML 文件', () => api.sources.importHtml(picked)))
  outcomes.value = results
  // The selections are consumed; the "已导入" marks are re-read from the server.
  profiles.value.forEach((p) => {
    p.selected = false
  })
  fileList.value = []
  importing.value = false
  if (results.some((r) => !r.error)) {
    emit('imported')
    await loadProfiles().catch(reportError)
  }
}

defineExpose({ open })
</script>

<template>
  <el-dialog v-model="visible" title="导入书签" width="560px" :close-on-click-modal="false">
    <div class="import-body">
      <div class="import-title">本机浏览器</div>
      <div v-loading="loading" class="import-browser">
        <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon />
        <div v-else-if="!loading && !profiles.length" class="import-muted">没有发现本机浏览器的书签</div>
        <div v-for="p in profiles" :key="`${p.kind}:${p.profile}`" class="import-profile">
          <el-checkbox v-model="p.selected">
            <span class="import-profile-name">{{ p.label }} / {{ p.profile_name || p.profile }}</span>
            <span class="import-muted">{{ p.bookmark_count }} 个书签</span>
            <el-tag v-if="p.imported" size="small" type="info">已导入</el-tag>
          </el-checkbox>
        </div>
      </div>

      <div class="import-title">书签 HTML 文件</div>
      <el-upload
        v-model:file-list="fileList"
        class="import-upload"
        drag
        multiple
        :auto-upload="false"
        accept=".html,.htm"
      >
        <el-icon class="import-upload-icon"><UploadFilled /></el-icon>
        <div class="el-upload__text">拖入书签 HTML 文件到这里，或 <em>点击选择</em>（可多选）</div>
      </el-upload>

      <div v-if="outcomes.length" class="import-results">
        <div v-for="outcome in outcomes" :key="outcome.name" class="import-step">
          <div class="import-title">{{ outcome.name }}</div>
          <div v-if="outcome.error" class="import-error">{{ outcome.error }}</div>
          <div v-else-if="!outcome.reports.length" class="import-muted">没有产生结果</div>
          <div v-for="report in outcome.reports" :key="report.source_id" class="import-report">
            「{{ report.name }}」{{ formatReport(report) }}
          </div>
        </div>
      </div>
    </div>
    <template #footer>
      <el-button @click="visible = false">关闭</el-button>
      <el-button type="primary" :disabled="!hasSelection" :loading="importing" @click="runImport">导入</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.import-body {
  max-height: 70vh;
  overflow: auto;
}

.import-title {
  margin: 4px 0 8px;
  font-weight: 600;
}

.import-browser {
  min-height: 32px;
  max-height: 220px;
  overflow: auto;
}

.import-profile {
  padding: 3px 0;
}

.import-profile :deep(.el-checkbox__label) {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.import-muted,
.import-error {
  font-size: 12px;
}

.import-muted {
  color: var(--el-text-color-secondary);
}

.import-error {
  color: var(--el-color-danger);
}

.import-upload-icon {
  margin-bottom: 8px;
  font-size: 28px;
  color: var(--el-text-color-secondary);
}

.import-upload {
  width: 100%;
}

.import-upload :deep(.el-upload-dragger) {
  width: 100%;
  padding: 16px;
}

.import-results {
  margin-top: 4px;
  padding: 8px 12px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
}

.import-step + .import-step {
  margin-top: 8px;
}

.import-report {
  line-height: 22px;
  word-break: break-all;
}
</style>
