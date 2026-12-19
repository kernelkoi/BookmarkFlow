import { http } from './client'
import type {
  AddItemIn,
  AllowlistEntryView,
  BackupInfo,
  CardGenerationOutcome,
  ChildrenPage,
  ChildrenParams,
  ContentSearchResult,
  CopyIn,
  CopyResult,
  CopySourceIn,
  CopySourceStructureIn,
  CreateFolderIn,
  CreateMonitorIn,
  CreateResourceIn,
  DeleteFolderOut,
  DeleteResult,
  DeleteSourceOut,
  DiscoverOut,
  ExportIn,
  FetchPageOutcome,
  FolderNode,
  Health,
  HistoryOut,
  ImportReport,
  InsightsStatus,
  ItemRow,
  KnowledgeCardView,
  MonitorEventView,
  MonitorPreview,
  MonitorPreviewIn,
  MonitorRunOutcome,
  MonitorRunView,
  MonitorTaskView,
  MoveIn,
  MoveNodeIn,
  MoveNodeOut,
  MoveResult,
  NotificationChannelView,
  NotificationPage,
  NotificationRuleView,
  NotificationView,
  Page,
  PageStatusView,
  RemoveIn,
  RemoveResult,
  ReportsOut,
  ResourceDetail,
  ResourceRow,
  ResourcesParams,
  ScanIn,
  SchedulerStatusView,
  SourceInfo,
  SourceItemsParams,
  StatsOut,
  StructureCopyOut,
  UndoResult,
  UpdateFolderIn,
  UpdateMonitorIn,
  UpdateResourceIn,
  UpsertNotificationChannelIn,
  UpsertNotificationRuleIn,
  WsFolder,
  WsFolderNode,
  WsItemRow,
  WorkspaceItemsParams,
} from './types'

/** File name from `Content-Disposition`: RFC 5987 `filename*=UTF-8''...` first, then plain `filename="..."`. */
function fileNameFromDisposition(header: unknown): string | null {
  if (typeof header !== 'string') return null
  const extended = /filename\*\s*=\s*[^']*''([^;]*)/i.exec(header)
  if (extended) {
    try {
      return decodeURIComponent(extended[1].trim())
    } catch {
      // not valid percent-encoding; fall through to the plain form
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header)
  return plain ? plain[1].trim() : null
}

/** Request functions grouped by the sections of design §6. */
export const api = {
  // §6.1 系统
  system: {
    health: (): Promise<Health> => http.get<Health>('/api/health').then((r) => r.data),
    stats: (): Promise<StatsOut> => http.get<StatsOut>('/api/stats').then((r) => r.data),
    backups: (): Promise<BackupInfo[]> => http.get<BackupInfo[]>('/api/backups').then((r) => r.data),
    history: (limit = 50): Promise<HistoryOut> =>
      http.get<HistoryOut>('/api/history', { params: { limit } }).then((r) => r.data),
    undo: (auditId: number): Promise<UndoResult> =>
      http.post<UndoResult>(`/api/history/${auditId}/undo`).then((r) => r.data),
  },

  // §6.2 来源
  sources: {
    list: (): Promise<SourceInfo[]> => http.get<SourceInfo[]>('/api/sources').then((r) => r.data),
    discover: (): Promise<DiscoverOut> => http.get<DiscoverOut>('/api/sources/discover').then((r) => r.data),
    importHtml: (files: File[], allowEmptyReplace = false): Promise<ImportReport[]> => {
      const form = new FormData()
      for (const file of files) form.append('files', file, file.name)
      // A boolean form field: FastAPI reads `true`/`false` as the flag.
      form.append('allow_empty_replace', String(allowEmptyReplace))
      return http.post<ReportsOut>('/api/sources/import-html', form).then((r) => r.data.reports)
    },
    scan: (targets: ScanIn['targets'], allowEmptyReplace = false): Promise<ImportReport[]> =>
      http
        .post<ReportsOut>('/api/sources/scan', {
          targets,
          allow_empty_replace: allowEmptyReplace,
        } satisfies ScanIn)
        .then((r) => r.data.reports),
    tree: (sourceId: number): Promise<FolderNode[]> =>
      http.get<FolderNode[]>(`/api/sources/${sourceId}/tree`).then((r) => r.data),
    items: (sourceId: number, params: SourceItemsParams): Promise<Page<ItemRow>> =>
      http.get<Page<ItemRow>>(`/api/sources/${sourceId}/items`, { params }).then((r) => r.data),
    children: (sourceId: number, params: ChildrenParams = {}): Promise<ChildrenPage> =>
      http
        .get<ChildrenPage>(`/api/sources/${sourceId}/children`, { params })
        .then((r) => r.data),
    remove: (sourceId: number): Promise<DeleteSourceOut> =>
      http.delete<DeleteSourceOut>(`/api/sources/${sourceId}`).then((r) => r.data),
  },

  // §6.3 工作区
  workspace: {
    tree: (): Promise<WsFolderNode[]> => http.get<WsFolderNode[]>('/api/workspace/tree').then((r) => r.data),
    createFolder: (body: CreateFolderIn): Promise<WsFolder> =>
      http.post<WsFolder>('/api/workspace/folders', body).then((r) => r.data),
    updateFolder: (folderId: number, body: UpdateFolderIn): Promise<WsFolder> =>
      http.patch<WsFolder>(`/api/workspace/folders/${folderId}`, body).then((r) => r.data),
    deleteFolder: (folderId: number): Promise<DeleteFolderOut> =>
      http.delete<DeleteFolderOut>(`/api/workspace/folders/${folderId}`).then((r) => r.data),
    items: (params: WorkspaceItemsParams): Promise<Page<WsItemRow>> =>
      http.get<Page<WsItemRow>>('/api/workspace/items', { params }).then((r) => r.data),
    children: (params: ChildrenParams = {}): Promise<ChildrenPage> =>
      http.get<ChildrenPage>('/api/workspace/children', { params }).then((r) => r.data),
    moveNode: (body: MoveNodeIn): Promise<MoveNodeOut> =>
      http.post<MoveNodeOut>('/api/workspace/nodes/move', body).then((r) => r.data),
    copySourceStructure: (body: CopySourceStructureIn): Promise<StructureCopyOut> =>
      http.post<StructureCopyOut>('/api/workspace/nodes/copy-source', body).then((r) => r.data),
    addItem: (body: AddItemIn): Promise<WsItemRow> =>
      http.post<WsItemRow>('/api/workspace/items', body).then((r) => r.data),
    copy: (body: CopyIn): Promise<CopyResult> =>
      http.post<CopyResult>('/api/workspace/items/copy', body).then((r) => r.data),
    copySource: (body: CopySourceIn): Promise<CopyResult> =>
      http.post<CopyResult>('/api/workspace/items/copy-source', body).then((r) => r.data),
    move: (body: MoveIn): Promise<MoveResult> =>
      http.post<MoveResult>('/api/workspace/items/move', body).then((r) => r.data),
    remove: (body: RemoveIn): Promise<RemoveResult> =>
      http.post<RemoveResult>('/api/workspace/items/remove', body).then((r) => r.data),
  },

  // §6.4 资源、导出
  resources: {
    list: (params: ResourcesParams): Promise<Page<ResourceRow>> =>
      http.get<Page<ResourceRow>>('/api/resources', { params }).then((r) => r.data),
    create: (body: CreateResourceIn): Promise<ResourceDetail> =>
      http.post<ResourceDetail>('/api/resources', body).then((r) => r.data),
    get: (resourceId: number): Promise<ResourceDetail> =>
      http.get<ResourceDetail>(`/api/resources/${resourceId}`).then((r) => r.data),
    update: (resourceId: number, body: UpdateResourceIn): Promise<ResourceDetail> =>
      http.patch<ResourceDetail>(`/api/resources/${resourceId}`, body).then((r) => r.data),
    remove: (resourceId: number): Promise<DeleteResult> =>
      http.delete<DeleteResult>(`/api/resources/${resourceId}`).then((r) => r.data),
    exportHtml: async (
      body: ExportIn,
    ): Promise<{
      blob: Blob
      filename: string | null
      missingOriginalUrlCount: number | null
      exportedCount: number | null
      skippedCount: number | null
    }> => {
      const res = await http.post<Blob>('/api/export/html', body, { responseType: 'blob' })
      // Sent for every source export; absent for the workspace scopes.
      const missing = res.headers['x-bookmarkflow-original-url-missing']
      const count = typeof missing === 'string' && missing.trim() !== '' ? Number(missing) : null
      const exported = res.headers['x-bookmarkflow-exported']
      const skipped = res.headers['x-bookmarkflow-skipped']
      const toNum = (v: unknown): number | null => {
        const n = typeof v === 'string' && v.trim() !== '' ? Number(v) : null
        return n !== null && Number.isFinite(n) ? n : null
      }
      return {
        blob: res.data,
        filename: fileNameFromDisposition(res.headers['content-disposition']),
        missingOriginalUrlCount: Number.isFinite(count) ? count : null,
        exportedCount: toNum(exported),
        skippedCount: toNum(skipped),
      }
    },
  },

  // 参赛版智能资源能力（隔离 v4 模式）
  insights: {
    status: (): Promise<InsightsStatus> =>
      http.get<InsightsStatus>('/api/insights/status').then((r) => r.data),
    getPage: (resourceId: number): Promise<PageStatusView | null> =>
      http
        .get<{ page: PageStatusView | null }>(`/api/insights/resources/${resourceId}/page`)
        .then((r) => r.data.page),
    fetchPage: (resourceId: number, force = false): Promise<FetchPageOutcome> =>
      http
        .post<FetchPageOutcome>(`/api/insights/resources/${resourceId}/fetch`, { force })
        .then((r) => r.data),
    getCards: (resourceId: number): Promise<KnowledgeCardView[]> =>
      http
        .get<{ items: KnowledgeCardView[] }>(`/api/insights/resources/${resourceId}/cards`)
        .then((r) => r.data.items),
    generateCard: (resourceId: number, force = false): Promise<CardGenerationOutcome> =>
      http
        .post<CardGenerationOutcome>(`/api/insights/resources/${resourceId}/cards`, { force })
        .then((r) => r.data),
    searchContent: (q: string, limit = 20, offset = 0): Promise<ContentSearchResult> =>
      http
        .get<ContentSearchResult>('/api/insights/search', { params: { q, limit, offset } })
        .then((r) => r.data),
    listMonitors: (): Promise<MonitorTaskView[]> =>
      http.get<{ items: MonitorTaskView[] }>('/api/insights/monitors').then((r) => r.data.items),
    schedulerStatus: (): Promise<SchedulerStatusView> =>
      http.get<SchedulerStatusView>('/api/insights/monitors/scheduler').then((r) => r.data),
    previewMonitor: (body: MonitorPreviewIn): Promise<MonitorPreview> =>
      http.post<MonitorPreview>('/api/insights/monitors/preview', body).then((r) => r.data),
    createMonitor: (body: CreateMonitorIn): Promise<MonitorTaskView> =>
      http
        .post<{ task: MonitorTaskView }>('/api/insights/monitors', body)
        .then((r) => r.data.task),
    upsertMonitor: (
      resourceId: number,
      keyword = '',
      intervalSeconds = 300,
    ): Promise<MonitorTaskView> =>
      http
        .post<{ task: MonitorTaskView }>('/api/insights/monitors', {
          resource_id: resourceId,
          keyword,
          interval_seconds: intervalSeconds,
        })
        .then((r) => r.data.task),
    updateMonitor: (taskId: number, body: UpdateMonitorIn): Promise<MonitorTaskView> =>
      http
        .patch<{ task: MonitorTaskView }>(`/api/insights/monitors/${taskId}`, body)
        .then((r) => r.data.task),
    deleteMonitor: (taskId: number): Promise<{ ok: boolean }> =>
      http.delete<{ ok: boolean }>(`/api/insights/monitors/${taskId}`).then((r) => r.data),
    runMonitor: (taskId: number): Promise<MonitorRunOutcome> =>
      http.post<MonitorRunOutcome>(`/api/insights/monitors/${taskId}/run`).then((r) => r.data),
    pauseMonitor: (taskId: number): Promise<MonitorTaskView> =>
      http
        .post<{ task: MonitorTaskView }>(`/api/insights/monitors/${taskId}/pause`)
        .then((r) => r.data.task),
    resumeMonitor: (taskId: number): Promise<MonitorTaskView> =>
      http
        .post<{ task: MonitorTaskView }>(`/api/insights/monitors/${taskId}/resume`)
        .then((r) => r.data.task),
    listMonitorRuns: (taskId: number, limit = 50): Promise<MonitorRunView[]> =>
      http
        .get<{ items: MonitorRunView[] }>(`/api/insights/monitors/${taskId}/runs`, {
          params: { limit },
        })
        .then((r) => r.data.items),
    listMonitorEvents: (taskId?: number): Promise<MonitorEventView[]> =>
      http
        .get<{ items: MonitorEventView[] }>('/api/insights/monitors/events', {
          params: taskId ? { task_id: taskId } : undefined,
        })
        .then((r) => r.data.items),
    listAllowlist: (): Promise<AllowlistEntryView[]> =>
      http
        .get<{ items: AllowlistEntryView[] }>('/api/insights/allowlist')
        .then((r) => r.data.items),
    addAllowlist: (
      url: string,
      label = '',
      enabled = true,
    ): Promise<AllowlistEntryView> =>
      http
        .post<{ entry: AllowlistEntryView }>('/api/insights/allowlist', { url, label, enabled })
        .then((r) => r.data.entry),
    toggleAllowlist: (entryId: number, enabled: boolean): Promise<AllowlistEntryView> =>
      http
        .patch<{ entry: AllowlistEntryView }>(`/api/insights/allowlist/${entryId}`, { enabled })
        .then((r) => r.data.entry),
    deleteAllowlist: (entryId: number): Promise<{ ok: boolean }> =>
      http.delete<{ ok: boolean }>(`/api/insights/allowlist/${entryId}`).then((r) => r.data),
    listNotifications: (params?: {
      unread_only?: boolean
      task_id?: number
      kind?: string
      limit?: number
      offset?: number
    }): Promise<NotificationPage> =>
      http.get<NotificationPage>('/api/insights/notifications', { params }).then((r) => r.data),
    unreadNotificationCount: (): Promise<number> =>
      http
        .get<{ unread_count: number }>('/api/insights/notifications/unread-count')
        .then((r) => r.data.unread_count),
    markNotificationRead: (notificationId: number, isRead = true): Promise<NotificationView> =>
      http
        .patch<{ notification: NotificationView }>(`/api/insights/notifications/${notificationId}`, {
          is_read: isRead,
        })
        .then((r) => r.data.notification),
    markAllNotificationsRead: (taskId?: number): Promise<number> =>
      http
        .post<{ updated: number }>('/api/insights/notifications/read-all', {
          task_id: taskId ?? null,
        })
        .then((r) => r.data.updated),
    deleteNotification: (notificationId: number): Promise<{ ok: boolean }> =>
      http
        .delete<{ ok: boolean }>(`/api/insights/notifications/${notificationId}`)
        .then((r) => r.data),
    clearReadNotifications: (): Promise<number> =>
      http
        .post<{ deleted: number }>('/api/insights/notifications/clear-read')
        .then((r) => r.data.deleted),
    getNotificationRule: (taskId = 0): Promise<NotificationRuleView> =>
      http
        .get<{ rule: NotificationRuleView }>('/api/insights/notifications/rules', {
          params: { task_id: taskId },
        })
        .then((r) => r.data.rule),
    saveNotificationRule: (body: UpsertNotificationRuleIn): Promise<NotificationRuleView> =>
      http
        .put<{ rule: NotificationRuleView }>('/api/insights/notifications/rules', body)
        .then((r) => r.data.rule),
    listNotificationChannels: (): Promise<NotificationChannelView[]> =>
      http
        .get<{ items: NotificationChannelView[] }>('/api/insights/notifications/channels')
        .then((r) => r.data.items),
    saveNotificationChannel: (
      body: UpsertNotificationChannelIn,
    ): Promise<NotificationChannelView> =>
      http
        .post<{ channel: NotificationChannelView }>('/api/insights/notifications/channels', body)
        .then((r) => r.data.channel),
    deleteNotificationChannel: (channelId: number): Promise<{ ok: boolean }> =>
      http
        .delete<{ ok: boolean }>(`/api/insights/notifications/channels/${channelId}`)
        .then((r) => r.data),
  },
}
