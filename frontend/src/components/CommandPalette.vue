<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight, Bell, Compass, Files, Monitor, Search, Setting } from '@element-plus/icons-vue'
import { api } from '../api'
import type { ContentSearchHit, ResourceRow } from '../api/types'
import { formatShortUrl, isWebUrl, urlMonogram } from '../utils/format'

const props = defineProps<{
  modelValue: boolean
  insightsEnabled: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  openSettings: []
}>()

interface PaletteItem {
  id: string
  kind: 'nav' | 'bookmark' | 'content' | 'action'
  title: string
  subtitle?: string
  url?: string
  badge?: string
  run: () => void
}

const router = useRouter()
const inputRef = ref<HTMLInputElement>()
const query = ref('')
const loading = ref(false)
const bookmarks = ref<ResourceRow[]>([])
const contentHits = ref<ContentSearchHit[]>([])
const activeIndex = ref(0)
let seq = 0
let timer: number | null = null

function close(): void {
  emit('update:modelValue', false)
}

function openExternal(url: string): void {
  if (isWebUrl(url)) {
    window.open(url, '_blank', 'noopener,noreferrer')
  }
  close()
}

function go(path: string, q?: Record<string, string>): void {
  void router.push(q ? { path, query: q } : { path })
  close()
}

const items = computed<PaletteItem[]>(() => {
  const q = query.value.trim()
  if (!q) {
    const defaults: PaletteItem[] = [
      { id: 'nav-ws', kind: 'nav', title: '导入书签', subtitle: '从浏览器或 HTML 导入，管理书签来源', run: () => go('/import') },
      { id: 'nav-res', kind: 'nav', title: '我的文件夹', subtitle: '整理书签目录', run: () => go('/resources', { view: 'ws' }) },
      { id: 'nav-history', kind: 'nav', title: '操作记录', subtitle: '查看历史与撤销', run: () => go('/history') },
      { id: 'nav-search', kind: 'nav', title: '检索全部书签', subtitle: '按关键词、未分类或重复书签筛选全部书签', run: () => go('/resources', { view: 'all' }) },
    ]
    if (props.insightsEnabled) {
      defaults.push(
        { id: 'nav-mon', kind: 'nav', title: '网站监控', subtitle: '管理定时检查与网页变化基线', run: () => go('/monitors') },
        { id: 'nav-not', kind: 'nav', title: '更新消息', subtitle: '查看未读变化提醒与 Diff', run: () => go('/monitors', { tab: 'updates' }) },
      )
    }
    defaults.push({
      id: 'act-settings',
      kind: 'action',
      title: '应用设置',
      subtitle: '桌面运行、本地备份、白名单与 MCP 接入',
      run: () => {
        close()
        emit('openSettings')
      },
    })
    return defaults
  }

  const list: PaletteItem[] = []
  for (const row of bookmarks.value) {
    list.push({
      id: `bm-${row.id}`,
      kind: 'bookmark',
      title: row.display_title || row.title || row.url,
      subtitle: formatShortUrl(row.url),
      url: row.url,
      badge: row.source_count > 1 ? '重复' : undefined,
      run: () => openExternal(row.url),
    })
  }
  for (const hit of contentHits.value) {
    list.push({
      id: `ct-${hit.snapshot_id}`,
      kind: 'content',
      title: hit.page_title || hit.bookmark_title || hit.url,
      subtitle: hit.snippet,
      url: hit.url,
      badge: '正文',
      run: () => openExternal(hit.url),
    })
  }
  list.push({
    id: 'act-full-search',
    kind: 'action',
    title: `在全部书签中查看「${q}」的全部结果`,
    subtitle: props.insightsEnabled ? '支持切换书签 / 网页正文检索并打开详情面板' : '分页查看全部匹配书签并批量整理',
    run: () => go('/resources', { view: 'all', q }),
  })
  return list
})

async function runSearch(term: string): Promise<void> {
  const current = ++seq
  loading.value = true
  try {
    const [bmRes, ctRes] = await Promise.all([
      api.resources.list({ q: term, limit: 7, offset: 0 }),
      props.insightsEnabled
        ? api.insights.searchContent(term, 4, 0).catch(() => ({ hits: [] as ContentSearchHit[] }))
        : Promise.resolve({ hits: [] as ContentSearchHit[] }),
    ])
    if (current !== seq) return
    bookmarks.value = bmRes.items
    contentHits.value = ctRes.hits
    activeIndex.value = 0
  } catch {
    if (current === seq) {
      bookmarks.value = []
      contentHits.value = []
    }
  } finally {
    if (current === seq) loading.value = false
  }
}

watch(query, (val) => {
  if (timer !== null) {
    window.clearTimeout(timer)
    timer = null
  }
  const trimmed = val.trim()
  activeIndex.value = 0
  if (!trimmed) {
    seq++
    bookmarks.value = []
    contentHits.value = []
    loading.value = false
    return
  }
  timer = window.setTimeout(() => {
    timer = null
    void runSearch(trimmed)
  }, 180)
})

watch(
  () => props.modelValue,
  async (open) => {
    if (!open) return
    query.value = ''
    bookmarks.value = []
    contentHits.value = []
    activeIndex.value = 0
    await nextTick()
    inputRef.value?.focus()
  },
)

function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return
  const len = items.value.length
  if (!len) return
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    activeIndex.value = (activeIndex.value + 1) % len
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    activeIndex.value = (activeIndex.value - 1 + len) % len
  } else if (event.key === 'Enter') {
    event.preventDefault()
    items.value[activeIndex.value]?.run()
  }
}

onBeforeUnmount(() => {
  if (timer !== null) window.clearTimeout(timer)
})
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :show-close="false"
    width="600px"
    top="12vh"
    class="cp-dialog"
    @update:model-value="(v: boolean) => emit('update:modelValue', v)"
  >
    <div class="cp-wrap" @keydown="onKeydown">
      <div class="cp-input-row">
        <el-icon class="cp-search-icon"><Search /></el-icon>
        <input
          ref="inputRef"
          v-model="query"
          type="text"
          class="cp-input"
          :placeholder="insightsEnabled ? '搜索书签、已缓存正文，或快速跳转…' : '搜索书签，或快速跳转页面…'"
          autocomplete="off"
          spellcheck="false"
        />
        <kbd class="cp-esc">ESC</kbd>
      </div>

      <div class="cp-list" role="listbox" aria-label="快捷搜索结果">
        <div v-if="loading && query.trim()" class="cp-hint">正在检索…</div>
        <button
          v-for="(item, idx) in items"
          :key="item.id"
          type="button"
          role="option"
          :aria-selected="idx === activeIndex"
          class="cp-item"
          :class="{ 'is-active': idx === activeIndex }"
          @mouseenter="activeIndex = idx"
          @click="item.run()"
        >
          <span
            v-if="item.kind === 'bookmark' && item.url"
            class="cp-monogram"
            :style="{ '--mono-hue': urlMonogram(item.url, item.title).hue }"
          >
            {{ urlMonogram(item.url, item.title).letter }}
          </span>
          <el-icon v-else class="cp-item-icon">
            <Compass v-if="item.id === 'nav-ws'" />
            <Files v-else-if="item.id === 'nav-res'" />
            <Monitor v-else-if="item.id === 'nav-mon'" />
            <Bell v-else-if="item.id === 'nav-not'" />
            <Setting v-else-if="item.id === 'act-settings'" />
            <Search v-else-if="item.kind === 'content' || item.id === 'nav-search'" />
            <ArrowRight v-else />
          </el-icon>

          <span class="cp-item-body">
            <span class="cp-item-title">{{ item.title }}</span>
            <span v-if="item.subtitle" class="cp-item-sub">{{ item.subtitle }}</span>
          </span>

          <span v-if="item.badge" class="bf-pill bf-pill--muted">{{ item.badge }}</span>
        </button>
      </div>

      <div class="cp-foot">
        <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
        <span><kbd>↵</kbd> 打开</span>
        <span><kbd>Esc</kbd> 关闭</span>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
:global(.cp-dialog.el-dialog) {
  padding: 0;
  overflow: hidden;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-2xl);
}

:global(.cp-dialog .el-dialog__header) {
  display: none;
}

:global(.cp-dialog .el-dialog__body) {
  padding: 0;
}

.cp-wrap {
  display: flex;
  flex-direction: column;
}

.cp-input-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-4) var(--space-5);
  border-bottom: 1px solid var(--border);
}

.cp-search-icon {
  flex: none;
  font-size: 16px;
  color: var(--text-3);
}

.cp-input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text);
  font-family: var(--font-sans);
  font-size: var(--text-15);
}

.cp-input::placeholder {
  color: var(--text-4);
}

.cp-esc {
  padding: 2px 6px;
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: 10px;
}

.cp-list {
  max-height: 360px;
  overflow-y: auto;
  padding: var(--space-2);
}

.cp-hint {
  padding: var(--space-2) var(--space-3);
  color: var(--text-3);
  font-size: var(--text-12);
}

.cp-item {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  width: 100%;
  padding: var(--space-2) var(--space-3);
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
  transition: background var(--motion-fast) var(--ease);
}

.cp-item.is-active {
  background: var(--selected);
}

.cp-item-icon {
  flex: none;
  width: 24px;
  height: 24px;
  color: var(--text-2);
  font-size: 15px;
}

.cp-monogram {
  display: grid;
  flex: none;
  width: 24px;
  height: 24px;
  place-items: center;
  border-radius: var(--radius-sm);
  background: hsla(var(--mono-hue, 16), 46%, 50%, 0.13);
  color: hsl(var(--mono-hue, 16), 48%, 38%);
  font-size: var(--text-11);
  font-weight: 600;
}

html.dark .cp-monogram {
  background: hsla(var(--mono-hue, 16), 46%, 60%, 0.18);
  color: hsl(var(--mono-hue, 16), 60%, 72%);
}

.cp-item-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
}

.cp-item-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--text-13);
  font-weight: 500;
  color: var(--text);
}

.cp-item-sub {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--text-11);
  color: var(--text-3);
}

.cp-foot {
  display: flex;
  align-items: center;
  gap: var(--space-4);
  padding: var(--space-2) var(--space-5);
  border-top: 1px solid var(--border);
  background: var(--bg);
  color: var(--text-3);
  font-size: var(--text-11);
}

.cp-foot kbd {
  padding: 0 4px;
  margin-right: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  background: var(--bg-elev);
  font-family: var(--font-mono);
  font-size: 10px;
}
</style>
