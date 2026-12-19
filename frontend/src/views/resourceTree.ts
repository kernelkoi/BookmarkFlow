import type { FolderNode, SourceInfo, WsFolderNode } from '../api/types'
import type { Row } from './resourceNodes'

export interface NodeBase {
  key: string
  label: string
}

/** "全部资源": a pseudo node listing every resource. */
export type AllNode = NodeBase & { kind: 'all'; count: number }

/** Workspace root; its direct entries are the "未整理" items. */
export type WsRootNode = NodeBase & { kind: 'ws'; count: number; children: TreeNodeModel[] }

export type WsFolderNodeModel = NodeBase & {
  kind: 'ws-folder'
  /** Nested item total. */
  count: number
  folderId: number
  position: number
  children: TreeNodeModel[]
}

/** Caption row above the sources; it cannot be selected or dropped on. */
export type HeaderNode = NodeBase & { kind: 'header' }

/** Source root: stands for the whole source. */
export type SourceNode = NodeBase & {
  kind: 'source'
  count: number
  sourceId: number
  importedAt: string
  folderCount: number
  children?: TreeNodeModel[]
}

export type SourceFolderNode = NodeBase & {
  kind: 'source-folder'
  count: number
  sourceId: number
  sourceFolderId: number
  children: TreeNodeModel[]
}

/** Stand-in child of a source root until its folder tree is loaded. */
export type PlaceholderNode = NodeBase & { kind: 'placeholder' }

export type TreeNodeModel =
  | AllNode
  | WsRootNode
  | WsFolderNodeModel
  | HeaderNode
  | SourceNode
  | SourceFolderNode
  | PlaceholderNode

/** What the table lists. A null folder means "the root" or, for a source, the whole source. */
export type View =
  | { kind: 'all' }
  | { kind: 'ws'; folderId: number | null }
  | { kind: 'source'; sourceId: number; folderId: number | null }

export type SourceMeta = {
  fidelity: 'original' | 'legacy'
  revision: number | null
}

export type DropMode = 'before' | 'after' | 'inside'

export function workspaceNodes(list: WsFolderNode[] | null | undefined): TreeNodeModel[] {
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

export function sourceNodes(sourceId: number, list: FolderNode[] | null | undefined): TreeNodeModel[] {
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
export function sourceRoot(
  source: SourceInfo,
  loadedFolders: FolderNode[] | undefined,
): TreeNodeModel {
  const root: SourceNode = {
    key: `src-${source.id}`,
    kind: 'source',
    label: source.name,
    count: source.item_count,
    sourceId: source.id,
    importedAt: source.imported_at,
    folderCount: source.folder_count,
  }
  if (loadedFolders) root.children = sourceNodes(source.id, loadedFolders)
  else if (source.folder_count > 0) {
    root.children = [{ key: `ph-${source.id}`, kind: 'placeholder', label: '加载中…' }]
  }
  return root
}

export function registerNodes(
  nodes: TreeNodeModel[],
  parent: TreeNodeModel | null,
  into: Map<string, TreeNodeModel>,
  parents: Map<string, TreeNodeModel | null>,
): void {
  for (const node of nodes) {
    into.set(node.key, node)
    parents.set(node.key, parent)
    registerNodes('children' in node ? (node.children ?? []) : [], node, into, parents)
  }
}

export function indexTree(roots: TreeNodeModel[]): {
  index: Map<string, TreeNodeModel>
  parents: Map<string, TreeNodeModel | null>
} {
  const index = new Map<string, TreeNodeModel>()
  const parents = new Map<string, TreeNodeModel | null>()
  registerNodes(roots, null, index, parents)
  return { index, parents }
}

export function viewOf(node: TreeNodeModel): View {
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

export function crumbPathOf(
  currentKey: string,
  index: Map<string, TreeNodeModel>,
  parents: Map<string, TreeNodeModel | null>,
): TreeNodeModel[] {
  const node = index.get(currentKey)
  if (!node) return []
  const path: TreeNodeModel[] = []
  let current: TreeNodeModel | null = node
  while (current) {
    path.unshift(current)
    current = parents.get(current.key) ?? null
  }
  return path
}

/** Only the workspace root and workspace folders accept drops; `0` is the root. */
export function folderIdOf(node: TreeNodeModel | null | undefined): number | null {
  if (!node) return null
  if (node.kind === 'ws') return 0
  return node.kind === 'ws-folder' ? node.folderId : null
}

export function isInSubtree(
  rootKey: string,
  node: TreeNodeModel,
  parents: Map<string, TreeNodeModel | null>,
): boolean {
  let current: TreeNodeModel | null = node
  while (current) {
    if (current.key === rootKey) return true
    current = parents.get(current.key) ?? null
  }
  return false
}

/** Moving a workspace row onto the folder it already lives in has no effect, so it is not a target. */
export function canAcceptRowDrop(node: TreeNodeModel, row: Pick<Row, 'context'>, currentView: View): boolean {
  const targetFolder = folderIdOf(node)
  if (targetFolder === null) return false
  const alreadyThere =
    row.context === 'workspace' &&
    currentView.kind === 'ws' &&
    currentView.folderId === (targetFolder === 0 ? null : targetFolder)
  return !alreadyThere
}

export function canAllowTreeDrop(
  drag: TreeNodeModel,
  target: TreeNodeModel,
  type: 'prev' | 'inner' | 'next',
  parents: Map<string, TreeNodeModel | null>,
): boolean {
  if (folderIdOf(target) === null) return false
  if (drag.kind === 'ws-folder') {
    if (type === 'inner') return !isInSubtree(drag.key, target, parents)
    // Being ordered before or after the workspace root itself means nothing.
    return target.kind === 'ws-folder'
  }
  // A source subtree lands inside a workspace folder; ordering it next to one means nothing.
  return type === 'inner'
}
