import { ref, type ComputedRef, type Ref, type ShallowRef } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { ExportIn } from '../api/types'
import { reportError as defaultReportError, saveBlob as defaultSaveBlob, type SavedFile } from '../utils/ui'
import type { View, WsFolderNodeModel } from '../views/resourceTree'

export type ExportScope = ExportIn['scope']

export interface ResourceExportOptions {
  view: ShallowRef<View>
  currentFolder: ComputedRef<WsFolderNodeModel | null>
  currentSourceName: ComputedRef<string>
  sourceRevision: Ref<number | null>
  pickedItems: ComputedRef<number[]>
  pickedResources: ComputedRef<number[]>
  exportHtml?: typeof api.resources.exportHtml
  saveBlob?: (blob: Blob, filename: string) => SavedFile | void | Promise<SavedFile | void>
  confirmDegraded?: (message: string) => Promise<boolean>
  notify?: {
    success: (message: string) => void
    warning: (message: string) => void
    info: (message: string) => void
  }
  reportError?: (error: unknown) => void
}

async function defaultConfirmDegraded(message: string): Promise<boolean> {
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

export function useResourceExport(options: ResourceExportOptions) {
  const exporting = ref(false)
  const runExport = options.exportHtml ?? api.resources.exportHtml
  const saveFile = options.saveBlob ?? defaultSaveBlob
  const confirmDegraded = options.confirmDegraded ?? defaultConfirmDegraded
  const notify = options.notify ?? {
    success: (message: string) => ElMessage.success(message),
    warning: (message: string) => ElMessage.warning(message),
    info: (message: string) => ElMessage.info(message),
  }
  const report = options.reportError ?? defaultReportError

  async function download(blob: Blob, filename: string | null, fallback: string): Promise<SavedFile> {
    const name = filename ?? fallback
    const saved = await saveFile(blob, name)
    return saved && typeof saved === 'object' ? saved : { filename: name }
  }

  function savedLocation(saved: SavedFile): string {
    return saved.path ? `，已保存到：${saved.path}` : `，已保存为：${saved.filename}`
  }

  function reportExportCounts(exported: number, skipped: number | null, saved: SavedFile): void {
    if (skipped && skipped > 0) {
      notify.warning(`已导出 ${exported} 项，跳过 ${skipped} 项（所选对象已不存在）${savedLocation(saved)}`)
    } else {
      notify.success(`已导出 ${exported} 项${savedLocation(saved)}`)
    }
  }

  async function exportWorkspaceScope(scope: 'workspace' | 'folder' | 'items'): Promise<void> {
    const body: ExportIn = { scope }
    let fallbackName = 'bookmarkflow-我的文件夹.html'
    let folderLabel = ''
    if (scope === 'folder') {
      const folder = options.currentFolder.value
      if (!folder) return
      body.folder_id = folder.folderId
      folderLabel = folder.label
      fallbackName = `bookmarkflow-${folder.label}.html`
    } else if (scope === 'items') {
      const itemIds = options.pickedItems.value
      if (!itemIds.length) return
      body.item_ids = itemIds
      fallbackName = 'bookmarkflow-所选.html'
    }
    const { blob, filename, exportedCount, skippedCount } = await runExport(body)
    const saved = await download(blob, filename, fallbackName)
    if (scope === 'workspace') {
      notify.success(`我的文件夹已导出${savedLocation(saved)}`)
    } else if (scope === 'folder') {
      notify.success(`文件夹「${folderLabel}」已导出${savedLocation(saved)}`)
    } else if (exportedCount !== null) {
      reportExportCounts(exportedCount, skippedCount, saved)
    } else {
      notify.success(`已导出所选条目${savedLocation(saved)}`)
    }
  }

  async function exportSelectedResources(): Promise<void> {
    const resourceIds = options.pickedResources.value
    if (!resourceIds.length) return
    const { blob, filename, exportedCount, skippedCount } = await runExport({
      scope: 'resources',
      resource_ids: resourceIds,
    })
    const saved = await download(blob, filename, 'bookmarkflow-所选.html')
    if (exportedCount !== null) reportExportCounts(exportedCount, skippedCount, saved)
    else notify.success(`已导出所选资源${savedLocation(saved)}`)
  }

  async function exportSource(): Promise<{ blob: Blob; filename: string | null; missing: number | null }> {
    const current = options.view.value
    if (current.kind !== 'source') throw new Error('当前列表不是来源')
    const body: ExportIn = { scope: 'source', source_id: current.sourceId }
    if (current.folderId !== null) body.folder_id = current.folderId
    if (options.sourceRevision.value !== null) body.expected_revision = options.sourceRevision.value

    try {
      const result = await runExport(body)
      return { blob: result.blob, filename: result.filename, missing: result.missingOriginalUrlCount }
    } catch (error) {
      if (error instanceof ApiError && error.code === 'source_fields_unknown') {
        const count = Number(error.detail?.missing_url_count ?? 0)
        const ok = await confirmDegraded(
          `来源里有 ${count} 条书签没有原地址，导出会改用资源当前地址。接受这一降级并继续？`,
        )
        if (ok) {
          body.allow_incomplete = true
          const result = await runExport(body)
          return { blob: result.blob, filename: result.filename, missing: result.missingOriginalUrlCount }
        }
        throw new Error('__cancelled__')
      }
      throw error
    }
  }

  async function exportScope(scope: ExportScope): Promise<void> {
    if (exporting.value) return
    exporting.value = true
    try {
      if (scope === 'source') {
        const { blob, filename, missing } = await exportSource()
        const saved = await download(
          blob,
          filename,
          `bookmarkflow-${options.currentSourceName.value}.html`,
        )
        if (missing && missing > 0) {
          notify.info(
            `导出完成；其中 ${missing} 条使用了资源当前地址${savedLocation(saved)}`,
          )
        } else {
          notify.success(`已导出来源「${options.currentSourceName.value}」${savedLocation(saved)}`)
        }
      } else if (scope === 'resources') {
        await exportSelectedResources()
      } else {
        await exportWorkspaceScope(scope)
      }
    } catch (error) {
      if (!(error instanceof Error && error.message === '__cancelled__')) report(error)
    } finally {
      exporting.value = false
    }
  }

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

  return {
    exporting,
    exportScope,
    onExportCommand,
  }
}
