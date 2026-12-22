import { nextTick, ref, shallowRef, type ComputedRef, type Ref, type ShallowRef } from 'vue'
import type { TreeInstance } from 'element-plus'
import type { FolderNode } from '../api/types'
import { api } from '../api'
import {
  indexTree,
  registerNodes,
  sourceNodes,
  sourceRoot,
  viewOf,
  workspaceNodes,
  type SourceMeta,
  type TreeNodeModel,
  type View,
} from '../views/resourceTree'

export interface ResourceTreeState {
  duplicateCount: Ref<number>
  treeData: ShallowRef<TreeNodeModel[]>
  index: ShallowRef<Map<string, TreeNodeModel>>
  currentKey: Ref<string>
  view: ShallowRef<View>
  parents: Map<string, TreeNodeModel | null>
  sourceTrees: Map<number, FolderNode[]>
  sourceMeta: Map<number, SourceMeta>
  sourceSignature: Ref<string | null>
  loadTree: () => Promise<void>
  loadSourceTree: (sourceId: number) => Promise<void>
  ensureSourceTree: (sourceId: number) => Promise<void>
  selectDefault: () => void
  select: (node: TreeNodeModel) => void
  setExpandNext: (key: string | null) => void
}

interface ResourceTreeOptions {
  treeRef: ComputedRef<TreeInstance | undefined>
  resetFilter: () => void
  loadRows: (reset?: boolean) => Promise<void>
  reportError: (error: unknown) => void
}

export function useResourceTree(options: ResourceTreeOptions): ResourceTreeState {
  const duplicateCount = ref(0)
  const treeData = shallowRef<TreeNodeModel[]>([])
  const index = shallowRef(new Map<string, TreeNodeModel>())
  const currentKey = ref('all')
  const view = shallowRef<View>({ kind: 'all' })
  const parents = new Map<string, TreeNodeModel | null>()
  const sourceTrees = new Map<number, FolderNode[]>()
  const sourceMeta = new Map<number, SourceMeta>()
  const sourceSignature = ref<string | null>(null)
  const loadingSources = new Set<number>()
  let expandNext: string | null = null
  let treeSeq = 0

  function rebuildIndex(): void {
    const built = indexTree(treeData.value)
    parents.clear()
    for (const [key, parent] of built.parents) parents.set(key, parent)
    index.value = built.index
  }

  function initialExpansion(): string[] {
    try {
      const keys: unknown = JSON.parse(localStorage.getItem('bookmarkflow.expanded') ?? 'null')
      if (Array.isArray(keys)) return keys.filter(k => typeof k === 'string')
    } catch { /* Ignore invalid preferences. */ }
    return ['ws']
  }

  function expandedKeys(): string[] {
    return [...index.value.keys()].filter((key) => options.treeRef.value?.getNode(key)?.expanded)
  }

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
    const signature = sourceList
      .map((source) => `${source.id}:${source.imported_at}:${source.item_count}:${source.folder_count}`)
      .join('|')
    if (seq !== treeSeq) return
    if (signature !== sourceSignature.value) {
      sourceMeta.clear()
      await Promise.all([...sourceTrees.keys()].map((id) => reloadSourceTree(id, seq)))
      if (seq !== treeSeq) return
      sourceSignature.value = signature
    }
    if (seq !== treeSeq) return

    const expanded = treeData.value.length ? expandedKeys() : initialExpansion()
    duplicateCount.value = stats.duplicates_cross_source
    treeData.value = [
      { key: 'all', kind: 'all', label: '全部书签', count: stats.resources },
      {
        key: 'ws',
        kind: 'ws',
        label: '我的文件夹',
        count: stats.workspace_items,
        children: workspaceNodes(wsTree),
      },
      { key: 'sources', kind: 'header', label: '导入来源' },
      ...sourceList.map((source) => sourceRoot(source, sourceTrees.get(source.id))),
    ]
    rebuildIndex()
    if (!index.value.has(currentKey.value)) {
      const current = view.value
      if (current.kind === 'source' && index.value.has(`src-${current.sourceId}`)) {
        currentKey.value = `src-${current.sourceId}`
        view.value = { kind: 'source', sourceId: current.sourceId, folderId: null }
        options.resetFilter()
      } else {
        selectDefault()
      }
    }

    await nextTick()
    if (seq !== treeSeq) return
    if (forceExpand !== null && !expanded.includes(forceExpand)) expanded.push(forceExpand)
    for (const key of expanded) {
      const node = index.value.get(key)
      const storeNode = options.treeRef.value?.getNode(key)
      if (!node || !storeNode) continue
      storeNode.expand()
      if (node.kind === 'source' && !sourceTrees.has(node.sourceId)) void loadSourceTree(node.sourceId)
    }
    options.treeRef.value?.setCurrentKey(currentKey.value)
  }

  async function loadSourceTree(sourceId: number): Promise<void> {
    if (loadingSources.has(sourceId)) return
    loadingSources.add(sourceId)
    try {
      const folders = await api.sources.tree(sourceId)
      sourceTrees.set(sourceId, folders)
      const nodes = sourceNodes(sourceId, folders)
      options.treeRef.value?.updateKeyChildren(`src-${sourceId}`, nodes)
      const map = new Map(index.value)
      registerNodes(nodes, index.value.get(`src-${sourceId}`) ?? null, map, parents)
      index.value = map
      await nextTick()
      if (index.value !== map) return
      for (const key of initialExpansion()) {
        if (key.startsWith(`src-${sourceId}-`)) options.treeRef.value?.getNode(key)?.expand()
      }
    } catch (error) {
      options.treeRef.value?.updateKeyChildren(`src-${sourceId}`, [])
      options.reportError(error)
    } finally {
      loadingSources.delete(sourceId)
    }
  }

  async function ensureSourceTree(sourceId: number): Promise<void> {
    if (sourceTrees.has(sourceId)) return
    await loadSourceTree(sourceId)
  }

  function selectDefault(): void {
    currentKey.value = 'ws'
    view.value = { kind: 'ws', folderId: null }
    options.resetFilter()
  }

  function select(node: TreeNodeModel): void {
    currentKey.value = node.key
    view.value = viewOf(node)
    options.resetFilter()
    if (node.kind === 'source') void ensureSourceTree(node.sourceId)
    void options.loadRows(true)
  }

  function setExpandNext(key: string | null): void {
    expandNext = key
  }

  return {
    duplicateCount,
    treeData,
    index,
    currentKey,
    view,
    parents,
    sourceTrees,
    sourceMeta,
    sourceSignature,
    loadTree,
    loadSourceTree,
    ensureSourceTree,
    selectDefault,
    select,
    setExpandNext,
  }
}
