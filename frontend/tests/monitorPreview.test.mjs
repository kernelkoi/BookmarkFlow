import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { mock, test } from 'node:test'
import { compileFunction } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

const sfc = readFileSync(new URL('../src/components/MonitorFormDialog.vue', import.meta.url), 'utf8')
const script = compileScript(parse(sfc).descriptor, { id: 'monitor-form' })
const load = compileFunction(ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, ['require', 'exports'])

class ApiError extends Error {}
async function dialog(previewMonitor, editingTask = null) {
  const props = vue.reactive({ modelValue: false, editingTask })
  const insights = { previewMonitor: mock.fn(previewMonitor), createMonitor: mock.fn() }
  const modules = {
    vue, '../api/client': { ApiError },
    '../api': { api: { resources: { list: async () => ({ items: [] }) }, insights } },
    'element-plus/es/components/message/index.mjs': { ElMessage: { warning() {}, success() {} } },
    '../utils/ui': { reportError(error) { throw error } },
  }
  const exports = {}
  const emit = mock.fn()
  load((name) => modules[name] ?? {}, exports)
  const state = exports.default.setup(props, { emit, expose() {} })
  props.modelValue = true
  await vue.nextTick()
  return { state, props, insights, emit }
}

test('preview normalizes the target and sends only the active rule, never a grant', async () => {
  const { state, insights, emit } = await dialog(async () => {
    throw Object.assign(new ApiError(), { code: 'url_not_allowed' })
  })
  Object.assign(state.form, { url: 'example.com/news?utm_source=test#x', mode: 'selector', selector: ' main ' })
  await state.runPreview()
  assert.deepEqual(insights.previewMonitor.mock.calls[0].arguments[0], {
    url: 'https://example.com/news', mode: 'selector', config: { selector: 'main' }, keyword: '',
  })
  assert.equal(state.needsGrant.value, true)
  assert.equal(emit.mock.callCount(), 0)
  state.authorize()
  assert.deepEqual(emit.mock.calls[0].arguments, ['authorize', 'https://example.com/news'])
  assert.equal(insights.createMonitor.mock.callCount(), 0)
})

test('duplicate clicks, a changed rule and a late error cannot replace the latest preview', async () => {
  const first = Promise.withResolvers()
  const second = Promise.withResolvers()
  const queue = [first, second]
  const { state, insights } = await dialog(() => queue.shift().promise)
  Object.assign(state.form, { url: 'https://example.com/', mode: 'keyword', keyword: 'one' })
  const stale = state.runPreview()
  await state.runPreview()
  await state.submit()
  assert.equal(insights.previewMonitor.mock.callCount(), 1)
  assert.equal(insights.createMonitor.mock.callCount(), 0)
  state.form.keyword = 'two'
  const current = state.runPreview()
  first.reject(new ApiError('stale'))
  await stale
  assert.equal(state.previewing.value, true)
  assert.equal(state.previewError.value, '')
  second.resolve({ sample: 'two' })
  await current
  assert.equal(state.preview.value.sample, 'two')
  state.form.keyword = 'third'
  assert.equal(state.preview.value, null)
})

test('creating from a bookmark pins the URL seen during preview even after another search', async () => {
  const { state, insights } = await dialog(async () => ({ sample: 'preview' }))
  const url = 'https://example.com/item'
  state.targetSource.value = 'bookmark'
  state.resourceOptions.value = [{ id: 8, url }]
  state.form.resource_id = 8
  state.selectBookmark(8)
  await state.runPreview()
  state.resourceOptions.value = [{ id: 8, url: 'https://example.com/moved' }]
  await state.submit()
  for (const op of [insights.previewMonitor, insights.createMonitor]) {
    assert.equal(op.mock.callCount(), 1)
    assert.equal(op.mock.calls[0].arguments[0].url, url)
    assert.equal(op.mock.calls[0].arguments[0].resource_id, 8)
  }
})

test('editing targets the bookmark and closing invalidates its pending preview', async () => {
  const pending = Promise.withResolvers()
  const { state, props, insights } = await dialog(() => pending.promise, {
    resource_id: 8, mode: 'json_api', config: { json_path: 'items[0]' }, keyword: '',
    url: 'https://example.com/news',
  })
  const read = state.runPreview()
  assert.deepEqual(insights.previewMonitor.mock.calls[0].arguments[0], {
    resource_id: 8, url: 'https://example.com/news', mode: 'json_api', config: { json_path: 'items[0]' }, keyword: '',
  })
  props.modelValue = false
  pending.resolve({ sample: 'old' })
  await read
  assert.equal(state.preview.value, null)
  assert.equal(state.previewing.value, false)
})
