import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { mock, test } from 'node:test'
import { compileFunction } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import {
  computeDiffLines,
  formatRelativeDate,
  formatShortUrl,
  urlMonogram,
} from '../src/utils/format.ts'

test('formatShortUrl trims protocol, www and long paths cleanly', () => {
  assert.equal(formatShortUrl('https://www.example.com/'), 'example.com')
  assert.equal(formatShortUrl('https://docs.python.org/3/library/sqlite3.html'), 'docs.python.org/3/library/sqlite3.html')
  assert.equal(formatShortUrl('not-a-url'), 'not-a-url')
})

test('urlMonogram produces deterministic letter and hue', () => {
  const first = urlMonogram('https://github.com/openai/codex')
  const second = urlMonogram('https://github.com/openai/codex')
  assert.equal(first.letter, 'G')
  assert.equal(first.hue, second.hue)
  assert.ok(first.hue >= 0 && first.hue < 360)

  const fallback = urlMonogram('javascript:void(0)', '书签')
  assert.equal(fallback.letter, '书')
})

test('computeDiffLines marks equal, added and removed lines', () => {
  const diff = computeDiffLines('line1\nold\nline3', 'line1\nnew\nline3')
  assert.deepEqual(diff, [
    { kind: 'same', text: 'line1' },
    { kind: 'del', text: 'old' },
    { kind: 'add', text: 'new' },
    { kind: 'same', text: 'line3' },
  ])
})

test('formatRelativeDate formats recent dates without throwing', () => {
  assert.equal(formatRelativeDate(null), '—')
  assert.equal(formatRelativeDate(new Date()), '刚刚')
})

class FakeApiError extends Error {
  constructor(code, detail = null) {
    super(code)
    this.code = code
    this.detail = detail
  }
}

const exportSource = readFileSync(
  new URL('../src/composables/resourceExport.ts', import.meta.url),
  'utf8',
)
const loadExport = compileFunction(
  ts.transpileModule(exportSource, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText,
  ['require', 'exports'],
)

function loadResourceExport() {
  const exports = {}
  const modules = {
    vue,
    'element-plus/es/components/message/index.mjs': { ElMessage: { success() {}, warning() {}, info() {} } },
    'element-plus/es/components/message-box/index.mjs': { ElMessageBox: { confirm: async () => {} } },
    '../api': { api: { resources: { exportHtml: async () => ({}) } } },
    '../api/client': { ApiError: FakeApiError },
    '../utils/ui': { reportError() {}, saveBlob() {} },
  }
  loadExport((name) => {
    if (!(name in modules)) throw new Error('unexpected import ' + name)
    return modules[name]
  }, exports)
  return exports
}

test('useResourceExport reports selected resource export counts and downloads file', async () => {
  const { useResourceExport } = loadResourceExport()
  const saved = []
  const notices = []
  const exp = useResourceExport({
    view: vue.shallowRef({ kind: 'all' }),
    currentFolder: vue.computed(() => null),
    currentSourceName: vue.computed(() => ''),
    sourceRevision: vue.ref(null),
    pickedItems: vue.computed(() => []),
    pickedResources: vue.computed(() => [10, 11]),
    exportHtml: async (body) => {
      assert.deepEqual(body, { scope: 'resources', resource_ids: [10, 11] })
      return {
        blob: new Blob(['<DL></DL>']),
        filename: 'picked.html',
        exportedCount: 1,
        skippedCount: 1,
        missingOriginalUrlCount: null,
      }
    },
    saveBlob: (blob, filename) => saved.push({ size: blob.size, filename }),
    notify: {
      success: (m) => notices.push(['success', m]),
      warning: (m) => notices.push(['warning', m]),
      info: (m) => notices.push(['info', m]),
    },
  })

  await exp.exportScope('resources')
  assert.deepEqual(saved, [{ size: 9, filename: 'picked.html' }])
  assert.deepEqual(notices, [
    ['warning', '已导出 1 项，跳过 1 项（所选对象已不存在），已保存为：picked.html'],
  ])
})

test('useResourceExport reports success with saved path for whole workspace', async () => {
  const { useResourceExport } = loadResourceExport()
  const saved = []
  const notices = []
  const exp = useResourceExport({
    view: vue.shallowRef({ kind: 'all' }),
    currentFolder: vue.computed(() => null),
    currentSourceName: vue.computed(() => ''),
    sourceRevision: vue.ref(null),
    pickedItems: vue.computed(() => []),
    pickedResources: vue.computed(() => []),
    exportHtml: async (body) => {
      assert.deepEqual(body, { scope: 'workspace' })
      return {
        blob: new Blob(['<DL></DL>']),
        filename: 'bookmarkflow-workspace.html',
        exportedCount: null,
        skippedCount: null,
        missingOriginalUrlCount: null,
      }
    },
    saveBlob: (blob, filename) => {
      saved.push({ size: blob.size, filename })
      return { filename, path: 'E:/exports/bookmarkflow-workspace.html' }
    },
    notify: {
      success: (m) => notices.push(['success', m]),
      warning: (m) => notices.push(['warning', m]),
      info: (m) => notices.push(['info', m]),
    },
  })

  await exp.exportScope('workspace')
  assert.deepEqual(saved, [{ size: 9, filename: 'bookmarkflow-workspace.html' }])
  assert.deepEqual(notices, [
    ['success', '我的文件夹已导出，已保存到：E:/exports/bookmarkflow-workspace.html'],
  ])
})

test('useResourceExport handles 409 source_fields_unknown retry and cancel cleanly', async () => {
  const { useResourceExport } = loadResourceExport()
  const calls = []
  const saved = []
  const notices = []
  const reported = mock.fn()

  const exp = useResourceExport({
    view: vue.shallowRef({ kind: 'source', sourceId: 3, folderId: null }),
    currentFolder: vue.computed(() => null),
    currentSourceName: vue.computed(() => 'Chrome'),
    sourceRevision: vue.ref(null),
    pickedItems: vue.computed(() => []),
    pickedResources: vue.computed(() => []),
    exportHtml: async (body) => {
      calls.push({ ...body })
      if (!body.allow_incomplete) {
        throw new FakeApiError('source_fields_unknown', { missing_url_count: 2 })
      }
      return {
        blob: new Blob(['ok']),
        filename: null,
        exportedCount: null,
        skippedCount: null,
        missingOriginalUrlCount: 2,
      }
    },
    saveBlob: (_blob, filename) => saved.push(filename),
    confirmDegraded: async () => true,
    notify: {
      success: (m) => notices.push(['success', m]),
      warning: (m) => notices.push(['warning', m]),
      info: (m) => notices.push(['info', m]),
    },
    reportError: reported,
  })

  await exp.exportScope('source')
  assert.equal(calls.length, 2)
  assert.equal(calls[1].allow_incomplete, true)
  assert.deepEqual(saved, ['bookmarkflow-Chrome.html'])
  assert.deepEqual(notices, [
    ['info', '导出完成；其中 2 条使用了资源当前地址，已保存为：bookmarkflow-Chrome.html'],
  ])
  assert.equal(reported.mock.callCount(), 0)

  const cancelled = useResourceExport({
    view: vue.shallowRef({ kind: 'source', sourceId: 3, folderId: null }),
    currentFolder: vue.computed(() => null),
    currentSourceName: vue.computed(() => 'Chrome'),
    sourceRevision: vue.ref(null),
    pickedItems: vue.computed(() => []),
    pickedResources: vue.computed(() => []),
    exportHtml: async () => {
      throw new FakeApiError('source_fields_unknown', { missing_url_count: 1 })
    },
    confirmDegraded: async () => false,
    reportError: reported,
  })
  await cancelled.exportScope('source')
  assert.equal(reported.mock.callCount(), 0)
})
