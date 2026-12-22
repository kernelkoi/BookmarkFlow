<script setup lang="ts">
import { nextTick, ref, shallowRef, watch } from 'vue'
import {
  Delete,
  EditPen,
  Monitor,
  Folder,
  Plus,
} from '@element-plus/icons-vue'
import type {
  AllowDragFunction,
  AllowDropFunction,
  NodeDropType,
  TreeInstance,
  TreeNodeData,
} from 'element-plus'
import type { TreeNodeModel } from '../views/resourceTree'

type DragNode = Parameters<AllowDragFunction>[0]

const props = defineProps<{
  treeData: TreeNodeModel[]
  currentKey: string
  dropKey: string | null
  allowDrag: AllowDragFunction
  allowDrop: AllowDropFunction
  nodeTitle: (node: TreeNodeModel) => string
  onNodeClick: (data: TreeNodeData) => void
  onNodeExpand: (data: TreeNodeData) => void
  onNodeDragStart: () => void
  onNodeDrop: (draggingNode: DragNode, dropNode: DragNode, dropType: NodeDropType) => void
  renameFolder: (data: TreeNodeData) => void
  deleteFolder: (data: TreeNodeData) => void
}>()

const emit = defineEmits<{
  (event: 'new-folder', parent: TreeNodeModel): void
  (event: 'manage'): void
  (event: 'panel-dragover', payload: DragEvent): void
  (event: 'panel-dragleave', payload: DragEvent): void
  (event: 'panel-drop', payload: DragEvent): void
}>()

const menu = shallowRef<TreeNodeModel>()
const menuEl = ref<HTMLDivElement>()
const position = ref({ top: '0', left: '0' })
watch(() => props.treeData, () => { menu.value = undefined })

function openMenu(event: MouseEvent, node: TreeNodeModel) {
  if (node.kind !== 'ws-folder' && node.kind !== 'ws') return
  event.preventDefault()
  position.value = {
    top: Math.max(0, Math.min(event.clientY, innerHeight - 140)) + 'px',
    left: Math.max(0, Math.min(event.clientX, innerWidth - 155)) + 'px',
  }
  menu.value = node
  void nextTick(() => menuEl.value?.focus())
}

function saveExpansion(data: TreeNodeData, expanded: boolean) {
  const keys: string[] = []
  // Source children are installed lazily via updateKeyChildren. Walk the live tree.
  type LiveNode = ReturnType<TreeInstance['getNode']>
  function visit(node: LiveNode) {
    if (!node) return
    const key = String(node.key)
    if (key === data.key ? expanded : node.expanded) keys.push(key)
    node.childNodes.forEach(visit)
  }
  const tree = treeRef.value
  if (tree) props.treeData.forEach(root => visit(tree.getNode(root.key)))
  try { localStorage.setItem('bookmarkflow.expanded', JSON.stringify(keys)) } catch { /* Session only. */ }
  if (expanded) props.onNodeExpand(data)
}

const treeRef = ref<TreeInstance>()
defineExpose({ getTree: () => treeRef.value })
</script>

<template>
  <aside
    class="res-side"
    @dragover.capture="emit('panel-dragover', $event)"
    @dragleave="emit('panel-dragleave', $event)"
    @drop.capture="emit('panel-drop', $event)"
  >
    <el-tree
      ref="treeRef"
      class="res-tree"
      :data="props.treeData"
      :indent="14"
      node-key="key"
      draggable
      :allow-drag="props.allowDrag"
      :allow-drop="props.allowDrop"
      highlight-current
      :expand-on-click-node="false"
      :current-node-key="props.currentKey"
      @node-click="props.onNodeClick"
      @node-expand="(data: TreeNodeData) => saveExpansion(data, true)"
      @node-collapse="(data: TreeNodeData) => saveExpansion(data, false)"
      @node-contextmenu="openMenu"
      @node-drag-start="props.onNodeDragStart"
      @node-drop="props.onNodeDrop"
    >
      <template #default="{ data }">
        <div
          class="tree-node"
          :class="[`kind-${data.kind}`, { 'is-drop-target': props.dropKey === data.key }]"
          :data-node-key="data.key"
        >
          <el-icon v-if="data.kind === 'source'" class="tree-source-icon"><Monitor /></el-icon>
          <el-icon v-if="data.kind.endsWith('-folder')" class="tree-source-icon"><Folder /></el-icon>
          <span class="tree-label" :title="props.nodeTitle(data)">{{ data.label }}</span>
          <el-button v-if="data.kind === 'ws'" link :icon="Plus" title="新建文件夹"
            aria-label="新建文件夹" class="new-folder" @click.stop="emit('new-folder', data)" />
          <template v-else-if="data.kind === 'header'">
            <span class="tree-badge tree-badge--ro" title="不会修改浏览器书签">只读</span>
            <el-button link class="manage" @click.stop="emit('manage')">管理</el-button>
          </template>
          <span v-if="data.kind !== 'ws' && data.count !== undefined" class="tree-count">{{ data.count }}</span>
          <span v-if="data.kind === 'ws-folder'" class="tree-actions">
            <el-button link :icon="EditPen" title="改名" @click.stop="props.renameFolder(data)" />
            <el-button link :icon="Delete" title="删除" @click.stop="props.deleteFolder(data)" />
          </span>
        </div>
      </template>
    </el-tree>
    <Teleport to="body">
      <div v-if="menu" ref="menuEl" class="folder-menu" :style="position" tabindex="-1"
        @keydown.esc="menu = undefined" @click="menu = undefined"
        @focusout="!menuEl?.contains($event.relatedTarget as Node) && (menu = undefined)">
        <button @click="emit('new-folder', menu)">新建子文件夹</button>
        <template v-if="menu.kind === 'ws-folder'">
          <button @click="props.renameFolder(menu)">重命名</button>
          <button @click="props.deleteFolder(menu)">删除文件夹</button>
        </template>
      </div>
    </Teleport>
  </aside>
</template>

<style scoped>
.folder-menu {
  position: fixed;
  z-index: 105;
  min-width: 144px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-2);
  padding: 5px;
}
.folder-menu button {
  display: block;
  width: 100%;
  padding: 8px 12px;
  text-align: left;
  font: inherit;
  color: var(--text);
  background: transparent;
  border: none;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.folder-menu button:hover { background: var(--hover); }

.res-side { padding: 0 4px; }
.new-folder, .manage { margin-left: auto; padding: 4px; }
.kind-ws, .kind-header { color: var(--text-2); font-size: 12px; font-weight: 600; }
.res-tree :deep(.el-tree-node__content:has(.kind-header)) { margin-top: 14px; }
.res-tree :deep(.el-tree-node__content:has(.kind-header) .el-tree-node__expand-icon) { width: 10px; padding: 0; }
.res-tree {
  --el-tree-node-content-height: 37px;
  padding: 0;
  background: transparent;
}

.res-tree :deep(.el-tree-node__label) {
  flex: 1;
  min-width: 0;
}

.res-tree :deep(.el-tree-node__content) {
  height: 37px;
  padding-right: var(--space-2);
  border-radius: var(--radius-sm);
}

.res-tree :deep(.el-tree-node__content:hover) {
  background: var(--hover);
}

.res-tree :deep(.el-tree-node.is-current > .el-tree-node__content) {
  background: var(--selected);
  color: var(--brand);
  font-weight: 500;
}

.tree-node {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 7px;
  min-width: 0;
  border-radius: var(--radius-sm);
}

.tree-node.is-drop-target {
  outline: 1px solid var(--brand);
  background: var(--tint-brand);
}

.res-tree :deep(.el-tree-node__content:has(.is-drop-target)) {
  background: var(--tint-brand);
  box-shadow: 0 0 0 1px var(--brand) inset;
}

.tree-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tree-source-icon {
  flex: none;
  color: var(--text-3);
  font-size: 14px;
}

.tree-badge {
  flex: none;
  padding: 0 5px;
  border-radius: var(--radius-xs);
  font-size: 10px;
  font-weight: 500;
  line-height: 1.6;
}

.tree-badge--rw {
  background: var(--tint-brand);
  color: var(--brand);
}

.tree-badge--ro {
  background: var(--bg-subtle);
  color: var(--text-3);
}

.tree-count {
  flex: none;
  margin-left: auto;
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

.tree-actions {
  flex: none;
  margin-left: var(--space-1);
  display: none;
}

.res-tree :deep(.el-tree-node__content:hover) .tree-actions,
.res-tree :deep(.el-tree-node__content:focus-within) .tree-actions {
  display: inline-flex;
}

.kind-header {
  margin-top: var(--space-2);
}

.kind-header .tree-label,
.kind-placeholder .tree-label {
  color: var(--text-3);
  font-size: var(--text-12);
  font-weight: 600;
  letter-spacing: 0.03em;
}

</style>
