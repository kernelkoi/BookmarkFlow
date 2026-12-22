import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { mock, test } from 'node:test'
import { compileFunction } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

// Execute the real SFC setup with deterministic API delays, without a DOM or network.
const source = readFileSync(new URL('../src/components/ResourceDrawer.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source).descriptor, { id: 'drawer' })
const load = compileFunction(ts.transpileModule(script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, ['require', 'exports'])
const resource = (id) => ({ id, title: 'page ' + id, url: 'https://example.com/' + id, workspace_folder_ids: [] })
const target = { id: 0, name: '未整理' }

async function drawer() {
  const api = {
    resources: { get: async (id) => resource(id), update: mock.fn() },
    workspace: { tree: async () => [], copy: mock.fn(async () => ({})) },
  }
  const invalidate = mock.fn()
  const reportError = mock.fn()
  const modules = {
    vue, '../api': { api }, '../utils/ui': { reportError },
    '../composables/history': { useHistory: () => ({ invalidate }) },
    '../utils/format': { formatCopyResult: () => 'copied' },
    'element-plus/es/components/message/index.mjs': { ElMessage: { success() {} } },
  }
  const exports = {}
  load((name) => modules[name] ?? {}, exports)
  const state = exports.default.setup({}, { expose() {} })
  state.pickerRef.value = { open: async () => target }
  await state.open(1)
  return { state, api, invalidate, reportError }
}

test('a late save invalidates the list but cannot replace another open resource', async () => {
  const { state, api, invalidate } = await drawer()
  const update = Promise.withResolvers()
  api.resources.update = () => update.promise
  state.form.title = 'edited'
  const write = state.save()
  await state.open(2)
  state.form.title = 'draft on second page'
  update.resolve({ ...resource(1), title: 'edited' })
  await write
  assert.equal(state.detail.value.id, 2)
  assert.equal(state.form.title, 'draft on second page')
  assert.equal(invalidate.mock.callCount(), 1)
})

test('saving twice submits once, preserving edits since submission', async () => {
  const { state, api } = await drawer()
  const update = Promise.withResolvers()
  api.resources.update = mock.fn(() => update.promise)
  state.form.title = 'submitted'
  const write = state.save()
  state.form.title = 'next draft'
  await state.save()
  update.resolve({ ...resource(1), title: 'submitted' })
  await write
  assert.equal(api.resources.update.mock.callCount(), 1)
  assert.equal(state.detail.value.title, 'submitted')
  assert.equal(state.form.title, 'next draft')
  assert.equal(state.dirty.value, true)
})

test('a superseded directory picker cannot start a copy', async () => {
  const { state, api } = await drawer()
  const choice = Promise.withResolvers()
  state.pickerRef.value.open = () => choice.promise
  const add = state.addToWorkspace()
  await state.open(2)
  choice.resolve(target)
  await add
  assert.equal(api.workspace.copy.mock.callCount(), 0)
  assert.equal(state.detail.value.id, 2)
})

test('copy updates membership once without losing unsaved fields', async () => {
  const { state, api } = await drawer()
  state.form.title = 'draft'
  api.resources.get = async () => ({ ...resource(1), workspace_folder_ids: [0] })
  await Promise.all([state.addToWorkspace(), state.addToWorkspace()])
  assert.equal(api.workspace.copy.mock.callCount(), 1)
  assert.deepEqual(state.folderPaths.value, ['未整理'])
  assert.equal(state.form.title, 'draft')
  assert.equal(state.dirty.value, true)
})

test('a committed copy invalidates the list even if reloading the drawer fails', async () => {
  const { state, api, invalidate, reportError } = await drawer()
  state.form.title = 'draft'
  api.resources.get = async () => { throw new Error('reload failed') }
  await state.addToWorkspace()
  assert.equal(invalidate.mock.callCount(), 1)
  assert.equal(reportError.mock.callCount(), 1)
  assert.equal(state.form.title, 'draft')
})

test('an earlier copy refresh cannot overwrite another resource or unlock its save', async () => {
  const { state, api } = await drawer()
  const reload = Promise.withResolvers()
  const started = Promise.withResolvers()
  api.resources.get = async (id) => {
    if (id !== 1) return resource(id)
    started.resolve()
    return reload.promise
  }
  const copy = state.addToWorkspace()
  await started.promise
  await state.open(2)
  state.form.title = 'edit on page 2'
  const update = Promise.withResolvers()
  api.resources.update = mock.fn(() => update.promise)
  const write = state.save()
  reload.resolve({ ...resource(1), workspace_folder_ids: [0] })
  await copy
  assert.equal(state.detail.value.id, 2)
  assert.equal(state.form.title, 'edit on page 2')
  const duplicate = state.save()
  update.resolve({ ...resource(2), title: 'edit on page 2' })
  await Promise.all([write, duplicate])
  assert.equal(api.resources.update.mock.callCount(), 1)
  assert.equal(state.dirty.value, false)
})

test('failed save retains edits for retry without claiming a write', async () => {
  const { state, api, invalidate, reportError } = await drawer()
  state.form.title = 'draft'
  api.resources.update = async () => { throw new Error('failed save') }
  await state.save()
  assert.equal(invalidate.mock.callCount(), 0)
  assert.equal(reportError.mock.callCount(), 1)
  assert.equal(state.form.title, 'draft')
  assert.equal(state.dirty.value, true)
  api.resources.update = async (id, body) => ({ ...resource(id), ...body })
  await state.save()
  assert.equal(state.detail.value.title, 'draft')
  assert.equal(state.dirty.value, false)
  assert.equal(invalidate.mock.callCount(), 1)
})
