import { ref, watch } from 'vue'

function preference(key: string, initial: boolean) {
  const value = ref(initial)
  try {
    const saved = localStorage.getItem(key)
    if (saved !== null) value.value = saved === 'true'
  } catch { /* Preferences are optional in restricted WebViews. */ }
  watch(value, next => {
    try { localStorage.setItem(key, String(next)) } catch { /* Keep the session value. */ }
  })
  return value
}

export const compact = preference('bookmarkflow.compact', false)
export const collapsed = preference('bookmarkflow.collapsed', matchMedia('(max-width: 959px)').matches)
export const mobileOpen = ref(false)
export const resourceCount = ref<number>()
export const activeResource = ref('')
export const monitorCount = ref<number>()
