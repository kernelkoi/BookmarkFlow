<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { Close } from '@element-plus/icons-vue'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { ResourceDetail, UpdateResourceIn, WsFolderNode } from '../api/types'
import { useHistory } from '../composables/history'
import { formatCopyResult, isWebUrl } from '../utils/format'
import { copyText, reportError } from '../utils/ui'
import FolderPicker from './FolderPicker.vue'
import ResourceDrawerContent from './ResourceDrawerContent.vue'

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
  <!-- Keep the list mounted while inspecting a bookmark. -->
  <aside v-if="inline && visible" class="el-drawer bf-inspector" aria-label="书签详情">
    <div class="inspector-head">
      <span class="inspector-head-title">书签详情</span>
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
      <ResourceDrawerContent
        v-model:title="form.title"
        v-model:url="form.url"
        :detail="detail"
        :dirty="dirty"
        :pending="pending"
        :web-url="webUrl"
        :folder-paths="folderPaths"
        @save="save"
        @enter="onEnter"
        @add-to-workspace="addToWorkspace"
        @open-page="openPage"
        @copy-link="copyLink"
      />
    </div>
    <FolderPicker ref="pickerRef" />
  </aside>

  <!-- Standalone drawer -->
  <el-drawer v-else-if="!inline" v-model="visible" title="书签详情" size="min(460px, 100vw)">
    <div v-loading="loading" class="drawer-body">
      <ResourceDrawerContent
        v-model:title="form.title"
        v-model:url="form.url"
        :detail="detail"
        :dirty="dirty"
        :pending="pending"
        :web-url="webUrl"
        :folder-paths="folderPaths"
        @save="save"
        @enter="onEnter"
        @add-to-workspace="addToWorkspace"
        @open-page="openPage"
        @copy-link="copyLink"
      />
    </div>
    <FolderPicker ref="pickerRef" />
  </el-drawer>
</template>

<style scoped>
.bf-inspector {
  position: absolute;
  inset: 0 0 0 auto;
  z-index: 30;
  display: flex;
  flex: none;
  flex-direction: column;
  width: min(100%, clamp(400px, 35vw, 480px));
  min-height: 0;
  border-left: 1px solid var(--border);
  background: var(--bg-elev);
  box-shadow: var(--shadow-2);
}

.inspector-head {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  height: 56px;
  padding: 0 var(--space-5);
  border-bottom: 1px solid var(--border);
}

.inspector-head-title {
  color: var(--text);
  font-size: var(--text-15);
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

</style>
