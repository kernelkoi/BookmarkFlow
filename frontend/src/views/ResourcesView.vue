<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, toRaw, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import type {
  AllowDragFunction,
  AllowDropFunction,
  NodeDropType,
  TableInstance,
  TreeNodeData,
  TreeInstance,
} from 'element-plus'
import { ArrowDown, Close, Delete, Download, EditPen, Files, FolderAdd, Monitor, Plus, Rank, Search, Upload } from '@element-plus/icons-vue'
import { api } from '../api'
import type { ExportIn, FolderNode, ItemRow, ResourceRow, SourceInfo, WsFolderNode, WsItemRow } from '../api/types'
import { resourceKey, useBasket, workspaceKey, type BasketContext, type BasketEntry } from '../composables/basket'
import { useHistory } from '../composables/history'
import AddBookmarkDialog from '../components/AddBookmarkDialog.vue'
import FolderPicker from '../components/FolderPicker.vue'
import ImportDialog from '../components/ImportDialog.vue'
import ResourceDrawer from '../components/ResourceDrawer.vue'
import { formatCopyResult, formatTime, isWebUrl } from '../utils/format'
import { reportError, saveBlob } from '../utils/ui'

// ---- shapes -----------------------------------------------------------------

interface NodeBase {
  key: string
  label: string
}

/** "全部资源": a pseudo node listing every resource. */
type AllNode = NodeBase & { kind: 'all'; count: number }
/** Workspace root; its direct entries are the "未整理" items. */
type WsRootNode = NodeBase & { kind: 'ws'; count: number; children: TreeNodeModel[] }
type WsFolderNodeModel = NodeBase & {
  kind: 'ws-folder'
  /** Nested item total. */
  count: number
  folderId: number
  position: number
  children: TreeNodeModel[]
}
/** Caption row above the sources; it cannot be selected or dropped on. */
type HeaderNode = NodeBase & { kind: 'header' }
/** Source root: stands for the whole source. */
type SourceNode = NodeBase & {
  kind: 'source'
  count: number
  sourceId: number
  importedAt: string
  folderCount: number
  children?: TreeNodeModel[]
}
type SourceFolderNode = NodeBase & {
  kind: 'source-folder'
  count: number
  sourceId: number
  sourceFolderId: number
  children: TreeNodeModel[]
}
/** Stand-in child of a source root until its folder tree is loaded. */
type PlaceholderNode = NodeBase & { kind: 'placeholder' }

type TreeNodeModel =
  | AllNode
  | WsRootNode
  | WsFolderNodeModel
  | HeaderNode
  | SourceNode
  | SourceFolderNode
  | PlaceholderNode

/** What the table lists. A null folder means "the root" or, for a source, the whole source. */
type View =
  | { kind: 'all' }
  | { kind: 'ws'; folderId: number | null }
  | { kind: 'source'; sourceId: number; folderId: number | null }

/** One table row, whichever list it came from. */
type Row = {
  key: string
  context: BasketContext
  resource_id: number
  item_id: number | null
  url: string
  title: string
  source_names: string[]
  source_count: number
  added_at: string | null
}

type DragNode = Parameters<AllowDragFunction>[0]

const PAGE_SIZES = [20, 50, 100, 200]
const FILTER_DEBOUNCE_MS = 300

const modelOf = (data: TreeNodeData): TreeNodeModel => data as TreeNodeModel

// ---- shared state -----------------------------------------------------------

const basket = useBasket()
const { count: basketCount, resourceIds: pickedResources, itemIds: pickedItems } = basket
const { revision, invalidate, undo } = useHistory()
const route = useRoute()
const router = useRouter()

const treeRef = ref<TreeInstance>()
const tableRef = ref<TableInstance>()
const importRef = ref<InstanceType<typeof ImportDialog>>()
const addRef = ref<InstanceType<typeof AddBookmarkDialog>>()
const pickerRef = ref<InstanceType<typeof FolderPicker>>()
const drawerRef = ref<InstanceType<typeof ResourceDrawer>>()

// ---- left panel -------------------------------------------------------------

const treeData = shallowRef<TreeNodeModel[]>([])
const index = shallowRef(new Map<string, TreeNodeModel>())
const currentKey = ref('ws')
const view = shallowRef<View>({ kind: 'ws', folderId: null })
/** Tree node the dragged table row is over and may be dropped on. */
const dropKey = ref<string | null>(null)

const parents = new Map<string, TreeNodeModel | null>()
/** Folder trees of the sources that have been expanded. */
const sourceTrees = new Map<number, TreeNodeModel[]>()
const loadingSources = new Set<number>()
let sourceSignature: string | null = null
/** Key to expand on the next rebuild: the parent of a folder that was just created. */
let expandNext: string | null = null
let treeSeq = 0

function workspaceNodes(list: WsFolderNode[] | null | undefined): TreeNodeModel[] {
  return (list ?? []).map((folder) => ({
    key: `ws-${folder.id}`,
    kind: 'ws-folder',
    label: folder.name,
    count: folder.total,
    folderId: folder.id,
    position: folder.position,
    children: workspaceNodes(folder.children),
  }))
}

function sourceNodes(sourceId: number, list: FolderNode[] | null | undefined): TreeNodeModel[] {
  return (list ?? []).map((folder) => ({
    key: `src-${sourceId}-${folder.id}`,
    kind: 'source-folder',
    label: folder.name,
    count: folder.total,
    sourceId,
    sourceFolderId: folder.id,
    children: sourceNodes(sourceId, folder.children),
  }))
}

/** The root node of one source; without a cached tree it holds a placeholder so that it can be expanded. */
function sourceRoot(source: SourceInfo): TreeNodeModel {
  const root: SourceNode = {
    key: `src-${source.id}`,
    kind: 'source',
    label: source.name,
    count: source.item_count,
    sourceId: source.id,
    importedAt: source.imported_at,
    folderCount: source.folder_count,
  }
  const loaded = sourceTrees.get(source.id)
  if (loaded) root.children = loaded
  else if (source.folder_count > 0) root.children = [{ key: `ph-${source.id}`, kind: 'placeholder', label: '加载中…' }]
  return root
}

function register(nodes: TreeNodeModel[], parent: TreeNodeModel | null, into: Map<string, TreeNodeModel>): void {
  for (const node of nodes) {
    into.set(node.key, node)
    parents.set(node.key, parent)
    register('children' in node ? node.children ?? [] : [], node, into)
  }
}

function rebuildIndex(): void {
  parents.clear()
  const map = new Map<string, TreeNodeModel>()
  register(treeData.value, null, map)
  index.value = map
}

function expandedKeys(): string[] {
  return [...index.value.keys()].filter((key) => treeRef.value?.getNode(key)?.expanded)
}

/** Re-read a cached source tree; a source that is gone drops out of the cache. */
async function reloadSourceTree(sourceId: number): Promise<void> {
  try {
    sourceTrees.set(sourceId, sourceNodes(sourceId, await api.sources.tree(sourceId)))
  } catch {
    sourceTrees.delete(sourceId)
  }
}

async function loadTree(): Promise<void> {
  const seq = ++treeSeq
  const forceExpand = expandNext
  expandNext = null

  const [wsTree, sourceList, stats] = await Promise.all([
    api.workspace.tree(),
    api.sources.list(),
    api.system.stats(),
  ])
  // Folder trees of sources are only re-read when the sources themselves changed (import, removal, undo).
  const signature = sourceList.map((s) => `${s.id}:${s.imported_at}:${s.item_count}:${s.folder_count}`).join('|')
  if (signature !== sourceSignature) {
    sourceSignature = signature
    await Promise.all([...sourceTrees.keys()].map(reloadSourceTree))
  }
  if (seq !== treeSeq) return

  // Read the expanded nodes only now: the user may have changed them while the requests were running.
  const expanded = expandedKeys()
  treeData.value = [
    { key: 'all', kind: 'all', label: '全部资源', count: stats.resources },
    {
      key: 'ws',
      kind: 'ws',
      label: '工作区',
      count: stats.workspace_items,
      children: workspaceNodes(wsTree),
    },
    { key: 'sources', kind: 'header', label: '来源' },
    ...sourceList.map(sourceRoot),
  ]
  rebuildIndex()
  if (!index.value.has(currentKey.value)) selectDefault()

  // el-tree rebuilds its nodes from the new array; bring back the expanded and highlighted ones.
  await nextTick()
  if (seq !== treeSeq) return
  if (forceExpand !== null && !expanded.includes(forceExpand)) expanded.push(forceExpand)
  for (const key of expanded) {
    const node = index.value.get(key)
    const storeNode = treeRef.value?.getNode(key)
    if (!node || !storeNode) continue
    storeNode.expand()
    if (node.kind === 'source' && !sourceTrees.has(node.sourceId)) void loadSourceTree(node.sourceId)
  }
  treeRef.value?.setCurrentKey(currentKey.value)
}

/** Fetch a source's folders when its root is expanded for the first time. */
async function loadSourceTree(sourceId: number): Promise<void> {
  if (loadingSources.has(sourceId)) return
  loadingSources.add(sourceId)
  try {
    const nodes = sourceNodes(sourceId, await api.sources.tree(sourceId))
    sourceTrees.set(sourceId, nodes)
    treeRef.value?.updateKeyChildren(`src-${sourceId}`, nodes)
    const map = new Map(index.value)
    register(nodes, index.value.get(`src-${sourceId}`) ?? null, map)
    index.value = map
  } catch (error) {
    // Without children the root turns back into a leaf.
    treeRef.value?.updateKeyChildren(`src-${sourceId}`, [])
    reportError(error)
  } finally {
    loadingSources.delete(sourceId)
  }
}

function onNodeExpand(data: TreeNodeData): void {
  const node = modelOf(data)
  if (node.kind === 'source' && !sourceTrees.has(node.sourceId)) void loadSourceTree(node.sourceId)
}

function viewOf(node: TreeNodeModel): View {
  switch (node.kind) {
    case 'all':
      return { kind: 'all' }
    case 'ws':
      return { kind: 'ws', folderId: null }
    case 'ws-folder':
      return { kind: 'ws', folderId: node.folderId }
    case 'source':
      return { kind: 'source', sourceId: node.sourceId, folderId: null }
    case 'source-folder':
      return { kind: 'source', sourceId: node.sourceId, folderId: node.sourceFolderId }
    default:
      return { kind: 'ws', folderId: null }
  }
}

function resetFilter(): void {
  clearTimeout(filterTimer)
  keyword.value = ''
  query.value = ''
  page.value = 1
}

function select(node: TreeNodeModel): void {
  currentKey.value = node.key
  view.value = viewOf(node)
  resetFilter()
  void loadRows()
}

/** The node being viewed is gone (its folder was deleted): fall back to the workspace root. */
function selectDefault(): void {
  currentKey.value = 'ws'
  view.value = { kind: 'ws', folderId: null }
  resetFilter()
}

/** «查看来源» from the import dialog arrives as `?source=<id>`; select it once the tree is loaded. */
async function applySourceQuery(): Promise<boolean> {
  const raw = route.query.source
  const value = Array.isArray(raw) ? raw[0] : raw
  if (!value) return false
  const id = Number(value)
  const node = Number.isInteger(id) && id > 0 ? index.value.get(`src-${id}`) : undefined
  if (!node || node.kind !== 'source') return false

  currentKey.value = node.key
  view.value = { kind: 'source', sourceId: node.sourceId, folderId: null }
  resetFilter()
  if (!sourceTrees.has(node.sourceId)) void loadSourceTree(node.sourceId)
  await nextTick()
  treeRef.value?.setCurrentKey(node.key)
  treeRef.value?.getNode(node.key)?.expand()

  // Consume the parameter so later refreshes do not jump back to the source.
  const rest = { ...route.query }
  delete rest.source
  void router.replace({ path: route.path, query: rest })
  return true
}

/** Source-specific tooltip: item and folder counts plus the import time. */
function nodeTitle(node: TreeNodeModel): string {
  if (node.kind === 'source') {
    const parts = [`${node.count} 条`]
    if (node.folderCount) parts.push(`${node.folderCount} 个目录`)
    if (node.importedAt) parts.push(`导入于 ${formatTime(node.importedAt)}`)
    return `${node.label}（${parts.join(' · ')}）`
  }
  return node.label
}

function onNodeClick(data: TreeNodeData): void {
  const node = modelOf(data)
  if (node.kind === 'header' || node.kind === 'placeholder') {
    // el-tree highlights whatever was clicked; put the highlight back on the list being shown.
    treeRef.value?.setCurrentKey(currentKey.value)
    return
  }
  if (node.key !== currentKey.value) select(node)
}

// ---- table ------------------------------------------------------------------

const rows = ref<Row[]>([])
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const limit = ref(50)
const keyword = ref('')
/** The filter behind the rows on screen. */
const query = ref('')
let requestSeq = 0
let filterTimer: ReturnType<typeof setTimeout> | undefined

const rowContext = computed<BasketContext>(() => {
  if (view.value.kind === 'all') return 'all'
  return view.value.kind === 'source' ? 'source' : 'workspace'
})

const currentFolder = computed<WsFolderNodeModel | null>(() => {
  const node = index.value.get(currentKey.value)
  return node?.kind === 'ws-folder' ? node : null
})

const namesOf = (row: Row): string => row.source_names.join('、')

/** Rows the "移除" action applies to in the current view: none in a source (its mirror is read-only). */
const removableCount = computed(() => {
  if (rowContext.value === 'workspace') return pickedItems.value.length
  return rowContext.value === 'all' ? pickedResources.value.length : 0
})

const removeHint = computed(() => {
  if (rowContext.value === 'workspace') return '把所选的工作区条目移出工作区（可撤销）'
  if (rowContext.value === 'all') return '删除所选资源，来源镜像里的副本会保留（可撤销）'
  return '来源是只读镜像，不能移除'
})

function fromItem(item: ItemRow): Row {
  return {
    key: resourceKey(item.resource_id),
    context: 'source',
    resource_id: item.resource_id,
    item_id: null,
    url: item.url,
    title: item.display_title || item.title || item.url,
    source_names: [],
    source_count: 1 + item.other_source_count,
    added_at: item.added_at,
  }
}

function fromWsItem(item: WsItemRow): Row {
  return {
    key: workspaceKey(item.item_id),
    context: 'workspace',
    resource_id: item.resource_id,
    item_id: item.item_id,
    url: item.url,
    title: item.display_title || item.title || item.url,
    source_names: item.source_names ?? [],
    source_count: item.source_names?.length ?? 0,
    added_at: item.added_at,
  }
}

function fromResource(resource: ResourceRow): Row {
  return {
    key: resourceKey(resource.id),
    context: 'all',
    resource_id: resource.id,
    item_id: null,
    url: resource.url,
    title: resource.display_title || resource.title || resource.url,
    source_names: resource.source_names ?? [],
    source_count: resource.source_count,
    added_at: resource.created_at,
  }
}

async function fetchRows(): Promise<{ rows: Row[]; total: number }> {
  const params = { q: query.value || undefined, limit: limit.value, offset: (page.value - 1) * limit.value }
  const current = view.value
  switch (current.kind) {
    case 'all': {
      const result = await api.resources.list(params)
      return { rows: result.items.map(fromResource), total: result.total }
    }
    case 'ws': {
      const result = await api.workspace.items({ ...params, folder: current.folderId ?? 'root' })
      return { rows: result.items.map(fromWsItem), total: result.total }
    }
    case 'source': {
      // The source root lists the whole source; a folder lists its direct entries.
      const result = await api.sources.items(
        current.sourceId,
        current.folderId === null ? params : { ...params, folder: current.folderId },
      )
      return { rows: result.items.map(fromItem), total: result.total }
    }
  }
}

async function loadRows(): Promise<void> {
  const seq = ++requestSeq
  loading.value = true
  try {
    const result = await fetchRows()
    if (seq !== requestSeq) return
    rows.value = result.rows
    total.value = result.total
    // el-table has to know the new rows before the ones in the basket can be ticked.
    await nextTick()
    if (seq === requestSeq) syncSelection()
  } catch (error) {
    if (seq === requestSeq) reportError(error)
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function onFilterInput(): void {
  clearTimeout(filterTimer)
  filterTimer = setTimeout(() => {
    query.value = keyword.value.trim()
    page.value = 1
    void loadRows()
  }, FILTER_DEBOUNCE_MS)
}

function onFilterClear(): void {
  clearTimeout(filterTimer)
  query.value = ''
  page.value = 1
  void loadRows()
}

function onPageChange(): void {
  void loadRows()
}

function onPageSize(size: number): void {
  limit.value = size
  page.value = 1
  void loadRows()
}

async function refreshAll(): Promise<void> {
  await loadTree()
  await applySourceQuery()
  await loadRows()
}

// ---- selection basket -------------------------------------------------------

function entryOf(row: Row): BasketEntry {
  const entry: BasketEntry = { context: row.context, resource_id: row.resource_id, title: row.title, url: row.url }
  if (row.item_id !== null) entry.item_id = row.item_id
  return entry
}

function onSelect(_selection: Row[], row: Row): void {
  if (basket.has(row.key)) basket.remove([row.key])
  else basket.add([entryOf(row)])
}

/** The header checkbox: tick every row of the current list, or clear them if all are ticked. */
function onSelectAll(): void {
  const unchecked = rows.value.filter((row) => !basket.has(row.key))
  if (unchecked.length) basket.add(unchecked.map(entryOf))
  else basket.remove(rows.value.map((row) => row.key))
}

/** Make el-table's checkboxes match the basket for the rows on screen. */
function syncSelection(): void {
  const table = tableRef.value
  if (!table) return
  table.clearSelection()
  for (const row of rows.value) {
    if (basket.has(row.key)) table.toggleRowSelection(row, true)
  }
}

watch(basket.items, () => {
  void nextTick().then(syncSelection)
})

// ---- toolbar actions --------------------------------------------------------

const acting = ref(false)
const exporting = ref(false)

async function copyToWorkspace(resourceIds: number[]): Promise<void> {
  const target = await pickerRef.value?.open()
  if (!target || acting.value) return
  acting.value = true
  try {
    const result = await api.workspace.copy({
      resource_ids: [...new Set(resourceIds)],
      target_folder_id: target.id,
    })
    ElMessage.success(formatCopyResult(result, target.name))
    await invalidate()
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
}

async function moveSelectionTo(): Promise<void> {
  const itemIds = pickedItems.value
  if (!itemIds.length) return
  const target = await pickerRef.value?.open()
  if (!target || acting.value) return
  acting.value = true
  try {
    const result = await api.workspace.move({ item_ids: itemIds, target_folder_id: target.id })
    basket.retainMovedItems(result.moved.map((item) => item.item_id))
    const parts = [`已移动 ${result.moved.length} 项到「${target.name}」`]
    if (result.merged > 0) parts.push(`${result.merged} 项与目标目录重复，已合并`)
    ElMessage.success(parts.join('，'))
    await invalidate()
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
}

async function removeWorkspaceItems(itemIds: number[]): Promise<void> {
  if (acting.value) return
  acting.value = true
  try {
    const result = await api.workspace.remove({ item_ids: itemIds })
    basket.remove(itemIds.map(workspaceKey))
    ElMessage.success(`已移出工作区 ${result.removed} 项`)
    await invalidate()
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
}

/**
 * Delete resources one by one (the API has no bulk delete). Each leaves the source mirrors alone:
 * the resource leaves the workspace, and is only removed when no source refers to it any more.
 */
async function deleteResources(resourceIds: number[]): Promise<void> {
  const ids = [...new Set(resourceIds)]
  if (!ids.length) return
  try {
    await ElMessageBox.confirm(
      `删除所选 ${ids.length} 个资源？它们会移出工作区，来源镜像里的副本会保留。可撤销。`,
      '删除资源',
      { type: 'warning', confirmButtonText: '删除' },
    )
  } catch {
    return
  }
  if (acting.value) return
  acting.value = true
  let removed = 0
  let deleted = 0
  let failed = 0
  let firstError: unknown = null
  for (const id of ids) {
    try {
      const result = await api.resources.remove(id)
      removed += result.workspace_items_removed
      if (result.resource_deleted) deleted += 1
      basket.removeResources([id])
    } catch (error) {
      failed += 1
      firstError ??= error
    }
  }
  acting.value = false
  if (failed > 0) reportError(firstError)
  if (failed < ids.length) {
    if (deleted > 0) ElMessage.success(`已删除 ${deleted} 个资源，移出工作区 ${removed} 项`)
    else if (removed > 0) ElMessage.success(`已移出工作区 ${removed} 项，资源仍被来源引用，予以保留`)
    else ElMessage.info('所选资源仍被来源引用，未改动')
  }
  if (failed < ids.length) await invalidate()
}

/** 「移除」 and the Delete key: what it does depends on the list being shown. */
async function removeSelection(): Promise<void> {
  if (acting.value) return
  if (rowContext.value === 'workspace') await removeWorkspaceItems(pickedItems.value)
  else if (rowContext.value === 'all') await deleteResources(pickedResources.value)
}

function onRowRemove(row: Row): void {
  if (row.item_id !== null) void removeWorkspaceItems([row.item_id])
}

type ExportScope = ExportIn['scope']

function onExportCommand(command: string | number | object): void {
  if (command === 'workspace' || command === 'folder' || command === 'items') void exportScope(command)
}

async function exportScope(scope: ExportScope): Promise<void> {
  const body: ExportIn = { scope }
  let fallbackName = 'bookmarkflow-工作区.html'
  if (scope === 'folder') {
    const folder = currentFolder.value
    if (!folder) return
    body.folder_id = folder.folderId
    fallbackName = `bookmarkflow-${folder.label}.html`
  } else if (scope === 'items') {
    const itemIds = pickedItems.value
    if (!itemIds.length) return
    body.item_ids = itemIds
    fallbackName = 'bookmarkflow-所选.html'
  }
  exporting.value = true
  try {
    const { blob, filename } = await api.resources.exportHtml(body)
    saveBlob(blob, filename ?? fallbackName)
  } catch (error) {
    reportError(error)
  } finally {
    exporting.value = false
  }
}

function openResource(resourceId: number): void {
  drawerRef.value?.open(resourceId)
}

// ---- workspace folders ------------------------------------------------------

const NAME_VALIDATOR = (value: string): boolean | string => value.trim().length > 0 || '请输入目录名'

/** New folders go into the workspace folder being viewed, or the root when no folder is. */
async function createFolder(): Promise<void> {
  const parent = currentFolder.value
  let name: string
  try {
    const result = await ElMessageBox.prompt('目录名', parent ? `在「${parent.label}」中新建文件夹` : '在工作区根目录新建文件夹', {
      inputValidator: NAME_VALIDATOR,
    })
    name = result.value.trim()
  } catch {
    return
  }
  try {
    await api.workspace.createFolder({ name, parent_id: parent?.folderId ?? 0 })
    expandNext = parent?.key ?? 'ws'
    await invalidate()
  } catch (error) {
    reportError(error)
  }
}

async function renameFolder(data: TreeNodeData): Promise<void> {
  const node = modelOf(data)
  if (node.kind !== 'ws-folder') return
  let name: string
  try {
    const result = await ElMessageBox.prompt('目录名', '改名', { inputValue: node.label, inputValidator: NAME_VALIDATOR })
    name = result.value.trim()
  } catch {
    return
  }
  if (name === node.label) return
  try {
    await api.workspace.updateFolder(node.folderId, { name })
    await invalidate()
  } catch (error) {
    reportError(error)
  }
}

async function deleteFolder(data: TreeNodeData): Promise<void> {
  const node = modelOf(data)
  if (node.kind !== 'ws-folder') return
  try {
    await ElMessageBox.confirm(
      `删除目录「${node.label}」？其中 ${node.count} 个条目会移出工作区，来源里的副本保留。可撤销。`,
      '删除目录',
      { type: 'warning', confirmButtonText: '删除' },
    )
  } catch {
    return
  }
  try {
    const result = await api.workspace.deleteFolder(node.folderId)
    ElMessage.success(`已删除目录「${node.label}」，移出 ${result.removed_items} 个条目`)
    await invalidate()
  } catch (error) {
    reportError(error)
  }
}

// ---- drag and drop ----------------------------------------------------------

let draggedRow: Row | null = null

/** Only the workspace root and workspace folders accept drops; `0` is the root. */
function folderIdOf(node: TreeNodeModel): number | null {
  if (node.kind === 'ws') return 0
  return node.kind === 'ws-folder' ? node.folderId : null
}

// --- table rows onto the tree (native HTML5 drag and drop) ---

function onRowDragStart(row: Row, event: DragEvent): void {
  draggedRow = row
  if (!event.dataTransfer) return
  event.dataTransfer.effectAllowed = row.context === 'workspace' ? 'move' : 'copy'
  // Firefox does not start a drag unless data is set.
  event.dataTransfer.setData('text/plain', row.url)
}

function onRowDragEnd(): void {
  draggedRow = null
  dropKey.value = null
}

function rowDropTarget(event: DragEvent): TreeNodeModel | null {
  // The whole row of a node is the target, the indentation and expand icon included.
  const content = (event.target as Element | null)?.closest('.el-tree-node__content')
  const key = content?.querySelector('[data-node-key]')?.getAttribute('data-node-key')
  return key ? (index.value.get(key) ?? null) : null
}

/** Moving a workspace row onto the folder it already lives in has no effect, so it is not a target. */
function acceptsRow(node: TreeNodeModel, row: Row): boolean {
  const targetFolder = folderIdOf(node)
  if (targetFolder === null) return false
  const alreadyThere =
    row.context === 'workspace' && view.value.kind === 'ws' && view.value.folderId === (targetFolder === 0 ? null : targetFolder)
  return !alreadyThere
}

// The handlers sit on the panel in the capture phase: el-tree cancels the default of every dragover
// that reaches its nodes, which would make the browser offer a drop on the read-only sources too.
function onPanelDragOver(event: DragEvent): void {
  if (!draggedRow) return
  const target = rowDropTarget(event)
  if (target && acceptsRow(target, draggedRow)) {
    event.preventDefault()
    if (event.dataTransfer) event.dataTransfer.dropEffect = draggedRow.context === 'workspace' ? 'move' : 'copy'
    dropKey.value = target.key
  } else {
    event.stopPropagation()
    dropKey.value = null
  }
}

function onPanelDragLeave(event: DragEvent): void {
  if (!(event.currentTarget as Element).contains(event.relatedTarget as Node | null)) dropKey.value = null
}

function onPanelDrop(event: DragEvent): void {
  if (!draggedRow) return
  event.preventDefault()
  event.stopPropagation()
  const row = draggedRow
  const target = rowDropTarget(event)
  draggedRow = null
  dropKey.value = null
  if (target && acceptsRow(target, row)) void dropRow(row, folderIdOf(target) as number)
}

async function dropRow(row: Row, targetFolderId: number): Promise<void> {
  try {
    if (row.context === 'workspace' && row.item_id !== null) {
      await api.workspace.move({ item_ids: [row.item_id], target_folder_id: targetFolderId })
    } else {
      await api.workspace.copy({ resource_ids: [row.resource_id], target_folder_id: targetFolderId })
    }
    await invalidate()
  } catch (error) {
    reportError(error)
  }
}

// --- tree nodes (el-tree's own dragging) ---

/** Workspace folders move; source folders, roots included, are copied as a whole. */
const allowDrag: AllowDragFunction = (dragging) => {
  const kind = modelOf(dragging.data).kind
  return kind === 'ws-folder' || kind === 'source' || kind === 'source-folder'
}

function isInSubtree(rootKey: string, node: TreeNodeModel): boolean {
  let current: TreeNodeModel | null = node
  while (current) {
    if (current.key === rootKey) return true
    current = parents.get(current.key) ?? null
  }
  return false
}

const allowDrop: AllowDropFunction = (dragging, dropNode, type) => {
  const drag = modelOf(dragging.data)
  const target = modelOf(dropNode.data)
  if (folderIdOf(target) === null) return false
  if (drag.kind === 'ws-folder') {
    if (type === 'inner') return !isInSubtree(drag.key, target)
    // Being ordered before or after the workspace root itself means nothing.
    return target.kind === 'ws-folder'
  }
  // A source subtree lands inside a workspace folder; ordering it next to one means nothing.
  return type === 'inner'
}

/**
 * `position` of a folder dropped before or after another one; left out for anything else, so
 * that the server appends it. el-tree has already moved the folder among its new siblings, and
 * the server numbers each folder's children from its first one, so the folder's index is where
 * it must land.
 */
function dropPosition(drag: WsFolderNodeModel, parent: TreeNodeModel | undefined): { position?: number } {
  const siblings = parent && 'children' in parent ? parent.children ?? [] : []
  const index = siblings.indexOf(drag)
  const first = siblings[0]
  if (index < 0 || !first || first.kind !== 'ws-folder') return {}
  return { position: first.position + index }
}

function onNodeDrop(draggingNode: DragNode, dropNode: DragNode, dropType: NodeDropType): void {
  // el-tree hands out reactive copies of the nodes; the tree model keeps the plain objects.
  const drag = toRaw(modelOf(draggingNode.data))
  const target = toRaw(modelOf(dropNode.data))
  // Dropped inside a node, or next to a folder, which means into that folder's parent.
  const parent = dropType === 'inner' ? target : (parents.get(target.key) ?? undefined)
  const targetFolderId = parent ? folderIdOf(parent) : null
  if (targetFolderId === null) return
  void (async () => {
    try {
      if (drag.kind === 'ws-folder') {
        await api.workspace.updateFolder(drag.folderId, {
          parent_id: targetFolderId,
          ...(dropType === 'inner' ? {} : dropPosition(drag, parent)),
        })
      } else if (drag.kind === 'source' || drag.kind === 'source-folder') {
        await api.workspace.copySource({
          source_id: drag.sourceId,
          source_folder_id: drag.kind === 'source-folder' ? drag.sourceFolderId : null,
          target_folder_id: targetFolderId,
        })
      }
    } catch (error) {
      reportError(error)
    }
    // el-tree has already moved the node on screen; rebuild it from the server either way.
    await invalidate()
  })()
}

// ---- lifecycle --------------------------------------------------------------

function onKeydown(event: KeyboardEvent): void {
  const target = event.target as HTMLElement | null
  if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return
  // A dialog, drawer or message box owns the keyboard while it is open.
  if (target?.closest('.el-overlay')) return
  if (event.ctrlKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'z') {
    event.preventDefault()
    void undo()
  } else if (event.key === 'Delete') {
    event.preventDefault()
    void removeSelection()
  } else if (event.key === 'Escape') {
    basket.clear()
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  void refreshAll().catch(reportError)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  clearTimeout(filterTimer)
})

// Any successful write (here, in the drawer, or an undo) makes the tree and the list stale.
watch(revision, () => {
  void refreshAll().catch(reportError)
})

// «查看来源» while this page is already open only changes the query, not the revision.
watch(
  () => route.query.source,
  (value) => {
    if (value) void refreshAll().catch(reportError)
  },
)
</script>

<template>
  <div class="res-layout">
    <aside
      class="res-side"
      @dragover.capture="onPanelDragOver"
      @dragleave="onPanelDragLeave"
      @drop.capture="onPanelDrop"
    >
      <el-tree
        ref="treeRef"
        class="res-tree"
        :data="treeData"
        node-key="key"
        draggable
        :allow-drag="allowDrag"
        :allow-drop="allowDrop"
        highlight-current
        :expand-on-click-node="false"
        :current-node-key="currentKey"
        @node-click="onNodeClick"
        @node-expand="onNodeExpand"
        @node-drop="onNodeDrop"
      >
        <template #default="{ data }">
          <div class="tree-node" :class="[`kind-${data.kind}`, { 'is-drop-target': dropKey === data.key }]" :data-node-key="data.key">
            <el-icon v-if="data.kind === 'source'" class="tree-source-icon"><Monitor /></el-icon>
            <span class="tree-label" :title="nodeTitle(data)">{{ data.label }}</span>
            <span v-if="data.count !== undefined" class="tree-count">({{ data.count }})</span>
            <span v-if="data.kind === 'ws-folder'" class="tree-actions">
              <el-button link :icon="EditPen" title="改名" @click.stop="renameFolder(data)" />
              <el-button link :icon="Delete" title="删除" @click.stop="deleteFolder(data)" />
            </span>
          </div>
        </template>
      </el-tree>
    </aside>

    <section class="res-main">
      <div class="res-toolbar">
        <el-button type="primary" :icon="Plus" @click="addRef?.open(currentFolder?.folderId ?? 0)">添加书签</el-button>
        <el-button :icon="Upload" @click="importRef?.open()">导入</el-button>
        <el-button :icon="FolderAdd" @click="createFolder">新建文件夹</el-button>
        <span class="res-sep" aria-hidden="true"></span>
        <el-button :disabled="!pickedResources.length || acting" @click="copyToWorkspace(pickedResources)">复制到…</el-button>
        <el-button :disabled="!pickedItems.length || acting" @click="moveSelectionTo">移动到…</el-button>
        <el-button :disabled="!removableCount || acting" :title="removeHint" @click="removeSelection">移除</el-button>
        <el-dropdown trigger="click" @command="onExportCommand">
          <el-button :icon="Download" :loading="exporting">
            导出
            <el-icon class="res-caret"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="workspace">整个工作区</el-dropdown-item>
              <el-dropdown-item command="folder" :disabled="!currentFolder">当前目录</el-dropdown-item>
              <el-dropdown-item command="items" :disabled="!pickedItems.length" divided>
                所选（{{ pickedItems.length }}）
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <span v-if="basketCount" class="res-basket">
          已选 {{ basketCount }} 项
          <el-button link :icon="Close" @click="basket.clear()">清空</el-button>
        </span>
        <el-input
          v-model="keyword"
          class="res-filter"
          clearable
          :prefix-icon="Search"
          placeholder="筛选当前列表"
          @input="onFilterInput"
          @clear="onFilterClear"
        />
      </div>

      <div class="res-table-wrap">
        <el-table
          ref="tableRef"
          v-loading="loading"
          :data="rows"
          row-key="key"
          height="100%"
          @select="onSelect"
          @select-all="onSelectAll"
        >
          <el-table-column type="selection" width="36" reserve-selection />
          <el-table-column width="36">
            <template #default="{ row }: { row: Row }">
              <span
                class="res-handle"
                draggable="true"
                title="拖到左侧的工作区目录"
                @dragstart="onRowDragStart(row, $event)"
                @dragend="onRowDragEnd"
              >
                <el-icon><Rank /></el-icon>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="标题" min-width="195">
            <template #default="{ row }: { row: Row }">
              <el-button link class="res-title" :title="row.title" @click="openResource(row.resource_id)">
                <span class="res-ellipsis">{{ row.title }}</span>
              </el-button>
            </template>
          </el-table-column>
          <el-table-column label="地址" min-width="190">
            <template #default="{ row }: { row: Row }">
              <a
                v-if="isWebUrl(row.url)"
                class="res-ellipsis res-url"
                :href="row.url"
                target="_blank"
                rel="noopener noreferrer"
                :title="row.url"
              >
                {{ row.url }}
              </a>
              <span v-else class="res-ellipsis" :title="row.url">{{ row.url }}</span>
            </template>
          </el-table-column>
          <el-table-column v-if="rowContext !== 'source'" label="来源" min-width="105">
            <template #default="{ row }: { row: Row }">
              <span class="res-source">
                <span class="res-ellipsis" :title="namesOf(row)">{{ namesOf(row) }}</span>
                <el-tag v-if="row.source_count > 1" size="small" type="warning" effect="plain">重复</el-tag>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="添加时间" width="148" class-name="res-time">
            <template #default="{ row }: { row: Row }">{{ formatTime(row.added_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" :width="rowContext === 'all' ? 132 : 96" fixed="right">
            <template #default="{ row }: { row: Row }">
              <el-button
                v-if="rowContext === 'source' || rowContext === 'all'"
                link
                type="primary"
                :disabled="acting"
                @click="copyToWorkspace([row.resource_id])"
              >
                {{ rowContext === 'source' ? '复制到工作区' : '加入工作区' }}
              </el-button>
              <el-button
                v-if="rowContext === 'workspace'"
                link
                type="primary"
                :disabled="acting"
                @click="onRowRemove(row)"
              >
                移出工作区
              </el-button>
              <el-button
                v-if="rowContext === 'all'"
                link
                type="danger"
                :disabled="acting"
                @click="deleteResources([row.resource_id])"
              >
                删除
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <div class="res-empty">
              <el-icon class="res-empty-art"><Files /></el-icon>
              <p class="res-empty-title">{{ keyword ? '没有匹配的书签' : '这里还没有书签' }}</p>
              <p class="res-empty-desc">
                {{ keyword ? '清空筛选，或换一个关键词试试' : '从浏览器导入书签，或手动添加一条' }}
              </p>
              <el-button v-if="keyword" @click="onFilterClear">清空筛选</el-button>
              <el-button v-else type="primary" :icon="Upload" @click="importRef?.open()">导入书签</el-button>
            </div>
          </template>
        </el-table>
      </div>

      <el-pagination
        v-model:current-page="page"
        class="res-pagination"
        :page-size="limit"
        :total="total"
        :page-sizes="PAGE_SIZES"
        layout="total, prev, pager, next, sizes"
        @current-change="onPageChange"
        @size-change="onPageSize"
      />
    </section>

    <ImportDialog ref="importRef" @imported="invalidate" />
    <AddBookmarkDialog ref="addRef" @exists="openResource" />
    <FolderPicker ref="pickerRef" />
    <ResourceDrawer ref="drawerRef" />
  </div>
</template>

<style scoped>
.res-layout {
  display: flex;
  flex: 1 1 0;
  gap: var(--space-3);
  min-height: 0;
}

/* left panel */

.res-side {
  flex: none;
  width: 264px;
  padding: var(--space-2);
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-elev);
}

.res-tree {
  --el-tree-node-content-height: 30px;
  padding: 0;
  background: transparent;
}

.res-tree :deep(.el-tree-node__label) {
  flex: 1;
  min-width: 0;
}

.res-tree :deep(.el-tree-node__content) {
  height: 30px;
  padding-right: var(--space-2);
  border-radius: var(--radius-md);
}

.res-tree :deep(.el-tree-node__content:hover) {
  background: var(--hover);
}

.res-tree :deep(.el-tree-node.is-current > .el-tree-node__content) {
  background: var(--selected);
}

.tree-node {
  display: flex;
  flex: 1;
  align-items: center;
  min-width: 0;
  border-radius: var(--radius-md);
}

.tree-node.is-drop-target {
  outline: 1px solid var(--brand);
  background: var(--tint-brand);
}

/* The whole node row lights up as a drop target, the indentation included. */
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
  margin-right: var(--space-1);
  color: var(--text-3);
  font-size: 15px;
}

.tree-count {
  flex: none;
  margin-left: var(--space-1);
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

.tree-actions {
  flex: none;
  margin-left: auto;
  display: none;
}

.res-tree :deep(.el-tree-node__content:hover) .tree-actions,
.res-tree :deep(.el-tree-node__content:focus-within) .tree-actions {
  display: inline-flex;
}

.kind-header .tree-label,
.kind-placeholder .tree-label {
  color: var(--text-3);
  font-size: var(--text-12);
}

/* right panel */

.res-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-elev);
}

.res-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}

.res-toolbar :deep(.el-button + .el-button) {
  margin-left: 0;
}

.res-sep {
  width: 1px;
  height: 18px;
  margin: 0 2px;
  background: var(--border);
}

.res-basket {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  height: 26px;
  padding: 0 var(--space-4);
  border-radius: var(--radius-pill);
  background: var(--tint-brand);
  color: var(--brand-strong);
  font-size: var(--text-12);
  white-space: nowrap;
}

.res-basket :deep(.el-button) {
  height: auto;
  padding: 0;
  color: var(--brand-strong);
  font-size: var(--text-12);
}

.res-filter {
  width: 200px;
  margin-left: auto;
}

.res-caret {
  margin-left: var(--space-1);
}

.res-table-wrap {
  flex: 1 1 0;
  min-height: 0;
}

.res-pagination {
  margin-top: var(--space-2);
  justify-content: flex-end;
}

/* table cells */

.res-handle {
  display: inline-flex;
  color: var(--text-4);
  cursor: grab;
  opacity: 0.35;
  transition: opacity var(--motion-fast) var(--ease);
}

.res-table-wrap :deep(.el-table__row:hover) .res-handle {
  opacity: 1;
}

.res-handle:hover {
  color: var(--text-2);
}

.res-ellipsis {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.res-title {
  max-width: 100%;
  justify-content: flex-start;
  color: var(--text);
  font-weight: 500;
}

.res-title:hover {
  color: var(--brand-strong);
}

.res-title :deep(span) {
  min-width: 0;
}

.res-url {
  color: var(--brand-strong);
  text-decoration: none;
}

.res-url:hover {
  text-decoration: underline;
}

.res-source {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.res-table-wrap :deep(.res-time .cell) {
  white-space: nowrap;
}

/* empty state */

.res-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-10) var(--space-6);
  color: var(--text-3);
}

.res-empty-art {
  margin-bottom: var(--space-2);
  color: var(--text-4);
  font-size: 34px;
}

.res-empty-title {
  color: var(--text-2);
  font-family: var(--font-serif);
  font-size: var(--text-18);
  font-weight: 600;
}

.res-empty-desc {
  font-size: var(--text-12);
}

.res-empty :deep(.el-button) {
  margin-top: var(--space-3);
}
</style>
