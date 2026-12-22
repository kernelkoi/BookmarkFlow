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

/** Parse backend UTC ISO timestamp into a Date, or null when invalid. */
function parseUtcDate(value: string | null | undefined): Date | null {
  if (!value) return null
  const date = new Date(NAIVE_TIMESTAMP.test(value) ? `${value}Z` : value)
  return Number.isNaN(date.getTime()) ? null : date
}

/** Human-friendly relative time from a Date (e.g. "刚刚", "5 分钟前", "昨天 14:20"). */
export function formatRelativeDate(date: Date | null): string {
  if (!date) return '—'
  const diffMs = Date.now() - date.getTime()
  const absSec = Math.round(Math.abs(diffMs) / 1000)
  const future = diffMs < 0

  if (absSec < 45) return future ? '即将' : '刚刚'
  if (absSec < 3600) {
    const mins = Math.max(1, Math.round(absSec / 60))
    return future ? `${mins} 分钟后` : `${mins} 分钟前`
  }
  if (absSec < 86400) {
    const hours = Math.round(absSec / 3600)
    return future ? `${hours} 小时后` : `${hours} 小时前`
  }
  const now = new Date()
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
  const targetDay = new Date(date.getFullYear(), date.getMonth(), date.getDate())
  const hhmm = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  if (!future && targetDay.getTime() === yesterday.getTime()) {
    return `昨天 ${hhmm}`
  }
  if (absSec < 86400 * 7) {
    const days = Math.round(absSec / 86400)
    return future ? `${days} 天后` : `${days} 天前`
  }
  if (date.getFullYear() === now.getFullYear()) {
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${hhmm}`
  }
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

/** Relative time for an ISO string from the backend. */
export function formatRelativeTime(value: string | null | undefined): string {
  return formatRelativeDate(parseUtcDate(value))
}

/** Relative time for a Unix timestamp in seconds. */
export function formatUnixRelative(ts: number | null | undefined): string {
  if (!ts) return '—'
  return formatRelativeDate(new Date(ts * 1000))
}

/** Exact local timestamp for tooltips from a Unix timestamp in seconds. */
export function formatUnixExact(ts: number | null | undefined): string {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/** Compact display URL: host + short path without scheme/www noise. */
export function formatShortUrl(url: string): string {
  const trimmed = url.trim()
  if (!trimmed) return ''
  try {
    const u = new URL(trimmed)
    const host = u.hostname.replace(/^www\./i, '')
    const path = u.pathname === '/' ? '' : u.pathname.replace(/\/$/, '')
    const full = `${host}${path}${u.search}`
    return full.length > 68 ? `${full.slice(0, 65)}…` : full
  } catch {
    return trimmed.length > 68 ? `${trimmed.slice(0, 65)}…` : trimmed
  }
}

/** Deterministic monogram + soft warm hue for a URL (no external network requests). */
export function urlMonogram(url: string, fallbackTitle = ''): { letter: string; hue: number } {
  let host = ''
  try {
    host = new URL(url.trim()).hostname.replace(/^www\./i, '')
  } catch {
    host = fallbackTitle.trim()
  }
  const source = host || fallbackTitle.trim() || '?'
  const letter = source.slice(0, 1).toUpperCase()
  let hash = 0
  for (let i = 0; i < source.length; i++) {
    hash = (hash * 31 + source.charCodeAt(i)) >>> 0
  }
  const palette = [16, 32, 145, 205, 260, 340]
  return { letter, hue: palette[hash % palette.length] }
}

export interface DiffLine {
  kind: 'same' | 'add' | 'del'
  text: string
}

/** Lightweight line-level LCS diff for before/after monitor snapshots (safe, no v-html). */
export function computeDiffLines(beforeText: string | null | undefined, afterText: string | null | undefined): DiffLine[] {
  const a = (beforeText ?? '').replace(/\r\n/g, '\n').split('\n').filter((l, i, arr) => !(arr.length === 1 && l === ''))
  const b = (afterText ?? '').replace(/\r\n/g, '\n').split('\n').filter((l, i, arr) => !(arr.length === 1 && l === ''))
  if (!a.length && !b.length) return []
  if (!a.length) return b.map((text) => ({ kind: 'add', text }))
  if (!b.length) return a.map((text) => ({ kind: 'del', text }))

  // Cap matrix size for very large snapshots to stay O(1) instant in UI.
  const MAX_LINES = 160
  if (a.length > MAX_LINES || b.length > MAX_LINES) {
    return [
      ...a.slice(0, MAX_LINES).map((text): DiffLine => ({ kind: 'del', text })),
      ...b.slice(0, MAX_LINES).map((text): DiffLine => ({ kind: 'add', text })),
    ]
  }

  const m = a.length
  const n = b.length
  const dp: number[][] = Array.from({ length: m + 1 }, () => new Array<number>(n + 1).fill(0))
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }

  const result: DiffLine[] = []
  let i = 0
  let j = 0
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      result.push({ kind: 'same', text: a[i] })
      i++
      j++
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      result.push({ kind: 'del', text: a[i] })
      i++
    } else {
      result.push({ kind: 'add', text: b[j] })
      j++
    }
  }
  while (i < m) result.push({ kind: 'del', text: a[i++] })
  while (j < n) result.push({ kind: 'add', text: b[j++] })
  return result
}
