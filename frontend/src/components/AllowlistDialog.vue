<script setup lang="ts">
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { Delete, Plus } from '@element-plus/icons-vue'
import { api } from '../api'
import type { AllowlistEntryView } from '../api/types'
import { reportError } from '../utils/ui'

const props = defineProps<{ modelValue: boolean; prefillUrl?: string }>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'changed'): void
}>()

const loading = ref(false)
const adding = ref(false)
const entries = ref<AllowlistEntryView[]>([])
const newUrl = ref('')
const newLabel = ref('')

async function load(): Promise<void> {
  loading.value = true
  try {
    entries.value = await api.insights.listAllowlist()
  } catch (err) {
    reportError(err)
  } finally {
    loading.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      newUrl.value = props.prefillUrl ?? ''
      newLabel.value = ''
      load()
    }
  },
)

async function addEntry(): Promise<void> {
  if (!newUrl.value.trim() || adding.value) return
  adding.value = true
  try {
    await api.insights.addAllowlist(newUrl.value.trim(), newLabel.value.trim(), true)
    newUrl.value = ''
    newLabel.value = ''
    await load()
    emit('changed')
    ElMessage.success('已添加到授权白名单')
  } catch (err) {
    reportError(err)
  } finally {
    adding.value = false
  }
}

async function toggleEntry(entry: AllowlistEntryView, val: boolean): Promise<void> {
  if (entry.id === null) return
  try {
    await api.insights.toggleAllowlist(entry.id, val)
    entry.enabled = val
    emit('changed')
  } catch (err) {
    reportError(err)
  }
}

async function removeEntry(entry: AllowlistEntryView): Promise<void> {
  if (entry.id === null) return
  try {
    await api.insights.deleteAllowlist(entry.id)
    await load()
    emit('changed')
    ElMessage.success('已移除授权网址')
  } catch (err) {
    reportError(err)
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="授权抓取白名单"
    width="640px"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <p class="al-intro">
      出于 SSRF 与隐私安全保护，系统仅允许抓取明确授权的公开 HTTPS（标准 443 端口、无查询串）地址。
      从备份恢复数据库时，所有数据库授权项会自动禁用以防误发网络请求。
    </p>

    <div class="al-add">
      <el-input
        v-model="newUrl"
        placeholder="https://example.com/releases"
        class="al-url-input"
        clearable
        @keyup.enter="addEntry"
      />
      <el-input
        v-model="newLabel"
        placeholder="备注名称（可选）"
        class="al-label-input"
        clearable
        @keyup.enter="addEntry"
      />
      <el-button type="primary" :icon="Plus" :loading="adding" @click="addEntry">添加</el-button>
    </div>

    <el-table :data="entries" v-loading="loading" size="small" max-height="320" class="al-table">
      <el-table-column label="授权网址" min-width="260">
        <template #default="{ row }">
          <div class="al-cell-url">{{ row.url }}</div>
          <div v-if="row.label" class="al-cell-label">{{ row.label }}</div>
        </template>
      </el-table-column>
      <el-table-column label="来源" width="90">
        <template #default="{ row }">
          <span class="bf-pill" :class="row.source === 'env' ? 'bf-pill--muted' : 'bf-pill--brand'">
            {{ row.source === 'env' ? '环境变量' : '界面配置' }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="启用" width="70" align="center">
        <template #default="{ row }">
          <el-switch
            :model-value="row.enabled"
            size="small"
            :disabled="row.source === 'env'"
            @change="(v: string | number | boolean) => toggleEntry(row, Boolean(v))"
          />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="70" align="center">
        <template #default="{ row }">
          <el-button
            v-if="row.source === 'database'"
            link
            type="danger"
            :icon="Delete"
            @click="removeEntry(row)"
          />
          <span v-else class="al-readonly">只读</span>
        </template>
      </el-table-column>
    </el-table>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.al-intro {
  margin: 0 0 var(--space-5);
  color: var(--text-2);
  font-size: var(--text-13);
  line-height: 1.5;
}

.al-add {
  display: flex;
  gap: var(--space-2);
  margin-bottom: var(--space-5);
}

.al-url-input {
  flex: 1;
}

.al-label-input {
  width: 160px;
}

.al-cell-url {
  font-family: var(--font-mono);
  font-size: var(--text-12);
  color: var(--text);
  word-break: break-all;
}

.al-cell-label {
  font-size: var(--text-11);
  color: var(--text-3);
}

.al-readonly {
  font-size: var(--text-11);
  color: var(--text-3);
}
</style>
