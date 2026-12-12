<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Moon, RefreshLeft, Sunny } from '@element-plus/icons-vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { useHistory } from './composables/history'
import { useTheme } from './composables/theme'
import { reportError } from './utils/ui'

const route = useRoute()
const router = useRouter()
const { canUndo, topEntry, undoing, undo, refresh } = useHistory()
const { dark, toggle } = useTheme()

const nav = [
  { path: '/workspace', label: '工作台' },
  { path: '/resources', label: '资源管理' },
  { path: '/search', label: '智能检索' },
]

/** ⌘/Ctrl+K: focus the current search box, or go to the search page first. */
async function onGlobalKey(event: KeyboardEvent): Promise<void> {
  if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return
  if (event.key.toLowerCase() !== 'k') return
  event.preventDefault()
  let input = document.querySelector<HTMLInputElement>('.search-bar input, .res-filter input')
  if (!input) {
    await router.push('/search')
    await nextTick()
    input = document.querySelector<HTMLInputElement>('.search-bar input')
  }
  input?.focus()
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKey)
  refresh().catch(reportError)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKey)
})
</script>

<template>
  <el-config-provider :locale="zhCn">
    <div class="app">
      <header class="app-header">
        <router-link to="/workspace" class="app-brand">
          <span class="app-mark">B</span>
          <span class="app-title">BookmarkFlow</span>
        </router-link>

        <nav class="app-nav">
          <router-link
            v-for="item in nav"
            :key="item.path"
            :to="item.path"
            class="app-nav-item"
            :class="{ 'is-active': route.path === item.path }"
          >
            {{ item.label }}
          </router-link>
        </nav>

        <div class="app-actions">
          <el-tooltip :disabled="!canUndo" :content="`撤销：${topEntry?.label ?? ''}`" placement="bottom">
            <el-button
              :icon="RefreshLeft"
              :disabled="!canUndo"
              :loading="undoing"
              @click="undo"
            >
              撤销
            </el-button>
          </el-tooltip>
          <el-tooltip :content="dark ? '切换到浅色' : '切换到深色'" placement="bottom">
            <el-button
              class="app-theme"
              circle
              :icon="dark ? Sunny : Moon"
              :aria-label="dark ? '切换到浅色' : '切换到深色'"
              @click="toggle"
            />
          </el-tooltip>
        </div>
      </header>

      <main class="app-main">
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
  gap: var(--space-6);
  height: 44px;
  padding: 0 var(--space-5);
  border-bottom: 1px solid var(--border);
  background: var(--bg);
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
  display: grid;
  width: 20px;
  height: 20px;
  place-items: center;
  border-radius: var(--radius-sm);
  background: var(--brand);
  color: #fff;
  font-family: var(--font-serif);
  font-size: var(--text-11);
  font-weight: 700;
  line-height: 1;
}

.app-title {
  font-family: var(--font-serif);
  font-size: var(--text-15);
  font-weight: 600;
  letter-spacing: 0.02em;
}

.app-nav {
  display: flex;
  align-self: stretch;
  gap: var(--space-1);
}

.app-nav-item {
  position: relative;
  display: inline-flex;
  align-items: center;
  padding: 0 var(--space-4);
  border-radius: var(--radius-md);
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
  color: var(--text);
  font-weight: 500;
}

.app-nav-item.is-active::after {
  position: absolute;
  right: var(--space-4);
  bottom: 0;
  left: var(--space-4);
  height: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--brand);
  content: "";
}

.app-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-left: auto;
}

.app-theme {
  color: var(--text-2);
}

.app-main {
  display: flex;
  flex: 1 1 0;
  flex-direction: column;
  min-height: 0;
  padding: var(--space-8);
  overflow: hidden;
}

@media (max-width: 1100px) {
  .app-main {
    padding: var(--space-5);
  }
}
</style>
