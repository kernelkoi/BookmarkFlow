<script setup lang="ts">
import { ref, watch } from 'vue'
import { useInsightsStatus } from '../composables/insights'
import { CopyDocument, Link, Plus } from '@element-plus/icons-vue'
import type { ResourceDetail } from '../api/types'
import { formatTime, formatShortUrl, urlMonogram } from '../utils/format'
import InsightsPanel from './InsightsPanel.vue'

const props = defineProps<{
  detail: ResourceDetail | null
  title: string
  url: string
  dirty: boolean
  pending: 'save' | 'copy' | null
  webUrl: boolean
  folderPaths: string[]
}>()

const { insightsEnabled } = useInsightsStatus()
const sections = { info: '基本信息', insights: '网页洞察', monitor: '网站监控' }
const section = ref<keyof typeof sections>('info')
watch(() => props.detail?.id, () => { section.value = 'info' })
watch(insightsEnabled, enabled => { if (!enabled) section.value = 'info' })

const emit = defineEmits<{
  'update:title': [value: string]
  'update:url': [value: string]
  save: []
  enter: [event: KeyboardEvent]
  addToWorkspace: []
  openPage: []
  copyLink: []
}>()
</script>

<template>
  <template v-if="detail">
    <div class="drawer-summary">
      <span aria-hidden="true" class="drawer-mark" :style="{ '--hue': urlMonogram(detail.url, detail.title).hue }">
        {{ urlMonogram(detail.url, detail.title).letter }}
      </span>
      <div class="drawer-identity">
        <strong :title="detail.title">{{ detail.title || detail.url }}</strong>
        <span :title="detail.url">{{ formatShortUrl(detail.url) }}</span>
      </div>
    </div>
    <div class="drawer-actions">
      <el-button type="primary" size="small" :icon="Plus" :disabled="pending !== null" @click="emit('addToWorkspace')">
        加入文件夹
      </el-button>
      <el-button size="small" :icon="Link" :disabled="!webUrl" @click="emit('openPage')">打开网页</el-button>
      <el-button size="small" :icon="CopyDocument" @click="emit('copyLink')">复制链接</el-button>
    </div>
    <div v-if="insightsEnabled" class="drawer-switch" role="group" aria-label="详情栏目">
      <button
        v-for="(label, key) in sections"
        :key="key"
        type="button"
        :aria-pressed="section === key"
        @click="section = key"
      >
        {{ label }}
      </button>
    </div>

    <div v-show="section === 'info'">
      <el-form label-position="top" class="drawer-form" @submit.prevent="emit('save')">
        <el-form-item label="标题">
          <el-input
            :model-value="title"
            @update:model-value="(v: string) => emit('update:title', v)"
            @keyup.enter="emit('enter', $event)"
          />
        </el-form-item>
        <el-form-item label="地址">
          <el-input
            :model-value="url"
            class="drawer-url-input"
            @update:model-value="(v: string) => emit('update:url', v)"
            @keyup.enter="emit('enter', $event)"
          />
        </el-form-item>
        <div v-if="dirty" class="drawer-save">
          <el-button
            type="primary"
            size="small"
            :loading="pending === 'save'"
            :disabled="pending === 'copy'"
            @click="emit('save')"
          >
            保存修改
          </el-button>
        </div>
      </el-form>

      <div class="drawer-block">
        <div class="drawer-section">来源目录 ({{ detail.occurrences.length }})</div>
        <div v-if="!detail.occurrences.length" class="drawer-muted">不在任何来源里</div>
        <div v-for="(occ, index) in detail.occurrences" :key="index" class="occ">
          <div class="occ-head">
            <span class="occ-source" :title="occ.source_name">{{ occ.source_name }}</span>
            <span class="occ-path" :title="occ.folder_path">{{ occ.folder_path || '—' }}</span>
            <span class="occ-time">{{ formatTime(occ.added_at) }}</span>
          </div>
          <div
            v-if="occ.original_title && occ.original_title !== detail.title"
            class="occ-original"
            :title="occ.original_title"
          >
            原始标题：{{ occ.original_title }}
          </div>
        </div>

        <div class="drawer-section">我的文件夹</div>
        <div class="drawer-paths">
          <span v-for="path in folderPaths" :key="path" class="drawer-path-chip">{{ path }}</span>
          <span v-if="!folderPaths.length" class="drawer-muted">尚未归入文件夹</span>
        </div>
      </div>

    </div>
    <InsightsPanel
      v-if="insightsEnabled && section !== 'info'"
      :key="detail.url"
      :section="section"
      :resource-id="detail.id"
      :url="detail.url"
      :title="detail.title"
    />
  </template>
</template>

<style scoped>
.drawer-form :deep(.el-form-item) {
  margin-bottom: var(--space-3);
}

.drawer-form :deep(.el-form-item__label) {
  padding-bottom: 4px;
  font-size: var(--text-12);
  line-height: 1.3;
}

.drawer-url-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-size: var(--text-12);
}

.drawer-save {
  display: flex;
  justify-content: flex-end;
  margin-bottom: var(--space-3);
}

.drawer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-top: var(--space-2);
  padding-bottom: var(--space-4);
  margin-bottom: var(--space-2);
}

.drawer-actions .el-button {
  margin-left: 0;
}

.drawer-summary {
  display: flex;
  gap: var(--space-3);
  align-items: center;
  margin-bottom: var(--space-4);
}

.drawer-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 42px;
  height: 42px;
  border-radius: var(--radius-md);
  background: hsla(var(--hue), 60%, 50%, 0.15);
  color: hsl(var(--hue), 48%, 36%);
  font-weight: 600;
  font-size: var(--text-18);
}

html.dark .drawer-mark { color: hsl(var(--hue), 60%, 72%); }

.drawer-identity {
  min-width: 0;
  font-size: var(--text-15);
}

.drawer-identity > * {
  display: block;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.drawer-identity span {
  margin-top: 3px;
  color: var(--text-3);
  font-size: var(--text-12);
}

.drawer-switch {
  display: flex;
  gap: var(--space-4);
  margin-bottom: var(--space-4);
  border-bottom: 1px solid var(--border);
}

.drawer-switch button {
  padding: 12px 0;
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  color: var(--text-2);
  font: inherit;
  cursor: pointer;
}

.drawer-switch button[aria-pressed="true"] {
  border-bottom-color: currentColor;
  color: var(--brand);
  font-weight: 600;
}

.drawer-block {
  padding-top: var(--space-1);
}

.drawer-section {
  margin: var(--space-4) 0 var(--space-2);
  color: var(--text-2);
  font-size: var(--text-12);
  font-weight: 600;
}

.drawer-muted {
  color: var(--text-3);
  font-size: var(--text-12);
}

.drawer-paths {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
}

.drawer-path-chip {
  overflow-wrap: anywhere;
  padding: 2px 8px;
  border-radius: var(--radius-xs);
  background: var(--bg-subtle);
  color: var(--text-2);
  font-size: var(--text-12);
}

.occ {
  padding: var(--space-2) var(--space-3);
  margin-bottom: var(--space-1);
  border-radius: var(--radius-sm);
  background: var(--bg);
}

.occ-head {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  min-width: 0;
}

.occ-source {
  flex: none;
  max-width: 110px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: var(--text-12);
  font-weight: 500;
}

.occ-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-3);
  font-size: var(--text-11);
}

.occ-time {
  flex: none;
  color: var(--text-3);
  font-size: var(--text-11);
  font-variant-numeric: tabular-nums;
}

.occ-original {
  margin-top: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-3);
  font-size: var(--text-11);
}
</style>
