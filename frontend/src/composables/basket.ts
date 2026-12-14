import { computed, ref } from 'vue'

/** Where an entry was picked: a source folder, the workspace, or the "all resources" list. */
export type BasketContext = 'source' | 'workspace' | 'all'

/**
 * One selected entry. Source rows carry `node_key` (source id + kind + node id), workspace rows
 * also carry `item_id`, and only the flat 全部资源 list is identified by `resource_id`.
 */
export interface BasketEntry {
  context: BasketContext
  resource_id: number
  item_id?: number
  /** Identity of the node that was ticked, when the list knows one (see `nodeKey`). */
  node_key?: string
  title: string
  url: string
}

type EntryKey = Pick<BasketEntry, 'context' | 'resource_id' | 'item_id' | 'node_key'>

/** Basket key of a resource picked from the all-resources list. */
export const resourceKey = (resourceId: number): string => `r${resourceId}`

/** Key of one workspace node; the kind is part of the identity. */
export const workspaceNodeKey = (kind: 'folder' | 'bookmark', id: number): string =>
  `ws:${kind === 'folder' ? 'f' : 'b'}${id}`

/** Key of one node inside a source; two sources may use the same numeric ids. */
export const sourceNodeKey = (sourceId: number, kind: 'folder' | 'bookmark', id: number): string =>
  `src${sourceId}:${kind === 'folder' ? 'f' : 'b'}${id}`

/** Basket key of a workspace bookmark, kept for callers that only know its item id. */
export const workspaceKey = (itemId: number): string => workspaceNodeKey('bookmark', itemId)

/**
 * The same resource picked from two non-workspace lists stays one entry only in 「全部资源」;
 * source rows carry their source and node id, so two occurrences never share a key.
 */
export function basketKeyOf(entry: EntryKey): string {
  if (entry.node_key) return entry.node_key
  if (entry.context === 'workspace') return workspaceKey(entry.item_id ?? -1)
  // Source rows must carry `node_key`; without a source id, fall back to the resource so two
  // sources can only merge, never collide under a key that names neither of them.
  return resourceKey(entry.resource_id)
}

// Module-level state: one basket for the whole app, it survives route changes.
const entries = ref<BasketEntry[]>([])

/** Selection basket: checked table rows accumulate here until the user clears it. */
export function useBasket() {
  const items = computed(() => entries.value)
  const count = computed(() => entries.value.length)
  /** Resource ids picked from source folders or the all-resources list, without duplicates. */
  const resourceIds = computed(() => [
    ...new Set(entries.value.filter((e) => e.context !== 'workspace').map((e) => e.resource_id)),
  ])
  /** Ids of picked workspace items. */
  const itemIds = computed(() => [
    ...new Set(entries.value.filter((e) => e.context === 'workspace').map((e) => e.item_id ?? -1)),
  ])

  function has(key: string): boolean {
    return entries.value.some((e) => basketKeyOf(e) === key)
  }

  /** Add entries, skipping ones already in the basket. */
  function add(list: BasketEntry[]): void {
    const known = new Set(entries.value.map(basketKeyOf))
    entries.value = [
      ...entries.value,
      ...list.filter((e) => {
        const key = basketKeyOf(e)
        if (known.has(key)) return false
        known.add(key)
        return true
      }),
    ]
  }

  function remove(keys: string[]): void {
    const dropped = new Set(keys)
    entries.value = entries.value.filter((e) => !dropped.has(basketKeyOf(e)))
  }

  /** Drop every entry of either kind that refers to one of these resources. */
  function removeResources(resourceIdsToRemove: number[]): void {
    const dropped = new Set(resourceIdsToRemove)
    entries.value = entries.value.filter((e) => !dropped.has(e.resource_id))
  }

  /**
   * Drop the entries picked from one source, after that source was removed or re-imported:
   * its mirror's node ids (and possibly resources) no longer name what the user ticked.
   */
  function removeSource(sourceId: number): void {
    const prefix = `src${sourceId}:`
    entries.value = entries.value.filter(
      (e) => !(e.context === 'source' && (e.node_key ?? '').startsWith(prefix)),
    )
  }

  /**
   * After the whole basket's workspace entries were moved, keep only the items the server reports
   * as moved; the others were merged into an existing entry or no longer exist.
   */
  function retainMovedItems(movedItemIds: number[]): void {
    const kept = new Set(movedItemIds)
    entries.value = entries.value.filter((e) => e.context !== 'workspace' || kept.has(e.item_id ?? -1))
  }

  function clear(): void {
    entries.value = []
  }

  return { items, count, resourceIds, itemIds, has, add, remove, removeResources, removeSource, retainMovedItems, clear }
}
