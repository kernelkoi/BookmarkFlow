import { ref } from 'vue'

const STORAGE_KEY = 'bookmarkflow.theme'

/** Dark mode follows the system until the user picks a side, then stays put. */
const stored = window.localStorage.getItem(STORAGE_KEY)
const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
const dark = ref(stored ? stored === 'dark' : prefersDark)

function apply(): void {
  document.documentElement.classList.toggle('dark', dark.value)
}

apply()

export function useTheme() {
  function toggle(): void {
    dark.value = !dark.value
    window.localStorage.setItem(STORAGE_KEY, dark.value ? 'dark' : 'light')
    apply()
  }

  return { dark, toggle }
}
