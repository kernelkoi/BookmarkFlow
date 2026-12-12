<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import type { InputInstance } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { api } from '../api'
import type { ResourceRow } from '../api/types'
import { useHistory } from '../composables/history'
import ResourceDrawer from '../components/ResourceDrawer.vue'
import { isWebUrl } from '../utils/format'
import { reportError } from '../utils/ui'

const PAGE_SIZES = [20, 50, 100, 200]

const { revision } = useHistory()

const inputRef = ref<InputInstance>()
const drawerRef = ref<InstanceType<typeof ResourceDrawer>>()
const keyword = ref('')
/** The query behind the rows on screen. */
const query = ref('')
const rows = ref<ResourceRow[]>([])
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const limit = ref(50)
let requestSeq = 0

const namesOf = (row: ResourceRow): string => (row.source_names ?? []).join('、')
const titleOf = (row: ResourceRow): string => row.display_title || row.title || row.url

async function load(): Promise<void> {
  const seq = ++requestSeq
  loading.value = true
  try {
    const result = await api.resources.list({
      q: query.value,
      limit: limit.value,
      offset: (page.value - 1) * limit.value,
    })
    if (seq !== requestSeq) return
    rows.value = result.items
    total.value = result.total
  } catch (error) {
    if (seq === requestSeq) reportError(error)
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function search(): void {
  const next = keyword.value.trim()
  if (!next) return
  if (next !== query.value) page.value = 1
  query.value = next
  void load()
}

function clearSearch(): void {
  requestSeq++
  query.value = ''
  rows.value = []
  total.value = 0
  loading.value = false
}

/** Enter searches, except the Enter that confirms an IME composition. */
function onEnter(event: KeyboardEvent): void {
  if (!event.isComposing) search()
}

function onPageChange(): void {
  void load()
}

function onPageSize(size: number): void {
  limit.value = size
  page.value = 1
  void load()
}

onMounted(() => {
  inputRef.value?.focus()
})

// The rows on screen go stale when something is edited or undone, e.g. in the drawer.
watch(revision, () => {
  if (query.value) void load()
})
</script>

<template>
  <div class="search-page">
    <div class="search-bar">
      <el-input
        ref="inputRef"
        v-model="keyword"
        size="large"
        clearable
        placeholder="按标题或地址搜索，回车开始"
        @keyup.enter="onEnter"
        @clear="clearSearch"
      />
      <el-button size="large" type="primary" :icon="Search" @click="search">搜索</el-button>
    </div>

    <el-table
      v-loading="loading"
      :data="rows"
      row-key="id"
      class="search-results"
      :empty-text="query ? '没有匹配的资源' : '输入关键词后回车搜索'"
      @row-click="(row: ResourceRow) => drawerRef?.open(row.id)"
    >
      <el-table-column label="标题" min-width="300">
        <template #default="{ row }: { row: ResourceRow }">
          <span class="search-ellipsis" :title="row.title">{{ titleOf(row) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="地址" min-width="280">
        <template #default="{ row }: { row: ResourceRow }">
          <a
            v-if="isWebUrl(row.url)"
            class="search-ellipsis search-url"
            :href="row.url"
            target="_blank"
            rel="noopener noreferrer"
            :title="row.url"
            @click.stop
          >
            {{ row.url }}
          </a>
          <span v-else class="search-ellipsis" :title="row.url">{{ row.url }}</span>
        </template>
      </el-table-column>
      <el-table-column label="来源" min-width="160">
        <template #default="{ row }: { row: ResourceRow }">
          <span class="search-source">
            <span class="search-ellipsis" :title="namesOf(row)">{{ namesOf(row) }}</span>
            <el-tag v-if="row.source_count > 1" size="small" type="warning" effect="plain">重复</el-tag>
          </span>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      v-if="total"
      v-model:current-page="page"
      class="search-pagination"
      :page-size="limit"
      :total="total"
      :page-sizes="PAGE_SIZES"
      layout="total, prev, pager, next, sizes"
      @current-change="onPageChange"
      @size-change="onPageSize"
    />

    <ResourceDrawer ref="drawerRef" />
  </div>
</template>

<style scoped>
.search-page {
  flex: 0 0 auto;
}

.search-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}

.search-results :deep(.el-table__row) {
  cursor: pointer;
}

.search-ellipsis {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.search-url {
  color: var(--el-color-primary);
  text-decoration: none;
}

.search-url:hover {
  text-decoration: underline;
}

.search-source {
  display: flex;
  align-items: center;
  gap: 6px;
}

.search-pagination {
  margin-top: 12px;
  justify-content: flex-end;
}
</style>
