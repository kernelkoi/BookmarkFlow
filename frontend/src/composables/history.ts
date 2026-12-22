import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { api } from '../api'
import type { AuditEntry } from '../api/types'
import { reportError } from '../utils/ui'

const HISTORY_LIMIT = 50

// Module-level state: the undo stack is app-wide.
const items = ref<AuditEntry[]>([])
const undoTopId = ref<number | null>(null)
const undoing = ref(false)
/** Bumped after every successful write; mounted views watch it and reload their data. */
const revision = ref(0)

/** Recent operations and undo. Only the entry whose id is `undo_top_id` can be undone (last in, first out). */
export function useHistory() {
  const canUndo = computed(() => undoTopId.value !== null)
  const topEntry = computed(() => items.value.find((entry) => entry.id === undoTopId.value) ?? null)

  async function refresh(): Promise<void> {
    const res = await api.system.history(HISTORY_LIMIT)
    items.value = res.items
    undoTopId.value = res.undo_top_id
  }

  /** Undo the newest undoable operation, then reload the history and tell the views their data changed. */
  async function undo(): Promise<void> {
    if (undoTopId.value === null || undoing.value) return
    undoing.value = true
    try {
      const result = await api.system.undo(undoTopId.value)
      ElMessage.success(`已撤销：${result.label || result.undone_action}`)
      await invalidate()
    } catch (error) {
      reportError(error)
      // The stack may have moved on (a conflict, another tab); show what is undoable now.
      await refresh().catch(reportError)
    } finally {
      undoing.value = false
    }
  }

  /** Call after every successful write: reloads the history and signals the views to reload their data. */
  async function invalidate(): Promise<void> {
    revision.value++
    await refresh().catch(reportError)
  }

  return {
    items: computed(() => items.value),
    undoTopId: computed(() => undoTopId.value),
    canUndo,
    topEntry,
    revision,
    undoing,
    refresh,
    undo,
    invalidate,
  }
}
