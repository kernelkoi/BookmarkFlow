<script setup lang="ts">
import { computed, nextTick, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import type { InputInstance } from 'element-plus'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { WsFolderNode } from '../api/types'
import { useHistory } from '../composables/history'
import { reportError } from '../utils/ui'

interface FolderOption {
  id: number
  name: string
  children?: FolderOption[]
}

const emit = defineEmits<{ exists: [resourceId: number] }>()

const { invalidate } = useHistory()

const visible = ref(false)
const submitting = ref(false)
const folders = ref<FolderOption[]>([])
const urlRef = ref<InputInstance>()
const form = reactive({ url: '', title: '', folderId: 0 })

const canSubmit = computed(() => form.url.trim().length > 0 && !submitting.value)
const TREE_PROPS = { label: 'name', children: 'children' }

function toOptions(list: WsFolderNode[] | null | undefined): FolderOption[] {
  return (list ?? []).map((folder) => {
    const option: FolderOption = { id: folder.id, name: folder.name }
    const children = toOptions(folder.children)
    if (children.length) option.children = children
    return option
  })
}

/** Open the form; `defaultFolderId` preselects the workspace folder the user is looking at. */
async function open(defaultFolderId = 0): Promise<void> {
  Object.assign(form, { url: '', title: '', folderId: defaultFolderId })
  folders.value = [{ id: 0, name: '未整理' }]
  visible.value = true
  try {
    folders.value = [{ id: 0, name: '未整理' }, ...toOptions(await api.workspace.tree())]
  } catch (error) {
    reportError(error)
  }
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return
  submitting.value = true
  try {
    const title = form.title.trim()
    await api.resources.create({ url: form.url.trim(), title: title || undefined, folder_id: form.folderId })
    visible.value = false
    await invalidate()
  } catch (error) {
    // The address is already in the library: point at the existing resource instead of just failing.
    if (error instanceof ApiError && error.code === 'url_exists') {
      visible.value = false
      ElMessage.warning(error.message)
      const id = error.detail?.id
      if (typeof id === 'number') emit('exists', id)
      return
    }
    reportError(error)
  } finally {
    submitting.value = false
  }
}

/** Enter submits, except the Enter that confirms an IME composition. */
function onEnter(event: KeyboardEvent): void {
  if (!event.isComposing) void submit()
}

function focusUrl(): void {
  nextTick(() => urlRef.value?.focus())
}

defineExpose({ open })
</script>

<template>
  <el-dialog v-model="visible" title="添加书签" width="440px" @opened="focusUrl">
    <el-form label-width="48px" @submit.prevent="submit">
      <el-form-item label="地址">
        <el-input ref="urlRef" v-model="form.url" placeholder="https://" @keyup.enter="onEnter" />
      </el-form-item>
      <el-form-item label="标题">
        <el-input v-model="form.title" placeholder="留空则显示地址" @keyup.enter="onEnter" />
      </el-form-item>
      <el-form-item label="放入">
        <el-tree-select
          v-model="form.folderId"
          :data="folders"
          :props="TREE_PROPS"
          node-key="id"
          check-strictly
          default-expand-all
          class="add-folder"
        />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :disabled="!canSubmit" :loading="submitting" @click="submit">添加</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.add-folder {
  width: 100%;
}
</style>
