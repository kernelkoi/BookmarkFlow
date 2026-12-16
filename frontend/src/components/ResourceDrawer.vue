<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { CopyDocument, Link, Plus } from '@element-plus/icons-vue'
import { api } from '../api'
import type { ResourceDetail, UpdateResourceIn, WsFolderNode } from '../api/types'
import { useHistory } from '../composables/history'
import { formatCopyResult, formatTime, isWebUrl } from '../utils/format'
import { copyText, reportError } from '../utils/ui'
import FolderPicker from './FolderPicker.vue'
import InsightsPanel from './InsightsPanel.vue'

const { invalidate } = useHistory()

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
/** Even reopening the same resource starts a new editing session. */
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
  const [loaded, tree] = await Promise.all([api.resources.get(id), api.workspace.tree()])
  if (!isCurrent(seq)) return
  workspaceTree = tree
  apply(loaded, baseline)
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
  const seq = openSeq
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
  const seq = openSeq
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

defineExpose({ open })
</script>

<template>
  <el-drawer v-model="visible" title="资源详情" size="500px">
    <div v-loading="loading" class="drawer-body">
      <template v-if="detail">
        <el-form label-width="48px" @submit.prevent="save">
          <el-form-item label="标题">
            <el-input v-model="form.title" @keyup.enter="onEnter" />
          </el-form-item>
          <el-form-item label="地址">
            <el-input v-model="form.url" @keyup.enter="onEnter" />
          </el-form-item>
          <div v-if="dirty" class="drawer-save">
            <el-button type="primary" :loading="pending === 'save'" :disabled="pending === 'copy'" @click="save">
              保存修改
            </el-button>
          </div>
        </el-form>

        <div class="drawer-section">来源目录 ({{ detail.occurrences.length }})</div>
        <div v-if="!detail.occurrences.length" class="drawer-muted">不在任何来源里</div>
        <div v-for="(occ, index) in detail.occurrences" :key="index" class="occ">
          <div class="occ-head">
            <span class="occ-source">{{ occ.source_name }}</span>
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
        <div class="drawer-muted">{{ folderPaths.length ? folderPaths.join('、') : '未加入工作区' }}</div>

        <div class="drawer-actions">
          <el-button type="primary" :icon="Plus" :disabled="pending !== null" @click="addToWorkspace">
            加入工作区
          </el-button>
          <el-button :icon="Link" :disabled="!webUrl" @click="openPage">打开网页</el-button>
          <el-button :icon="CopyDocument" @click="copyLink">复制链接</el-button>
        </div>

        <InsightsPanel :resource-id="detail.id" />
      </template>
    </div>
    <FolderPicker ref="pickerRef" />
  </el-drawer>
</template>

<style scoped>
.drawer-body {
  min-height: 200px;
}

.drawer-save {
  display: flex;
  justify-content: flex-end;
}

.drawer-section {
  margin: var(--space-6) 0 var(--space-2);
  color: var(--text);
  font-size: var(--text-13);
  font-weight: 600;
}

.drawer-muted {
  color: var(--text-3);
}

.occ {
  padding: var(--space-2) 0;
  border-bottom: 1px solid var(--border);
}

.occ-head {
  display: flex;
  gap: var(--space-2);
  line-height: 20px;
}

.occ-source {
  flex: none;
  font-weight: 600;
}

.occ-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.occ-time {
  flex: none;
  color: var(--text-3);
  font-size: var(--text-12);
}

.occ-original {
  color: var(--text-3);
  font-size: var(--text-12);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drawer-actions {
  display: flex;
  gap: var(--space-2);
  margin-top: var(--space-7);
}
</style>
