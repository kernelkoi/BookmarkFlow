import { ref } from 'vue'

const STORAGE_KEY = 'bookmarkflow.theme'

/** Dark mode follows the system until the user picks a side, then stays put. */
let stored: string | null = null
try { stored = window.localStorage.getItem(STORAGE_KEY) } catch { /* Follow system appearance. */ }
const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
const dark = ref(stored ? stored === 'dark' : prefersDark)

function apply(): void {
  document.documentElement.classList.toggle('dark', dark.value)
}

apply()

export function useTheme() {
  function toggle(): void {
    dark.value = !dark.value
    try { window.localStorage.setItem(STORAGE_KEY, dark.value ? 'dark' : 'light') } catch { /* Session only. */ }
    apply()
  }

  return { dark, toggle }
}
