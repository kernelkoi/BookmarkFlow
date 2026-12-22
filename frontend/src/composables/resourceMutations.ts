import { ref, type ComputedRef, type ShallowRef } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import type { TreeNodeData } from 'element-plus'
import { api } from '../api'
import type { NodeRef } from '../api/types'
import { workspaceKey } from './basket'
import type { Row, RowContext } from '../views/resourceNodes'
import type { SourceMeta, TreeNodeModel, View, WsFolderNodeModel } from '../views/resourceTree'
import { reportError as defaultReportError } from '../utils/ui'
import { formatCopyResult } from '../utils/format'

interface FolderTarget {
  id: number
  name: string
}

interface MutationBasket {
  remove: (keys: string[]) => void
  removeResources: (resourceIds: number[]) => void
  retainMovedItems: (itemIds: number[]) => void
}

interface ResourceMutationOptions {
  basket: MutationBasket
  pickedItemIds: ComputedRef<number[]>
  rowContext: ComputedRef<RowContext>
  view: ShallowRef<View>
  index: ShallowRef<Map<string, TreeNodeModel>>
  currentFolder: ComputedRef<WsFolderNodeModel | null>
  sourceMeta: Map<number, SourceMeta>
  setExpandNext: (key: string | null) => void
  openFolderPicker: () => Promise<FolderTarget | null>
  invalidate: () => Promise<void>
  reportError?: (error: unknown) => void
}

const NAME_VALIDATOR = (value: string): boolean | string => value.trim().length > 0 || '请输入目录名'

export function useResourceMutations(options: ResourceMutationOptions) {
  const acting = ref(false)
  const report = options.reportError ?? defaultReportError

  function workspaceFolderName(folderId: number): string | null {
    if (folderId === 0) return '未整理'
    const node = options.index.value.get(`ws-${folderId}`)
    return node?.kind === 'ws-folder' ? node.label : null
  }

  async function copyToWorkspace(resourceIds: number[], targetFolderId?: number): Promise<void> {
    let target: FolderTarget | null
    if (targetFolderId !== undefined) {
      const name = workspaceFolderName(targetFolderId)
      if (name === null) {
        ElMessage.warning('目标目录不存在或不是文件夹，未执行复制')
        return
      }
      target = { id: targetFolderId, name }
    } else {
      target = await options.openFolderPicker()
    }
    if (!target || acting.value) return
    acting.value = true
    try {
      const result = await api.workspace.copy({
        resource_ids: [...new Set(resourceIds)],
        target_folder_id: target.id,
      })
      const suffix = options.rowContext.value === 'source' ? '（普通复制，不保留来源顺序）' : ''
      ElMessage.success(formatCopyResult(result, target.name) + suffix)
      await options.invalidate()
    } catch (error) {
      report(error)
    } finally {
      acting.value = false
    }
  }

  async function moveSelectionTo(itemIds = options.pickedItemIds.value): Promise<void> {
    if (!itemIds.length) return
    const target = await options.openFolderPicker()
    if (!target || acting.value) return
    acting.value = true
    try {
      const result = await api.workspace.move({ item_ids: itemIds, target_folder_id: target.id })
      options.basket.retainMovedItems(result.moved.map((item) => item.item_id))
      const parts = [`已移动 ${result.moved.length} 项到「${target.name}」`]
      if (result.merged > 0) parts.push(`${result.merged} 项与目标目录重复，已合并`)
      ElMessage.success(parts.join('，'))
      await options.invalidate()
    } catch (error) {
      report(error)
    } finally {
      acting.value = false
    }
  }

  async function removeWorkspaceItems(itemIds: number[]): Promise<void> {
    if (acting.value) return
    acting.value = true
    try {
      const result = await api.workspace.remove({ item_ids: itemIds })
      options.basket.remove(itemIds.map(workspaceKey))
      ElMessage.success(`已移出文件夹 ${result.removed} 项`)
      await options.invalidate()
    } catch (error) {
      report(error)
    } finally {
      acting.value = false
    }
  }

  async function deleteResources(resourceIds: number[]): Promise<void> {
    const ids = [...new Set(resourceIds)]
    if (!ids.length) return
    try {
      await ElMessageBox.confirm(
        `删除所选 ${ids.length} 条书签？它们会从我的文件夹移出，来源镜像里的副本会保留。可撤销。`,
        '删除书签',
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
        options.basket.removeResources([id])
      } catch (error) {
        failed += 1
        firstError ??= error
      }
    }
    acting.value = false
    if (failed > 0) report(firstError)
    if (failed < ids.length) {
      if (deleted > 0) ElMessage.success(`已删除 ${deleted} 条书签，移出文件夹 ${removed} 项`)
      else if (removed > 0) ElMessage.success(`已移出文件夹 ${removed} 项，该书签仍被导入来源引用，已保留`)
      else ElMessage.info('所选书签仍被导入来源引用，未改动')
    }
    if (failed < ids.length) await options.invalidate()
  }

  async function resolveSourceMeta(sourceId: number): Promise<SourceMeta> {
    const cached = options.sourceMeta.get(sourceId)
    if (cached) return cached
    const page = await api.sources.children(sourceId, { parent_id: 0, limit: 1 })
    const meta: SourceMeta = {
      fidelity: page.order_fidelity === 'original' ? 'original' : 'legacy',
      revision: page.revision,
    }
    options.sourceMeta.set(sourceId, meta)
    return meta
  }

  function formatStructureCopy(result: { added: unknown[]; folder_ids: number[] }, targetName: string): string {
    return `已按结构复制到「${targetName}」：${result.added.length} 条书签、${result.folder_ids.length} 个目录`
  }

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
    await options.invalidate()
  }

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
    await options.invalidate()
  }

  async function copyStructureRow(row: Row): Promise<void> {
    if (!row.ref || options.view.value.kind !== 'source') return
    const sourceId = options.view.value.sourceId
    const target = await options.openFolderPicker()
    if (!target || acting.value) return
    acting.value = true
    try {
      await copyStructureRef(sourceId, row.ref, target.id, target.name)
    } catch (error) {
      report(error)
    } finally {
      acting.value = false
    }
  }

  async function copyPlainRow(row: Row): Promise<void> {
    if (row.resource_id !== null) await copyToWorkspace([row.resource_id])
  }

  async function copyPlainFolder(row: Row): Promise<void> {
    if (!row.ref || options.view.value.kind !== 'source') return
    const target = await options.openFolderPicker()
    if (!target || acting.value) return
    acting.value = true
    try {
      await plainCopySource(options.view.value.sourceId, row.node_id, target.id, target.name)
    } catch (error) {
      report(error)
    } finally {
      acting.value = false
    }
  }

  async function copyCurrentSource(): Promise<void> {
    const current = options.view.value
    if (current.kind !== 'source') return
    const target = await options.openFolderPicker()
    if (!target || acting.value) return
    acting.value = true
    try {
      const ref: NodeRef | null = current.folderId === null ? null : { kind: 'folder', id: current.folderId }
      await copyStructureRef(current.sourceId, ref, target.id, target.name)
    } catch (error) {
      report(error)
    } finally {
      acting.value = false
    }
  }

  async function createFolder(parent = options.currentFolder.value): Promise<void> {
    let name: string
    try {
      const result = await ElMessageBox.prompt(
        '目录名',
        parent ? `在「${parent.label}」中新建文件夹` : '在「我的文件夹」中新建文件夹',
        { inputValidator: NAME_VALIDATOR },
      )
      name = result.value.trim()
    } catch {
      return
    }
    try {
      await api.workspace.createFolder({ name, parent_id: parent?.folderId ?? 0 })
      options.setExpandNext(parent?.key ?? 'ws')
      await options.invalidate()
    } catch (error) {
      report(error)
    }
  }

  async function renameFolder(data: TreeNodeData): Promise<void> {
    const node = data as TreeNodeModel
    if (node.kind !== 'ws-folder') return
    let name: string
    try {
      const result = await ElMessageBox.prompt('目录名', '改名', {
        inputValue: node.label,
        inputValidator: NAME_VALIDATOR,
      })
      name = result.value.trim()
    } catch {
      return
    }
    if (name === node.label) return
    try {
      await api.workspace.updateFolder(node.folderId, { name })
      await options.invalidate()
    } catch (error) {
      report(error)
    }
  }

  async function deleteFolder(data: TreeNodeData): Promise<void> {
    const node = data as TreeNodeModel
    if (node.kind !== 'ws-folder') return
    try {
      await ElMessageBox.confirm(
        `删除文件夹「${node.label}」？其中 ${node.count} 条书签会移出文件夹，导入来源里的副本保留。可撤销。`,
        '删除文件夹',
        { type: 'warning', confirmButtonText: '删除' },
      )
    } catch {
      return
    }
    try {
      const result = await api.workspace.deleteFolder(node.folderId)
      ElMessage.success(`已删除文件夹「${node.label}」，移出 ${result.removed_items} 项`)
      await options.invalidate()
    } catch (error) {
      report(error)
    }
  }

  return {
    acting,
    workspaceFolderName,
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
  }
}
