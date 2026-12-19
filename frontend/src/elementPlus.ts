import type { App } from 'vue'
import {
  ElAlert, ElButton, ElCheckbox, ElConfigProvider, ElDialog, ElDrawer, ElDropdown,
  ElForm, ElIcon, ElInput, ElInputNumber, ElLoading, ElMessage, ElMessageBox,
  ElPagination, ElRadio, ElSelect, ElSwitch, ElTable, ElTabs, ElTag, ElTooltip,
  ElTree, ElTreeSelect, ElUpload,
} from 'element-plus/es/components/index.mjs'

export function installElementPlus(app: App): void {
  // Parent plugins also register children such as ElOption and ElTableColumn.
  for (const plugin of [
    ElAlert, ElButton, ElCheckbox, ElConfigProvider, ElDialog, ElDrawer, ElDropdown,
    ElForm, ElIcon, ElInput, ElInputNumber, ElLoading, ElMessage, ElMessageBox,
    ElPagination, ElRadio, ElSelect, ElSwitch, ElTable, ElTabs, ElTag, ElTooltip,
    ElTree, ElTreeSelect, ElUpload,
  ]) {
    app.use(plugin)
  }
}
