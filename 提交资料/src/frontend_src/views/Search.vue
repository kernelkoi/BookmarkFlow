<script setup lang="ts">
import { ref } from 'vue'
import { api } from '../api'

interface Hit {
  id: number
  title: string
  url: string
  folder: string | null
  content: string
  snippet: string
}

const keyword = ref('')
const semantic = ref(false)
const loading = ref(false)
const error = ref('')
const hits = ref<Hit[]>([])
const keywordHits = ref(0)
const semanticHits = ref(0)

async function search() {
  if (!keyword.value.trim()) return
  loading.value = true
  error.value = ''
  hits.value = []
  try {
    if (semantic.value) {
      const res = await api.post('/search/hybrid', { query: keyword.value, top_k: 20 })
      const r = res.data
      if (r.ok) {
        hits.value = r.results
        keywordHits.value = r.keyword_hits
        semanticHits.value = r.semantic_hits
      } else {
        error.value = r.error || 'semantic search unavailable'
      }
    } else {
      const res = await api.get('/search', { params: { q: keyword.value } })
      hits.value = res.data as unknown as Hit[]
      keywordHits.value = res.data.length
      semanticHits.value = 0
    }
  } catch {
    error.value = 'search failed'
  } finally {
    loading.value = false
  }
}

function open(h: Hit) {
  window.open(h.url, '_blank')
}
</script>

<template>
  <div class="search-page">
    <div class="search-bar">
      <el-input
        v-model="keyword"
        placeholder="搜索书签：标题、URL 或已提取的正文内容"
        size="large"
        clearable
        @keyup.enter="search"
      >
        <template #prepend>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>
      <el-checkbox v-model="semantic">混合检索（关键词 + 语义）</el-checkbox>
      <el-button type="primary" :loading="loading" @click="search">搜索</el-button>
    </div>

    <div v-if="error" class="error">{{ error }}</div>

    <div v-if="hits.length" class="meta">
      关键词命中 {{ keywordHits }} 条{{ semanticHits ? `，语义命中 ${semanticHits} 条` : '' }}
    </div>

    <div v-loading="loading" class="hit-list">
      <el-card v-for="h in hits" :key="h.id" class="hit" shadow="hover" @click="open(h)">
        <div class="hit-head">
          <span class="title">{{ h.title || h.url }}</span>
          <el-tag v-if="h.folder" size="small" type="info">{{ h.folder }}</el-tag>
          <el-tag v-else size="small" type="warning">未分类</el-tag>
        </div>
        <div class="url">{{ h.url }}</div>
        <div v-if="h.snippet" class="snippet" v-html="h.snippet"></div>
        <div v-else-if="h.content" class="snippet">{{ h.content.slice(0, 160) }}</div>
      </el-card>
      <el-empty v-if="!loading && hits.length === 0 && keyword" description="没有匹配的书签" />
    </div>
  </div>
</template>

<style scoped>
.search-page {
  max-width: 860px;
  margin: 0 auto;
}
.search-bar {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-bottom: 16px;
}
.search-bar .el-input {
  flex: 1;
}
.meta {
  color: #909399;
  font-size: 13px;
  margin-bottom: 12px;
}
.hit {
  margin-bottom: 12px;
  cursor: pointer;
}
.hit-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.title {
  font-weight: 600;
  font-size: 15px;
}
.url {
  color: #409eff;
  font-size: 13px;
  margin: 4px 0;
  word-break: break-all;
}
.snippet {
  color: #606266;
  font-size: 13px;
  line-height: 1.5;
}
.error {
  color: #f56c6c;
  margin-bottom: 12px;
}
</style>