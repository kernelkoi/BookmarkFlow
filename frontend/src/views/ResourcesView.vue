<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, toRaw, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import type {
  AllowDragFunction,
  AllowDropFunction,
  NodeDropType,
  TreeNodeData,
  TreeInstance,
} from 'element-plus'
import {

  ArrowLeft,
  Close,
  CopyDocument,

  MoreFilled,
  Plus,
  Search,
  Upload,
} from '@element-plus/icons-vue'
import brandMark from '../assets/brand-mark.png'
import { activeResource, mobileOpen, resourceCount } from '../composables/sidebar'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { ContentSearchHit, NodeRef } from '../api/types'
import { useBasket, type BasketEntry } from '../composables/basket'
import { useHistory } from '../composables/history'
import { useInsightsStatus } from '../composables/insights'
import { useResourceExport } from '../composables/resourceExport'
import {
  useResourceList,
  type AllResourceFilter,
  type ResourceSearchMode,
} from '../composables/resourceList'
import { useResourceMutations } from '../composables/resourceMutations'
import { useResourceTree } from '../composables/resourceTree'
import AddBookmarkDialog from '../components/AddBookmarkDialog.vue'
import FolderPicker from '../components/FolderPicker.vue'
import ResourceDrawer from '../components/ResourceDrawer.vue'
import ResourceTable from '../components/ResourceTable.vue'
import ResourceTreeSidebar from '../components/ResourceTreeSidebar.vue'
import { formatShortUrl, formatTime, isWebUrl } from '../utils/format'
import { reportError } from '../utils/ui'
import {
  dropZone,
  type Row,
  type RowContext,
} from './resourceNodes'
import {
  canAcceptRowDrop,
  canAllowTreeDrop,
  crumbPathOf,
  folderIdOf,
  type DropMode,
  type TreeNodeModel,
  type WsFolderNodeModel,
} from './resourceTree'

// ---- shapes -----------------------------------------------------------------

type DragNode = Parameters<AllowDragFunction>[0]

const PAGE_SIZES = [20, 50, 100, 200]
const CONTENT_PAGE_SIZES = [20, 50, 100]
const FILTER_DEBOUNCE_MS = 300

const modelOf = (data: TreeNodeData): TreeNodeModel => data as TreeNodeModel

// ---- shared state -----------------------------------------------------------

const basket = useBasket()
const { count: basketCount, resourceIds: pickedResources, itemIds: pickedItems } = basket
const { revision, invalidate, undo } = useHistory()
const { insightsEnabled, ensureInsightsStatus } = useInsightsStatus()
const route = useRoute()
const router = useRouter()

const showingLibrary = computed(() => route.path === '/resources')
const treeSidebarRef = ref<InstanceType<typeof ResourceTreeSidebar>>()
const treeRef = computed<TreeInstance | undefined>(() => treeSidebarRef.value?.getTree())
const tableWrapRef = ref<HTMLElement>()
const addRef = ref<InstanceType<typeof AddBookmarkDialog>>()
const pickerRef = ref<InstanceType<typeof FolderPicker>>()
const drawerRef = ref<InstanceType<typeof ResourceDrawer>>()

// ---- left panel -------------------------------------------------------------

/** Tree node the dragged table row is over and may be dropped on. */
const dropKey = ref<string | null>(null)
let loadRowsForTree = (_reset = true): Promise<void> => Promise.resolve()

const tree = useResourceTree({
  treeRef,
  resetFilter,
  loadRows: (reset = true) => loadRowsForTree(reset),
  reportError,
})
const {
  treeData,
  duplicateCount,
  index,
  currentKey,
  view,
  parents,
  sourceTrees,
  sourceMeta,
  loadTree,
  loadSourceTree,
  ensureSourceTree,
  select: selectTree,
  setExpandNext,
} = tree

watch(currentKey, key => { activeResource.value = key }, { immediate: true })
const unfiledCount = ref<number>()
watch(treeData, nodes => {
  const all = nodes[0]
  if (all?.kind !== 'all') return
  resourceCount.value = all.count
  unfiledCount.value = undefined
  if (all.count) {
    void api.resources.list({ in_workspace: false, limit: 1, offset: 0 }).then(result => {
      if (treeData.value === nodes) unfiledCount.value = result.total
    }).catch(() => { /* The list works even if its optional counter is unavailable. */ })
  }
})
const directoryNodes = computed(() => treeData.value.filter(node => node.kind !== 'all'))
const welcome = computed(() => view.value.kind === 'all' && resourceCount.value === 0
  && !treeData.value.some(node => node.kind === 'source') && !keyword.value && !isContentSearch.value)

function onNodeExpand(data: TreeNodeData): void {
  const node = modelOf(data)
  if (node.kind === 'source' && !sourceTrees.has(node.sourceId)) void loadSourceTree(node.sourceId)
}
function resetFilter(): void {
  clearTimeout(filterTimer)
  keyword.value = ''
  query.value = ''
  page.value = 1
}

/** Apply one-shot navigation query params (`?source=`, `?view=all`, `?filter=`, `?mode=`, `?q=`). */
async function applyNavigationQuery(): Promise<boolean> {
  if (!showingLibrary.value) return false
  const rawSource = route.query.source
  const sourceVal = Array.isArray(rawSource) ? rawSource[0] : rawSource
  if (sourceVal) {
    const id = Number(sourceVal)
    const node = Number.isInteger(id) && id > 0 ? index.value.get(`src-${id}`) : undefined
    if (!node || node.kind !== 'source') return false

    currentKey.value = node.key
    view.value = { kind: 'source', sourceId: node.sourceId, folderId: null }
    allFilter.value = 'all'
    searchMode.value = 'bookmarks'
    resetFilter()
    orderFidelity.value = null
    sourceRevision.value = null
    if (!sourceTrees.has(node.sourceId)) void loadSourceTree(node.sourceId)
    await nextTick()
    treeRef.value?.setCurrentKey(node.key)
    treeRef.value?.getNode(node.key)?.expand()

    const rest = { ...route.query }
    delete rest.source
    void router.replace({ path: route.path, query: rest })
    return true
  }

  const rawView = Array.isArray(route.query.view) ? route.query.view[0] : route.query.view
  const rawFilter = Array.isArray(route.query.filter) ? route.query.filter[0] : route.query.filter
  const rawMode = Array.isArray(route.query.mode) ? route.query.mode[0] : route.query.mode
  const rawQ = Array.isArray(route.query.q) ? route.query.q[0] : route.query.q
  if (!rawView && !rawFilter && !rawMode && !rawQ) return false

  const allNode = index.value.get('all')
  if (rawView === 'ws') {
    currentKey.value = 'ws'
    view.value = { kind: 'ws', folderId: null }
    allFilter.value = 'all'
    searchMode.value = 'bookmarks'
    resetFilter()
  } else if (rawView === 'all' || rawFilter || rawMode || rawQ) {
    currentKey.value = 'all'
    view.value = { kind: 'all' }
    allFilter.value =
      rawFilter === 'unfiled' || rawFilter === 'duplicates' ? rawFilter : 'all'
    searchMode.value =
      rawMode === 'content' && insightsEnabled.value === true ? 'content' : 'bookmarks'
    if (searchMode.value === 'content') limit.value = Math.min(limit.value, 100)
    clearTimeout(filterTimer)
    const nextQ = typeof rawQ === 'string' ? rawQ.trim() : ''
    keyword.value = nextQ
    query.value = nextQ
    page.value = 1
    orderFidelity.value = null
    sourceRevision.value = null
    await nextTick()
    if (allNode) treeRef.value?.setCurrentKey(allNode.key)
  }

  const rest = { ...route.query }
  delete rest.view
  delete rest.filter
  delete rest.mode
  delete rest.q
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

let pendingDirectory: string | undefined
function onNodeClick(data: TreeNodeData): void {
  const node = modelOf(data)
  if (node.kind === 'header' || node.kind === 'placeholder') {
    // el-tree highlights whatever was clicked; put the highlight back on the list being shown.
    treeRef.value?.setCurrentKey(currentKey.value)
    return
  }
  mobileOpen.value = false
  if (!showingLibrary.value) {
    pendingDirectory = node.key
    void router.push('/resources').finally(() => { pendingDirectory = undefined })
    return
  }
  if (node.key !== currentKey.value) select(node)
}

// ---- breadcrumb -------------------------------------------------------------

/** The tree path of the list on screen; it comes from the left tree already loaded. */
const crumbPath = computed<TreeNodeModel[]>(() => crumbPathOf(currentKey.value, index.value, parents))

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
const contentHits = ref<ContentSearchHit[]>([])
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const limit = ref(50)
const keyword = ref('')
/** The filter behind the rows on screen. */
const query = ref('')
const allFilter = ref<AllResourceFilter>('all')
const searchMode = ref<ResourceSearchMode>('bookmarks')
/** How the children of the current parent were ordered; null for the flat resource list. */
const orderFidelity = ref<'original' | 'legacy' | 'workspace' | null>(null)
/** Snapshot revision of the source on screen; null for a legacy source or a workspace folder. */
const sourceRevision = ref<number | null>(null)
const activeRowKey = ref<string | null>(null)
const dropIndicator = ref<{ key: string; mode: DropMode } | null>(null)
let filterTimer: ReturnType<typeof setTimeout> | undefined

const isContentSearch = computed(
  () => view.value.kind === 'all' && searchMode.value === 'content' && insightsEnabled.value === true,
)
const activePageSizes = computed(() => (isContentSearch.value ? CONTENT_PAGE_SIZES : PAGE_SIZES))

interface HighlightSegment {
  text: string
  match: boolean
}

function highlightSnippet(text: string): HighlightSegment[] {
  const q = query.value.trim()
  if (!q || !text) return [{ text, match: false }]
  const tokens = Array.from(new Set(q.split(/\s+/).filter(Boolean))).sort((a, b) => b.length - a.length)
  if (!tokens.length) return [{ text, match: false }]
  const escaped = tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const re = new RegExp(`(${escaped.join('|')})`, 'gi')
  const parts = text.split(re).filter((p) => p.length > 0)
  return parts.map((part) => ({
    text: part,
    match: tokens.some((t) => t.toLowerCase() === part.toLowerCase()),
  }))
}

function formatHitSources(hit: ContentSearchHit): string[] {
  return [...new Set(hit.sources.map((s) => s.source_name))]
}

function select(node: TreeNodeModel): void {
  if (node.kind !== 'all') {
    allFilter.value = 'all'
    searchMode.value = 'bookmarks'
  }
  if (node.kind === 'source' || node.kind === 'source-folder') {
    orderFidelity.value = null
    sourceRevision.value = null
  }
  selectTree(node)
}

function setAllFilter(next: AllResourceFilter): void {
  if (allFilter.value === next) return
  allFilter.value = next
  searchMode.value = 'bookmarks'
  page.value = 1
  void loadRows(true)
}

function setSearchMode(next: ResourceSearchMode): void {
  if (searchMode.value === next) return
  searchMode.value = next
  if (next === 'content') limit.value = Math.min(limit.value, 100)
  page.value = 1
  void loadRows(true)
}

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

const mutations = useResourceMutations({
  basket,
  pickedItemIds: pickedItems,
  rowContext,
  view,
  index,
  currentFolder,
  sourceMeta,
  setExpandNext,
  openFolderPicker: async () => (await pickerRef.value?.open()) ?? null,
  invalidate,
  reportError,
})
const {
  acting,
  copyToWorkspace,
  moveSelectionTo,
  removeWorkspaceItems,
  deleteResources,
  resolveSourceMeta,
  plainCopySource,
  copyStructureRef,
  copyStructureRow,
  copyPlainRow,
  copyPlainFolder,
  copyCurrentSource,
  createFolder,
  renameFolder,
  deleteFolder,
} = mutations

const namesOf = (row: Row): string => row.source_names.join('、')

/** Rows the "移除" action applies to in the current view: none in a source (its mirror is read-only). */
const removableCount = computed(() => {
  if (rowContext.value === 'workspace') return pickedItems.value.length
  return rowContext.value === 'all' ? pickedResources.value.length : 0
})

const removeHint = computed(() => {
  if (rowContext.value === 'workspace') return '把所选书签移出当前文件夹（可撤销）'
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

const resourceList = useResourceList({
  tree,
  view,
  rows,
  contentHits,
  total,
  loading,
  page,
  limit,
  query,
  allFilter,
  searchMode,
  insightsEnabled,
  orderFidelity,
  sourceRevision,
  basket,
  reportError,
})
const { loadRows } = resourceList
loadRowsForTree = loadRows
async function loadMore(): Promise<void> {
  if (loading.value || !canLoadMore.value) return
  await resourceList.loadMore(canLoadMore.value)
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
  keyword.value = ''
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

function openImportDialog(): void {
  void router.push('/import?pick=browser')
}

async function refreshAll(): Promise<void> {
  await loadTree()
  await applyNavigationQuery()
  if (showingLibrary.value) await loadRows(true)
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
  if (!row) return
  if (row.kind === 'folder') void openFolder(row)
  else if (row.kind === 'bookmark') openRow(row)
}

function stepActiveRow(delta: 1 | -1): void {
  const list = rows.value
  if (!list.length) return
  const currentIdx = list.findIndex((item) => item.key === activeRowKey.value)
  const nextIdx =
    currentIdx === -1
      ? (delta > 0 ? 0 : list.length - 1)
      : Math.max(0, Math.min(list.length - 1, currentIdx + delta))
  const nextRow = list[nextIdx]
  if (!nextRow) return
  activeRowKey.value = nextRow.key
  if (drawerRef.value?.visible && nextRow.kind === 'bookmark' && nextRow.resource_id !== null) {
    openResource(nextRow.resource_id)
  }
  void nextTick(() => {
    const el = tableWrapRef.value?.querySelector<HTMLElement>('.el-table__row.is-active-row')
    el?.scrollIntoView({ block: 'nearest' })
  })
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

const sourceCount = computed(() => treeData.value.filter((node) => node.kind === 'source').length)
const totalResourcesCount = computed(() => {
  const allNode = index.value.get('all')
  return allNode?.kind === 'all' ? allNode.count : 0
})

function browseAllFromEmpty(keepKeyword = false): void {
  const allNode = index.value.get('all')
  const savedKeyword = keepKeyword ? keyword.value.trim() : ''
  currentKey.value = 'all'
  view.value = { kind: 'all' }
  allFilter.value = 'all'
  searchMode.value = 'bookmarks'
  clearTimeout(filterTimer)
  keyword.value = savedKeyword
  query.value = savedKeyword
  page.value = 1
  if (allNode) treeRef.value?.setCurrentKey(allNode.key)
  void loadRows(true)
}

// ---- toolbar actions --------------------------------------------------------

const { exporting, onExportCommand } = useResourceExport({
  view,
  currentFolder,
  currentSourceName,
  sourceRevision,
  pickedItems,
  pickedResources,
  reportError,
})

/** 「移除」 and the Delete key: what it does depends on the list being shown. */
async function removeSelection(): Promise<void> {
  if (acting.value) return
  if (rowContext.value === 'workspace') await removeWorkspaceItems(pickedItems.value)
  else if (rowContext.value === 'all') await deleteResources(pickedResources.value)
}

function onRowRemove(row: Row): void {
  if (row.item_id !== null) void removeWorkspaceItems([row.item_id])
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

// ---- drag and drop ----------------------------------------------------------

let draggedRow: Row | null = null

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

function acceptsRow(node: TreeNodeModel, row: Row): boolean {
  return canAcceptRowDrop(node, row, view.value)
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

const allowDrop: AllowDropFunction = (dragging, dropNode, type) => {
  if (type !== 'prev' && type !== 'inner' && type !== 'next') return false
  return canAllowTreeDrop(modelOf(dragging.data), modelOf(dropNode.data), type, parents)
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
  if (!showingLibrary.value || mobileOpen.value) return
  const target = event.target as HTMLElement | null
  if (document.querySelector('.folder-menu')) return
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
  if (!event.ctrlKey && !event.metaKey && !event.altKey && event.key === '/') {
    event.preventDefault()
    document.querySelector<HTMLInputElement>('.res-filter input')?.focus()
    return
  }
  if (
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey &&
    !target?.closest('.res-side') &&
    (event.key === 'ArrowDown' || event.key === 'ArrowUp')
  ) {
    event.preventDefault()
    stepActiveRow(event.key === 'ArrowDown' ? 1 : -1)
    return
  }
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
  void ensureInsightsStatus().then(() => refreshAll()).catch(reportError)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  clearTimeout(filterTimer)
})

// Any successful write (here, in the drawer, or an undo) makes the tree and the list stale.
watch(revision, () => {
  void refreshAll().catch(reportError)
})

// One-shot query navigation while this page is already open (e.g. «查看来源», Ctrl+K, metric cards).
watch(
  () => [route.path, route.query.source, route.query.view, route.query.filter, route.query.q, route.query.mode],
  (values, previous) => {
    if (!showingLibrary.value) return
    if (values.slice(1).some(Boolean)) void refreshAll().catch(reportError)
    else if (values[0] !== previous[0]) {
      const target = pendingDirectory && index.value.get(pendingDirectory)
      if (target) select(target)
      else void loadRows(true)
    }
  },
)
</script>

<template>
  <Teleport to="#directory-rail">
    <ResourceTreeSidebar
      ref="treeSidebarRef"
      :tree-data="directoryNodes"
      :current-key="showingLibrary ? currentKey : ''"
      :drop-key="dropKey"
      :allow-drag="allowDrag"
      :allow-drop="allowDrop"
      :node-title="nodeTitle"
      :on-node-click="onNodeClick"
      :on-node-expand="onNodeExpand"
      :on-node-drag-start="onNodeDragStart"
      :on-node-drop="onNodeDrop"
      :rename-folder="renameFolder"
      :delete-folder="deleteFolder"
      @new-folder="node => createFolder(node.kind === 'ws-folder' ? node : null)"
      @manage="mobileOpen = false; router.push('/import')"
      @panel-dragover="onPanelDragOver"
      @panel-dragleave="onPanelDragLeave"
      @panel-drop="onPanelDrop"
    />

  </Teleport>
  <router-view v-if="!showingLibrary" :key="route.path" />
  <div v-else class="res-layout">
    <section v-if="welcome" class="welcome">
      <img :src="brandMark" alt="" width="56" height="56" />
      <h1>把浏览器书签放在一起</h1>
      <p>统一搜索、分类整理<span v-if="insightsEnabled">、关注网站变化</span></p>
      <div>
        <el-button type="primary" size="large" :icon="Upload" @click="router.push('/import?pick=browser')">从浏览器导入</el-button>
        <el-button size="large" @click="router.push('/import?pick=html')">导入 HTML</el-button>
      </div>
      <el-button link type="primary" @click="addRef?.open(0)">手动添加书签</el-button>
      <small>数据保存在本机，不修改浏览器书签</small>
    </section>
    <section v-else class="res-main">
      <div class="res-header">
        <div class="res-header-top">
          <h1 v-if="view.kind === 'all'">全部书签</h1>
          <div v-else class="res-crumbs">
            <el-button
              v-if="canGoUp" class="res-back"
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
              可整理
            </span>
            <span
              v-else-if="view.kind === 'source' && orderFidelity !== null"
              class="bf-pill res-context-pill"
              :class="orderFidelity === 'legacy' ? 'bf-pill--warn' : 'bf-pill--muted'"
              :title="orderFidelity === 'legacy' ? '旧版导入来源，未记录原始排序' : '来源镜像为只读，不会修改原浏览器书签'"
            >
              只读来源
            </span>
          </div>

          <div class="res-primary-actions">
            <el-button v-if="rowContext !== 'source'" type="primary" :icon="Plus" @click="addRef?.open(currentFolder?.folderId ?? 0)">
              添加书签
            </el-button>
            <el-button v-if="rowContext === 'source'" :icon="Upload" @click="openImportDialog">导入</el-button>
            <el-button
              v-if="rowContext === 'source' && (sourceRevision !== null || orderFidelity === 'legacy')"
              type="primary"
              :icon="CopyDocument"
              :disabled="acting"
              :title="sourceRevision !== null ? '保留目录结构、空目录和原始顺序复制到我的文件夹' : '普通复制当前目录到我的文件夹（旧来源不保留原始顺序）'"
              @click="copyCurrentSource"
            >
              复制到我的文件夹
            </el-button>
            <el-dropdown trigger="click" @command="onExportCommand">
              <el-button :icon="MoreFilled" aria-label="导出" title="导出书签" />
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="workspace">导出我的文件夹</el-dropdown-item>
                  <el-dropdown-item command="folder" :disabled="view.kind !== 'ws' || !currentFolder">
                    当前文件夹
                  </el-dropdown-item>
                  <el-dropdown-item v-if="view.kind === 'source'" command="source">
                    {{ view.folderId === null ? '当前来源' : '当前来源目录' }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="pickedItems.length" command="items" divided>
                    所选文件夹条目（{{ pickedItems.length }}）
                  </el-dropdown-item>
                  <el-dropdown-item
                    v-if="pickedResources.length"
                    command="resources"
                    :divided="!pickedItems.length"
                  >
                    所选书签（{{ pickedResources.length }}）
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </div>

        <div class="res-toolbar">
          <el-input
            v-model="keyword"
            class="res-filter"
            clearable
            :prefix-icon="Search"
            :placeholder="isContentSearch ? '搜索已缓存网页正文关键词…' : view.kind === 'all' ? '搜索全部书签的标题或网址…' : '筛选当前目录的标题或网址…'"
            @input="onFilterInput"
            @clear="onFilterClear"
          />
          <div
            v-if="view.kind === 'all' && !isContentSearch"
            class="res-seg"
            role="tablist"
            aria-label="全部资源快捷筛选"
          >
            <button
              type="button"
              class="res-seg-btn"
              :class="{ 'is-active': allFilter === 'all' }"
              @click="setAllFilter('all')"
            >
              全部 {{ resourceCount }}
            </button>
            <button
              type="button"
              class="res-seg-btn"
              :class="{ 'is-active': allFilter === 'unfiled' }"
              title="尚未加入我的文件夹的书签"
              @click="setAllFilter('unfiled')"
            >
              未分类 {{ unfiledCount }}
            </button>
            <button
              type="button"
              class="res-seg-btn"
              :class="{ 'is-active': allFilter === 'duplicates' }"
              title="在两个及以上来源中重复出现的书签"
              @click="setAllFilter('duplicates')"
            >
              重复书签 {{ duplicateCount }}
            </button>
          </div>
          <div
            v-if="view.kind === 'all' && insightsEnabled === true"
            class="res-seg"
            role="tablist"
            aria-label="检索范围"
          >
            <button
              type="button"
              class="res-seg-btn"
              :class="{ 'is-active': searchMode === 'bookmarks' }"
              @click="setSearchMode('bookmarks')"
            >
              书签
            </button>
            <button
              type="button"
              class="res-seg-btn"
              :class="{ 'is-active': searchMode === 'content' }"
              title="按已缓存网页正文检索"
              @click="setSearchMode('content')"
            >
              网页正文
            </button>
          </div>
        </div>
      </div>

      <div v-if="noticeList.length" class="res-status-strip" role="status">
        <div
          v-for="notice in noticeList"
          :key="notice.title"
          class="res-status-item"
          :class="`is-${notice.type}`"
          :title="notice.desc"
        >
          <strong class="res-status-title">{{ notice.title }}</strong>
          <span class="res-status-desc">{{ notice.desc }}</span>
        </div>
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
        <div v-if="isContentSearch" v-loading="loading" class="res-content-hits">
          <div v-if="!query" class="res-content-empty">
            输入关键词以检索已抓取缓存的网页正文内容（点击结果可在右侧查看详情）
          </div>
          <div v-else-if="!loading && contentHits.length === 0" class="res-content-empty">
            未在已缓存网页正文中找到「{{ query }}」，请确认目标页面已在详情抽屉中完成抓取
          </div>
          <article
            v-for="hit in contentHits"
            :key="hit.resource_id"
            class="res-hit-card"
            tabindex="0"
            @click="openResource(hit.resource_id)"
            @keydown.enter.prevent="openResource(hit.resource_id)"
          >
            <div class="res-hit-head">
              <span class="res-hit-title">{{ hit.page_title || hit.bookmark_title || hit.url }}</span>
            </div>
            <div class="res-hit-meta">
              <a
                v-if="isWebUrl(hit.url)"
                :href="hit.url"
                target="_blank"
                rel="noopener noreferrer"
                class="res-hit-url"
                @click.stop
              >
                {{ formatShortUrl(hit.url) }}
              </a>
              <span v-else class="res-hit-url">{{ hit.url }}</span>
              <span v-if="formatHitSources(hit).length" class="res-hit-sources">
                {{ formatHitSources(hit).join('、') }}
              </span>
            </div>
            <p v-if="hit.snippet" class="res-hit-snippet">
              <template v-for="(seg, idx) in highlightSnippet(hit.snippet)" :key="idx">
                <mark v-if="seg.match" class="res-hit-mark">{{ seg.text }}</mark>
                <template v-else>{{ seg.text }}</template>
              </template>
            </p>
          </article>
        </div>
        <ResourceTable
          v-else
          :rows="rows"
          :loading="loading"
          :row-context="rowContext"
          :source-revision="sourceRevision"
          :acting="acting"
          :keyword="keyword"
          :fully-loaded="fullyLoaded"
          :all-loaded-selected="allLoadedSelected"
          :some-loaded-selected="someLoadedSelected"
          :select-all-hint="selectAllHint"
          :is-selected="basket.has"
          :row-class-name="rowClassName"
          :on-select-all="onSelectAll"
          :on-toggle-row="toggleRow"
          :on-row-click="onRowClick"
          :on-row-dblclick="onRowDblclick"
          :on-row-drag-start="onRowDragStart"
          :on-row-drag-end="onRowDragEnd"
          :open-folder="openFolder"
          :open-row="openRow"
          :names-of="namesOf"
          :copy-structure-row="copyStructureRow"
          :copy-plain-folder="copyPlainFolder"
          :copy-plain-row="copyPlainRow"
          :on-row-remove="onRowRemove"
          :add-row-to-workspace="addRowToWorkspace"
          :delete-row="deleteRow"
          :on-filter-clear="onFilterClear"
          :on-import="openImportDialog"
          :source-count="sourceCount"
          :total-resources-count="totalResourcesCount"
          :is-sub-view="isChildrenView"
          :on-browse-all="() => browseAllFromEmpty(false)"
          :on-search-all="() => browseAllFromEmpty(true)"
        />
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
        :page-sizes="activePageSizes"
        layout="total, prev, pager, next, sizes"
        @current-change="onPageChange"
        @size-change="onPageSize"
      />
    </section>

    <ResourceDrawer ref="drawerRef" inline />

    <AddBookmarkDialog ref="addRef" @exists="openResource" />
  </div>
  <FolderPicker ref="pickerRef" />
</template>

<style scoped>
.res-layout {
  position: relative;
  display: flex;
  flex: 1 1 0;
  gap: 0;
  min-height: 0;
  background: var(--bg-elev);
  min-width: 0;
}

/* center list pane */

.res-main {
  position: relative;
  display: flex;
  flex: 1 1 0;
  flex-direction: column;
  min-width: 0;
  padding: 0 clamp(18px, 3vw, 48px);
  background: var(--bg-elev);
}

.res-header {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 18px;
  padding: 16px 0 12px;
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
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 12px;
}
.res-filter { flex-basis: 100%; }
.res-filter :deep(.el-input__wrapper) {
  height: 44px;
  padding: 0 14px;
  border-radius: var(--radius-lg);
}
.res-filter :deep(.el-input__prefix) { font-size: 18px; }
.res-primary-actions :deep(.el-button) { height: 36px; border-radius: var(--radius-md); }
.res-header h1, .welcome h1 { font-size: 24px; line-height: 1.4; margin: 0; letter-spacing: -.5px; }
.welcome {
  display: flex;
  flex-direction: column;
  margin: auto;
  align-items: center;
  gap: 20px;
  text-align: center;
  padding: 32px 12px 72px;
}
.welcome h1 { font-size: clamp(21px, 3vw, 28px); }
.welcome p { margin: -10px 0 8px; color: var(--text-2); }
.welcome small { color: var(--text-3); }
.welcome div { display: flex; flex-wrap: wrap; justify-content: center; gap: 12px; }
.welcome .el-button { margin: 0; }
.res-seg {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
}

.res-seg-btn {
  padding: 5px 12px;
  border: 0;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-2);
  font-family: inherit;
  font-size: var(--text-12);
  font-weight: 500;
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease), color var(--motion-fast) var(--ease);
}

.res-seg-btn:hover {
  color: var(--text);
}

.res-seg-btn.is-active {
  background: var(--bg-elev);
  color: var(--brand);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
}

.res-content-hits {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  height: 100%;
  padding: var(--space-4) var(--space-5);
  overflow-y: auto;
}

.res-content-empty {
  padding: var(--space-10) var(--space-6);
  text-align: center;
  color: var(--text-3);
  font-size: var(--text-13);
}

.res-hit-card {
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-elev);
  cursor: pointer;
  transition: border-color var(--motion-fast) var(--ease), background var(--motion-fast) var(--ease);
}

.res-hit-card:hover {
  border-color: var(--border-strong);
  background: var(--hover);
}

.res-hit-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: 4px;
}

.res-hit-title {
  color: var(--text);
  font-size: var(--text-14);
  font-weight: 600;
}

.res-hit-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3);
  margin-bottom: 6px;
  font-size: var(--text-12);
  color: var(--text-3);
}

.res-hit-url {
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--text-11);
  text-decoration: none;
}

.res-hit-url:hover {
  color: var(--brand);
  text-decoration: underline;
}

.res-hit-snippet {
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.6;
}

.res-hit-mark {
  padding: 0 2px;
  border-radius: 3px;
  background: var(--tint-brand-strong);
  color: var(--text);
}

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

.res-status-strip {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 4px;
  padding: var(--space-2) var(--space-5) 0;
}

.res-status-item {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-height: 28px;
  padding: 4px var(--space-3);
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.4;
}

.res-status-item.is-warning {
  background: var(--warn-bg);
  color: var(--warn);
}

.res-status-title {
  flex: none;
  font-weight: 600;
}

.res-status-desc {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  opacity: 0.9;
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

.res-crumb.is-current { font-size: 20px; font-weight: 600; }
@media (max-width: 960px) {
  .res-crumb { max-width: 116px; }
  .res-main { padding-inline: 16px; }
  .res-header { padding: 10px 0; gap: 10px; }
  .res-seg-btn { padding: 5px 8px; }
}
@media (max-width: 719px) {
  .res-crumbs { max-width: 100%; }
  .res-crumb-path { overflow: auto; }
  .res-header h1 { font-size: 20px; }
  .res-pagination, .res-basket { overflow-x: auto; justify-content: flex-start; }
  .res-table-wrap { min-height: 150px; }
  .res-main { min-height: 520px; }
  .res-layout { flex: auto; }
}
</style>
