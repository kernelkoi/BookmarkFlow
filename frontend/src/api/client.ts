import axios from 'axios'
import { getBackendStatus, isDesktopApp } from '../utils/desktop'
import type { ApiErrorBody } from './types'

/**
 * A failed request. `code` and `message` come from the response's `detail`; the UI shows `message`.
 * `status` is 0 when the server could not be reached at all.
 */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  /** The whole `detail` object, for codes that attach data (e.g. `url_exists` carries `id`). */
  readonly detail: Record<string, unknown> | null

  constructor(status: number, code: string, message: string, detail: Record<string, unknown> | null = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.detail = detail
  }
}

/** Same origin in web mode; lazily resolves the local Tauri sidecar origin in desktop mode. */
export const http = axios.create({ baseURL: '', timeout: 300000 })

async function waitForSidecar(): Promise<string> {
  const deadline = Date.now() + 15000
  do {
    const status = await getBackendStatus()
    if (status?.state === 'running') return status.api_base
    if (status?.state === 'stopped' || status?.state === 'crashed') {
      throw new ApiError(0, 'desktop_unavailable', '桌面后端已停止，请前往「设置 → 桌面运行」重启后端服务')
    }
    await new Promise((resolve) => window.setTimeout(resolve, 250))
  } while (Date.now() < deadline)
  throw new ApiError(0, 'desktop_timeout', '等待桌面后端启动超时，请在「设置 → 桌面运行」检查后端状态后重试')
}

// Share a cold start across concurrent requests. Never reuse a completed probe after a restart.
let pendingBase: Promise<string> | null = null

http.interceptors.request.use(async (config) => {
  if (isDesktopApp()) {
    pendingBase ??= waitForSidecar().finally(() => {
      pendingBase = null
    })
    config.baseURL = await pendingBase
  }
  return config
})

const STATUS_MESSAGES: Record<number, string> = {
  400: '请求不合法',
  403: '请求被拒绝',
  404: '请求的内容不存在',
  409: '操作与当前状态冲突',
  413: '上传的文件过大',
  422: '请求参数不合法',
}

function parseDetail(
  detail: unknown,
  status: number,
): { code: string; message: string; detail: Record<string, unknown> | null } {
  // 422 bodies from the validator are a list of errors, not the `{code, message}` shape.
  if (detail && typeof detail === 'object' && !Array.isArray(detail) && typeof (detail as ApiErrorBody).message === 'string') {
    const body = detail as ApiErrorBody
    return { code: typeof body.code === 'string' ? body.code : 'unknown', message: body.message, detail: body }
  }
  return { code: 'unknown', message: STATUS_MESSAGES[status] ?? `请求失败（HTTP ${status}）`, detail: null }
}

/** Turn any axios failure into an ApiError. */
export async function toApiError(error: unknown): Promise<ApiError> {
  if (error instanceof ApiError) return error
  if (!axios.isAxiosError(error)) {
    return new ApiError(0, 'client', error instanceof Error ? error.message : String(error))
  }
  if (!error.response) {
    return new ApiError(0, 'network', error.code === 'ECONNABORTED' ? '请求超时' : '无法连接到 BookmarkFlow 服务')
  }
  const { status, data } = error.response
  let body: unknown = data
  // Blob responses (file downloads) carry the error JSON as a Blob; read it before parsing.
  if (body instanceof Blob && body.type.includes('json')) {
    body = await body.text().then((text: string) => JSON.parse(text)).catch(() => null)
  }
  const detail = (body as { detail?: unknown } | null)?.detail
  const parsed = parseDetail(detail, status)
  return new ApiError(status, parsed.code, parsed.message, parsed.detail)
}

/** Text to show for any thrown value. */
export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

http.interceptors.response.use(
  (response) => response,
  (error: unknown) => toApiError(error).then((apiError) => Promise.reject<never>(apiError)),
)
