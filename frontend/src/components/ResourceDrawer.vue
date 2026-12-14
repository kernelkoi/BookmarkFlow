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

const { invalidate } = useHistory()

const pickerRef = ref<InstanceType<typeof FolderPicker>>()

const visible = ref(false)
const loading = ref(false)
const saving = ref(false)
const detail = ref<ResourceDetail | null>(null)
const form = reactive({ title: '', url: '' })
/** Workspace folders holding the resource, as "parent / folder" paths. */
const folderPaths = ref<string[]>([])

const dirty = computed(
  () => detail.value !== null && (form.title !== detail.value.title || form.url.trim() !== detail.value.url),
)
const webUrl = computed(() => detail.value !== null && isWebUrl(detail.value.url))

let workspaceTree: WsFolderNode[] = []
/** Bumped on every open, so a slow earlier fetch cannot overwrite a newer resource (F10). */
let openSeq = 0

function collectPaths(list: WsFolderNode[] | null | undefined, prefix: string, into: Map<number, string>): void {
  for (const folder of list ?? []) {
    const path = prefix ? `${prefix} / ${folder.name}` : folder.name
    into.set(folder.id, path)
    collectPaths(folder.children, path, into)
  }
}

function apply(resource: ResourceDetail): void {
  detail.value = resource
  Object.assign(form, { title: resource.title, url: resource.url })
  const paths = new Map<number, string>()
  collectPaths(workspaceTree, '', paths)
  folderPaths.value = (resource.workspace_folder_ids ?? []).map((id) =>
    id === 0 ? '未整理' : (paths.get(id) ?? `#${id}`),
  )
}

/** Fetch the workspace tree once, then show `resource`, unless a newer open superseded it. */
async function show(resource: Promise<ResourceDetail>, seq?: number): Promise<void> {
  const [loaded, tree] = await Promise.all([resource, api.workspace.tree()])
  if (seq !== undefined && seq !== openSeq) return
  workspaceTree = tree
  apply(loaded)
}

async function open(resourceId: number): Promise<void> {
  const seq = ++openSeq
  detail.value = null
  visible.value = true
  loading.value = true
  try {
    await show(api.resources.get(resourceId), seq)
  } catch (error) {
    if (seq !== openSeq) return
    visible.value = false
    reportError(error)
  } finally {
    if (seq === openSeq) loading.value = false
  }
}

async function save(): Promise<void> {
  const resource = detail.value
  if (!resource || !dirty.value || saving.value) return
  const url = form.url.trim()
  if (!url) {
    ElMessage.warning('地址不能为空')
    return
  }
  const body: UpdateResourceIn = {}
  if (form.title !== resource.title) body.title = form.title
  if (url !== resource.url) body.url = url
  saving.value = true
  try {
    apply(await api.resources.update(resource.id, body))
    ElMessage.success('已保存')
    await invalidate()
  } catch (error) {
    reportError(error)
  } finally {
    saving.value = false
  }
}

async function addToWorkspace(): Promise<void> {
  const resource = detail.value
  const target = await pickerRef.value?.open()
  if (!resource || !target) return
  try {
    const result = await api.workspace.copy({ resource_ids: [resource.id], target_folder_id: target.id })
    ElMessage.success(formatCopyResult(result, target.name))
    await show(api.resources.get(resource.id))
    await invalidate()
  } catch (error) {
    reportError(error)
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
            <el-button type="primary" :loading="saving" @click="save">保存修改</el-button>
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
          <el-button type="primary" :icon="Plus" @click="addToWorkspace">加入工作区</el-button>
          <el-button :icon="Link" :disabled="!webUrl" @click="openPage">打开网页</el-button>
          <el-button :icon="CopyDocument" @click="copyLink">复制链接</el-button>
        </div>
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
