<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, toRaw, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import type {
  AllowDragFunction,
  AllowDropFunction,
  NodeDropType,
  TreeNodeData,
  TreeInstance,
} from 'element-plus'
import {
  ArrowDown,
  ArrowLeft,
  Close,
  CopyDocument,
  Delete,
  Download,
  EditPen,
  Files,
  Folder,
  FolderAdd,
  Monitor,
  Plus,
  Rank,
  Search,
  Upload,
} from '@element-plus/icons-vue'
import { api } from '../api'
import { ApiError } from '../api/client'
import type {
  ExportIn,
  FolderNode,
  NodeRef,
  SourceInfo,
  WsFolderNode,
} from '../api/types'
import { useBasket, workspaceKey, type BasketEntry } from '../composables/basket'
import { useHistory } from '../composables/history'
import AddBookmarkDialog from '../components/AddBookmarkDialog.vue'
import FolderPicker from '../components/FolderPicker.vue'
import ImportDialog from '../components/ImportDialog.vue'
import ResourceDrawer from '../components/ResourceDrawer.vue'
import { formatCopyResult, formatTime, isWebUrl } from '../utils/format'
import { reportError, saveBlob } from '../utils/ui'
import {
  dropZone,
  rowFromNode,
  rowFromResource,
  type Row,
  type RowContext,
} from './resourceNodes'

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

type SourceMeta = {
  fidelity: 'original' | 'legacy'
  revision: number | null
}

type DropMode = 'before' | 'after' | 'inside'

type DragNode = Parameters<AllowDragFunction>[0]

const PAGE_SIZES = [20, 50, 100, 200]
/** The mixed children pages are read in chunks of this size; a larger total shows 加载更多. */
const CHILD_LIMIT = 200
const FILTER_DEBOUNCE_MS = 300

const modelOf = (data: TreeNodeData): TreeNodeModel => data as TreeNodeModel

// ---- shared state -----------------------------------------------------------

const basket = useBasket()
const { count: basketCount, resourceIds: pickedResources, itemIds: pickedItems } = basket
const { revision, invalidate, undo } = useHistory()
const route = useRoute()
const router = useRouter()

const treeRef = ref<TreeInstance>()
const tableWrapRef = ref<HTMLElement>()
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
/** Keep the API snapshot separate: el-tree splices nodes out of its data even on copy. */
const sourceTrees = new Map<number, FolderNode[]>()
/** Revision and order fidelity of sources read so far; a legacy source has no revision. */
const sourceMeta = new Map<number, SourceMeta>()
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
  if (loaded) root.children = sourceNodes(source.id, loaded)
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
async function reloadSourceTree(sourceId: number, seq: number): Promise<void> {
  try {
    const folders = await api.sources.tree(sourceId)
    if (seq === treeSeq) sourceTrees.set(sourceId, folders)
  } catch {
    if (seq !== treeSeq) return
    sourceTrees.delete(sourceId)
    sourceMeta.delete(sourceId)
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
  if (seq !== treeSeq) return
  if (signature !== sourceSignature) {
    // A re-import may change the snapshot revision; do not reuse a stale one for structure copies.
    sourceMeta.clear()
    await Promise.all([...sourceTrees.keys()].map((id) => reloadSourceTree(id, seq)))
    if (seq !== treeSeq) return
    sourceSignature = signature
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
  if (!index.value.has(currentKey.value)) {
    const current = view.value
    if (current.kind === 'source' && index.value.has(`src-${current.sourceId}`)) {
      currentKey.value = `src-${current.sourceId}`
      view.value = { kind: 'source', sourceId: current.sourceId, folderId: null }
      resetFilter()
    } else selectDefault()
  }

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
    const folders = await api.sources.tree(sourceId)
    sourceTrees.set(sourceId, folders)
    const nodes = sourceNodes(sourceId, folders)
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

async function ensureSourceTree(sourceId: number): Promise<void> {
  if (sourceTrees.has(sourceId)) return
  await loadSourceTree(sourceId)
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
  if (node.kind === 'source' || node.kind === 'source-folder') {
    // Do not let the previous source's fidelity or revision decide the next list's actions.
    orderFidelity.value = null
    sourceRevision.value = null
  }
  if (node.kind === 'source') void ensureSourceTree(node.sourceId)
  void loadRows(true)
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
  orderFidelity.value = null
  sourceRevision.value = null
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

// ---- breadcrumb -------------------------------------------------------------

/** The tree path of the list on screen; it comes from the left tree already loaded. */
const crumbPath = computed<TreeNodeModel[]>(() => {
  const node = index.value.get(currentKey.value)
  if (!node) return []
  const path: TreeNodeModel[] = []
  let current: TreeNodeModel | null = node
  while (current) {
    path.unshift(current)
    current = parents.get(current.key) ?? null
  }
  return path
})

const crumbs = computed(() =>
  crumbPath.value.filter((node) => node.kind === 'all' || node.kind === 'ws' || node.kind === 'ws-folder' || node.kind === 'source' || node.kind === 'source-folder'),
)

const canGoUp = computed(() => {
  const node = index.value.get(currentKey.value)
  return Boolean(node && parents.get(node.key))
})

function goUp(): void {
  const node = index.value.get(currentKey.value)
  const parent = node ? parents.get(node.key) : null
  if (parent) select(parent)
}

function goCrumb(node: TreeNodeModel): void {
  if (node.key !== currentKey.value) select(node)
}

/** Source name of the list on screen, for the export menu and the fidelity tag. */
const currentSourceName = computed(() => {
  if (view.value.kind !== 'source') return ''
  return index.value.get(`src-${view.value.sourceId}`)?.label ?? `来源 ${view.value.sourceId}`
})

// ---- table ------------------------------------------------------------------

const rows = ref<Row[]>([])
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const limit = ref(50)
const keyword = ref('')
/** The filter behind the rows on screen. */
const query = ref('')
/** How the children of the current parent were ordered; null for the flat resource list. */
const orderFidelity = ref<'original' | 'legacy' | 'workspace' | null>(null)
/** Snapshot revision of the source on screen; null for a legacy source or a workspace folder. */
const sourceRevision = ref<number | null>(null)
const activeRowKey = ref<string | null>(null)
const dropIndicator = ref<{ key: string; mode: DropMode } | null>(null)
let requestSeq = 0
let filterTimer: ReturnType<typeof setTimeout> | undefined

const rowContext = computed<RowContext>(() => {
  if (view.value.kind === 'all') return 'all'
  return view.value.kind === 'source' ? 'source' : 'workspace'
})

const isChildrenView = computed(() => view.value.kind !== 'all')
const currentParentId = computed(() => {
  if (view.value.kind === 'all') return 0
  return view.value.folderId ?? 0
})
const fullyLoaded = computed(() => !isChildrenView.value || rows.value.length >= total.value)
const canLoadMore = computed(() => isChildrenView.value && rows.value.length < total.value)

/** Relative ordering is only meaningful on the complete, unfiltered workspace list. */
const relativeReorderAllowed = computed(
  () => view.value.kind === 'ws' && !query.value && fullyLoaded.value && !loading.value,
)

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

const noticeList = computed(() => {
  const notices: { type: 'warning' | 'info'; title: string; desc: string }[] = []
  if (view.value.kind === 'source' && orderFidelity.value === 'legacy') {
    notices.push({
      type: 'warning',
      title: '原始顺序未知',
      desc: '该来源由旧版镜像投影而来，文件夹与书签的原始次序不可知。按结构复制不可用；普通复制不保留顺序，导出会用资源当前地址替代缺失的原地址。',
    })
  }
  if (isChildrenView.value && !fullyLoaded.value) {
    notices.push({
      type: 'info',
      title: `目录尚未全部加载（${rows.value.length} / ${total.value}）`,
      desc: '加载更多之前，相对前后顺序无法确定：只能把节点拖入目录，不能调整前后顺序。',
    })
  }
  if (isChildrenView.value && query.value) {
    notices.push({
      type: 'info',
      title: '筛选结果不能调整前后顺序',
      desc: '当前列表不是完整存储顺序；清空筛选后可拖动调整前后顺序。',
    })
  }
  return notices
})

async function fetchChildPage(
  offset: number,
  expectedRevision: number | null = null,
): Promise<{
  rows: Row[]
  total: number
  fidelity: 'original' | 'legacy' | 'workspace'
  revision: number | null
}> {
  const current = view.value
  if (current.kind === 'all') return { rows: [], total: 0, fidelity: 'workspace', revision: null }
  const params = {
    parent_id: current.folderId ?? 0,
    q: query.value || undefined,
    limit: CHILD_LIMIT,
    offset,
    // A later page pins the snapshot the first page came from, so a re-import between
    // pages cannot mix two snapshots into one list (F03). The backend refuses with 409.
    ...(current.kind === 'source' && expectedRevision !== null
      ? { expected_revision: expectedRevision }
      : {}),
  }
  if (current.kind === 'ws') {
    const result = await api.workspace.children(params)
    return {
      rows: result.items.map((node) => rowFromNode(node, 'workspace')),
      total: result.total,
      fidelity: result.order_fidelity,
      revision: result.revision,
    }
  }
  const result = await api.sources.children(current.sourceId, params)
  return {
    rows: result.items.map((node) => rowFromNode(node, 'source', current.sourceId)),
    total: result.total,
    fidelity: result.order_fidelity,
    revision: result.revision,
  }
}

async function loadRows(reset = true, recovering = false): Promise<void> {
  const seq = ++requestSeq
  loading.value = true
  const current = view.value
  if (reset) {
    if (current.kind !== 'source') {
      orderFidelity.value = current.kind === 'ws' ? 'workspace' : null
      sourceRevision.value = null
    }
  }
  try {
    if (current.kind === 'all') {
      const result = await api.resources.list({
        q: query.value || undefined,
        limit: limit.value,
        offset: (page.value - 1) * limit.value,
      })
      if (seq !== requestSeq) return
      rows.value = result.items.map(rowFromResource)
      total.value = result.total
    } else {
      const result = await fetchChildPage(
        reset ? 0 : rows.value.length,
        reset ? null : sourceRevision.value,
      )
      if (seq !== requestSeq) return
      // Legacy snapshots have no revision to pin. Detect a re-import on the response too.
      if (!reset && current.kind === 'source' && result.revision !== sourceRevision.value) {
        await recoverSource(current.sourceId, seq)
        return
      }
      rows.value = reset ? result.rows : [...rows.value, ...result.rows]
      total.value = result.total
      orderFidelity.value = result.fidelity
      sourceRevision.value = result.revision
      if (current.kind === 'source') {
        sourceMeta.set(current.sourceId, {
          fidelity: result.fidelity === 'original' ? 'original' : 'legacy',
          revision: result.revision,
        })
      }
    }
    await nextTick()
  } catch (error) {
    if (seq !== requestSeq) return
    if (
      !recovering && current.kind === 'source' && error instanceof ApiError &&
      ['source_snapshot_changed', 'source_not_found', 'node_not_found'].includes(error.code)
    ) {
      await recoverSource(current.sourceId, seq)
      return
    }
    reportError(error)
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

async function recoverSource(sourceId: number, seq: number): Promise<void> {
  rows.value = []
  total.value = 0
  sourceRevision.value = null
  orderFidelity.value = null
  basket.removeSource(sourceId)
  sourceMeta.delete(sourceId)
  // The timestamp and counts can stay identical across two imports in one second.
  sourceSignature = null
  ElMessage.warning('来源已变化，已清除该来源的旧选择，正在刷新列表')
  try {
    await loadTree()
    if (seq === requestSeq) await loadRows(true, true)
  } catch (error) {
    if (seq === requestSeq) reportError(error)
  }
}

async function loadMore(): Promise<void> {
  if (loading.value || !canLoadMore.value) return
  await loadRows(false)
}

function onFilterInput(): void {
  clearTimeout(filterTimer)
  filterTimer = setTimeout(() => {
    query.value = keyword.value.trim()
    page.value = 1
    void loadRows(true)
  }, FILTER_DEBOUNCE_MS)
}

function onFilterClear(): void {
  clearTimeout(filterTimer)
  query.value = ''
  page.value = 1
  void loadRows(true)
}

function onPageChange(): void {
  void loadRows(true)
}

function onPageSize(size: number): void {
  limit.value = size
  page.value = 1
  void loadRows(true)
}

function onImported(): void {
  sourceSignature = null
  void invalidate()
}

async function refreshAll(): Promise<void> {
  await loadTree()
  await applySourceQuery()
  await loadRows(true)
}

// ---- opening folders and keyboard ------------------------------------------

function focusTable(): void {
  tableWrapRef.value?.focus()
}

function onRowClick(row: Row): void {
  activeRowKey.value = row.key
  focusTable()
}

async function openFolder(row: Row): Promise<void> {
  if (row.kind !== 'folder' || !row.ref) return
  if (row.context === 'workspace') {
    const node = index.value.get(`ws-${row.node_id}`)
    if (node) {
      select(node)
      return
    }
    view.value = { kind: 'ws', folderId: row.node_id }
    currentKey.value = 'ws'
  } else {
    const sourceId = view.value.kind === 'source' ? view.value.sourceId : 0
    if (!sourceId) return
    await ensureSourceTree(sourceId)
    const node = index.value.get(`src-${sourceId}-${row.node_id}`)
    if (node) {
      select(node)
      return
    }
    view.value = { kind: 'source', sourceId, folderId: row.node_id }
    currentKey.value = `src-${sourceId}`
    orderFidelity.value = null
    sourceRevision.value = null
  }
  resetFilter()
  void loadRows(true)
}

function onRowDblclick(row: Row): void {
  if (row.kind === 'folder') void openFolder(row)
}

function onTableEnter(): void {
  const row = rows.value.find((item) => item.key === activeRowKey.value)
  if (row?.kind === 'folder') void openFolder(row)
}

// ---- selection basket -------------------------------------------------------

function entryOf(row: Row): BasketEntry {
  const entry: BasketEntry = {
    context: row.context,
    resource_id: row.resource_id ?? -1,
    node_key: row.key,
    title: row.title,
    url: row.url,
  }
  if (row.context === 'workspace' && row.item_id !== null) entry.item_id = row.item_id
  return entry
}

function toggleRow(row: Row): void {
  if (row.kind !== 'bookmark') return
  if (basket.has(row.key)) basket.remove([row.key])
  else basket.add([entryOf(row)])
}

const loadedBookmarks = computed(() => rows.value.filter((row) => row.kind === 'bookmark'))
const loadedSelectedCount = computed(() => loadedBookmarks.value.filter((row) => basket.has(row.key)).length)
const allLoadedSelected = computed(
  () => loadedBookmarks.value.length > 0 && loadedSelectedCount.value === loadedBookmarks.value.length,
)
const someLoadedSelected = computed(
  () => loadedSelectedCount.value > 0 && loadedSelectedCount.value < loadedBookmarks.value.length,
)
const selectAllHint = computed(() => {
  if (view.value.kind === 'all') {
    // The flat resource list is paginated, so "全选" only ever means this page.
    return `全选本页书签（全部资源共 ${total.value} 项，本页 ${loadedBookmarks.value.length} 项）`
  }
  return fullyLoaded.value
    ? '全选当前列表的书签'
    : `目录只加载了 ${rows.value.length} / ${total.value} 项，先点「加载更多」再全选`
})

/** The header checkbox: tick every loaded bookmark of the current list, or clear them. */
function onSelectAll(): void {
  if (!fullyLoaded.value) return
  const selectable = loadedBookmarks.value
  const unchecked = selectable.filter((row) => !basket.has(row.key))
  if (unchecked.length) basket.add(unchecked.map(entryOf))
  else basket.remove(selectable.map((row) => row.key))
}

// ---- toolbar actions --------------------------------------------------------

const acting = ref(false)
const exporting = ref(false)

/** Name of a known workspace folder, 0 being the root; null means it is not a folder we know. */
function workspaceFolderName(folderId: number): string | null {
  if (folderId === 0) return '未整理'
  const node = index.value.get(`ws-${folderId}`)
  return node?.kind === 'ws-folder' ? node.label : null
}

async function copyToWorkspace(resourceIds: number[], targetFolderId?: number): Promise<void> {
  let target: { id: number; name: string } | null
  if (targetFolderId !== undefined) {
    const name = workspaceFolderName(targetFolderId)
    if (name === null) {
      ElMessage.warning('目标目录不存在或不是文件夹，未执行复制')
      return
    }
    target = { id: targetFolderId, name }
  } else {
    target = (await pickerRef.value?.open()) ?? null
  }
  if (!target || acting.value) return
  acting.value = true
  try {
    const result = await api.workspace.copy({
      resource_ids: [...new Set(resourceIds)],
      target_folder_id: target.id,
    })
    const suffix = rowContext.value === 'source' ? '（普通复制，不保留来源顺序）' : ''
    ElMessage.success(formatCopyResult(result, target.name) + suffix)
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

// ---- export -----------------------------------------------------------------

type ExportScope = ExportIn['scope']

function onExportCommand(command: string | number | object): void {
  if (
    command === 'workspace' ||
    command === 'folder' ||
    command === 'items' ||
    command === 'resources' ||
    command === 'source'
  ) {
    void exportScope(command)
  }
}

function download(blob: Blob, filename: string | null, fallback: string): void {
  saveBlob(blob, filename ?? fallback)
}

/** Export the workspace, one workspace folder, or the chosen workspace items. */
async function exportWorkspaceScope(scope: 'workspace' | 'folder' | 'items'): Promise<void> {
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
  const { blob, filename, exportedCount, skippedCount } = await api.resources.exportHtml(body)
  download(blob, filename, fallbackName)
  if (scope === 'items' && exportedCount !== null) reportExportCounts(exportedCount, skippedCount)
}

/** Export the selected resources from either the source list or the all-resources list. */
async function exportSelectedResources(): Promise<void> {
  const resourceIds = pickedResources.value
  if (!resourceIds.length) return
  const { blob, filename, exportedCount, skippedCount } = await api.resources.exportHtml({
    scope: 'resources',
    resource_ids: resourceIds,
  })
  download(blob, filename, 'bookmarkflow-所选.html')
  if (exportedCount !== null) reportExportCounts(exportedCount, skippedCount)
}

/** Tell the user how many of the selected entries actually went out, and how many were stale. */
function reportExportCounts(exported: number, skipped: number | null): void {
  if (skipped && skipped > 0) {
    ElMessage.warning(`已导出 ${exported} 项，跳过 ${skipped} 项（所选对象已不存在）`)
  } else {
    ElMessage.success(`已导出 ${exported} 项`)
  }
}

async function confirmExport(message: string): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, '导出降级确认', {
      type: 'warning',
      confirmButtonText: '接受并导出',
      cancelButtonText: '取消',
    })
    return true
  } catch {
    return false
  }
}

/** Export the source on screen; missing original addresses ask for an explicit degradation first. */
async function exportSource(): Promise<{ blob: Blob; filename: string | null; missing: number | null }> {
  const current = view.value
  if (current.kind !== 'source') throw new Error('当前列表不是来源')
  const body: ExportIn = { scope: 'source', source_id: current.sourceId }
  if (current.folderId !== null) body.folder_id = current.folderId
  if (sourceRevision.value !== null) body.expected_revision = sourceRevision.value

  // Ask only when the server reports that some original addresses are actually missing.
  try {
    const result = await api.resources.exportHtml(body)
    return { blob: result.blob, filename: result.filename, missing: result.missingOriginalUrlCount }
  } catch (error) {
    if (error instanceof ApiError && error.code === 'source_fields_unknown') {
      const count = Number(error.detail?.missing_url_count ?? 0)
      const ok = await confirmExport(
        `来源里有 ${count} 条书签没有原地址，导出会改用资源当前地址。接受这一降级并继续？`,
      )
      if (ok) {
        body.allow_incomplete = true
        const result = await api.resources.exportHtml(body)
        return { blob: result.blob, filename: result.filename, missing: result.missingOriginalUrlCount }
      }
      throw new Error('__cancelled__')
    }
    throw error
  }
}

async function exportScope(scope: ExportScope): Promise<void> {
  exporting.value = true
  try {
    if (scope === 'source') {
      const { blob, filename, missing } = await exportSource()
      download(blob, filename, `bookmarkflow-${currentSourceName.value}.html`)
      if (missing && missing > 0) {
        ElMessage.info(`导出完成；其中 ${missing} 条使用了资源当前地址`)
      }
    } else if (scope === 'resources') {
      await exportSelectedResources()
    } else {
      await exportWorkspaceScope(scope)
    }
  } catch (error) {
    if (!(error instanceof Error && error.message === '__cancelled__')) reportError(error)
  } finally {
    exporting.value = false
  }
}

function openResource(resourceId: number): void {
  drawerRef.value?.open(resourceId)
}

function openRow(row: Row): void {
  if (row.resource_id !== null) openResource(row.resource_id)
}

function addRowToWorkspace(row: Row): void {
  if (row.resource_id !== null) void copyToWorkspace([row.resource_id])
}

function deleteRow(row: Row): void {
  if (row.resource_id !== null) void deleteResources([row.resource_id])
}

// ---- source copies ----------------------------------------------------------

/** Revision and fidelity of a source; read from its root children page and cached. */
async function resolveSourceMeta(sourceId: number): Promise<SourceMeta> {
  const cached = sourceMeta.get(sourceId)
  if (cached) return cached
  const page = await api.sources.children(sourceId, { parent_id: 0, limit: 1 })
  const meta: SourceMeta = {
    fidelity: page.order_fidelity === 'original' ? 'original' : 'legacy',
    revision: page.revision,
  }
  sourceMeta.set(sourceId, meta)
  return meta
}

function formatStructureCopy(result: { added: unknown[]; folder_ids: number[] }, targetName: string): string {
  return `已按结构复制到「${targetName}」：${result.added.length} 条书签、${result.folder_ids.length} 个目录`
}

/** Copy one source node (null = whole source) with its names, empty folders and order. */
async function copyStructureRef(
  sourceId: number,
  ref: NodeRef | null,
  targetId: number,
  targetName: string,
): Promise<void> {
  const meta = await resolveSourceMeta(sourceId)
  if (meta.revision === null) {
    if (ref === null || ref.kind === 'folder') {
      await plainCopySource(sourceId, ref?.id ?? null, targetId, targetName)
    } else {
      ElMessage.warning('该来源来自旧版镜像，无法按结构复制单个书签；请用「普通复制」，或复制整个来源/目录')
    }
    return
  }
  const result = await api.workspace.copySourceStructure({
    source_id: sourceId,
    source_ref: ref,
    target_parent_id: targetId,
    expected_revision: meta.revision,
  })
  ElMessage.success(formatStructureCopy(result, targetName))
  await invalidate()
}

/** The old merge copy: keeps folders but not the source's mixed order. */
async function plainCopySource(
  sourceId: number,
  folderId: number | null,
  targetId: number,
  targetName: string,
): Promise<void> {
  const result = await api.workspace.copySource({
    source_id: sourceId,
    source_folder_id: folderId,
    target_folder_id: targetId,
  })
  ElMessage.success(`${formatCopyResult(result, targetName)}（普通复制，不保留来源顺序）`)
  await invalidate()
}

async function copyStructureRow(row: Row): Promise<void> {
  if (!row.ref || view.value.kind !== 'source') return
  const sourceId = view.value.sourceId
  const target = await pickerRef.value?.open()
  if (!target || acting.value) return
  acting.value = true
  try {
    await copyStructureRef(sourceId, row.ref, target.id, target.name)
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
}

async function copyPlainRow(row: Row): Promise<void> {
  if (!row.resource_id) return
  await copyToWorkspace([row.resource_id])
}

async function copyPlainFolder(row: Row): Promise<void> {
  if (!row.ref || view.value.kind !== 'source') return
  const target = await pickerRef.value?.open()
  if (!target || acting.value) return
  acting.value = true
  try {
    await plainCopySource(view.value.sourceId, row.node_id, target.id, target.name)
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
}

/** Toolbar copy of the source (or source folder) on screen; structure copy when the snapshot allows. */
async function copyCurrentSource(): Promise<void> {
  const current = view.value
  if (current.kind !== 'source') return
  const target = await pickerRef.value?.open()
  if (!target || acting.value) return
  acting.value = true
  try {
    const ref: NodeRef | null = current.folderId === null ? null : { kind: 'folder', id: current.folderId }
    await copyStructureRef(current.sourceId, ref, target.id, target.name)
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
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
function folderIdOf(node: TreeNodeModel | null | undefined): number | null {
  if (!node) return null
  if (node.kind === 'ws') return 0
  return node.kind === 'ws-folder' ? node.folderId : null
}

function parentFolderIdOf(key: string): number {
  const parent = parents.get(key) ?? null
  return folderIdOf(parent) ?? 0
}

// --- table rows onto the tree (native HTML5 drag and drop) ---

function onRowDragStart(row: Row, event: DragEvent): void {
  draggedRow = row
  dropIndicator.value = null
  if (!event.dataTransfer) return
  event.dataTransfer.effectAllowed = row.context === 'workspace' ? 'move' : 'copy'
  // Firefox does not start a drag unless data is set.
  event.dataTransfer.setData('text/plain', row.url || row.title)
}

function onRowDragEnd(): void {
  draggedRow = null
  dropKey.value = null
  dropIndicator.value = null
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
  if (!draggedRow) {
    treeDropKey = rowDropTarget(event)?.key ?? null
    return
  }
  event.preventDefault()
  event.stopPropagation()
  const row = draggedRow
  const target = rowDropTarget(event)
  draggedRow = null
  dropKey.value = null
  if (!target || !acceptsRow(target, row)) return
  const targetFolderId = folderIdOf(target)
  if (targetFolderId === null) return
  void dropRow(row, targetFolderId)
}

/** A row dropped on a workspace folder: move a workspace node, copy a source node, add a resource. */
async function dropRow(row: Row, targetFolderId: number): Promise<void> {
  if (acting.value) return
  try {
    if (row.context === 'workspace' && row.ref) {
      acting.value = true
      await api.workspace.moveNode({
        node: row.ref,
        destination: 'inside',
        anchor: targetFolderId === 0 ? undefined : { kind: 'folder', id: targetFolderId },
        expected_parent_id: currentParentId.value,
        target_parent_id: targetFolderId,
      })
      ElMessage.success(`已移动「${row.title}」`)
      await invalidate()
      return
    }
    if (row.context === 'source' && view.value.kind === 'source') {
      const sourceId = view.value.sourceId
      const meta = await resolveSourceMeta(sourceId)
      if (meta.revision === null) {
        // A legacy source has no reliable structure; keep the old merge copy.
        if (row.kind === 'bookmark' && row.resource_id !== null) await copyToWorkspace([row.resource_id], targetFolderId)
        else if (row.kind === 'folder') await plainCopySource(sourceId, row.node_id, targetFolderId, folderName(targetFolderId))
        return
      }
      if (row.ref) await copyStructureRef(sourceId, row.ref, targetFolderId, folderName(targetFolderId))
      return
    }
    if (row.resource_id) await copyToWorkspace([row.resource_id], targetFolderId)
  } catch (error) {
    reportError(error)
  } finally {
    acting.value = false
  }
}

function folderName(folderId: number): string {
  if (folderId === 0) return '未整理'
  return index.value.get(`ws-${folderId}`)?.label ?? '目标目录'
}

// --- table rows reordered inside the workspace list ---

function tableDropTarget(event: DragEvent): { row: Row; element: HTMLElement } | null {
  const element = (event.target as Element | null)?.closest('tr.el-table__row') as HTMLElement | null
  if (!element) return null
  const body = element.parentElement
  if (!body) return null
  const index = Array.from(body.children).indexOf(element)
  const row = rows.value[index]
  return row ? { row, element } : null
}

function onTableDragOver(event: DragEvent): void {
  if (!draggedRow) return
  const current = view.value
  const target = tableDropTarget(event)
  if (
    current.kind !== 'ws' ||
    draggedRow.context !== 'workspace' ||
    !draggedRow.ref ||
    !target ||
    target.row.context !== 'workspace' ||
    !target.row.ref ||
    target.row.key === draggedRow.key
  ) {
    dropIndicator.value = null
    return
  }
  const mode = dropZone(target.element.getBoundingClientRect(), event.clientY, target.row.kind)
  const allowed = mode === 'inside' ? target.row.kind === 'folder' : relativeReorderAllowed.value
  if (!allowed) {
    dropIndicator.value = null
    return
  }
  event.preventDefault()
  event.stopPropagation()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
  dropIndicator.value = { key: target.row.key, mode }
}

function onTableDragLeave(event: DragEvent): void {
  if (!(event.currentTarget as Element).contains(event.relatedTarget as Node | null)) {
    dropIndicator.value = null
  }
}

function onTableDrop(event: DragEvent): void {
  const indicator = dropIndicator.value
  const drag = draggedRow
  dropIndicator.value = null
  if (!indicator || !drag) return
  const target = rows.value.find((row) => row.key === indicator.key)
  if (!target || !target.ref) return
  event.preventDefault()
  event.stopPropagation()
  void moveRow(drag, target, indicator.mode)
}

/**
 * Move one workspace node next to a target row or into a target folder.
 * `before`/`after` use the target as the anchor; `inside` uses the target folder itself.
 */
async function moveRow(drag: Row, target: Row, mode: DropMode): Promise<void> {
  if (!drag.ref || !target.ref || acting.value) return
  acting.value = true
  const targetParent = mode === 'inside' ? target.node_id : target.parent_id
  const anchor: NodeRef | undefined =
    mode === 'inside' ? { kind: 'folder', id: target.node_id } : target.ref
  try {
    await api.workspace.moveNode({
      node: drag.ref,
      destination: mode,
      anchor,
      expected_parent_id: currentParentId.value,
      target_parent_id: targetParent,
    })
    ElMessage.success('顺序已更新')
    await invalidate()
  } catch (error) {
    if (error instanceof ApiError && error.code === 'workspace_cycle') {
      ElMessage.warning('不能把目录移进它自己或它的子目录')
      return
    }
    if (error instanceof ApiError && error.code === 'workspace_order_changed') {
      ElMessage.warning('内容已经变化，已刷新列表，请重新拖动')
      await loadRows(true)
      return
    }
    reportError(error)
  } finally {
    acting.value = false
  }
}

function rowClassName({ row }: { row: Row }): string {
  const classes: string[] = []
  if (row.kind === 'folder') classes.push('is-folder')
  if (dropIndicator.value?.key === row.key) classes.push(`drop-${dropIndicator.value.mode}`)
  return classes.join(' ')
}

// --- tree nodes (el-tree's own dragging) ---

// el-tree emits node-drop on dragend even when the pointer left the tree or Esc cancelled.
let treeDropKey: string | null = null

function onNodeDragStart(): void {
  treeDropKey = null
}

/** Workspace folders move; source folders, roots included, are copied as a whole. */
const allowDrag: AllowDragFunction = (dragging) => {
  if (acting.value) return false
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

function onNodeDrop(draggingNode: DragNode, dropNode: DragNode, dropType: NodeDropType): void {
  if (dropType === 'none') return
  // el-tree hands out reactive copies of the nodes; the tree model keeps the plain objects.
  const drag = toRaw(modelOf(draggingNode.data))
  const target = toRaw(modelOf(dropNode.data))
  const targetFolderId = dropType === 'inner' ? folderIdOf(target) : folderIdOf(parents.get(target.key) ?? null)
  if (treeDropKey !== target.key || targetFolderId === null || acting.value) {
    // Discard the optimistic move without writing to the workspace or the undo history.
    void loadTree().catch(reportError)
    return
  }
  acting.value = true
  void (async () => {
    try {
      if (drag.kind === 'ws-folder') {
        const destination: DropMode = dropType === 'inner' ? 'inside' : dropType
        const anchor: NodeRef | undefined =
          destination === 'inside'
            ? target.kind === 'ws-folder'
              ? { kind: 'folder', id: target.folderId }
              : undefined
            : { kind: 'folder', id: (target as WsFolderNodeModel).folderId }
        await api.workspace.moveNode({
          node: { kind: 'folder', id: drag.folderId },
          destination,
          anchor,
          expected_parent_id: parentFolderIdOf(drag.key),
          target_parent_id: targetFolderId,
        })
      } else if (drag.kind === 'source' || drag.kind === 'source-folder') {
        const ref: NodeRef | null = drag.kind === 'source-folder' ? { kind: 'folder', id: drag.sourceFolderId } : null
        // copyStructureRef refreshes through invalidate itself; nothing more to do.
        await copyStructureRef(
          drag.sourceId,
          ref,
          targetFolderId,
          target.kind === 'ws' ? '未整理' : target.label,
        )
        return
      }
    } catch (error) {
      if (error instanceof ApiError && error.code === 'workspace_cycle') {
        ElMessage.warning('不能把目录移进它自己或它的子目录')
        await loadRows(true)
      } else if (error instanceof ApiError && error.code === 'workspace_order_changed') {
        ElMessage.warning('内容已经变化，已刷新列表，请重新拖动')
        await loadRows(true)
      } else {
        reportError(error)
      }
    } finally {
      acting.value = false
    }
    // el-tree has already moved the node on screen; rebuild it from the server either way.
    await invalidate()
  })()
}

// ---- lifecycle --------------------------------------------------------------

function onKeydown(event: KeyboardEvent): void {
  const target = event.target as HTMLElement | null
  if (event.defaultPrevented || event.isComposing || target?.closest('.el-overlay, .el-popper')) return
  if (event.key === 'Escape') {
    // Element Plus keeps hidden dialogs mounted. Only the top visible layer handles Escape.
    if (Array.from(document.querySelectorAll('.el-overlay, .el-dropdown__popper, .el-select__popper'))
      .some((el) => el.getClientRects().length)) return
    if (drawerRef.value?.visible) {
      event.preventDefault()
      drawerRef.value.close()
      return
    }
    if (target?.matches('input[type="checkbox"]')) {
      basket.clear()
      return
    }
  }
  if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return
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
        @node-drag-start="onNodeDragStart"
        @node-drop="onNodeDrop"
      >
        <template #default="{ data }">
          <div class="tree-node" :class="[`kind-${data.kind}`, { 'is-drop-target': dropKey === data.key }]" :data-node-key="data.key">
            <el-icon v-if="data.kind === 'source'" class="tree-source-icon"><Monitor /></el-icon>
            <span class="tree-label" :title="nodeTitle(data)">{{ data.label }}</span>
            <span v-if="data.kind === 'ws'" class="tree-badge tree-badge--rw">可整理</span>
            <span v-else-if="data.kind === 'header'" class="tree-badge tree-badge--ro">只读镜像</span>
            <span v-if="data.count !== undefined" class="tree-count">{{ data.count }}</span>
            <span v-if="data.kind === 'ws-folder'" class="tree-actions">
              <el-button link :icon="EditPen" title="改名" @click.stop="renameFolder(data)" />
              <el-button link :icon="Delete" title="删除" @click.stop="deleteFolder(data)" />
            </span>
          </div>
        </template>
      </el-tree>
    </aside>

    <section class="res-main">
      <div class="res-header">
        <div class="res-header-top">
          <div class="res-crumbs">
            <el-button
              class="res-back"
              link
              :icon="ArrowLeft"
              :disabled="!canGoUp"
              title="返回上级目录"
              @click="goUp"
            />
            <div class="res-crumb-path">
              <template v-for="(crumb, position) in crumbs" :key="crumb.key">
                <span v-if="position > 0" class="res-crumb-sep">/</span>
                <el-button
                  link
                  class="res-crumb"
                  :class="{ 'is-current': crumb.key === currentKey }"
                  :title="crumb.label"
                  @click="goCrumb(crumb)"
                >
                  {{ crumb.label }}
                </el-button>
              </template>
            </div>
            <span v-if="view.kind === 'ws'" class="bf-pill bf-pill--brand res-context-pill">
              可编辑工作区
            </span>
            <span
              v-else-if="view.kind === 'source' && orderFidelity !== null"
              class="bf-pill res-context-pill"
              :class="orderFidelity === 'legacy' ? 'bf-pill--warn' : 'bf-pill--muted'"
            >
              {{ orderFidelity === 'legacy' ? '只读来源 · 原始顺序未知' : '只读来源 · 原始顺序' }}
            </span>
            <span v-else-if="view.kind === 'all'" class="bf-pill bf-pill--muted res-context-pill">
              跨来源去重视图
            </span>
          </div>

          <div class="res-primary-actions">
            <el-button size="small" type="primary" :icon="Plus" @click="addRef?.open(currentFolder?.folderId ?? 0)">
              添加书签
            </el-button>
            <el-button size="small" :icon="Upload" @click="importRef?.open()">导入</el-button>
            <el-button size="small" :icon="FolderAdd" @click="createFolder">新建文件夹</el-button>
            <el-button
              v-if="rowContext === 'source' && (sourceRevision !== null || orderFidelity === 'legacy')"
              size="small"
              :icon="CopyDocument"
              :disabled="acting"
              :title="sourceRevision !== null ? '保留目录、同名项、空目录和原始顺序' : '旧来源只能普通复制，不保留顺序'"
              @click="copyCurrentSource"
            >
              {{ sourceRevision !== null ? '按结构复制当前目录' : '普通复制当前目录' }}
            </el-button>
            <el-dropdown trigger="click" @command="onExportCommand">
              <el-button size="small" :icon="Download" :loading="exporting">
                导出
                <el-icon class="res-caret"><ArrowDown /></el-icon>
              </el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="workspace">整个工作区</el-dropdown-item>
                  <el-dropdown-item command="folder" :disabled="view.kind !== 'ws' || !currentFolder">
                    当前工作区目录
                  </el-dropdown-item>
                  <el-dropdown-item v-if="view.kind === 'source'" command="source">
                    {{ view.folderId === null ? '当前来源' : '当前来源目录' }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="pickedItems.length" command="items" divided>
                    所选工作区条目（{{ pickedItems.length }}）
                  </el-dropdown-item>
                  <el-dropdown-item
                    v-if="pickedResources.length"
                    command="resources"
                    :divided="!pickedItems.length"
                  >
                    所选去重资源（{{ pickedResources.length }}）
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>

        <div class="res-toolbar">
          <el-input
            v-model="keyword"
            size="small"
            class="res-filter"
            clearable
            :prefix-icon="Search"
            placeholder="筛选当前列表标题或地址…"
            @input="onFilterInput"
            @clear="onFilterClear"
          />
          <span class="res-toolbar-hint">
            {{ view.kind === 'ws' ? '拖拽手柄可排序或移入左侧目录' : view.kind === 'source' ? '来源镜像只读，可复制或拖入工作区' : '点击标题在右侧查看详情' }}
          </span>
        </div>
      </div>

      <div v-if="noticeList.length" class="res-notices">
        <el-alert
          v-for="notice in noticeList"
          :key="notice.title"
          :type="notice.type"
          :title="notice.title"
          :description="notice.desc"
          :closable="false"
          show-icon
        />
      </div>

      <div
        ref="tableWrapRef"
        class="res-table-wrap"
        tabindex="0"
        aria-label="书签列表，按 Enter 打开当前目录"
        @keydown.enter.stop.prevent="onTableEnter"
        @dragover.capture="onTableDragOver"
        @dragleave="onTableDragLeave"
        @drop.capture="onTableDrop"
      >
        <el-table
          v-loading="loading"
          :data="rows"
          row-key="key"
          height="100%"
          :row-class-name="rowClassName"
          @row-click="onRowClick"
          @row-dblclick="onRowDblclick"
        >
          <el-table-column width="40" class-name="res-select-col">
            <template #header>
              <el-checkbox
                :model-value="allLoadedSelected"
                :indeterminate="someLoadedSelected"
                :disabled="!fullyLoaded"
                :title="selectAllHint"
                :aria-label="selectAllHint"
                @change="onSelectAll"
              />
            </template>
            <template #default="{ row }: { row: Row }">
              <el-checkbox
                :model-value="basket.has(row.key)"
                :disabled="row.kind !== 'bookmark'"
                :aria-label="`选择「${row.title}」`"
                @change="toggleRow(row)"
              />
            </template>
          </el-table-column>
          <el-table-column width="30" class-name="res-handle-col">
            <template #default="{ row }: { row: Row }">
              <span
                class="res-handle"
                draggable="true"
                :title="row.context === 'workspace' ? '拖到左侧目录，或在列表中调整顺序' : '拖到左侧的工作区目录'"
                @dragstart="onRowDragStart(row, $event)"
                @dragend="onRowDragEnd"
              >
                <el-icon><Rank /></el-icon>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="标题" min-width="150">
            <template #default="{ row }: { row: Row }">
              <el-button
                v-if="row.kind === 'folder'"
                link
                class="res-title res-folder-title"
                :title="row.title"
                @click="openFolder(row)"
              >
                <el-icon class="res-folder-icon"><Folder /></el-icon>
                <span class="res-ellipsis">{{ row.title }}</span>
              </el-button>
              <el-button v-else link class="res-title" :title="row.title" @click="openRow(row)">
                <span class="res-ellipsis">{{ row.title }}</span>
              </el-button>
            </template>
          </el-table-column>
          <el-table-column
            label="地址"
            min-width="140"
            class-name="res-address-col"
            label-class-name="res-address-col"
          >
            <template #default="{ row }: { row: Row }">
              <span v-if="row.kind === 'folder'" class="res-folder-hint">目录</span>
              <a
                v-else-if="isWebUrl(row.url)"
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
          <el-table-column v-if="rowContext === 'all'" label="来源" min-width="105">
            <template #default="{ row }: { row: Row }">
              <span class="res-source">
                <span class="res-ellipsis" :title="namesOf(row)">{{ namesOf(row) }}</span>
                <el-tag v-if="row.source_count > 1" size="small" type="warning" effect="plain">重复</el-tag>
              </span>
            </template>
          </el-table-column>
          <el-table-column
            label="添加时间"
            width="132"
            class-name="res-time"
            label-class-name="res-time-col"
          >
            <template #default="{ row }: { row: Row }">{{ formatTime(row.added_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" :width="rowContext === 'all' ? 124 : 116" fixed="right">
            <template #default="{ row }: { row: Row }">
              <template v-if="row.context === 'source'">
                <el-button
                  v-if="sourceRevision !== null"
                  link
                  type="primary"
                  :disabled="acting"
                  @click="copyStructureRow(row)"
                >
                  按结构复制
                </el-button>
                <el-button
                  v-else
                  link
                  type="primary"
                  :disabled="acting"
                  :title="row.kind === 'folder' ? '普通复制目录，不保留来源顺序' : '普通复制资源，不保留来源顺序'"
                  @click="row.kind === 'folder' ? copyPlainFolder(row) : copyPlainRow(row)"
                >
                  普通复制
                </el-button>
              </template>
              <el-button
                v-if="row.context === 'workspace' && row.kind === 'bookmark'"
                link
                type="primary"
                :disabled="acting"
                @click="onRowRemove(row)"
              >
                移出工作区
              </el-button>
              <template v-if="row.context === 'all'">
                <el-button link type="primary" :disabled="acting" @click="addRowToWorkspace(row)">
                  加入工作区
                </el-button>
                <el-button link type="danger" :disabled="acting" @click="deleteRow(row)">
                  删除
                </el-button>
              </template>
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

      <!-- Floating contextual batch action bar -->
      <div v-if="basketCount" class="res-basket" role="region" aria-label="批量操作">
        <span class="res-basket-count">已选 {{ basketCount }} 项</span>
        <el-button
          size="small"
          type="primary"
          :disabled="!pickedResources.length || acting"
          :title="rowContext === 'source' ? '只复制资源，不保留来源顺序' : ''"
          @click="copyToWorkspace(pickedResources)"
        >
          {{ rowContext === 'source' ? '复制资源到…' : '复制到…' }}
        </el-button>
        <el-button
          v-if="pickedItems.length"
          size="small"
          :disabled="acting"
          @click="moveSelectionTo"
        >
          移动到…
        </el-button>
        <el-button
          size="small"
          :disabled="!removableCount || acting"
          :title="removeHint"
          @click="removeSelection"
        >
          移除
        </el-button>
        <el-button size="small" link class="res-basket-clear" :icon="Close" @click="basket.clear()">
          清空
        </el-button>
      </div>

      <div v-if="isChildrenView" class="res-child-footer">
        <span class="res-child-total">已显示 {{ rows.length }} / 共 {{ total }} 项</span>
        <el-button v-if="canLoadMore" size="small" :loading="loading" @click="loadMore">加载更多</el-button>
      </div>
      <el-pagination
        v-else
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

    <ResourceDrawer ref="drawerRef" inline />

    <ImportDialog ref="importRef" @imported="onImported" />
    <AddBookmarkDialog ref="addRef" @exists="openResource" />
    <FolderPicker ref="pickerRef" />
  </div>
</template>

<style scoped>
.res-layout {
  position: relative;
  display: flex;
  flex: 1 1 0;
  gap: 0;
  min-height: 0;
  background: var(--bg);
}

/* left navigation rail */

.res-side {
  flex: none;
  width: 248px;
  padding: var(--space-3) var(--space-2);
  overflow: auto;
  border-right: 1px solid var(--border);
  background: var(--bg);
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
  border-radius: var(--radius-sm);
}

.res-tree :deep(.el-tree-node__content:hover) {
  background: var(--hover);
}

.res-tree :deep(.el-tree-node.is-current > .el-tree-node__content) {
  background: var(--selected);
  font-weight: 500;
}

.tree-node {
  display: flex;
  flex: 1;
  align-items: center;
  gap: var(--space-1);
  min-width: 0;
  border-radius: var(--radius-sm);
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
  font-size: var(--text-11);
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
  font-size: var(--text-11);
  font-weight: 600;
  letter-spacing: 0.03em;
}

/* center list pane */

.res-main {
  position: relative;
  display: flex;
  flex: 1 1 0;
  flex-direction: column;
  min-width: 0;
  background: var(--bg-elev);
}

.res-header {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-5);
  border-bottom: 1px solid var(--border);
  background: var(--bg-elev);
}

.res-header-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}

.res-primary-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}

.res-primary-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.res-toolbar {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.res-filter {
  width: 260px;
}

.res-toolbar-hint {
  margin-left: auto;
  color: var(--text-3);
  font-size: var(--text-11);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.res-caret {
  margin-left: var(--space-1);
}

/* breadcrumb */

.res-crumbs {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  gap: var(--space-1);
  min-width: 0;
}

.res-back {
  flex: none;
}

.res-crumb-path {
  display: flex;
  align-items: center;
  min-width: 0;
  overflow: hidden;
}

.res-crumb {
  min-width: 0;
  max-width: 220px;
  overflow: hidden;
  color: var(--text-3);
  font-size: var(--text-13);
}

.res-crumb :deep(> span) {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.res-crumb.is-current {
  color: var(--text);
  font-size: var(--text-14);
  font-weight: 600;
}

.res-crumb-sep {
  flex: none;
  margin: 0 var(--space-1);
  color: var(--text-4);
  font-size: var(--text-11);
}

.res-context-pill {
  flex: none;
  margin-left: var(--space-2);
}

.res-notices {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: var(--space-1);
  padding: var(--space-2) var(--space-5) 0;
}

.res-notices :deep(.el-alert) {
  padding: var(--space-2) var(--space-3);
}

.res-notices :deep(.el-alert__title) {
  font-size: var(--text-12);
}

.res-notices :deep(.el-alert__description) {
  margin-top: 2px;
  font-size: var(--text-12);
  line-height: 1.5;
}

.res-table-wrap {
  flex: 1 1 0;
  min-height: 0;
  outline: none;
}

/* Fix checkbox & drag handle cell ellipsis truncation */
.res-table-wrap :deep(.res-select-col .cell),
.res-table-wrap :deep(.res-handle-col .cell) {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0 2px;
  overflow: visible;
  text-overflow: clip;
}

/* Floating contextual batch action bar */
.res-basket {
  display: inline-flex;
  flex: none;
  align-self: center;
  align-items: center;
  margin: var(--space-2) 0;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3) var(--space-2) var(--space-4);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-pill);
  background: var(--bg-elev);
  box-shadow: var(--shadow-2);
  white-space: nowrap;
}

.res-basket-count {
  color: var(--text);
  font-size: var(--text-12);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  padding-right: var(--space-1);
}

.res-basket-clear {
  color: var(--text-3);
}

.res-pagination {
  flex: none;
  padding: var(--space-2) var(--space-5);
  border-top: 1px solid var(--border);
  justify-content: flex-end;
}

.res-child-footer {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: flex-end;
  gap: var(--space-3);
  height: 36px;
  padding: 0 var(--space-5);
  border-top: 1px solid var(--border);
}

.res-child-total {
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
}

/* table cells */

.res-handle {
  display: inline-flex;
  color: var(--text-4);
  cursor: grab;
  opacity: 0.28;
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
  --el-button-text-color: var(--text);
  --el-button-hover-text-color: var(--brand);
  max-width: 100%;
  justify-content: flex-start;
  color: var(--text);
  font-weight: 500;
}

.res-title:hover {
  color: var(--brand);
}

.res-title :deep(span) {
  min-width: 0;
}

.res-folder-title {
  gap: var(--space-1);
}

.res-folder-icon {
  flex: none;
  color: var(--text-3);
}

.res-folder-hint {
  color: var(--text-4);
  font-size: var(--text-12);
}

.res-url {
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--text-12);
  text-decoration: none;
}

.res-url:hover {
  color: var(--brand);
  text-decoration: underline;
}

.res-source {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  color: var(--text-2);
  font-size: var(--text-12);
}

.res-table-wrap :deep(.res-time .cell) {
  color: var(--text-3);
  font-size: var(--text-12);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* drop indicators for table reordering */

.res-table-wrap :deep(.el-table__row.drop-before > td) {
  box-shadow: inset 0 2px 0 var(--brand);
}

.res-table-wrap :deep(.el-table__row.drop-after > td) {
  box-shadow: inset 0 -2px 0 var(--brand);
}

.res-table-wrap :deep(.el-table__row.drop-inside > td) {
  background: var(--tint-brand);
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
  font-size: 32px;
}

.res-empty-title {
  color: var(--text-2);
  font-family: var(--font-serif);
  font-size: var(--text-16);
  font-weight: 600;
}

.res-empty-desc {
  font-size: var(--text-12);
}

.res-empty :deep(.el-button) {
  margin-top: var(--space-3);
}

@media (max-width: 1100px) {
  .res-side {
    width: 216px;
  }

  .res-toolbar-hint {
    display: none;
  }
}

@media (max-width: 900px) {
  .res-crumb {
    max-width: 120px;
  }

  .res-filter {
    width: 160px;
  }

  /* The fixed action column would otherwise sit on top of the address and time cells. */
  .res-table-wrap :deep(.res-address-col),
  .res-table-wrap :deep(.res-time),
  .res-table-wrap :deep(.res-time-col) {
    display: none;
  }

  .res-table-wrap :deep(.el-table__cell .cell) {
    padding-right: var(--space-2);
    padding-left: var(--space-2);
  }
}
</style>
