<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import type { InputInstance } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { api } from '../api'
import type { ContentSearchHit, ResourceRow } from '../api/types'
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
const contentHits = ref<ContentSearchHit[]>([])
const insightsEnabled = ref(false)
const searchMode = ref<'bookmarks' | 'content'>('bookmarks')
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
    if (searchMode.value === 'content' && insightsEnabled.value) {
      const result = await api.insights.searchContent(
        query.value,
        limit.value,
        (page.value - 1) * limit.value,
      )
      if (seq !== requestSeq) return
      contentHits.value = result.hits
      rows.value = []
      total.value = result.total
    } else {
      const result = await api.resources.list({
        q: query.value,
        limit: limit.value,
        offset: (page.value - 1) * limit.value,
      })
      if (seq !== requestSeq) return
      rows.value = result.items
      contentHits.value = []
      total.value = result.total
    }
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
  contentHits.value = []
  total.value = 0
  loading.value = false
}

function switchMode(mode: 'bookmarks' | 'content'): void {
  if (searchMode.value === mode) return
  searchMode.value = mode
  page.value = 1
  if (query.value) void load()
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
  void api.insights
    .status()
    .then((s) => {
      insightsEnabled.value = s.enabled
    })
    .catch(() => {
      insightsEnabled.value = false
    })
})

// The rows on screen go stale when something is edited or undone, e.g. in the drawer.
watch(revision, () => {
  if (query.value) void load()
})
</script>

<template>
  <div class="search-page">
    <header class="search-head">
      <h1 class="search-title">智能检索</h1>
      <p class="search-sub">按标题或地址匹配，回车开始；点击结果打开详情</p>
    </header>

    <div class="search-bar">
      <el-input
        ref="inputRef"
        v-model="keyword"
        size="large"
        clearable
        :prefix-icon="Search"
        placeholder="输入关键词，回车搜索"
        @keyup.enter="onEnter"
        @clear="clearSearch"
      />
      <el-button size="large" type="primary" :icon="Search" @click="search">搜索</el-button>
    </div>

    <div v-if="insightsEnabled" class="search-mode-bar">
      <el-button-group size="small">
        <el-button
          :type="searchMode === 'bookmarks' ? 'primary' : 'default'"
          @click="switchMode('bookmarks')"
        >
          书签检索
        </el-button>
        <el-button
          :type="searchMode === 'content' ? 'primary' : 'default'"
          @click="switchMode('content')"
        >
          正文检索
        </el-button>
      </el-button-group>
    </div>

    <div class="search-panel">
      <el-table
        v-if="searchMode === 'content' && insightsEnabled"
        v-loading="loading"
        :data="contentHits"
        row-key="snapshot_id"
        class="search-results"
        @row-click="(row: ContentSearchHit) => drawerRef?.open(row.resource_id)"
      >
        <el-table-column label="页面与片段" min-width="380">
          <template #default="{ row }: { row: ContentSearchHit }">
            <div class="search-ellipsis" :title="row.page_title || row.bookmark_title">
              {{ row.page_title || row.bookmark_title || row.url }}
            </div>
            <div class="search-snippet">{{ row.snippet }}</div>
          </template>
        </el-table-column>
        <el-table-column label="原始来源" min-width="200">
          <template #default="{ row }: { row: ContentSearchHit }">
            <span class="search-ellipsis">
              {{ row.sources.map((s) => s.source_name).join('、') || '—' }}
            </span>
          </template>
        </el-table-column>
        <template #empty>
          <div class="search-empty">
            <el-icon class="search-empty-art"><Search /></el-icon>
            <p class="search-empty-title">{{ query ? '没有匹配的正文快照' : '输入关键词检索已缓存正文' }}</p>
          </div>
        </template>
      </el-table>

      <el-table
        v-else
        v-loading="loading"
        :data="rows"
        row-key="id"
        class="search-results"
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
      <template #empty>
        <div class="search-empty">
          <el-icon class="search-empty-art"><Search /></el-icon>
          <p class="search-empty-title">{{ query ? '没有匹配的资源' : '输入关键词开始检索' }}</p>
          <p class="search-empty-desc">
            {{ query ? '换一个关键词，或到「资源管理」里按目录浏览' : '阶段 1 匹配标题与地址；阶段 3 会扩展为检索中心' }}
          </p>
        </div>
      </template>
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
    </div>

    <ResourceDrawer ref="drawerRef" />
  </div>
</template>

<style scoped>
.search-page {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.search-head {
  margin-bottom: var(--space-6);
}

.search-title {
  font-family: var(--font-serif);
  font-size: var(--text-26);
  font-weight: 600;
  line-height: 1.2;
}

.search-sub {
  margin-top: var(--space-1);
  color: var(--text-3);
  font-size: var(--text-12);
}

.search-bar {
  display: flex;
  gap: var(--space-3);
  margin-bottom: var(--space-4);
}

.search-bar :deep(.el-input) {
  max-width: 720px;
}

.search-panel {
  padding: var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--bg-elev);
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
  color: var(--brand-strong);
  text-decoration: none;
}

.search-url:hover {
  text-decoration: underline;
}

.search-source {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

.search-pagination {
  margin-top: var(--space-2);
  justify-content: flex-end;
}

.search-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-10) var(--space-6);
  color: var(--text-3);
}

.search-empty-art {
  margin-bottom: var(--space-2);
  color: var(--text-4);
  font-size: 34px;
}

.search-empty-title {
  color: var(--text-2);
  font-family: var(--font-serif);
  font-size: var(--text-18);
  font-weight: 600;
}

.search-empty-desc {
  font-size: var(--text-12);
}
</style>
