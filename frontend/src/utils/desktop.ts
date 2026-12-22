/**
 * Optional Tauri 2 desktop bridge.
 *
 * Uses `window.__TAURI_INTERNALS__.invoke` when running inside the Tauri desktop shell and
 * degrades cleanly to no-ops in a regular browser — zero extra npm packages required.
 */
import { shallowRef } from 'vue'

export interface DesktopBackendStatus {
  state: 'starting' | 'running' | 'restarting' | 'crashed' | 'stopped'
  port: number
  api_base: string
  mcp_url: string
  data_dir: string
  restart_count: number
  last_error: string | null
}

export interface DesktopConfig {
  close_to_tray: boolean
  autostart: boolean
  native_notifications: boolean
  fetch_proxy_url: string
  export_dir: string
}

export interface SavedExportFile {
  filename: string
  path: string
}

interface TauriInternals {
  invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T>
}

function getTauri(): TauriInternals | null {
  const w = window as unknown as { __TAURI_INTERNALS__?: TauriInternals }
  return w.__TAURI_INTERNALS__ ?? null
}

export function isDesktopApp(): boolean {
  // A missing bridge must never send an API request to Tauri's static asset handler.
  return getTauri() !== null || window.location.hostname === 'tauri.localhost'
}

export const desktopMcpUrl = shallowRef('')
let restartGeneration = 0

export async function getBackendStatus(): Promise<DesktopBackendStatus | null> {
  const tauri = getTauri()
  if (!tauri?.invoke) {
    desktopMcpUrl.value = ''
    return null
  }
  const generation = restartGeneration
  let timeout: number | undefined
  try {
    // A transient IPC failure is retryable. Never leave the request queue waiting forever.
    const status = await Promise.race([
      Promise.resolve().then(() => tauri.invoke<DesktopBackendStatus>('get_backend_status')).catch(() => null),
      new Promise<null>((resolve) => {
        timeout = window.setTimeout(() => resolve(null), 2000)
      }),
    ])
    if (generation !== restartGeneration) return null
    if (status?.state !== 'running') {
      desktopMcpUrl.value = ''
      return status
    }
    const { port, api_base, mcp_url } = status
    if (
      !Number.isInteger(port) || port < 1 || port > 65535 ||
      api_base !== `http://127.0.0.1:${port}` || mcp_url !== `${api_base}/agent/mcp`
    ) {
      desktopMcpUrl.value = ''
      throw new Error('桌面后端地址无效，请重启 BookmarkFlow')
    }
    desktopMcpUrl.value = mcp_url
    return status
  } finally {
    window.clearTimeout(timeout)
  }
}

export async function restartBackend(): Promise<DesktopBackendStatus | null> {
  const tauri = getTauri()
  if (!tauri) return null
  restartGeneration++
  desktopMcpUrl.value = ''
  return tauri.invoke<DesktopBackendStatus>('restart_backend')
}

export async function getDesktopConfig(): Promise<DesktopConfig | null> {
  const tauri = getTauri()
  if (!tauri) return null
  return tauri.invoke<DesktopConfig>('get_desktop_config')
}

export async function setDesktopConfig(next: DesktopConfig): Promise<DesktopConfig | null> {
  const tauri = getTauri()
  if (!tauri) return null
  return tauri.invoke<DesktopConfig>('set_desktop_config', { next })
}

export async function sendTestNativeNotification(): Promise<void> {
  const tauri = getTauri()
  if (!tauri) return
  await tauri.invoke<void>('send_test_notification')
}

export async function getDefaultExportDir(): Promise<string> {
  const tauri = getTauri()
  if (!tauri) return ''
  return tauri.invoke<string>('get_default_export_dir')
}

/** Open the native folder picker; resolves to null when the user cancels. */
export async function pickExportDir(): Promise<string | null> {
  const tauri = getTauri()
  if (!tauri) return null
  return tauri.invoke<string | null>('pick_export_dir')
}

/** Write an exported file into the configured desktop export folder (Downloads by default). */
export async function saveDesktopExportFile(
  filename: string,
  contentsBase64: string,
): Promise<SavedExportFile> {
  const tauri = getTauri()
  if (!tauri) throw new Error('桌面端文件保存不可用')
  return tauri.invoke<SavedExportFile>('save_export_file', { filename, contentsBase64 })
}
