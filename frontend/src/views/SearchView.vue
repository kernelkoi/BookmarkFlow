<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import type { InputInstance } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { api } from '../api'
import type { ContentSearchHit, ResourceRow } from '../api/types'
import { useHistory } from '../composables/history'
import ResourceDrawer from '../components/ResourceDrawer.vue'
import { isWebUrl } from '../utils/format'
import { reportError } from '../utils/ui'

const CONTENT_PAGE_SIZES = [20, 50, 100]
const PAGE_SIZES = [...CONTENT_PAGE_SIZES, 200]
const RECENT_STORAGE_KEY = 'bookmarkflow.recentSearches'
const MAX_RECENT_SEARCHES = 8

const { revision } = useHistory()

const inputRef = ref<InputInstance>()
const drawerRef = ref<InstanceType<typeof ResourceDrawer>>()
const keyword = ref('')
/** The query behind the rows on screen. */
const query = ref('')
const recentQueries = ref<string[]>([])
const rows = ref<ResourceRow[]>([])
const contentHits = ref<ContentSearchHit[]>([])
const insightsEnabled = ref(false)
const searchMode = ref<'bookmarks' | 'content'>('bookmarks')
const total = ref(0)
const loading = ref(false)
const page = ref(1)
const limit = ref(50)
let requestSeq = 0
let debounceTimer: number | null = null

function loadRecentQueries(): void {
  try {
    const raw = window.localStorage.getItem(RECENT_STORAGE_KEY)
    const parsed = raw ? JSON.parse(raw) : []
    if (Array.isArray(parsed)) {
      recentQueries.value = parsed.filter((v): v is string => typeof v === 'string' && v.trim().length > 0).slice(0, MAX_RECENT_SEARCHES)
    }
  } catch {
    recentQueries.value = []
  }
}

function recordRecentQuery(term: string): void {
  const clean = term.trim()
  if (!clean) return
  const next = [clean, ...recentQueries.value.filter((q) => q !== clean)].slice(0, MAX_RECENT_SEARCHES)
  recentQueries.value = next
  try {
    window.localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(next))
  } catch {
    // Ignore storage quota / privacy mode failures.
  }
}

function clearRecentQueries(): void {
  recentQueries.value = []
  try {
    window.localStorage.removeItem(RECENT_STORAGE_KEY)
  } catch {
    // Ignore storage failures.
  }
}

function pickRecentQuery(term: string): void {
  keyword.value = term
  search()
}

const isContentMode = computed(() => searchMode.value === 'content' && insightsEnabled.value)

const subtitle = computed(() =>
  isContentMode.value
    ? '按已缓存网页正文进行关键词匹配（输入自动检索，点击结果打开详情）'
    : '按书签标题或地址进行关键词匹配（输入自动检索，点击结果打开详情）',
)

const placeholder = computed(() =>
  isContentMode.value ? '输入正文关键词（仅检索已抓取缓存的页面）' : '输入书签标题或地址关键词…',
)

const namesOf = (row: ResourceRow): string => (row.source_names ?? []).join('、')
const titleOf = (row: ResourceRow): string => row.display_title || row.title || row.url

function formatHitSources(hit: ContentSearchHit): string[] {
  return [...new Set(hit.sources.map((s) => s.source_name))]
}

interface Segment {
  text: string
  match: boolean
}

/** Split snippet into plain & matched segments safely (no v-html). */
function highlightSnippet(text: string): Segment[] {
  const q = query.value.trim()
  if (!q || !text) return [{ text, match: false }]
  const tokens = Array.from(new Set(q.split(/\s+/).filter(Boolean))).sort((a, b) => b.length - a.length)
  if (!tokens.length) return [{ text, match: false }]
  const escaped = tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const re = new RegExp(`(${escaped.join('|')})`, 'gi')
  const parts = text.split(re).filter((p) => p.length > 0)
  return parts.map((part) => ({
    text: part,
    match: tokens.some((t) => t.toLowerCase() === part.toLowerCase()),
  }))
}

async function load(): Promise<void> {
  if (isContentMode.value && Array.from(query.value).length > 200) {
    clearSearch()
    ElMessage.warning('正文检索关键词最多 200 个字符，请缩短后重试')
    return
  }
  const seq = ++requestSeq
  loading.value = true
  try {
    if (isContentMode.value) {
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
    if (seq !== requestSeq) return
    clearSearch()
    reportError(error)
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function search(saveHistory = true): void {
  if (debounceTimer !== null) {
    window.clearTimeout(debounceTimer)
    debounceTimer = null
  }
  const next = keyword.value.trim()
  if (!next) return
  if (next !== query.value) page.value = 1
  query.value = next
  if (saveHistory) recordRecentQuery(next)
  void load()
}

function clearSearch(): void {
  if (debounceTimer !== null) {
    window.clearTimeout(debounceTimer)
    debounceTimer = null
  }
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
  if (mode === 'content') limit.value = Math.min(limit.value, 100)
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
  loadRecentQueries()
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

onBeforeUnmount(() => {
  if (debounceTimer !== null) window.clearTimeout(debounceTimer)
})

watch(keyword, (val) => {
  if (debounceTimer !== null) window.clearTimeout(debounceTimer)
  const trimmed = val.trim()
  if (!trimmed) {
    clearSearch()
    return
  }
  debounceTimer = window.setTimeout(() => {
    debounceTimer = null
    search(false)
  }, 350)
})

// The rows on screen go stale when something is edited or undone, e.g. in the drawer.
watch(revision, () => {
  if (query.value) void load()
})
</script>

<template>
  <div class="search-page">
    <header class="search-head">
      <div class="search-head-top">
        <div>
          <h1 class="search-title">智能检索</h1>
          <p class="search-sub">{{ subtitle }}</p>
        </div>

        <div v-if="insightsEnabled" class="search-mode-bar" role="tablist" aria-label="检索模式">
          <button
            type="button"
            role="tab"
            :aria-selected="searchMode === 'bookmarks'"
            class="search-mode-btn"
            :class="{ 'is-active': searchMode === 'bookmarks' }"
            @click="switchMode('bookmarks')"
          >
            书签检索
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="searchMode === 'content'"
            class="search-mode-btn"
            :class="{ 'is-active': searchMode === 'content' }"
            @click="switchMode('content')"
          >
            正文检索
          </button>
        </div>
      </div>
    </header>

    <div class="search-bar">
      <el-input
        ref="inputRef"
        v-model="keyword"
        size="large"
        clearable
        :prefix-icon="Search"
        :placeholder="placeholder"
        @keyup.enter="onEnter"
        @clear="clearSearch"
      />
      <el-button size="large" type="primary" :icon="Search" @click="search(true)">搜索</el-button>
    </div>

    <div v-if="!query && recentQueries.length > 0" class="search-recent">
      <span class="search-recent-label">最近搜索：</span>
      <button
        v-for="term in recentQueries"
        :key="term"
        type="button"
        class="search-recent-chip"
        @click="pickRecentQuery(term)"
      >
        {{ term }}
      </button>
      <el-button link size="small" @click="clearRecentQueries">清空</el-button>
    </div>

    <div class="search-panel">
      <el-table
        v-if="isContentMode"
        v-loading="loading"
        :data="contentHits"
        row-key="snapshot_id"
        class="search-results"
        @row-click="(row: ContentSearchHit) => drawerRef?.open(row.resource_id)"
      >
        <el-table-column label="页面与正文片段" min-width="400">
          <template #default="{ row }: { row: ContentSearchHit }">
            <div class="search-hit-title" :title="row.page_title || row.bookmark_title">
              {{ row.page_title || row.bookmark_title || row.url }}
            </div>
            <div class="search-snippet">
              <template v-for="(seg, idx) in highlightSnippet(row.snippet)" :key="idx">
                <mark v-if="seg.match" class="search-mark">{{ seg.text }}</mark>
                <span v-else>{{ seg.text }}</span>
              </template>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="来源" min-width="220">
          <template #default="{ row }: { row: ContentSearchHit }">
            <div class="search-hit-sources">
              <span
                v-for="src in formatHitSources(row)"
                :key="src"
                class="search-source-chip"
                :title="src"
              >
                {{ src }}
              </span>
              <span v-if="!row.sources.length" class="search-muted">—</span>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <div class="search-empty">
            <el-icon class="search-empty-art"><Search /></el-icon>
            <p class="search-empty-title">
              {{ query ? '没有匹配的正文快照' : '输入关键词检索已缓存正文' }}
            </p>
            <p class="search-empty-desc">
              {{ query ? '仅匹配已显式抓取并缓存的页面正文，可换关键词重试' : '支持多词空格分词，点击结果可查看原文证据与洞察' }}
            </p>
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
            <span class="search-ellipsis search-hit-title" :title="row.title">{{ titleOf(row) }}</span>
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
        <el-table-column label="来源" min-width="180">
          <template #default="{ row }: { row: ResourceRow }">
            <span class="search-source">
              <span class="search-ellipsis" :title="namesOf(row)">{{ namesOf(row) || '仅工作区' }}</span>
              <el-tag v-if="row.source_count > 1" size="small" type="warning" effect="plain">重复</el-tag>
            </span>
          </template>
        </el-table-column>
        <template #empty>
          <div class="search-empty">
            <el-icon class="search-empty-art"><Search /></el-icon>
            <p class="search-empty-title">{{ query ? '没有匹配的书签' : '输入关键词搜索书签' }}</p>
            <p class="search-empty-desc">
              {{ query ? '换个词试试，或检查拼写' : '按标题或地址关键词匹配，支持空格多词' }}
            </p>
          </div>
        </template>
      </el-table>

      <el-pagination
        v-if="total > 0"
        v-model:current-page="page"
        class="search-pagination"
        :page-size="limit"
        :total="total"
        :page-sizes="isContentMode ? CONTENT_PAGE_SIZES : PAGE_SIZES"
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
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: var(--space-4);
  min-height: 0;
  max-width: 1200px;
  width: 100%;
  margin: 0 auto;
}

.search-head-top {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: var(--space-4);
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

.search-mode-bar {
  display: inline-flex;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-subtle);
  gap: 2px;
}

.search-mode-btn {
  height: 26px;
  padding: 0 var(--space-4);
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-2);
  font-family: var(--font-sans);
  font-size: var(--text-12);
  font-weight: 500;
  cursor: pointer;
  transition: all var(--motion-fast) var(--ease);
}

.search-mode-btn:hover {
  color: var(--text);
}

.search-mode-btn.is-active {
  background: var(--bg-elev);
  color: var(--text);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.search-bar {
  display: flex;
  gap: var(--space-3);
  max-width: 780px;
}

.search-recent {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  max-width: 780px;
}

.search-recent-label {
  font-size: var(--text-12);
  color: var(--text-3);
}

.search-recent-chip {
  padding: 2px 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--bg-elev);
  color: var(--text-2);
  font-size: var(--text-12);
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}

.search-recent-chip:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.search-panel {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  padding: var(--space-2) var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-xl);
  background: var(--bg-elev);
}

.search-results {
  flex: 1;
  min-height: 0;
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

.search-hit-title {
  color: var(--text);
  font-weight: 500;
}

.search-url {
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--text-12);
  text-decoration: none;
}

.search-url:hover {
  color: var(--brand);
  text-decoration: underline;
}

.search-source {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  color: var(--text-2);
  font-size: var(--text-12);
}

.search-hit-sources {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.search-source-chip {
  max-width: 100%;
  padding: 2px 7px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--text-11);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.search-snippet {
  margin-top: 4px;
  color: var(--text-2);
  font-size: var(--text-12);
  line-height: 1.55;
  white-space: normal;
}

.search-mark {
  padding: 0 2px;
  border-radius: 3px;
  background: var(--tint-brand-strong);
  color: var(--text);
  font-weight: 500;
}

.search-muted {
  color: var(--text-4);
  font-size: var(--text-12);
}

.search-pagination {
  margin-top: var(--space-3);
  padding-top: var(--space-2);
  border-top: 1px solid var(--border);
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
  font-size: 32px;
}

.search-empty-title {
  color: var(--text-2);
  font-family: var(--font-serif);
  font-size: var(--text-16);
  font-weight: 600;
}

.search-empty-desc {
  font-size: var(--text-12);
}
</style>
