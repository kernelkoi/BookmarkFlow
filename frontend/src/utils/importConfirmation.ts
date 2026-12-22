import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import { ApiError } from '../api/client'
import type { ImportReport } from '../api/types'

/** The retry flag applies to the entire request. Show its full scope before retrying once. */
export async function importWithConfirmation(
  names: string[],
  send: (allowEmpty: boolean) => Promise<ImportReport[]>,
): Promise<ImportReport[] | null> {
  try {
    return await send(false)
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 409 || error.code !== 'empty_replace_requires_confirmation') {
      throw error
    }
    try {
      await ElMessageBox.confirm(
        `${error.message} 本批次包含「${names.join('」、「')}」。继续会允许本批次内所有空快照清空对应来源的书签。「我的文件夹」不受影响，替换前自动备份，之前的操作将无法撤销。`,
        '确认空导入',
        { type: 'warning', confirmButtonText: '清空并替换', cancelButtonText: '取消' },
      )
    } catch {
      return null
    }
    return send(true)
  }
}
