<script lang="ts">
import { shallowRef } from 'vue'
import type { ImportReport } from '../api/types'

/** Outcome of one import step (browser scan or HTML upload). */
interface StepOutcome {
  name: string
  reports: ImportReport[]
  error: string
  /** URL nodes the browser held before import; lets the result explain skipped/merged counts. */
  expected?: number
}

// Retain the latest report in memory when the import page navigates to the library.
const lastBatch = shallowRef<StepOutcome[]>([])
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import type { UploadUserFile } from 'element-plus'
import { Check, Monitor, UploadFilled } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { messageOf } from '../api/client'
import { importWithConfirmation } from '../utils/importConfirmation'
import type { BrowserProfile, DiscoveredBrowser, ScanTarget, SourceInfo } from '../api/types'
import { formatSkipReason, formatTime, skippedTotal } from '../utils/format'
import { reportError } from '../utils/ui'
import { useBasket } from '../composables/basket'

/** One browser profile found by `discover`, with its checkbox state and existing mirror. */
interface ProfileRow extends BrowserProfile {
  kind: string
  label: string
  imported: boolean
  source: SourceInfo | null
  selected: boolean
}

const emit = defineEmits<{ imported: [newItems: number | null] }>()
const mode = ref<'browser' | 'html' | 'report'>('browser')
const hasReport = computed(() => lastBatch.value.length > 0)
const router = useRouter()
const basket = useBasket()

const visible = ref(false)
const loading = ref(false)
const importing = ref(false)
const loadError = ref('')
const profiles = ref<ProfileRow[]>([])
const fileList = ref<UploadUserFile[]>([])
const outcomes = ref<StepOutcome[]>([])

const files = computed<File[]>(() => fileList.value.flatMap((file) => (file.raw instanceof File ? [file.raw] : [])))
const hasSelection = computed(() => files.value.length > 0 || profiles.value.some((p) => p.selected))

/** The source that already mirrors this profile, if any. */
function findSource(sources: SourceInfo[], kind: string, profile: string): SourceInfo | null {
  return sources.find((s) => s.kind === kind && (s.profile === profile || s.location === profile)) ?? null
}

function toProfiles(browsers: DiscoveredBrowser[], sources: SourceInfo[]): ProfileRow[] {
  return browsers.flatMap((browser) =>
    (browser.profiles ?? []).map((profile) => {
      const source = findSource(sources, browser.kind, profile.profile)
      return {
        ...profile,
        kind: browser.kind,
        label: browser.label,
        imported: source !== null,
        source,
        selected: false,
      }
    }),
  )
}

let request = 0
async function loadProfiles(id: number): Promise<void> {
  const [discovered, sources] = await Promise.all([api.sources.discover(), api.sources.list()])
  if (id === request) profiles.value = toProfiles(discovered.browsers ?? [], sources)
}

async function open(
  pick: 'browser' | 'html' | 'report' = 'browser',
  initialFiles: UploadUserFile[] = [],
): Promise<void> {
  if (importing.value) return
  const id = ++request
  mode.value = pick
  visible.value = true
  outcomes.value = pick === 'report' ? lastBatch.value : []
  fileList.value = [...initialFiles]
  profiles.value = []
  loadError.value = ''
  loading.value = pick === 'browser'
  if (!loading.value) return
  try {
    await loadProfiles(id)
  } catch (error) {
    if (id === request) loadError.value = messageOf(error)
  } finally {
    if (id === request) loading.value = false
  }
}

/**
 * Run one step; its failure is reported as text instead of hiding the other step's result.
 *
 * An empty import that would replace an existing mirror is refused with
 * `empty_replace_requires_confirmation`. Only after the user confirms is the same step retried
 * with `allow_empty_replace: true`; the backend then replaces the mirror (after its own backup).
 */
async function runStep(
  name: string,
  names: string[],
  step: (allowEmptyReplace: boolean) => Promise<ImportReport[]>,
  expected?: number,
): Promise<StepOutcome> {
  try {
    const reports = await importWithConfirmation(names, step)
    return { name, reports: reports ?? [], error: reports ? '' : '已取消本批次空导入，未做改动', expected }
  } catch (error) {
    return { name, reports: [], error: messageOf(error), expected }
  }
}

async function runImport(): Promise<void> {
  if (!hasSelection.value || importing.value || loading.value) return
  const chosen = profiles.value.filter((p) => p.selected)
  const targets: ScanTarget[] = chosen.map((p) => ({ kind: p.kind, profile: p.profile }))
  const expected = chosen.reduce((sum, p) => sum + p.bookmark_count, 0)
  const picked = files.value

  importing.value = true
  try {
    const sources = await api.sources.list()
    const fileNames = picked.map((file) => file.name.trim())
    const profileNames = chosen.map((p) => `${p.label} · ${p.profile_name || p.profile}`)
    const replaced = sources.filter((source) => source.kind === 'html_file'
      ? fileNames.includes(source.location)
      : targets.some((t) => t.kind === source.kind && t.profile === source.profile))
    if (replaced.length) {
      const names = replaced.map((s) => s.name).join('」、「')
      try {
        await ElMessageBox.confirm(
          `将替换已有来源「${names}」的镜像。「我的文件夹」不受影响，替换前会自动备份，但之前的撤销历史会清空。`,
          '重新导入',
          { type: 'warning', confirmButtonText: '替换并导入', cancelButtonText: '取消' },
        )
      } catch {
        return
      }
    }
    const results: StepOutcome[] = []
    if (targets.length) {
      results.push(await runStep('本机浏览器', profileNames, (allow) => api.sources.scan(targets, allow), expected))
    }
    if (picked.length) {
      results.push(await runStep('书签 HTML 文件', fileNames, (allow) => api.sources.importHtml(picked, allow)))
    }
    outcomes.value = results
    lastBatch.value = results
    // A re-imported source's mirror is replaced, so any entries picked from it are stale (F02).
    for (const outcome of results) {
      for (const report of outcome.reports) {
        if (report.ok !== false && report.replaced && report.source_id) {
          basket.removeSource(report.source_id)
        }
      }
    }
    // The selections are consumed; the "已导入" marks are re-read from the server.
    profiles.value.forEach((p) => {
      p.selected = false
    })
    fileList.value = []
    if (results.some((step) => step.reports.some((report) => report.ok !== false))) {
      const reports = results.flatMap((step) => step.reports)
      const complete = results.every((step) => !step.error && step.reports.length > 0)
        && reports.every((r) => r.ok !== false && !r.replaced && !skippedTotal(r.skipped))
      emit('imported', complete ? reports.reduce((total, r) => total + r.items, 0) : null)
      if (mode.value === 'browser') await loadProfiles(request).catch(reportError)
    }
  } catch (error) {
    reportError(error)
  } finally {
    importing.value = false
  }
}

/** Open the imported source in the resource tree. */
function viewSource(sourceId: number): void {
  visible.value = false
  void router.push({ path: '/resources', query: { source: String(sourceId) } })
}

/** Why the final resource count differs from the browser's bookmark count. */
function explain(report: ImportReport, expected?: number): string {
  const parts: string[] = []
  const skipped = skippedTotal(report.skipped)
  if (expected && expected > 0) {
    parts.push(`扫描 ${expected} 个书签`)
    if (skipped > 0) parts.push(`跳过 ${skipped} 条（${reasonText(report)}）`)
    parts.push(`写入 ${report.items} 条`)
  } else if (skipped > 0) {
    parts.push(`跳过 ${skipped} 条（${reasonText(report)}）`)
  }
  const merged = report.resources_new + report.resources_existing
  if (report.resources_existing > 0) {
    parts.push(`归并为 ${merged} 个资源（${report.resources_existing} 个地址已存在）`)
  } else {
    parts.push(`生成 ${merged} 个资源`)
  }
  return parts.join(' · ')
}

function reasonText(report: ImportReport): string {
  return Object.entries(report.skipped ?? {})
    .map(([reason, count]) => `${formatSkipReason(reason)} ${count}`)
    .join('、')
}

/** A one-line verdict for a step whose batch only partly succeeded (F06). */
function stepSummary(reports: ImportReport[]): string {
  const failed = reports.filter((report) => report.ok === false).length
  if (!failed) return ''
  if (failed === reports.length) return `全部失败：${failed} 个来源均未导入`
  return `部分成功：成功 ${reports.length - failed} 个，失败 ${failed} 个`
}

defineExpose({ open, hasReport })
</script>

<template>
  <el-dialog v-model="visible" :title="mode === 'report' ? '最近导入结果' : '导入书签'" width="min(580px, 94vw)" :close-on-click-modal="false"
    :show-close="!importing" :close-on-press-escape="!importing">
    <div class="import-body">
      <div v-if="mode === 'browser'" class="import-title">本机浏览器</div>
      <div v-if="mode === 'browser'" v-loading="loading" class="import-browser">
        <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon />
        <div v-else-if="!loading && !profiles.length" class="import-muted">没有发现本机浏览器的书签</div>
        <div v-for="p in profiles" :key="`${p.kind}:${p.profile}`" class="import-profile">
          <el-checkbox v-model="p.selected" :disabled="importing">
            <span class="import-profile-body">
              <span class="import-profile-main">
                <el-icon class="import-profile-icon"><Monitor /></el-icon>
                <span class="import-profile-name" :title="`${p.label} · ${p.profile_name}`">
                  {{ p.label }} · {{ p.profile_name || p.profile }}
                </span>
                <span v-if="p.imported" class="import-profile-badge">
                  <el-icon><Check /></el-icon>已导入
                </span>
              </span>
              <span class="import-profile-meta">
                配置目录 {{ p.profile }} · 当前 {{ p.bookmark_count }} 条
                <template v-if="p.source">
                  · 上次导入 {{ p.source.item_count }} 条（{{ formatTime(p.source.imported_at) }}）
                </template>
              </span>
              <span v-if="p.selected && p.imported" class="import-profile-warn">
                再次导入会替换镜像并清空撤销历史
              </span>
            </span>
          </el-checkbox>
        </div>
      </div>

      <div v-if="mode !== 'report'" class="import-title">书签 HTML 文件</div>
      <el-upload
        v-if="mode !== 'report'"
        v-model:file-list="fileList"
        class="import-upload"
        drag
        multiple
        :auto-upload="false"
        :disabled="importing"
        accept=".html,.htm"
      >
        <el-icon class="import-upload-icon"><UploadFilled /></el-icon>
        <div class="el-upload__text">拖入书签 HTML 文件到这里，或 <em>点击选择</em>（可多选）</div>
      </el-upload>

      <div v-if="outcomes.length" class="import-results">
        <div v-for="outcome in outcomes" :key="outcome.name" class="import-step">
          <div class="import-step-title">{{ outcome.name }}</div>
          <div v-if="stepSummary(outcome.reports)" class="import-partial">{{ stepSummary(outcome.reports) }}</div>
          <div v-if="outcome.error" class="import-error">{{ outcome.error }}</div>
          <div v-else-if="!outcome.reports.length" class="import-muted">没有产生结果</div>
          <div
            v-for="(report, index) in outcome.reports"
            :key="`${report.source_id}-${index}`"
            class="import-report"
          >
            <div class="import-report-head">
              <span class="import-report-name" :title="report.name">「{{ report.name }}」</span>
              <span v-if="report.ok === false" class="import-report-state is-failed">导入失败</span>
              <span v-else class="import-report-state" :class="{ 'is-replaced': report.replaced }">
                {{ report.replaced ? '已替换' : '已新建' }}
              </span>
              <span v-if="report.ok !== false" class="import-report-time">{{ report.duration_ms }} ms</span>
            </div>
            <template v-if="report.ok === false">
              <div class="import-error">{{ report.error || '导入失败，请重试' }}</div>
            </template>
            <template v-else>
              <div class="import-report-stats">
                <span><em>目录</em>{{ report.folders }}</span>
                <span><em>条目</em>{{ report.items }}</span>
                <span><em>新资源</em>{{ report.resources_new }}</span>
                <span v-if="report.resources_existing"><em>已有</em>{{ report.resources_existing }}</span>
                <span v-if="skippedTotal(report.skipped)"><em>跳过</em>{{ skippedTotal(report.skipped) }}</span>
              </div>
              <p class="import-report-note">{{ explain(report, outcome.reports.length === 1 ? outcome.expected : undefined) }}</p>
              <div class="import-report-actions">
                <el-button link type="primary" @click="viewSource(report.source_id)">查看来源</el-button>
              </div>
            </template>
          </div>
        </div>
      </div>
    </div>
    <template #footer>
      <el-button :disabled="importing" @click="visible = false">关闭</el-button>
      <el-button v-if="mode !== 'report'" type="primary" :disabled="!hasSelection || loading" :loading="importing" @click="runImport">导入</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.import-body {
  max-height: 70vh;
  overflow: auto;
}

.import-title {
  margin: var(--space-1) 0 var(--space-2);
  color: var(--text);
  font-size: var(--text-13);
  font-weight: 600;
}

.import-browser {
  min-height: 32px;
  max-height: 220px;
  overflow: auto;
}

.import-profile {
  padding: var(--space-1) 0;
}

.import-profile :deep(.el-checkbox) {
  display: flex;
  align-items: flex-start;
  width: 100%;
  height: auto;
}

.import-profile :deep(.el-checkbox__input) {
  margin-top: 3px;
}

.import-profile :deep(.el-checkbox__label) {
  display: block;
  width: 100%;
  min-width: 0;
  padding-left: var(--space-2);
  line-height: 1.5;
  white-space: normal;
}

.import-profile-body {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.import-profile-main {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
}

.import-profile-icon {
  flex: none;
  color: var(--text-3);
  font-size: 15px;
}

.import-profile-name {
  overflow: hidden;
  color: var(--text);
  font-size: var(--text-13);
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.import-profile-badge {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 2px;
  height: 18px;
  padding: 0 var(--space-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-pill);
  color: var(--text-3);
  font-size: var(--text-11);
  line-height: 1;
}

.import-profile-meta {
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

.import-profile-warn {
  color: var(--warn);
  font-size: var(--text-12);
}

.import-muted,
.import-error {
  font-size: var(--text-12);
}

.import-muted {
  color: var(--text-3);
}

.import-error {
  color: var(--err);
}

.import-upload-icon {
  margin-bottom: var(--space-2);
  font-size: 28px;
  color: var(--text-3);
}

.import-upload {
  width: 100%;
}

.import-upload :deep(.el-upload-dragger) {
  width: 100%;
  padding: var(--space-6);
}

.import-results {
  margin-top: var(--space-3);
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-subtle);
}

.import-step + .import-step {
  margin-top: var(--space-3);
}

.import-step-title {
  margin-bottom: var(--space-2);
  color: var(--text-3);
  font-size: var(--text-12);
}

.import-report {
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-elev);
}

.import-report + .import-report {
  margin-top: var(--space-2);
}

.import-report-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.import-report-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--text);
  font-size: var(--text-13);
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.import-report-state {
  flex: none;
  height: 18px;
  padding: 0 var(--space-2);
  border-radius: var(--radius-sm);
  background: color-mix(in srgb, var(--ok) 12%, transparent);
  color: var(--ok);
  font-size: var(--text-11);
  line-height: 18px;
}

.import-report-state.is-replaced {
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  color: var(--warn);
}

.import-report-state.is-failed {
  background: color-mix(in srgb, var(--err) 14%, transparent);
  color: var(--err);
}

.import-partial {
  margin-bottom: var(--space-2);
  color: var(--warn);
  font-size: var(--text-12);
  font-weight: 600;
}

.import-report-time {
  flex: none;
  color: var(--text-3);
  font-size: var(--text-11);
  font-variant-numeric: tabular-nums;
}

.import-report-stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-4);
  margin-top: var(--space-2);
  color: var(--text-2);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

.import-report-stats em {
  margin-right: var(--space-1);
  color: var(--text-3);
  font-style: normal;
}

.import-report-note {
  margin-top: var(--space-1);
  color: var(--text-3);
  font-size: var(--text-12);
  line-height: 1.5;
}

.import-report-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--space-1);
}
</style>
