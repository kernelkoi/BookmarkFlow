/**
 * REST contract types (docs/BookmarkFlow详细设计.md §6).
 *
 * The §6.5 structures keep the names and field order of the design doc. Timestamps are UTC strings
 * shaped `YYYY-MM-DDTHH:MM:SSZ`. In request bodies a folder id of `0` means the workspace root.
 */

/** `detail` of a failed response. Some codes attach fields, e.g. `url_exists` carries `id`. */
export interface ApiErrorBody {
  code: string
  message: string
  [extra: string]: unknown
}

export interface Page<T> {
  total: number
  items: T[]
  limit: number
  offset: number
}

/** A folder or a bookmark inside one scope; the kind is part of the identity. */
export interface NodeRef {
  kind: 'folder' | 'bookmark'
  id: number
}

/** One child of a workspace folder or of a source folder, folders and bookmarks mixed. */
export interface NodeRow {
  ref: NodeRef
  parent_id: number
  position: number
  title: string
  resource_id: number | null
  original_title: string | null
  original_url: string | null
  url: string | null
  added_at: string | null
  root_kind: string | null
}

/** `order_fidelity` says how the stored order was obtained; a legacy source has no revision. */
export interface ChildrenPage {
  items: NodeRow[]
  total: number
  limit: number
  offset: number
  order_fidelity: 'original' | 'legacy' | 'workspace'
  revision: number | null
}

export interface ChildrenParams {
  parent_id?: number
  q?: string
  limit?: number
  offset?: number
  expected_revision?: number
}

// ---------------------------------------------------------------------------
// §6.5 数据结构
// ---------------------------------------------------------------------------

/** `profile` is empty for sources that are not a browser profile. */
export interface SourceInfo {
  id: number
  kind: string
  name: string
  location: string
  profile: string
  imported_at: string
  item_count: number
  folder_count: number
}

/** Folder of a source mirror. `count` is the direct item count, `total` includes descendants. */
export interface FolderNode {
  id: number
  name: string
  position: number
  added_at: string | null
  count: number
  total: number
  children: FolderNode[]
}

/** Folder of the workspace tree. `count` is the direct item count, `total` includes descendants. */
export interface WsFolderNode {
  id: number
  name: string
  position: number
  count: number
  total: number
  children: WsFolderNode[]
}

export interface WsFolder {
  id: number
  parent_id: number
  name: string
  position: number
}

export interface ImportReport {
  source_id: number
  kind: string
  name: string
  replaced: boolean
  folders: number
  items: number
  resources_new: number
  resources_existing: number
  skipped: Record<string, number>
  duration_ms: number
  ok?: boolean
  error?: string | null
  error_code?: string | null
}

/** Row of a source folder. */
export interface ItemRow {
  item_id: number
  folder_id: number
  resource_id: number
  url: string
  title: string
  original_title: string
  display_title: string
  added_at: string | null
  position: number
  other_source_count: number
  workspace_folder_count: number
}

/** Row of a workspace folder. */
export interface WsItemRow {
  item_id: number
  folder_id: number
  resource_id: number
  url: string
  title: string
  display_title: string
  added_at: string | null
  position: number
  source_names: string[]
}

export interface ResourceRow {
  id: number
  url: string
  title: string
  display_title: string
  source_count: number
  source_names: string[]
  in_workspace: boolean
  created_at: string
}

/** One appearance of a resource inside a source mirror. */
export interface Occurrence {
  source_id: number
  source_name: string
  folder_path: string
  original_title: string
  added_at: string | null
}

export interface ResourceDetail {
  id: number
  url: string
  title: string
  title_locked: boolean
  created_at: string
  updated_at: string | null
  in_workspace: boolean
  occurrences: Occurrence[]
  workspace_folder_ids: number[]
}

export interface CopyResult {
  added: WsItemRow[]
  skipped_existing: number
}

export interface MoveResult {
  moved: WsItemRow[]
  merged: number
}

export interface RemoveResult {
  removed: number
  audit_id: number
}

export interface DeleteResult {
  workspace_items_removed: number
  resource_deleted: boolean
  audit_id: number
}

export interface UndoResult {
  ok: boolean
  undone_action: string
  label: string
}

export interface BackupInfo {
  filename: string
  size_bytes: number
  created_at: string
}

// ---------------------------------------------------------------------------
// §6.1 系统
// ---------------------------------------------------------------------------

export interface Health {
  status: string
  version: string
  schema_version: number
}

export interface AuditEntry {
  id: number
  action: string
  label: string
  actor: string
  undoable: boolean
  undone_at: string | null
  created_at: string
}

export interface StatsOut {
  resources: number
  workspace_items: number
  workspace_folders: number
  duplicates_cross_source: number
  storage_bytes: number
  sources: SourceInfo[]
  recent_history: AuditEntry[]
}

export interface HistoryOut {
  items: AuditEntry[]
  undo_top_id: number | null
}

// ---------------------------------------------------------------------------
// §6.2 来源
// ---------------------------------------------------------------------------

export interface BrowserProfile {
  profile: string
  profile_name: string
  bookmark_count: number
}

export interface DiscoveredBrowser {
  kind: string
  label: string
  profiles: BrowserProfile[]
}

export interface DiscoverOut {
  browsers: DiscoveredBrowser[]
}

export interface ScanTarget {
  kind: string
  profile: string
}

export interface ScanIn {
  targets: ScanTarget[]
  allow_empty_replace?: boolean
}

export interface ReportsOut {
  reports: ImportReport[]
}

export interface DeleteSourceOut {
  ok: boolean
  backup: string | null
}

/** A missing `folder` lists the whole source; `root` lists the direct entries of its root. */
export interface SourceItemsParams {
  folder?: number | 'root'
  q?: string
  limit?: number
  offset?: number
}

// ---------------------------------------------------------------------------
// §6.3 工作区
// ---------------------------------------------------------------------------

export interface CreateFolderIn {
  name: string
  parent_id: number
}

export interface UpdateFolderIn {
  name?: string
  parent_id?: number
  position?: number
}

export interface DeleteFolderOut {
  ok: boolean
  removed_items: number
  audit_id: number
}

export interface WorkspaceItemsParams {
  folder?: number | 'root'
  q?: string
  limit?: number
  offset?: number
}

export interface AddItemIn {
  resource_id: number
  folder_id: number
}

export interface CopyIn {
  resource_ids: number[]
  target_folder_id: number
}

export interface CopySourceIn {
  source_id: number
  source_folder_id: number | null
  target_folder_id: number
}

export interface MoveIn {
  item_ids: number[]
  target_folder_id: number
}

export type MoveDestination = 'before' | 'after' | 'inside'

/** One anchor-based move: next to a sibling, or into a folder (the virtual root omits `anchor`). */
export interface MoveNodeIn {
  node: NodeRef
  destination: MoveDestination
  anchor?: NodeRef
  expected_parent_id: number
  target_parent_id: number
}

export interface MoveNodeOut {
  audit_id: number | null
}

/** Copy one source node (or the whole source when `source_ref` is null) faithfully. */
export interface CopySourceStructureIn {
  source_id: number
  source_ref?: NodeRef | null
  target_parent_id: number
  expected_revision: number
}

export interface StructureCopyOut {
  added: WsItemRow[]
  folder_ids: number[]
  audit_id: number | null
}

export interface RemoveIn {
  item_ids: number[]
}

// ---------------------------------------------------------------------------
// §6.4 资源、导出
// ---------------------------------------------------------------------------

export interface ResourcesParams {
  q?: string
  source_id?: number
  in_workspace?: boolean
  limit?: number
  offset?: number
}

export interface CreateResourceIn {
  url: string
  title?: string
  folder_id?: number | null
}

export interface UpdateResourceIn {
  title?: string
  url?: string
}

export interface ExportIn {
  scope: 'workspace' | 'folder' | 'items' | 'resources' | 'source'
  source_id?: number
  folder_id?: number
  item_ids?: number[]
  resource_ids?: number[]
  expected_revision?: number
  allow_incomplete?: boolean
}
