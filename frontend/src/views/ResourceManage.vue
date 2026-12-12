<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, type BookmarkOut, type FolderOut } from '../api'

interface TreeNode {
  id: number
  name: string
  isRoot?: boolean
  children?: TreeNode[]
}

const folders = ref<FolderOut[]>([])
const bookmarks = ref<BookmarkOut[]>([])
const loading = ref(false)

const currentFolderId = ref<number | null>(null) // null = 全部书签
const selectedRows = ref<BookmarkOut[]>([])

const treeProps = { label: 'name', children: 'children' }

const treeData = computed<TreeNode[]>(() => [
  { id: 0, name: '全部书签', isRoot: true, children: buildTree(folders.value) },
])

function buildTree(list: FolderOut[]): TreeNode[] {
  const map = new Map<number, TreeNode>()
  list.forEach((f) => map.set(f.id, { id: f.id, name: f.name, children: [] }))
  const roots: TreeNode[] = []
  list.forEach((f) => {
    const node = map.get(f.id)!
    if (f.parent_id && map.has(f.parent_id)) {
      map.get(f.parent_id)!.children!.push(node)
    } else {
      roots.push(node)
    }
  })
  return roots
}

const filteredBookmarks = computed(() => {
  if (currentFolderId.value === null) return bookmarks.value
  return bookmarks.value.filter((b) => b.folder_id === currentFolderId.value)
})

const currentFolderName = computed(() => {
  if (currentFolderId.value === null) return '全部书签'
  return folders.value.find((f) => f.id === currentFolderId.value)?.name ?? '未知文件夹'
})

const originLabels: Record<string, string> = {
  chrome: 'Chrome',
  edge: 'Edge',
  html: 'HTML 导入',
  manual: '手动添加',
}

function originLabel(origin: string): string {
  return originLabels[origin] ?? origin
}

async function loadTree() {
  const res = await api.get<FolderOut[]>('/tree')
  folders.value = res.data
}

async function loadBookmarks() {
  const res = await api.get<BookmarkOut[]>('/bookmarks')
  bookmarks.value = res.data
}

async function refresh() {
  await Promise.all([loadTree(), loadBookmarks()])
}

onMounted(refresh)

async function handleNodeClick(data: TreeNode) {
  currentFolderId.value = data.isRoot ? null : data.id
}

// ---------- 导入 ----------
const fileInput = ref<HTMLInputElement | null>(null)
const importing = ref(false)

function triggerImport() {
  fileInput.value?.click()
}

async function handleFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  importing.value = true
  try {
    const form = new FormData()
    form.append('file', file)
    const res = await api.post('/import/html-upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    ElMessage.success(
      `导入完成：新建文件夹 ${res.data.folders_created} 个、新建书签 ${res.data.bookmarks_created} 条、跳过 ${res.data.skipped} 条`,
    )
    await refresh()
  } catch (err: any) {
    ElMessage.error(err?.response?.data?.detail ?? '导入失败')
  } finally {
    importing.value = false
  }
}

// ---------- 导出 ----------
const exporting = ref(false)

async function handleExport() {
  exporting.value = true
  try {
    const res = await api.get('/export/html', { responseType: 'blob' })
    const blob = new Blob([res.data], { type: 'text/html' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'bookmarkflow_export.html'
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
    ElMessage.success('导出成功')
  } catch {
    ElMessage.error('导出失败')
  } finally {
    exporting.value = false
  }
}

// ---------- 添加书签 ----------
const addDialogVisible = ref(false)
const addForm = ref({ url: '', title: '', folder_id: null as number | null, tags: '' })
const addSaving = ref(false)

function openAddDialog() {
  addForm.value = { url: '', title: '', folder_id: currentFolderId.value, tags: '' }
  addDialogVisible.value = true
}

async function submitAdd() {
  if (!addForm.value.url.trim()) {
    ElMessage.warning('请填写 URL')
    return
  }
  addSaving.value = true
  try {
    await api.post('/bookmarks', addForm.value)
    ElMessage.success('添加成功')
    addDialogVisible.value = false
    await refresh()
  } catch (err: any) {
    if (err?.response?.status === 409) {
      ElMessage.error('该 URL 已存在')
    } else {
      ElMessage.error(err?.response?.data?.detail ?? '添加失败')
    }
  } finally {
    addSaving.value = false
  }
}

// ---------- 移动到文件夹 ----------
const moveDialogVisible = ref(false)
const moveTargetId = ref<number | null>(null)
const moving = ref(false)

function openMoveDialog() {
  if (!selectedRows.value.length) {
    ElMessage.warning('请先选择要移动的资源')
    return
  }
  moveTargetId.value = currentFolderId.value
  moveDialogVisible.value = true
}

async function submitMove() {
  if (moveTargetId.value === null) {
    ElMessage.warning('请选择目标文件夹')
    return
  }
  moving.value = true
  const targets = [...selectedRows.value]
  try {
    await Promise.all(
      targets.map((b) =>
        api.patch(`/bookmarks/${b.id}`, { folder_id: moveTargetId.value }),
      ),
    )
    ElMessage.success(`已移动 ${targets.length} 条资源到「${currentFolderNameOf(moveTargetId.value)}」`)
    moveDialogVisible.value = false
    selectedRows.value = []
    await refresh()
  } catch (err: any) {
    ElMessage.error(err?.response?.data?.detail ?? '移动失败')
  } finally {
    moving.value = false
  }
}

function currentFolderNameOf(id: number): string {
  return folders.value.find((f) => f.id === id)?.name ?? '未知文件夹'
}

// ---------- 删除 ----------
async function handleDelete(row: BookmarkOut) {
  try {
    await ElMessageBox.confirm(`确定删除「${row.title || row.url}」？`, '删除确认', {
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await api.delete(`/bookmarks/${row.id}`)
    ElMessage.success('已删除')
    selectedRows.value = selectedRows.value.filter((b) => b.id !== row.id)
    await refresh()
  } catch (err: any) {
    if (err?.response?.status === 501) {
      ElMessage.warning('后端暂未开放删除功能')
    } else {
      ElMessage.error(err?.response?.data?.detail ?? '删除失败')
    }
  }
}

const selectedCount = computed(() => selectedRows.value.length)
</script>

<template>
  <div class="manage">
    <div class="toolbar">
      <el-button type="primary" :loading="importing" @click="triggerImport">
        导入 HTML
      </el-button>
      <el-button :loading="exporting" @click="handleExport">导出 HTML</el-button>
      <el-button @click="openAddDialog">添加书签</el-button>
      <el-button
        :disabled="!selectedCount"
        @click="openMoveDialog"
      >
        移动到文件夹
      </el-button>
      <el-tag v-if="selectedCount" type="success" class="sel-count">
        已选 {{ selectedCount }} 项
      </el-tag>
      <span class="current-folder">当前目录：{{ currentFolderName }}</span>
      <input
        ref="fileInput"
        type="file"
        accept=".html,text/html"
        style="display: none"
        @change="handleFileChange"
      />
    </div>

    <el-row :gutter="16" class="body">
      <el-col :span="6">
        <el-card shadow="never" class="tree-card">
          <template #header>目录树</template>
          <el-tree
            :data="treeData"
            :props="treeProps"
            :current-node-key="currentFolderId ?? 0"
            node-key="id"
            default-expand-all
            highlight-current
            @node-click="handleNodeClick"
          >
            <template #default="{ data }">
              <span class="tree-node">
                <el-icon v-if="data.isRoot"><FolderOpened /></el-icon>
                {{ data.name }}
              </span>
            </template>
          </el-tree>
        </el-card>
      </el-col>
      <el-col :span="18">
        <el-card shadow="never" class="table-card">
          <el-table
            v-loading="loading"
            :data="filteredBookmarks"
            stripe
            empty-text="暂无资源"
            @selection-change="(rows: BookmarkOut[]) => (selectedRows = rows)"
          >
            <el-table-column type="selection" width="42" />
            <el-table-column prop="title" label="标题" min-width="180">
              <template #default="{ row }">
                <span>{{ row.title || '(无标题)' }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="url" label="URL" min-width="240" show-overflow-tooltip />
            <el-table-column label="来源" width="110">
              <template #default="{ row }">
                <el-tag size="small" :type="row.origin === 'manual' ? 'warning' : 'info'">
                  {{ originLabel(row.origin) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="tags" label="标签" width="120" show-overflow-tooltip />
            <el-table-column prop="added_at" label="添加时间" width="160" />
            <el-table-column label="操作" width="90" fixed="right">
              <template #default="{ row }">
                <el-button
                  size="small"
                  type="danger"
                  plain
                  @click="handleDelete(row)"
                >
                  删除
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-col>
    </el-row>

    <!-- 添加书签 -->
    <el-dialog v-model="addDialogVisible" title="添加书签" width="460px">
      <el-form label-width="72px">
        <el-form-item label="URL" required>
          <el-input v-model="addForm.url" placeholder="https://example.com" />
        </el-form-item>
        <el-form-item label="标题">
          <el-input v-model="addForm.title" placeholder="可选" />
        </el-form-item>
        <el-form-item label="文件夹">
          <el-select v-model="addForm.folder_id" placeholder="根目录" clearable style="width: 100%">
            <el-option
              v-for="f in folders"
              :key="f.id"
              :label="f.path"
              :value="f.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="标签">
          <el-input v-model="addForm.tags" placeholder="多个标签用逗号分隔" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="addDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="addSaving" @click="submitAdd">添加</el-button>
      </template>
    </el-dialog>

    <!-- 移动到文件夹 -->
    <el-dialog v-model="moveDialogVisible" title="移动到文件夹" width="420px">
      <el-form label-width="72px">
        <el-form-item label="目标文件夹">
          <el-select v-model="moveTargetId" placeholder="选择目标文件夹" style="width: 100%">
            <el-option
              v-for="f in folders"
              :key="f.id"
              :label="f.path"
              :value="f.id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="moveDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="moving" @click="submitMove">
          移动 {{ selectedCount }} 项
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.manage {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.sel-count {
  font-weight: 600;
}
.current-folder {
  margin-left: auto;
  color: #606266;
  font-size: 13px;
}
.body {
  align-items: flex-start;
}
.tree-card {
  :deep(.el-card__body) {
    padding: 8px;
  }
}
.tree-node {
  display: inline-block;
}
.table-card {
  min-height: 420px;
}
</style>