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
  duplicates_only?: boolean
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

// ---------------------------------------------------------------------------
// 参赛版智能资源能力（隔离 v4 模式）
// ---------------------------------------------------------------------------

export interface InsightsStatus {
  enabled: boolean
  schema_version: number
}

export interface PageLink {
  text: string
  url: string
}

export interface PageSnapshotView {
  id: number
  target_id: number
  digest: string
  url: string
  title: string
  body: string
  links: PageLink[]
  captured_at: number
}

export interface PageStatusView {
  resource_id: number
  target_id: number
  url: string
  shared: boolean
  health_state: string
  checked_at: number | null
  success_at: number | null
  retry_at: number | null
  failures: number
  missing_count: number
  status: number | null
  error: string | null
  snapshot: PageSnapshotView | null
}

export interface FetchPageOutcome {
  status: PageStatusView
  from_cache: boolean
  not_modified: boolean
  deduplicated: boolean
  stale_discarded: boolean
}

export interface KnowledgeCardView {
  id: number
  resource_id: number
  snapshot_id: number
  url: string
  method: string
  version: string
  is_offline_excerpt: boolean
  summary: string
  tags: string[]
  evidence: string[]
  created_at: number
}

export interface CardGenerationOutcome {
  card: KnowledgeCardView | null
  from_cache: boolean
  stale_discarded: boolean
}

export interface ContentSourceRef {
  source_id: number
  source_name: string
  source_kind: string
  original_title: string
}

export interface ContentSearchHit {
  resource_id: number
  snapshot_id: number
  url: string
  bookmark_title: string
  page_title: string
  captured_at: number
  snippet: string
  sources: ContentSourceRef[]
}

export interface ContentSearchResult {
  query: string
  total: number
  hits: ContentSearchHit[]
}

export type MonitorMode =
  | 'availability'
  | 'links'
  | 'keyword'
  | 'page_text'
  | 'selector'
  | 'json_api'
  | 'rss'

export interface MonitorTaskView {
  id: number
  target_id: number
  resource_id: number
  url: string
  name: string
  resource_title: string
  mode: MonitorMode
  keyword: string
  config: Record<string, unknown>
  interval_seconds: number
  paused: boolean
  generation: number
  next_run: number
  baseline_id: number | null
  failures: number
  max_retries: number
  last_error: string | null
  last_run: number | null
  created_at: number
  updated_at: number
  event_count: number
  http_status: number | null
}

export interface MonitorEventView {
  id: number
  task_id: number
  snapshot_id: number | null
  created_at: number
  title: string
  url: string
  event_key: string
  kind: string
  summary: string
  before_text: string
  after_text: string
  task_name: string
  task_mode: MonitorMode
}

export interface MonitorRunView {
  id: number
  task_id: number
  checked_at: number
  snapshot_id: number | null
  error: string | null
  added: number
  duration_ms: number
  http_status: number | null
  summary: string
}

export interface MonitorRunOutcome {
  task: MonitorTaskView | null
  added_events: MonitorEventView[]
  baseline_initialized: boolean
  empty_preserved_baseline: boolean
  stale_discarded: boolean
  skipped_paused: boolean
  error: string | null
}

export interface SchedulerStatusView {
  running: boolean
  poll_interval_seconds: number
  started_at: number | null
  last_tick_at: number | null
  tick_count: number
  error_count: number
  last_error: string | null
}

export interface AllowlistEntryView {
  id: number | null
  url: string
  label: string
  enabled: boolean
  source: 'database' | 'env'
  created_at: number | null
}

export interface MonitorPreview {
  http_status: number
  matched: boolean
  summary: string
  sample: string
}

export type MonitorPreviewIn = Pick<CreateMonitorIn, 'resource_id' | 'mode' | 'keyword' | 'config'> & {
  url: string
}

export interface CreateMonitorIn {
  resource_id?: number
  url?: string
  name?: string
  mode?: MonitorMode
  keyword?: string
  config?: Record<string, unknown>
  interval_seconds?: number
  max_retries?: number
  authorize_url?: boolean
}

export interface UpdateMonitorIn {
  name?: string
  mode?: MonitorMode
  keyword?: string
  config?: Record<string, unknown>
  interval_seconds?: number
  max_retries?: number
}

export interface NotificationView {
  id: number
  task_id: number | null
  event_id: number | null
  dedup_key: string
  kind: string
  severity: 'info' | 'warning' | 'critical'
  title: string
  body: string
  url: string
  before_text: string
  after_text: string
  task_name: string
  is_read: boolean
  read_at: number | null
  created_at: number
}

export interface NotificationPage {
  items: NotificationView[]
  total: number
  unread_count: number
  limit: number
  offset: number
}

export interface NotificationRuleView {
  task_id: number
  enabled: boolean
  kinds: string[]
  keyword_filter: string
  quiet_start_hour: number | null
  quiet_end_hour: number | null
  updated_at: number
}

export interface NotificationChannelView {
  id: number
  channel_type: 'in_app' | 'windows_toast' | 'webhook' | 'feishu'
  name: string
  enabled: boolean
  config_masked: Record<string, unknown>
  implemented: boolean
  created_at: number
  updated_at: number
}

export interface UpsertNotificationRuleIn {
  task_id?: number
  enabled: boolean
  kinds: string[]
  keyword_filter: string
  quiet_start_hour: number | null
  quiet_end_hour: number | null
}

export interface UpsertNotificationChannelIn {
  channel_id?: number
  channel_type: 'in_app' | 'windows_toast' | 'webhook' | 'feishu'
  name: string
  enabled: boolean
  config?: Record<string, unknown>
}
