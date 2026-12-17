<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref } from 'vue'
import type { TreeInstance } from 'element-plus'
import { api } from '../api'
import { messageOf } from '../api/client'
import type { WsFolderNode } from '../api/types'

export interface FolderChoice {
  /** Workspace folder id; `0` is the workspace root ("未整理"). */
  id: number
  name: string
}

interface Option {
  id: number
  name: string
  children?: Option[]
}

defineProps<{ title?: string }>()

const visible = ref(false)
const loading = ref(false)
const loadError = ref('')
const treeRef = ref<TreeInstance>()
const options = ref<Option[]>([])
const selectedId = ref<number | null>(null)
const byId = new Map<number, Option>()

let settleOpen: ((choice: FolderChoice | null) => void) | null = null

function toOptions(list: WsFolderNode[] | null | undefined): Option[] {
  return (list ?? []).map((folder) => {
    const option: Option = { id: folder.id, name: folder.name }
    byId.set(folder.id, option)
    const children = toOptions(folder.children)
    if (children.length) option.children = children
    return option
  })
}

/** Show the dialog, preselecting `preselectId` when it exists, and resolve to the chosen folder. */
async function open(preselectId?: number): Promise<FolderChoice | null> {
  selectedId.value = preselectId ?? null
  options.value = []
  byId.clear()
  loadError.value = ''
  visible.value = true
  const choice = new Promise<FolderChoice | null>((resolve) => {
    settleOpen = resolve
  })
  loading.value = true
  try {
    const root: Option = { id: 0, name: '未整理' }
    byId.set(0, root)
    options.value = [root, ...toOptions(await api.workspace.tree())]
  } catch (error) {
    loadError.value = messageOf(error)
  } finally {
    loading.value = false
    await nextTick()
    // Keep the requested folder selected; drop the pre-selection when it no longer exists.
    const initial = selectedId.value !== null && byId.has(selectedId.value) ? selectedId.value : null
    selectedId.value = initial
    treeRef.value?.setCurrentKey(initial)
  }
  return choice
}

function settle(choice: FolderChoice | null): void {
  visible.value = false
  settleOpen?.(choice)
  settleOpen = null
}

function confirm(): void {
  const option = selectedId.value === null ? undefined : byId.get(selectedId.value)
  if (option) settle({ id: option.id, name: option.name })
}

/** Double-clicking a folder picks it without the confirm step. */
function onDoubleClick(event: MouseEvent): void {
  const key = (event.target as Element | null)?.closest('.el-tree-node')?.getAttribute('data-key')
  if (key === null || key === undefined) return
  const option = byId.get(Number(key))
  if (option) settle({ id: option.id, name: option.name })
}

function onNodeClick(data: Record<string, unknown>): void {
  selectedId.value = typeof data.id === 'number' ? data.id : null
}

defineExpose({ open })

onBeforeUnmount(() => settle(null))
</script>

<template>
  <el-dialog v-model="visible" :title="title ?? '选择目录'" width="400px" append-to-body @close="settle(null)">
    <div v-loading="loading" class="picker-body">
      <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon />
      <el-tree
        v-else
        ref="treeRef"
        :data="options"
        :props="{ label: 'name', children: 'children' }"
        node-key="id"
        highlight-current
        default-expand-all
        :expand-on-click-node="false"
        @node-click="onNodeClick"
        @dblclick="onDoubleClick"
      />
    </div>
    <template #footer>
      <el-button @click="settle(null)">取消</el-button>
      <el-button type="primary" :disabled="selectedId === null" @click="confirm">确定</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.picker-body {
  min-height: 160px;
  max-height: 60vh;
  overflow: auto;
}
</style>
