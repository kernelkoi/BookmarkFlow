import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { messageOf } from '../api/client'
import { isDesktopApp, saveDesktopExportFile } from './desktop'

/** Show a failed request as a toast; the text is the backend's `message` or a fallback. */
export function reportError(error: unknown): void {
  // Identical toasts pile up when several requests fail at once (the backend being down); merge them.
  ElMessage.error({ message: messageOf(error), grouping: true })
}

/** Copy text to the clipboard; returns whether it worked. */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    // The Clipboard API needs a secure context and permission; fall back to a temporary textarea.
    const field = document.createElement('textarea')
    field.value = text
    field.setAttribute('readonly', '')
    field.style.position = 'fixed'
    field.style.opacity = '0'
    document.body.appendChild(field)
    field.select()
    const ok = document.execCommand('copy')
    field.remove()
    return ok
  }
}

export interface SavedFile {
  filename: string
  /** Absolute path when the desktop shell saved the file itself. */
  path?: string
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = ''
  const chunkSize = 0x8000
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize))
  }
  return btoa(binary)
}

/**
 * Save an exported file: the desktop shell writes it into the configured export folder,
 * while a regular browser triggers a download.
 */
export async function saveBlob(blob: Blob, filename: string): Promise<SavedFile> {
  const safeName = filename.replace(/[\\/:*?"<>|]/g, '_')
  if (isDesktopApp()) {
    const bytes = new Uint8Array(await blob.arrayBuffer())
    return saveDesktopExportFile(safeName, bytesToBase64(bytes))
  }
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = safeName
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return { filename: safeName }
}
