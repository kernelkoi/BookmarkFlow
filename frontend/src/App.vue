<script setup lang="ts">
import { onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { RefreshLeft } from '@element-plus/icons-vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { useHistory } from './composables/history'
import { reportError } from './utils/ui'

const route = useRoute()
const { canUndo, topEntry, undoing, undo, refresh } = useHistory()

onMounted(() => {
  refresh().catch(reportError)
})
</script>

<template>
  <el-config-provider :locale="zhCn" size="small">
    <el-container class="app">
      <el-header class="app-header" height="48px">
        <span class="app-title">BookmarkFlow</span>
        <el-menu class="app-nav" mode="horizontal" :ellipsis="false" router :default-active="route.path">
          <el-menu-item index="/workspace">工作台</el-menu-item>
          <el-menu-item index="/resources">资源管理</el-menu-item>
          <el-menu-item index="/search">智能检索</el-menu-item>
        </el-menu>
        <el-tooltip :disabled="!canUndo" :content="`撤销：${topEntry?.label ?? ''}`" placement="bottom">
          <el-button
            class="app-undo"
            :icon="RefreshLeft"
            :disabled="!canUndo"
            :loading="undoing"
            @click="undo"
          >
            撤销
          </el-button>
        </el-tooltip>
      </el-header>
      <el-main class="app-main">
        <router-view />
      </el-main>
    </el-container>
  </el-config-provider>
</template>

<style>
html,
body,
#app {
  height: 100%;
  margin: 0;
}
</style>

<style scoped>
.app {
  height: 100%;
}

.app-header {
  display: flex;
  align-items: center;
  gap: 24px;
  padding: 0 16px;
  border-bottom: 1px solid var(--el-border-color-light);
  background: var(--el-bg-color);
}

.app-title {
  font-size: 15px;
  font-weight: 600;
  white-space: nowrap;
}

.app-nav {
  --el-menu-horizontal-height: 47px;
  border-bottom: none;
}

.app-undo {
  margin-left: auto;
}

.app-main {
  display: flex;
  flex-direction: column;
  padding: 12px 16px;
}
</style>
