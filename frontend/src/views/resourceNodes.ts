/**
 * Pure mapping between the mixed children pages and table rows.
 *
 * A row's `key` is its node identity (scope + kind + id); 「全部资源」 keeps the resource key.
 * Nothing here touches Vue state, so the view only decides when to reload and what to do.
 */

import type { NodeRef, NodeRow, ResourceRow } from '../api/types'
import {
  resourceKey,
  sourceNodeKey,
  workspaceNodeKey,
  type BasketContext,
} from '../composables/basket'

/** Which list a row belongs to; `all` is the flat resource list. */
export type RowContext = BasketContext

/** One row of a children page (workspace or source), folders and bookmarks mixed. */
export interface NodeTableRow {
  key: string
  context: 'workspace' | 'source'
  kind: 'folder' | 'bookmark'
  node_id: number
  ref: NodeRef
  parent_id: number
  position: number
  resource_id: number | null
  item_id: number | null
  url: string
  title: string
  source_names: string[]
  source_count: number
  added_at: string | null
  original_title: string | null
  original_url: string | null
  root_kind: string | null
}

/** One row of the flat 「全部资源」 list. */
export interface ResourceTableRow {
  key: string
  context: 'all'
  kind: 'bookmark'
  node_id: number
  ref: null
  parent_id: 0
  position: number
  resource_id: number
  item_id: null
  url: string
  title: string
  source_names: string[]
  source_count: number
  added_at: string | null
  original_title: null
  original_url: null
  root_kind: null
}

export type Row = NodeTableRow | ResourceTableRow

/** Identity key of one scope's node, used by both the table and the basket. */
function keyOfNode(scope: 'workspace' | 'source', sourceId: number, ref: NodeRef): string {
  return scope === 'workspace'
    ? workspaceNodeKey(ref.kind, ref.id)
    : sourceNodeKey(sourceId, ref.kind, ref.id)
}

/** Map one `NodeRow` to a table row; source rows show their own recorded address when present. */
export function rowFromNode(
  node: NodeRow,
  scope: 'workspace' | 'source',
  sourceId = 0,
): NodeTableRow {
  const isFolder = node.ref.kind === 'folder'
  const address = node.original_url ?? node.url ?? ''
  return {
    key: keyOfNode(scope, sourceId, node.ref),
    context: scope,
    kind: node.ref.kind,
    node_id: node.ref.id,
    ref: node.ref,
    parent_id: node.parent_id,
    position: node.position,
    resource_id: node.resource_id,
    item_id: !isFolder && scope === 'workspace' ? node.ref.id : null,
    url: address,
    title: node.title || address || '未命名目录',
    source_names: [],
    source_count: 0,
    added_at: node.added_at,
    original_title: node.original_title,
    original_url: node.original_url,
    root_kind: node.root_kind,
  }
}

/** Map one resource of the flat list. */
export function rowFromResource(resource: ResourceRow): ResourceTableRow {
  return {
    key: resourceKey(resource.id),
    context: 'all',
    kind: 'bookmark',
    node_id: resource.id,
    ref: null,
    parent_id: 0,
    position: 0,
    resource_id: resource.id,
    item_id: null,
    url: resource.url,
    title: resource.display_title || resource.title || resource.url,
    source_names: resource.source_names ?? [],
    source_count: resource.source_count,
    added_at: resource.created_at,
    original_title: null,
    original_url: null,
    root_kind: null,
  }
}

/** Which edge of a row the pointer is over; a folder's middle means "inside". */
export function dropZone(
  rect: { top: number; height: number },
  clientY: number,
  targetKind: 'folder' | 'bookmark',
): 'before' | 'after' | 'inside' {
  const ratio = rect.height > 0 ? (clientY - rect.top) / rect.height : 0.5
  if (targetKind === 'folder') {
    if (ratio < 0.25) return 'before'
    if (ratio > 0.75) return 'after'
    return 'inside'
  }
  return ratio < 0.5 ? 'before' : 'after'
}
