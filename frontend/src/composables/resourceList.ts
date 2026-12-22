import { nextTick, type Ref, type ShallowRef } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { api } from '../api'
import { ApiError } from '../api/client'
import type { ContentSearchHit } from '../api/types'
import type { ResourceTreeState } from './resourceTree'
import { rowFromNode, rowFromResource, type Row } from '../views/resourceNodes'
import type { View } from '../views/resourceTree'

type OrderFidelity = 'original' | 'legacy' | 'workspace' | null
export type AllResourceFilter = 'all' | 'unfiled' | 'duplicates'
export type ResourceSearchMode = 'bookmarks' | 'content'

interface ResourceListOptions {
  tree: ResourceTreeState
  view: ShallowRef<View>
  rows: Ref<Row[]>
  contentHits: Ref<ContentSearchHit[]>
  total: Ref<number>
  loading: Ref<boolean>
  page: Ref<number>
  limit: Ref<number>
  query: Ref<string>
  allFilter: Ref<AllResourceFilter>
  searchMode: Ref<ResourceSearchMode>
  insightsEnabled: Ref<boolean | null>
  orderFidelity: Ref<OrderFidelity>
  sourceRevision: Ref<number | null>
  basket: { removeSource: (sourceId: number) => void }
  reportError: (error: unknown) => void
}

const CHILD_LIMIT = 200

export function useResourceList(options: ResourceListOptions) {
  let requestSeq = 0

  async function fetchChildPage(
    offset: number,
    expectedRevision: number | null = null,
  ): Promise<{
    rows: Row[]
    total: number
    fidelity: 'original' | 'legacy' | 'workspace'
    revision: number | null
  }> {
    const current = options.view.value
    if (current.kind === 'all') return { rows: [], total: 0, fidelity: 'workspace', revision: null }
    const params = {
      parent_id: current.folderId ?? 0,
      q: options.query.value || undefined,
      limit: CHILD_LIMIT,
      offset,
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

  async function recoverSource(sourceId: number, seq: number): Promise<void> {
    options.rows.value = []
    options.total.value = 0
    options.sourceRevision.value = null
    options.orderFidelity.value = null
    options.basket.removeSource(sourceId)
    options.tree.sourceMeta.delete(sourceId)
    options.tree.sourceSignature.value = null
    ElMessage.warning('来源已变化，已清除该来源的旧选择，正在刷新列表')
    try {
      await options.tree.loadTree()
      if (seq === requestSeq) await loadRows(true, true)
    } catch (error) {
      if (seq === requestSeq) options.reportError(error)
    }
  }

  async function loadRows(reset = true, recovering = false): Promise<void> {
    const seq = ++requestSeq
    options.loading.value = true
    const current = options.view.value
    if (reset && current.kind !== 'source') {
      options.orderFidelity.value = current.kind === 'ws' ? 'workspace' : null
      options.sourceRevision.value = null
    }
    try {
      if (current.kind === 'all') {
        if (options.searchMode.value === 'content' && options.insightsEnabled.value === true) {
          const q = options.query.value.trim()
          if (!q) {
            options.rows.value = []
            options.contentHits.value = []
            options.total.value = 0
            return
          }
          if (Array.from(q).length > 200) {
            options.rows.value = []
            options.contentHits.value = []
            options.total.value = 0
            ElMessage.warning('正文检索关键词最多 200 个字符，请缩短后重试')
            return
          }
          const contentLimit = Math.min(options.limit.value, 100)
          const result = await api.insights.searchContent(
            q,
            contentLimit,
            (options.page.value - 1) * contentLimit,
          )
          if (seq !== requestSeq) return
          options.rows.value = []
          options.contentHits.value = result.hits
          options.total.value = result.total
        } else {
          const result = await api.resources.list({
            q: options.query.value || undefined,
            in_workspace: options.allFilter.value === 'unfiled' ? false : undefined,
            duplicates_only: options.allFilter.value === 'duplicates' ? true : undefined,
            limit: options.limit.value,
            offset: (options.page.value - 1) * options.limit.value,
          })
          if (seq !== requestSeq) return
          options.contentHits.value = []
          options.rows.value = result.items.map(rowFromResource)
          options.total.value = result.total
        }
      } else {
        options.contentHits.value = []
        const result = await fetchChildPage(
          reset ? 0 : options.rows.value.length,
          reset ? null : options.sourceRevision.value,
        )
        if (seq !== requestSeq) return
        if (!reset && current.kind === 'source' && result.revision !== options.sourceRevision.value) {
          await recoverSource(current.sourceId, seq)
          return
        }
        options.rows.value = reset ? result.rows : [...options.rows.value, ...result.rows]
        options.total.value = result.total
        options.orderFidelity.value = result.fidelity
        options.sourceRevision.value = result.revision
        if (current.kind === 'source') {
          options.tree.sourceMeta.set(current.sourceId, {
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
      options.reportError(error)
    } finally {
      if (seq === requestSeq) options.loading.value = false
    }
  }

  function loadMore(canLoadMore: boolean): Promise<void> {
    if (options.loading.value || !canLoadMore) return Promise.resolve()
    return loadRows(false)
  }

  return { loadRows, loadMore, recoverSource }
}
