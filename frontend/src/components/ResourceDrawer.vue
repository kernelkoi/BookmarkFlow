<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Close, CopyDocument, Link, Plus } from '@element-plus/icons-vue'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { ResourceDetail, UpdateResourceIn, WsFolderNode } from '../api/types'
import { useHistory } from '../composables/history'
import { formatCopyResult, formatTime, isWebUrl } from '../utils/format'
import { copyText, reportError } from '../utils/ui'
import FolderPicker from './FolderPicker.vue'
import InsightsPanel from './InsightsPanel.vue'

const props = withDefaults(defineProps<{ inline?: boolean }>(), { inline: false })

const { invalidate, revision } = useHistory()

const pickerRef = ref<InstanceType<typeof FolderPicker>>()

const visible = ref(false)
const loading = ref(false)
const pending = ref<'save' | 'copy' | null>(null)
const detail = ref<ResourceDetail | null>(null)
const form = reactive({ title: '', url: '' })
/** Workspace folders holding the resource, as "parent / folder" paths. */
const folderPaths = ref<string[]>([])

const dirty = computed(
  () => detail.value !== null && (form.title !== detail.value.title || form.url.trim() !== detail.value.url),
)
const webUrl = computed(() => detail.value !== null && isWebUrl(detail.value.url))

let workspaceTree: WsFolderNode[] = []
/** A new open, refresh or write supersedes any earlier detail read. */
let openSeq = 0
const isCurrent = (seq: number): boolean => visible.value && seq === openSeq

function collectPaths(list: WsFolderNode[] | null | undefined, prefix: string, into: Map<number, string>): void {
  for (const folder of list ?? []) {
    const path = prefix ? `${prefix} / ${folder.name}` : folder.name
    into.set(folder.id, path)
    collectPaths(folder.children, path, into)
  }
}

function apply(resource: ResourceDetail, baseline?: typeof form): void {
  detail.value = resource
  // Keep unsaved edits made before a copy or while a save was in flight.
  if (!baseline || form.title === baseline.title) form.title = resource.title
  if (!baseline || form.url === baseline.url) form.url = resource.url
  const paths = new Map<number, string>()
  collectPaths(workspaceTree, '', paths)
  folderPaths.value = (resource.workspace_folder_ids ?? []).map((id) =>
    id === 0 ? '未整理' : (paths.get(id) ?? `#${id}`),
  )
}

async function show(id: number, seq: number, baseline?: ResourceDetail): Promise<void> {
  while (isCurrent(seq)) {
    // Undo can race the initial read or the refresh after a copy. Retry only the reads.
    const startedAt = props.inline ? revision.value : null
    const [loaded, tree] = await Promise.all([api.resources.get(id), api.workspace.tree()])
    if (!isCurrent(seq)) return
    if (props.inline && startedAt !== revision.value) continue
    workspaceTree = tree
    apply(loaded, baseline)
    return
  }
}

async function open(resourceId: number): Promise<void> {
  const seq = ++openSeq
  pending.value = null
  detail.value = null
  visible.value = true
  loading.value = true
  try {
    await show(resourceId, seq)
  } catch (error) {
    if (!isCurrent(seq)) return
    visible.value = false
    reportError(error)
  } finally {
    if (seq === openSeq) loading.value = false
  }
}

function close(): void {
  visible.value = false
}

async function save(): Promise<void> {
  const resource = detail.value
  if (!resource || !dirty.value || pending.value || !visible.value) return
  const url = form.url.trim()
  if (!url) {
    ElMessage.warning('地址不能为空')
    return
  }
  const body: UpdateResourceIn = {}
  if (form.title !== resource.title) body.title = form.title
  if (url !== resource.url) body.url = url
  const seq = ++openSeq
  const submitted = { ...form }
  pending.value = 'save'
  try {
    const saved = await api.resources.update(resource.id, body)
    void invalidate()
    if (!isCurrent(seq)) return
    apply(saved, submitted)
    ElMessage.success('已保存')
  } catch (error) {
    if (isCurrent(seq)) reportError(error)
  } finally {
    if (seq === openSeq) pending.value = null
  }
}

async function addToWorkspace(): Promise<void> {
  const resource = detail.value
  if (!resource || pending.value || !visible.value) return
  const seq = ++openSeq
  pending.value = 'copy'
  try {
    const target = await pickerRef.value?.open()
    if (!target || !isCurrent(seq)) return
    const result = await api.workspace.copy({ resource_ids: [resource.id], target_folder_id: target.id })
    void invalidate()
    if (!isCurrent(seq)) return
    ElMessage.success(formatCopyResult(result, target.name))
    await show(resource.id, seq, resource)
  } catch (error) {
    if (isCurrent(seq)) reportError(error)
  } finally {
    if (seq === openSeq) pending.value = null
  }
}

function openPage(): void {
  const url = detail.value?.url
  if (url && isWebUrl(url)) window.open(url, '_blank', 'noopener,noreferrer')
}

async function copyLink(): Promise<void> {
  if (!detail.value) return
  if (await copyText(detail.value.url)) ElMessage.success('已复制链接')
  else ElMessage.error('复制失败')
}

/** Enter saves, except the Enter that confirms an IME composition. */
function onEnter(event: KeyboardEvent): void {
  if (!event.isComposing) void save()
}

if (props.inline) {
  // Undo or a list action can change the open resource. Our own writes refresh it directly.
  watch(revision, async () => {
    const baseline = detail.value
    if (!visible.value || pending.value || !baseline) return
    const seq = ++openSeq
    try {
      await show(baseline.id, seq, baseline)
    } catch (error) {
      if (!isCurrent(seq)) return
      if (error instanceof ApiError && error.status === 404) close()
      else reportError(error)
    }
  }, { flush: 'sync' })
}

defineExpose({ open, close, visible, detail })
</script>

<template>
  <!-- Inline 3rd-pane inspector mode (used inside ResourcesView 3-column workbench) -->
  <aside v-if="inline && visible" class="el-drawer bf-inspector" aria-label="资源详情">
    <div class="inspector-head">
      <span class="inspector-head-title">资源详情</span>
      <el-button
        link
        size="small"
        class="inspector-close"
        :icon="Close"
        title="收起详情面板 (Esc)"
        aria-label="关闭详情面板"
        @click="close"
      />
    </div>
    <div v-loading="loading" class="drawer-body inspector-scroll">
      <template v-if="detail">
        <el-form label-position="top" class="drawer-form" @submit.prevent="save">
          <el-form-item label="标题">
            <el-input v-model="form.title" @keyup.enter="onEnter" />
          </el-form-item>
          <el-form-item label="地址">
            <el-input v-model="form.url" class="drawer-url-input" @keyup.enter="onEnter" />
          </el-form-item>
          <div v-if="dirty" class="drawer-save">
            <el-button
              type="primary"
              size="small"
              :loading="pending === 'save'"
              :disabled="pending === 'copy'"
              @click="save"
            >
              保存修改
            </el-button>
          </div>
        </el-form>

        <div class="drawer-actions">
          <el-button type="primary" size="small" :icon="Plus" :disabled="pending !== null" @click="addToWorkspace">
            加入工作区
          </el-button>
          <el-button size="small" :icon="Link" :disabled="!webUrl" @click="openPage">打开网页</el-button>
          <el-button size="small" :icon="CopyDocument" @click="copyLink">复制链接</el-button>
          <router-link
            v-if="detail.url.startsWith('https://')"
            :to="{ path: '/monitors', query: { new: '1', url: detail.url, title: detail.title } }"
            class="el-button el-button--small drawer-monitor-link"
          >
            监控此网页
          </router-link>
        </div>

        <div class="drawer-block">
          <div class="drawer-section">来源目录 ({{ detail.occurrences.length }})</div>
          <div v-if="!detail.occurrences.length" class="drawer-muted">不在任何来源里</div>
          <div v-for="(occ, index) in detail.occurrences" :key="index" class="occ">
            <div class="occ-head">
              <span class="occ-source" :title="occ.source_name">{{ occ.source_name }}</span>
              <span class="occ-path" :title="occ.folder_path">{{ occ.folder_path || '—' }}</span>
              <span class="occ-time">{{ formatTime(occ.added_at) }}</span>
            </div>
            <div
              v-if="occ.original_title && occ.original_title !== detail.title"
              class="occ-original"
              :title="occ.original_title"
            >
              原始标题：{{ occ.original_title }}
            </div>
          </div>

          <div class="drawer-section">工作区目录</div>
          <div class="drawer-paths">
            <span v-for="path in folderPaths" :key="path" class="drawer-path-chip">{{ path }}</span>
            <span v-if="!folderPaths.length" class="drawer-muted">未加入工作区</span>
          </div>
        </div>

        <InsightsPanel :key="detail.url" :resource-id="detail.id" />
      </template>
    </div>
    <FolderPicker ref="pickerRef" />
  </aside>

  <!-- Classic slide-over drawer mode (used in SearchView) -->
  <el-drawer v-else-if="!inline" v-model="visible" title="资源详情" size="460px">
    <div v-loading="loading" class="drawer-body">
      <template v-if="detail">
        <el-form label-position="top" class="drawer-form" @submit.prevent="save">
          <el-form-item label="标题">
            <el-input v-model="form.title" @keyup.enter="onEnter" />
          </el-form-item>
          <el-form-item label="地址">
            <el-input v-model="form.url" class="drawer-url-input" @keyup.enter="onEnter" />
          </el-form-item>
          <div v-if="dirty" class="drawer-save">
            <el-button
              type="primary"
              size="small"
              :loading="pending === 'save'"
              :disabled="pending === 'copy'"
              @click="save"
            >
              保存修改
            </el-button>
          </div>
        </el-form>

        <div class="drawer-actions">
          <el-button type="primary" size="small" :icon="Plus" :disabled="pending !== null" @click="addToWorkspace">
            加入工作区
          </el-button>
          <el-button size="small" :icon="Link" :disabled="!webUrl" @click="openPage">打开网页</el-button>
          <el-button size="small" :icon="CopyDocument" @click="copyLink">复制链接</el-button>
          <router-link
            v-if="detail.url.startsWith('https://')"
            :to="{ path: '/monitors', query: { new: '1', url: detail.url, title: detail.title } }"
            class="el-button el-button--small drawer-monitor-link"
          >
            监控此网页
          </router-link>
        </div>

        <div class="drawer-block">
          <div class="drawer-section">来源目录 ({{ detail.occurrences.length }})</div>
          <div v-if="!detail.occurrences.length" class="drawer-muted">不在任何来源里</div>
          <div v-for="(occ, index) in detail.occurrences" :key="index" class="occ">
            <div class="occ-head">
              <span class="occ-source" :title="occ.source_name">{{ occ.source_name }}</span>
              <span class="occ-path" :title="occ.folder_path">{{ occ.folder_path || '—' }}</span>
              <span class="occ-time">{{ formatTime(occ.added_at) }}</span>
            </div>
            <div
              v-if="occ.original_title && occ.original_title !== detail.title"
              class="occ-original"
              :title="occ.original_title"
            >
              原始标题：{{ occ.original_title }}
            </div>
          </div>

          <div class="drawer-section">工作区目录</div>
          <div class="drawer-paths">
            <span v-for="path in folderPaths" :key="path" class="drawer-path-chip">{{ path }}</span>
            <span v-if="!folderPaths.length" class="drawer-muted">未加入工作区</span>
          </div>
        </div>

        <InsightsPanel :key="detail.url" :resource-id="detail.id" />
      </template>
    </div>
    <FolderPicker ref="pickerRef" />
  </el-drawer>
</template>

<style scoped>
.bf-inspector {
  position: relative;
  display: flex;
  flex: none;
  flex-direction: column;
  width: 396px;
  min-height: 0;
  border-left: 1px solid var(--border);
  background: var(--bg-elev);
  box-shadow: none;
}

.inspector-head {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  height: 44px;
  padding: 0 var(--space-5);
  border-bottom: 1px solid var(--border);
}

.inspector-head-title {
  color: var(--text-3);
  font-size: var(--text-12);
  font-weight: 600;
}

.inspector-close {
  color: var(--text-3);
}

.inspector-close:hover {
  color: var(--text);
}

.inspector-scroll {
  flex: 1 1 0;
  min-height: 0;
  padding: var(--space-5);
  overflow-y: auto;
}

.drawer-body {
  min-height: 200px;
}

.drawer-form :deep(.el-form-item) {
  margin-bottom: var(--space-3);
}

.drawer-form :deep(.el-form-item__label) {
  padding-bottom: 4px;
  font-size: var(--text-12);
  line-height: 1.3;
}

.drawer-url-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-size: var(--text-12);
}

.drawer-save {
  display: flex;
  justify-content: flex-end;
  margin-bottom: var(--space-3);
}

.drawer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-top: var(--space-2);
  padding-bottom: var(--space-4);
  border-bottom: 1px solid var(--border);
}

.drawer-monitor-link {
  text-decoration: none;
}

.drawer-block {
  padding-top: var(--space-1);
}

.drawer-section {
  margin: var(--space-4) 0 var(--space-2);
  color: var(--text-2);
  font-size: var(--text-12);
  font-weight: 600;
}

.drawer-muted {
  color: var(--text-3);
  font-size: var(--text-12);
}

.drawer-paths {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
}

.drawer-path-chip {
  overflow-wrap: anywhere;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--text-12);
}

.occ {
  padding: var(--space-2) var(--space-3);
  margin-bottom: var(--space-1);
  border-radius: var(--radius-sm);
  background: var(--bg);
}

.occ-head {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  font-size: var(--text-12);
}

.occ-source {
  max-width: 48%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-weight: 500;
}

.occ-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--text-2);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.occ-time {
  flex: none;
  color: var(--text-3);
  font-size: var(--text-11);
  font-variant-numeric: tabular-nums;
}

.occ-original {
  margin-top: 2px;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--text-11);
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 1200px) {
  .bf-inspector {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 30;
    box-shadow: var(--shadow-2);
  }
}
</style>
