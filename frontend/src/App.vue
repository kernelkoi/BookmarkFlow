<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Moon, RefreshLeft, Search, Sunny } from '@element-plus/icons-vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { api } from './api'
import brandMark from './assets/brand-mark.png'
import { useHistory } from './composables/history'
import { useUnreadNotifications } from './composables/notifications'
import { useTheme } from './composables/theme'
import { reportError } from './utils/ui'

const route = useRoute()
const router = useRouter()
const { canUndo, topEntry, undoing, undo, refresh } = useHistory()
const { unreadCount, refreshUnread } = useUnreadNotifications()
const { dark, toggle } = useTheme()

type AppWindow = {
  minimize: () => Promise<void>
  toggleMaximize: () => Promise<void>
  close: () => Promise<void>
  isMaximized: () => Promise<boolean>
  onResized: (handler: () => void) => Promise<() => void>
}

const appWindow: AppWindow | null = (() => {
  const tauri = (
    window as unknown as { __TAURI__?: { window?: { getCurrentWindow?: () => AppWindow } } }
  ).__TAURI__
  return tauri?.window?.getCurrentWindow?.() ?? null
})()
const isDesktop = appWindow !== null
const maximized = ref(false)
let unlistenResize: (() => void) | null = null
let resizeTicket = 0

function syncMaximized(): void {
  if (!appWindow) return
  const ticket = ++resizeTicket
  appWindow
    .isMaximized()
    .then((value) => {
      if (ticket === resizeTicket) maximized.value = value
    })
    .catch(() => {})
}

function minimizeWindow(): void {
  appWindow?.minimize().catch(() => {})
}

function toggleMaximizeWindow(): void {
  if (!appWindow) return
  appWindow
    .toggleMaximize()
    .then(syncMaximized)
    .catch(() => {})
}

function closeWindow(): void {
  appWindow?.close().catch(() => {})
}

const insightsEnabled = ref(false)
let unreadTimer: number | null = null

const nav = [
  { path: '/workspace', label: '工作台' },
  { path: '/resources', label: '资源管理' },
  { path: '/monitors', label: '网站监控' },
  { path: '/notifications', label: '消息中心' },
  { path: '/search', label: '智能检索' },
]

const isFullBleed = computed(
  () =>
    route.path === '/resources' ||
    route.path === '/monitors' ||
    route.path === '/notifications',
)

const hasInlineFilter = computed(
  () => route.path === '/resources' || route.path === '/monitors',
)

watch(
  () => route.path,
  () => {
    void refreshUnread(insightsEnabled.value)
  },
)

async function focusSearch(): Promise<void> {
  let input = document.querySelector<HTMLInputElement>(
    '.search-bar input, .res-filter input, .mc-search input',
  )
  if (!input) {
    await router.push('/search')
    await nextTick()
    input = document.querySelector<HTMLInputElement>('.search-bar input')
  }
  input?.focus()
}

/** ⌘/Ctrl+K: focus the current search box, or go to the search page first. */
async function onGlobalKey(event: KeyboardEvent): Promise<void> {
  if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return
  if (event.key.toLowerCase() !== 'k') return
  event.preventDefault()
  if (event.isComposing || (event.target as HTMLElement | null)?.closest('.el-overlay')) return
  await focusSearch()
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKey)
  if (appWindow) {
    syncMaximized()
    appWindow
      .onResized(syncMaximized)
      .then((unlisten) => {
        unlistenResize = unlisten
      })
      .catch(() => {})
  }
  refresh().catch(reportError)
  api.insights
    .status()
    .then((s) => {
      insightsEnabled.value = s.enabled
      if (s.enabled) {
        void refreshUnread(true)
        unreadTimer = window.setInterval(() => {
          void refreshUnread(insightsEnabled.value)
        }, 30000)
      }
    })
    .catch(() => {
      insightsEnabled.value = false
    })
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKey)
  if (unreadTimer !== null) window.clearInterval(unreadTimer)
  unlistenResize?.()
  unlistenResize = null
})
</script>

<template>
  <el-config-provider :locale="zhCn">
    <div class="app">
      <header class="app-header" data-tauri-drag-region="deep">
        <div class="app-brand-wrap">
          <router-link to="/workspace" class="app-brand">
            <img class="app-mark" :src="brandMark" alt="" aria-hidden="true" />
            <span class="app-title">BookmarkFlow</span>
          </router-link>
        </div>

        <nav class="app-nav" aria-label="主导航">
          <router-link
            v-for="item in nav"
            :key="item.path"
            :to="item.path"
            class="app-nav-item"
            :class="{ 'is-active': route.path === item.path }"
          >
            {{ item.label }}
            <span
              v-if="item.path === '/notifications' && unreadCount > 0"
              class="app-nav-badge"
            >
              {{ unreadCount > 99 ? '99+' : unreadCount }}
            </span>
          </router-link>
        </nav>

        <div class="app-actions">
          <button
            type="button"
            class="app-cmd"
            title="快速聚焦搜索框（Ctrl+K）"
            @click="focusSearch"
          >
            <el-icon class="app-cmd-icon"><Search /></el-icon>
            <span class="app-cmd-text">{{ hasInlineFilter ? '筛选当前列表…' : insightsEnabled ? '搜索书签或正文…' : '搜索书签…' }}</span>
            <kbd class="app-kbd">Ctrl K</kbd>
          </button>

          <el-tooltip
            :disabled="!canUndo"
            :content="`撤销：${topEntry?.label ?? ''}`"
            :enterable="false"
            :popper-style="{ pointerEvents: 'none' }"
            placement="bottom"
          >
            <el-button
              size="small"
              :icon="RefreshLeft"
              :disabled="!canUndo"
              :loading="undoing"
              @click="undo"
            >
              撤销
            </el-button>
          </el-tooltip>

          <el-tooltip
            :content="dark ? '切换到浅色' : '切换到深色'"
            :enterable="false"
            :popper-style="{ pointerEvents: 'none' }"
            placement="bottom"
          >
            <el-button
              size="small"
              class="app-theme"
              circle
              :icon="dark ? Sunny : Moon"
              :aria-label="dark ? '切换到浅色' : '切换到深色'"
              @click="toggle"
            />
          </el-tooltip>
        </div>

        <div v-if="isDesktop" class="app-win-controls">
          <button
            type="button"
            class="app-win-btn"
            title="最小化"
            aria-label="最小化"
            @click="minimizeWindow"
          >
            <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
              <path d="M0 5h10" stroke="currentColor" stroke-width="1" />
            </svg>
          </button>
          <button
            type="button"
            class="app-win-btn"
            :title="maximized ? '还原' : '最大化'"
            :aria-label="maximized ? '还原' : '最大化'"
            @click="toggleMaximizeWindow"
          >
            <svg v-if="maximized" width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
              <path
                d="M2.5 2.5V0.5h7v7h-2M0.5 2.5h7v7h-7z"
                fill="none"
                stroke="currentColor"
                stroke-width="1"
              />
            </svg>
            <svg v-else width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
              <rect
                x="0.5"
                y="0.5"
                width="9"
                height="9"
                fill="none"
                stroke="currentColor"
                stroke-width="1"
              />
            </svg>
          </button>
          <button
            type="button"
            class="app-win-btn app-win-btn--close"
            title="关闭"
            aria-label="关闭"
            @click="closeWindow"
          >
            <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
              <path d="M0.5 0.5l9 9M9.5 0.5l-9 9" stroke="currentColor" stroke-width="1" />
            </svg>
          </button>
        </div>
      </header>

      <main class="app-main" :class="{ 'is-fullbleed': isFullBleed }">
        <router-view />
      </main>
    </div>
  </el-config-provider>
</template>

<style scoped>
.app {
  display: flex;
  flex-direction: column;
  height: 100%;
  background: var(--bg);
  color: var(--text);
}

.app-header {
  position: relative;
  z-index: 10;
  display: flex;
  flex: none;
  align-items: center;
  gap: var(--space-5);
  height: 44px;
  padding: 0 var(--space-6);
  border-bottom: 1px solid var(--border);
  background: var(--bg);
  user-select: none;
}

.app-brand-wrap {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--space-2);
}

.app-brand {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: var(--space-2);
  color: var(--text);
  text-decoration: none;
}

.app-mark {
  display: block;
  flex: none;
  width: 22px;
  height: 22px;
  object-fit: contain;
}

.app-title {
  font-family: var(--font-serif);
  font-size: var(--text-15);
  font-weight: 600;
  letter-spacing: 0.01em;
}

.app-mode-badge {
  flex: none;
}

.app-nav {
  display: flex;
  align-items: center;
  gap: 2px;
}

.app-nav-item {
  display: inline-flex;
  align-items: center;
  height: 30px;
  padding: 0 var(--space-5);
  border-radius: var(--radius-sm);
  color: var(--text-2);
  font-size: var(--text-13);
  text-decoration: none;
  transition:
    color var(--motion-fast) var(--ease),
    background var(--motion-fast) var(--ease);
}

.app-nav-item:hover {
  background: var(--hover);
  color: var(--text);
}

.app-nav-item.is-active {
  background: var(--selected);
  color: var(--text);
  font-weight: 500;
}

.app-nav-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 16px;
  height: 16px;
  margin-left: 6px;
  padding: 0 5px;
  border-radius: var(--radius-pill);
  background: var(--brand);
  color: #fff;
  font-size: 10px;
  font-weight: 600;
  line-height: 1;
}

.app-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-left: auto;
}

.app-cmd {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
  height: 28px;
  padding: 0 var(--space-3) 0 var(--space-4);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-elev);
  color: var(--text-3);
  font-family: var(--font-sans);
  font-size: var(--text-12);
  cursor: pointer;
  transition:
    border-color var(--motion-fast) var(--ease),
    color var(--motion-fast) var(--ease);
}

.app-cmd:hover {
  border-color: var(--border-strong);
  color: var(--text-2);
}

.app-cmd-icon {
  font-size: 13px;
}

.app-cmd-text {
  white-space: nowrap;
}

.app-kbd {
  padding: 0 5px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-3);
  font-family: var(--font-mono);
  font-size: var(--text-11);
  line-height: 1.5;
}

.app-theme {
  color: var(--text-2);
}

.app-win-controls {
  display: flex;
  align-self: stretch;
  margin-right: calc(var(--space-6) * -1);
  margin-left: calc(var(--space-2) - var(--space-5));
}

.app-win-btn {
  display: grid;
  width: 44px;
  height: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text-2);
  cursor: default;
  place-items: center;
  transition:
    background var(--motion-fast) var(--ease),
    color var(--motion-fast) var(--ease);
}

.app-win-btn:hover {
  background: var(--hover);
  color: var(--text);
}

.app-win-btn:active {
  background: var(--press);
}

.app-win-btn--close:hover {
  background: #e81123;
  color: #fff;
}

.app-win-btn--close:active {
  background: #f1707a;
  color: #fff;
}

.app-main {
  display: flex;
  flex: 1 1 0;
  flex-direction: column;
  min-height: 0;
  padding: var(--space-6) var(--space-8);
  overflow: hidden;
}

.app-main.is-fullbleed {
  padding: 0;
}

@media (max-width: 1100px) {
  .app-main:not(.is-fullbleed) {
    padding: var(--space-5);
  }

  .app-cmd-text {
    display: none;
  }
}
</style>
