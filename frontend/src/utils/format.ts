import type { CopyResult, ImportReport } from '../api/types'

const pad = (n: number): string => String(n).padStart(2, '0')

const NAIVE_TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/

/** UTC `YYYY-MM-DDTHH:MM:SSZ` from the backend → local `YYYY-MM-DD HH:mm`; a missing value shows "—". */
export function formatTime(value: string | null | undefined): string {
  if (!value) return '—'
  // A timestamp without a zone would be read as local time; the backend's times are UTC.
  const date = new Date(NAIVE_TIMESTAMP.test(value) ? `${value}Z` : value)
  if (Number.isNaN(date.getTime())) return '—'
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/**
 * Only http(s) addresses become clickable links: bookmark URLs come from external files and may be
 * `javascript:` bookmarklets, which would run inside the app if rendered as `href`.
 */
export function isWebUrl(url: string): boolean {
  return /^https?:\/\//i.test(url.trim())
}

/** One import report on a single line, e.g. `替换 · 目录 12 · 条目 300 · 新资源 20 · 跳过 3（data_url 3）`. */
export function formatReport(report: ImportReport): string {
  const parts = [report.replaced ? '替换' : '新建', `目录 ${report.folders}`, `条目 ${report.items}`, `新资源 ${report.resources_new}`]
  const skipped = Object.entries(report.skipped ?? {})
  const skippedTotal = skipped.reduce((sum, [, count]) => sum + count, 0)
  if (skippedTotal > 0) {
    parts.push(`跳过 ${skippedTotal}（${skipped.map(([reason, count]) => `${reason} ${count}`).join('，')}）`)
  }
  return parts.join(' · ')
}

/** Result line for copying resources into a workspace folder. */
export function formatCopyResult(result: CopyResult, folderName: string): string {
  const parts = [`已加入「${folderName}」${result.added.length} 项`]
  if (result.skipped_existing > 0) parts.push(`${result.skipped_existing} 项已在该目录，跳过`)
  return parts.join('，')
}
