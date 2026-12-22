<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import {
  MoreFilled,
  Files,
  Folder,
  Rank,
  Upload,
} from '@element-plus/icons-vue'
import type { Row, RowContext } from '../views/resourceNodes'
import {
  formatRelativeTime,
  formatShortUrl,
  formatTime,
  isWebUrl,
  urlMonogram,
} from '../utils/format'

const props = defineProps<{
  rows: Row[]
  loading: boolean
  rowContext: RowContext
  sourceRevision: number | null
  acting: boolean
  keyword: string
  fullyLoaded: boolean
  allLoadedSelected: boolean
  someLoadedSelected: boolean
  selectAllHint: string
  isSelected: (key: string) => boolean
  rowClassName: (args: { row: Row }) => string
  onSelectAll: () => void
  onToggleRow: (row: Row) => void
  onRowClick: (row: Row) => void
  onRowDblclick: (row: Row) => void
  onRowDragStart: (row: Row, event: DragEvent) => void
  onRowDragEnd: () => void
  openFolder: (row: Row) => void
  openRow: (row: Row) => void
  namesOf: (row: Row) => string
  copyStructureRow: (row: Row) => void
  copyPlainFolder: (row: Row) => void
  copyPlainRow: (row: Row) => void
  onRowRemove: (row: Row) => void
  addRowToWorkspace: (row: Row) => void
  deleteRow: (row: Row) => void
  onFilterClear: () => void
  onImport: () => void
  sourceCount: number
  totalResourcesCount: number
  isSubView: boolean
  onBrowseAll: () => void
  onSearchAll: () => void
}>()
// Watch the available list width, including sidebar and window-density changes.
const table = ref<{ $el: HTMLElement }>()
const narrow = ref(false)
let observer: ResizeObserver | undefined
onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    if (entry && entry.contentRect.width > 0) narrow.value = entry.contentRect.width < 620
  })
  if (table.value) observer.observe(table.value.$el)
})
onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <el-table
    ref="table"
    class="bookmark-list"
    v-loading="props.loading"
    @keydown.enter.stop
    :data="props.rows"
    row-key="key"
    height="100%"
    :row-class-name="props.rowClassName"
    @row-click="props.onRowClick"
    @row-dblclick="props.onRowDblclick"
  >
    <el-table-column width="40" class-name="res-select-col">
      <template #header>
        <el-checkbox
          :model-value="props.allLoadedSelected"
          :indeterminate="props.someLoadedSelected"
          :disabled="!props.fullyLoaded"
          :title="props.selectAllHint"
          :aria-label="props.selectAllHint"
          @change="props.onSelectAll"
        />
      </template>
      <template #default="{ row }: { row: Row }">
        <el-checkbox
          :model-value="props.isSelected(row.key)"
          :disabled="row.kind !== 'bookmark'"
          :aria-label="`选择「${row.title}」`"
          @change="props.onToggleRow(row)"
        />
      </template>
    </el-table-column>
    <el-table-column width="30" class-name="res-handle-col">
      <template #default="{ row }: { row: Row }">
        <span
          class="res-handle"
          draggable="true"
          :title="row.context === 'workspace' ? '拖到左侧目录，或在列表中调整顺序' : '拖到左侧的我的文件夹'"
          @dragstart="props.onRowDragStart(row, $event)"
          @dragend="props.onRowDragEnd"
        >
          <el-icon><Rank /></el-icon>
        </span>
      </template>
    </el-table-column>
    <el-table-column label="书签" min-width="120">
      <template #default="{ row }: { row: Row }">
        <div v-if="row.kind === 'folder'" class="res-primary-cell">
          <el-button
            link
            class="res-title res-folder-title"
            :title="row.title"
            @click="props.openFolder(row)"
          >
            <el-icon class="res-folder-icon"><Folder /></el-icon>
            <span class="res-ellipsis">{{ row.title }}</span>
          </el-button>
          <span class="res-folder-hint">文件夹</span>
        </div>
        <div v-else class="res-primary-cell res-bookmark-cell">
          <span
            class="res-monogram"
            :style="{ '--mono-hue': urlMonogram(row.url, row.title).hue }"
            aria-hidden="true"
          >
            {{ urlMonogram(row.url, row.title).letter }}
          </span>
          <div class="res-bookmark-text">
            <el-button link class="res-title" :title="row.title" @click="props.openRow(row)">
              <span class="res-ellipsis">{{ row.title }}</span>
            </el-button>
            <a
              v-if="isWebUrl(row.url)"
              class="res-ellipsis res-url"
              :href="row.url"
              target="_blank"
              rel="noopener noreferrer"
              :title="row.url"
              @click.stop
            >
              {{ formatShortUrl(row.url) }}
            </a>
            <span v-else class="res-ellipsis res-url" :title="row.url">{{ formatShortUrl(row.url) }}</span>
            <span v-if="narrow" class="res-ellipsis res-meta" :title="formatTime(row.added_at)">
              {{ formatRelativeTime(row.added_at) }}
              <template v-if="row.context === 'all'">
                · {{ props.namesOf(row) }}{{ row.source_count > 1 ? '（重复）' : '' }}
              </template>
            </span>
          </div>
        </div>
      </template>
    </el-table-column>
    <el-table-column v-if="!narrow && props.rowContext === 'all'" label="来源" width="156">
      <template #default="{ row }: { row: Row }">
        <span class="res-source">
          <span class="res-ellipsis" :title="props.namesOf(row)">{{ props.namesOf(row) }}</span>
          <el-tag v-if="row.source_count > 1" size="small" type="warning" effect="plain">重复</el-tag>
        </span>
      </template>
    </el-table-column>
    <el-table-column
      v-if="!narrow"
      label="添加时间"
      width="108"
      class-name="res-time"
      label-class-name="res-time-col"
    >
      <template #default="{ row }: { row: Row }">
        <span :title="formatTime(row.added_at)">{{ formatRelativeTime(row.added_at) }}</span>
      </template>
    </el-table-column>
    <el-table-column label="操作" width="56" align="center" class-name="res-action-col">
      <template #default="{ row }: { row: Row }">
        <div class="res-row-actions" @click.stop @dblclick.stop>
          <el-dropdown trigger="click" placement="bottom-end" :persistent="false" :disabled="props.acting">
            <el-button
              text
              :icon="MoreFilled"
              :disabled="props.acting"
              :aria-label="`更多操作：${row.title}`"
            />
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item v-if="row.kind === 'folder'" @click="props.openFolder(row)">
                  打开文件夹
                </el-dropdown-item>
                <el-dropdown-item v-else @click="props.openRow(row)">查看详情</el-dropdown-item>
                <template v-if="row.context === 'source'">
                  <el-dropdown-item v-if="props.sourceRevision !== null" @click="props.copyStructureRow(row)">
                    保留结构和顺序复制到我的文件夹
                  </el-dropdown-item>
                  <el-dropdown-item @click="row.kind === 'folder' ? props.copyPlainFolder(row) : props.copyPlainRow(row)">
                    普通复制到我的文件夹（不保留顺序）
                  </el-dropdown-item>
                </template>
                <el-dropdown-item
                  v-if="row.context === 'workspace' && row.kind === 'bookmark'"
                  @click="props.onRowRemove(row)"
                >
                  移出文件夹
                </el-dropdown-item>
                <template v-if="row.context === 'all'">
                  <el-dropdown-item @click="props.addRowToWorkspace(row)">加入我的文件夹</el-dropdown-item>
                  <el-dropdown-item divided @click="props.deleteRow(row)">
                    <span class="res-delete">删除书签</span>
                  </el-dropdown-item>
                </template>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </template>
    </el-table-column>
    <template #empty>
      <div class="res-empty">
        <el-icon class="res-empty-art"><Files /></el-icon>
        <template v-if="props.keyword.trim()">
          <p class="res-empty-title">没有匹配的书签</p>
          <p class="res-empty-desc">
            {{
              props.isSubView
                ? '当前目录未找到匹配项，可切换到全部书签扩大检索范围'
                : '清空筛选，或换一个关键词试试'
            }}
          </p>
          <div class="res-empty-actions">
            <el-button v-if="props.isSubView" type="primary" @click="props.onSearchAll">
              在全部书签中搜索
            </el-button>
            <el-button @click="props.onFilterClear">清空筛选</el-button>
          </div>
        </template>
        <template v-else-if="props.rowContext === 'workspace' && props.sourceCount > 0">
          <p class="res-empty-title">这个文件夹还是空的</p>
          <p class="res-empty-desc">
            从全部书签拖入内容，或点击添加书签。
          </p>
          <div class="res-empty-actions">
            <el-button type="primary" @click="props.onBrowseAll">
              查看全部书签 ({{ props.totalResourcesCount }})
            </el-button>
            <el-button :icon="Upload" @click="props.onImport">导入书签</el-button>
          </div>
        </template>
        <template v-else>
          <p class="res-empty-title">这里还没有书签</p>
          <p class="res-empty-desc">从浏览器导入书签，或手动添加一条</p>
          <div class="res-empty-actions">
            <el-button type="primary" :icon="Upload" @click="props.onImport">导入书签</el-button>
          </div>
        </template>
      </div>
    </template>
  </el-table>
</template>

<style scoped>
.res-handle {
  display: inline-flex;
  color: var(--text-4);
  cursor: grab;
  opacity: 0.28;
  transition: opacity var(--motion-fast) var(--ease);
}

.res-handle:hover {
  color: var(--text-2);
}

:deep(.el-table__row:hover) .res-handle {
  opacity: 1;
}

.res-ellipsis {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.res-title {
  --el-button-text-color: var(--text);
  --el-button-hover-text-color: var(--brand);
  max-width: 100%;
  justify-content: flex-start;
  color: var(--text);
  font-weight: 500;
}

.res-title:hover {
  color: var(--brand);
}

.res-title span {
  min-width: 0;
}

.res-folder-title {
  gap: var(--space-1);
}

.res-folder-icon {
  flex: none;
  color: var(--text-3);
}

.res-folder-hint {
  color: var(--text-4);
  font-size: var(--text-12);
}

.res-url {
  color: var(--text-3);
  font-size: var(--text-12);
  line-height: 1.4;
  text-decoration: none;
}

.res-url:hover {
  color: var(--brand);
  text-decoration: underline;
}

.res-primary-cell {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
}

.res-bookmark-cell {
  gap: var(--space-3);
}

.res-monogram {
  display: grid;
  flex: none;
  width: 34px;
  height: 34px;
  place-items: center;
  border-radius: var(--radius-sm);
  background: hsla(var(--mono-hue, 16), 46%, 50%, 0.13);
  color: hsl(var(--mono-hue, 16), 48%, 38%);
  font-size: var(--text-15);
  font-weight: 600;
  user-select: none;
}

html.dark .res-monogram {
  background: hsla(var(--mono-hue, 16), 46%, 60%, 0.18);
  color: hsl(var(--mono-hue, 16), 60%, 72%);
}

.res-bookmark-text {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  min-width: 0;
  gap: 1px;
}

.res-bookmark-text .res-title {
  font-size: var(--text-14);
  height: auto;
  padding: 0;
  line-height: 1.35;
}

.bookmark-list :deep(td.el-table__cell) {
  height: 64px;
  padding-block: 0;
}

:global(.is-compact .bookmark-list td.el-table__cell) {
  height: 48px;
}

.bookmark-list :deep(.res-action-col .cell) {
  padding: 0;
}

.res-row-actions :deep(.el-button) {
  padding: 8px;
  color: var(--text-2);
}

.res-delete {
  color: var(--el-color-danger);
}

:global(.is-compact .bookmark-list td.el-table__cell:has(.res-meta)) {
  height: 68px;
}

.res-meta {
  color: var(--text-3);
  font-size: var(--text-11);
  line-height: 1.4;
}

.res-bookmark-text > * {
  max-width: 100%;
}

@media (max-width: 480px) {
  .res-monogram, .res-folder-hint { display: none; }
}

.res-source {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  color: var(--text-2);
  font-size: var(--text-12);
}

.res-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-1);
  padding: var(--space-10) var(--space-6);
  color: var(--text-3);
}

.res-empty-art {
  margin-bottom: var(--space-2);
  color: var(--text-4);
  font-size: 32px;
}

.res-empty-title {
  color: var(--text-2);
  font-family: var(--font-sans);
  font-size: var(--text-15);
  font-weight: 600;
}

.res-empty-desc {
  max-width: 440px;
  text-align: center;
  font-size: var(--text-12);
  line-height: 1.6;
}

.res-empty-actions {
  display: inline-flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--space-2);
  margin-top: var(--space-3);
}
</style>
