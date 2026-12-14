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

/** Human labels for the backend's skip reason codes. */
const SKIP_LABELS: Record<string, string> = {
  empty_url: '空地址',
  invalid_url: '地址不合法',
  unsupported_scheme: '不支持的协议',
  unknown_type: '未知条目类型',
}

export function formatSkipReason(reason: string): string {
  return SKIP_LABELS[reason] ?? reason
}

/** Total skipped nodes across all reasons. */
export function skippedTotal(skipped: Record<string, number> | undefined): number {
  return Object.values(skipped ?? {}).reduce((sum, count) => sum + count, 0)
}

/** One import report on a single line, e.g. `替换 · 目录 12 · 条目 300 · 新资源 20 · 跳过 3（不支持的协议 3）`. */
export function formatReport(report: ImportReport): string {
  if (report.ok === false) return `导入失败：${report.error || '未知原因'}`
  const parts = [report.replaced ? '替换' : '新建', `目录 ${report.folders}`, `条目 ${report.items}`, `新资源 ${report.resources_new}`]
  const skipped = Object.entries(report.skipped ?? {})
  const skippedCount = skippedTotal(report.skipped)
  if (skippedCount > 0) {
    parts.push(`跳过 ${skippedCount}（${skipped.map(([reason, count]) => `${formatSkipReason(reason)} ${count}`).join('，')}）`)
  }
  return parts.join(' · ')
}

/** Result line for copying resources into a workspace folder. */
export function formatCopyResult(result: CopyResult, folderName: string): string {
  const parts = [`已加入「${folderName}」${result.added.length} 项`]
  if (result.skipped_existing > 0) parts.push(`${result.skipped_existing} 项已在该目录，跳过`)
  return parts.join('，')
}
