import { computed, ref } from 'vue'

/** Where an entry was picked: a source folder, the workspace, or the "all resources" list. */
export type BasketContext = 'source' | 'workspace' | 'all'

/**
 * One selected entry. Rows from the source and all-resources lists are identified by `resource_id`;
 * workspace rows also carry `item_id`, which lives in a different id space than source items.
 */
export interface BasketEntry {
  context: BasketContext
  resource_id: number
  item_id?: number
  title: string
  url: string
}

type EntryKey = Pick<BasketEntry, 'context' | 'resource_id' | 'item_id'>

/** Basket key of a resource picked from a source folder or the all-resources list. */
export const resourceKey = (resourceId: number): string => `r${resourceId}`

/** Basket key of a workspace item. */
export const workspaceKey = (itemId: number): string => `w${itemId}`

/** The same resource picked from two non-workspace lists stays one entry. */
export function basketKeyOf(entry: EntryKey): string {
  return entry.context === 'workspace' ? workspaceKey(entry.item_id ?? -1) : resourceKey(entry.resource_id)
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

  return { items, count, resourceIds, itemIds, has, add, remove, removeResources, retainMovedItems, clear }
}
