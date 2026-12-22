<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Bell, Clock, Collection, Fold, Expand, Monitor, RefreshLeft, Search, Setting, Upload } from '@element-plus/icons-vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import brandMark from './assets/brand-mark.png'
import CommandPalette from './components/CommandPalette.vue'
import SettingsDialog from './components/SettingsDialog.vue'
import { useHistory } from './composables/history'
import { useInsightsStatus } from './composables/insights'
import { useUnreadNotifications } from './composables/notifications'
import { api } from './api'
import { activeResource, collapsed, compact, mobileOpen, monitorCount, resourceCount } from './composables/sidebar'
import { reportError } from './utils/ui'

const route = useRoute()

const { canUndo, topEntry, undoing, undo, refresh } = useHistory()
const { unreadCount, refreshUnread } = useUnreadNotifications()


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

const { insightsEnabled, ensureInsightsStatus } = useInsightsStatus()
const paletteOpen = ref(false)
const settingsOpen = ref(false)
let unreadTimer: number | null = null

const nav = computed(() => [
  { path: '/resources?view=all', label: '全部书签', icon: Collection, count: resourceCount.value,
    active: route.path === '/resources' && activeResource.value === 'all' },
  { path: '/import', label: '导入书签', icon: Upload, active: route.path === '/import' },
  ...(insightsEnabled.value ? [
    { path: '/monitors', label: '网站监控', icon: Monitor, count: monitorCount.value,
      active: route.path === '/monitors' && route.query.tab !== 'updates' },
    { path: '/monitors?tab=updates', label: '更新消息', icon: Bell, count: unreadCount.value || undefined,
      active: route.path === '/monitors' && route.query.tab === 'updates' },
  ] : []),
])

function toggleRail() {
  if (matchMedia('(max-width: 719px)').matches) mobileOpen.value = !mobileOpen.value
  else collapsed.value = !collapsed.value
}

watch(() => route.fullPath, () => { mobileOpen.value = false })

watch(
  () => route.path,
  () => {
    void refreshUnread(insightsEnabled.value === true)
  },
)

function openPalette(): void {
  paletteOpen.value = true
}

/** ⌘/Ctrl+K: toggle global command & search palette. */
function onGlobalKey(event: KeyboardEvent): void {
  if (event.key === 'Escape' && mobileOpen.value) { mobileOpen.value = false; return }
  if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return
  if (event.key.toLowerCase() !== 'k') return
  event.preventDefault()
  if (event.isComposing) return
  if (!paletteOpen.value && (event.target as HTMLElement | null)?.closest('.el-overlay')) return
  paletteOpen.value = !paletteOpen.value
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
  void ensureInsightsStatus().then((enabled) => {
    if (enabled) {
      if (route.path !== '/monitors') {
        void api.insights.listMonitors().then(tasks => {
          if (monitorCount.value === undefined) monitorCount.value = tasks.length
        }).catch(() => { /* A failed count must not block navigation. */ })
      }
      void refreshUnread(true)
      unreadTimer = window.setInterval(() => {
        void refreshUnread(insightsEnabled.value === true)
      }, 30000)
    }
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
    <div class="app" :class="{ 'is-collapsed': collapsed, 'is-compact': compact, 'mobile-open': mobileOpen }">
      <button v-if="mobileOpen" class="scrim" aria-label="关闭导航" @click="mobileOpen = false" />
      <aside class="rail" aria-label="工具栏">
        <div class="brand" data-tauri-drag-region="deep">
          <img :src="brandMark" alt="" width="26" height="26" />
          <span>BookmarkFlow</span>
          <button type="button" class="icon fold" aria-label="折叠侧边栏" @click="toggleRail">
            <el-icon><Fold /></el-icon>
          </button>
        </div>
        <nav aria-label="主导航">
          <router-link v-for="item in nav" :key="item.path" :to="item.path"
            class="tool" :class="{ current: item.active }" :title="item.label"
            :aria-label="item.label" :aria-current="item.active ? 'page' : undefined"
            @click="mobileOpen = false">
            <el-icon><component :is="item.icon" /></el-icon>
            <span>{{ item.label }}</span>
            <small v-if="item.count !== undefined" :class="{ badge: item.icon === Bell }">{{ item.count }}</small>
          </router-link>
        </nav>
        <div id="directory-rail" />
        <footer>
          <router-link to="/history" class="tool" :class="{ current: route.path === '/history' }"
            aria-label="操作记录" title="操作记录" @click="mobileOpen = false">
            <el-icon><Clock /></el-icon><span>操作记录</span>
          </router-link>
          <button class="tool" title="设置" aria-label="应用设置" @click="mobileOpen = false; settingsOpen = true">
            <el-icon><Setting /></el-icon><span>设置</span>
          </button>
        </footer>
      </aside>
      <div class="scene">
        <header class="app-header" data-tauri-drag-region="deep">
          <button class="icon expand" aria-label="展开侧边栏" @click="toggleRail"><el-icon><Expand /></el-icon></button>
          <div class="drag-space" data-tauri-drag-region></div>
          <button class="quick" aria-label="快速搜索或跳转" title="快速搜索或跳转（Ctrl+K）" @click="openPalette">
            <el-icon><Search /></el-icon> <span>快速搜索</span> <kbd>Ctrl K</kbd>
          </button>
          <el-tooltip
            v-if="canUndo"
            :content="`撤销：${topEntry?.label ?? ''}`"
            :enterable="false"
            :popper-style="{ pointerEvents: 'none' }"
            placement="bottom"
          >
            <el-button
              size="small"
              :icon="RefreshLeft"
              :loading="undoing"
              @click="undo"
            >
              撤销
            </el-button>
          </el-tooltip>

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
        <main class="app-main"><router-view /></main>
      </div>

      <CommandPalette
        v-model="paletteOpen"
        :insights-enabled="insightsEnabled === true"
        @open-settings="settingsOpen = true"
      />
      <SettingsDialog v-model="settingsOpen" />
    </div>
  </el-config-provider>
</template>

<style scoped>
.app, .scene, .rail, .brand, .tool, .app-header, .icon, .quick { display: flex; }
.app { height: 100%; background: var(--bg-elev); color: var(--text); }
.scene, .rail { flex-direction: column; min-height: 0; }
.scene, .app-main, #directory-rail { min-width: 0; min-height: 0; flex: 1; }
.app-main { display: flex; flex-direction: column; overflow: auto; }
.rail {
  width: 232px; flex: none; padding: 0 12px 12px; background: var(--bg);
  border-right: 1px solid var(--border); transition: width var(--motion-slow) var(--ease);
  overflow: hidden;
}
.brand { align-items: center; gap: 9px; height: 64px; flex: none; padding-left: 8px;
  font: 650 17px var(--font-sans); letter-spacing: -.55px; user-select: none; }
.icon, .quick, .tool { align-items: center; color: inherit; border: 0; background: transparent;
  font: inherit; cursor: pointer; border-radius: var(--radius-md); }
.icon { padding: 6px; color: var(--text-2); font-size: 18px; }
.fold { margin-left: auto; }
.expand, .scrim { display: none; }
.tool { gap: 11px; width: 100%; padding: 0 11px; height: 40px; margin: 2px 0;
  font-size: 14px; font-weight: 500; text-decoration: none; white-space: nowrap;
  transition: background var(--motion-base) var(--ease); }
.tool .el-icon { font-size: 18px; }
.tool:hover, .icon:hover, .quick:hover { background: var(--hover); }
.tool.current { background: var(--selected); color: var(--brand); font-weight: 600; }
.tool small { margin-left: auto; color: var(--text-3); font-size: 12px; font-variant-numeric: tabular-nums; }
.tool .badge { background: var(--selected); color: var(--brand); padding: 0 6px; border-radius: 10px; }
#directory-rail { overflow: auto; margin: 12px -4px; }
footer { padding-top: 8px; border-top: 1px solid var(--border); }
.app-header { height: 40px; flex: none; align-items: center; gap: 12px; padding: 0 16px; user-select: none; }
.drag-space { flex: 1; align-self: stretch; }
.quick { font-size: 12px; gap: 6px; padding: 4px 7px; color: var(--text-2); }
.quick kbd { border: 1px solid var(--border); border-radius: 4px; padding: 0 4px; font: inherit; }
@media (min-width:720px) {
  .is-collapsed .rail { width: 60px; padding-inline: 9px; }
  .is-collapsed :is(.brand span,.fold,.tool span,.tool small,#directory-rail) { display: none; }
  .is-collapsed footer { margin-top: auto; }
  .is-collapsed .expand { display: flex; }
}
@media (max-width:719px) {
  .rail { display: none; position: absolute; inset: 0 auto 0 0; z-index: 101; }
  .expand, .mobile-open .rail { display: flex; }
  .scrim { display: block; position: absolute; inset: 0; border: 0; background: var(--scrim); z-index: 100; }
  .quick kbd { display: none; }
}
.app-win-controls {
  display: flex;
  align-self: stretch;
  margin-right: calc(var(--space-6) * -1);
  margin-left: 0;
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

</style>
