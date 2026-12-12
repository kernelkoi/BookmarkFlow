<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'

const stats = ref({ bookmarks: 0, folders: 0, dead: 0 })

onMounted(async () => {
  try {
    const [bm, tree] = await Promise.all([
      api.get('/bookmarks'),
      api.get('/tree'),
    ])
    stats.value = {
      bookmarks: (bm.data as unknown[]).length,
      folders: (tree.data as unknown[]).length,
      dead: (bm.data as { is_dead: number }[]).filter((b) => b.is_dead).length,
    }
  } catch {
    // backend may not be running during skeleton phase
  }
})
</script>

<template>
  <div class="workspace">
    <h2>工作台</h2>
    <el-row :gutter="16">
      <el-col :span="8">
        <el-card shadow="hover">
          <div class="stat-label">资源总数</div>
          <div class="stat-value">{{ stats.bookmarks }}</div>
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="hover">
          <div class="stat-label">文件夹数</div>
          <div class="stat-value">{{ stats.folders }}</div>
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="hover">
          <div class="stat-label">失效链接</div>
          <div class="stat-value">{{ stats.dead }}</div>
        </el-card>
      </el-col>
    </el-row>
    <el-card shadow="never" class="recent">
      <template #header>最新变化</template>
      <el-empty description="暂无变化记录（D2 接入同步后展示）" />
    </el-card>
  </div>
</template>

<style scoped>
.stat-label {
  color: #909399;
  font-size: 13px;
}
.stat-value {
  font-size: 28px;
  font-weight: 600;
  margin-top: 8px;
}
.recent {
  margin-top: 16px;
}
</style>