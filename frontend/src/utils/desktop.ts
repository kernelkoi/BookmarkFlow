/**
 * Optional Tauri 2 desktop bridge.
 *
 * Uses `window.__TAURI_INTERNALS__.invoke` when running inside the Tauri desktop shell and
 * degrades cleanly to no-ops in a regular browser — zero extra npm packages required.
 */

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
}

interface TauriInternals {
  invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T>
}

function getTauri(): TauriInternals | null {
  const w = window as unknown as { __TAURI_INTERNALS__?: TauriInternals }
  return w.__TAURI_INTERNALS__ ?? null
}

export function isDesktopApp(): boolean {
  return getTauri() !== null
}

export async function getBackendStatus(): Promise<DesktopBackendStatus | null> {
  const tauri = getTauri()
  if (!tauri) return null
  return tauri.invoke<DesktopBackendStatus>('get_backend_status')
}

export async function restartBackend(): Promise<DesktopBackendStatus | null> {
  const tauri = getTauri()
  if (!tauri) return null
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
