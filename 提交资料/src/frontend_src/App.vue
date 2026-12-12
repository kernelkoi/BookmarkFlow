<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

const route = useRoute()
const router = useRouter()
const activeMenu = ref<string[]>(['workspace'])

watch(
  () => route.name,
  (name) => {
    if (name === 'workspace' || name === 'resources' || name === 'search') {
      activeMenu.value = [String(name)]
    }
  },
  { immediate: true },
)

const menus = [
  { index: 'workspace', title: '工作台', route: '/workspace' },
  { index: 'resources', title: '资源管理', route: '/resources' },
  { index: 'search', title: '智能检索', route: '/search' },
]

function handleSelect(index: string) {
  const target = menus.find((m) => m.index === index)
  if (target) {
    router.push(target.route)
  }
}
</script>

<template>
  <el-container class="layout">
    <el-aside width="200px" class="aside">
      <div class="logo">BookmarkFlow</div>
      <el-menu :default-active="activeMenu[0]" @select="handleSelect">
        <el-menu-item v-for="m in menus" :key="m.index" :index="m.index">
          {{ m.title }}
        </el-menu-item>
      </el-menu>
    </el-aside>
    <el-main>
      <router-view />
    </el-main>
  </el-container>
</template>

<style scoped>
.layout {
  height: 100vh;
}
.aside {
  border-right: 1px solid #e4e7ed;
}
.logo {
  font-size: 18px;
  font-weight: 600;
  padding: 16px 20px;
  color: #303133;
}
</style>