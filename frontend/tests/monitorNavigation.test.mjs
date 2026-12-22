import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { mock, test } from 'node:test'
import { compileFunction } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'

function setupView(file, modules) {
  const src = readFileSync(new URL('../src/' + file, import.meta.url), 'utf8')
  const script = compileScript(parse(src).descriptor, { id: 'monitor-navigation' })
  const load = compileFunction(ts.transpileModule(script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, ['require', 'exports'])
  const exports = {}
  const dependencies = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
    '../utils/ui': { reportError(error) { throw error } },
    ...modules,
  }
  load((name) => dependencies[name] ?? {}, exports)
  return exports.default.setup({}, { expose() {}, emit() {} })
}

test('monitor details are opt-in and stale responses cannot reopen a task', async () => {
  const route = vue.reactive({ query: {} })
  const task = { id: 7, name: 'sample', failures: 0 }
  let finish
  const events = mock.fn(() => new Promise(resolve => { finish = resolve }))
  const insights = {
    listMonitors: async () => [task],
    schedulerStatus: async () => ({}),
    listMonitorEvents: events,
    listMonitorRuns: async () => [],
  }
  const state = setupView('views/MonitorsView.vue', {
    '../api': { api: { insights } },
    '../composables/insights': { useInsightsStatus: () => ({ ensureInsightsStatus: async () => true }) },
    '../composables/sidebar': { monitorCount: vue.ref(0) },
    'vue-router': {
      useRoute: () => route,
      useRouter: () => ({ push(location) { route.query = { taskId: String(location.query.taskId) } } }),
    },
  })
  await state.loadAll()
  assert.equal(state.selectedTask.value, null)
  assert.equal(events.mock.callCount(), 0)
  state.selectTask(task)
  await vue.nextTick()
  assert.equal(state.selectedTask.value.id, 7)
  assert.equal(events.mock.callCount(), 1)
  route.query = { tab: 'updates' }
  await vue.nextTick()
  finish([{ id: 13 }])
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(state.selectedTask.value, null)
  assert.deepEqual(state.taskEvents.value, [])
  assert.equal(state.detailLoading.value, false)
})

test('unread messages stay visible in detail until the user returns to the list', async () => {
  const notice = { id: 3, is_read: false }
  const insights = {
    listNotifications: async () => ({ items: [notice], total: 1, unread_count: 1 }),
    markNotificationRead: async () => ({ ...notice, is_read: true }),
  }
  const state = setupView('components/MonitorUpdatesPanel.vue', {
    '../api': { api: { insights } },
    '../composables/notifications': { useUnreadNotifications: () => ({ setUnreadCount() {} }) },
  })
  state.readFilter.value = 'unread'
  await state.loadAll()
  assert.equal(state.selectedItem.value, null)
  await state.selectNotification(notice)
  assert.equal(state.selectedItem.value.is_read, true)
  state.backToList()
  assert.equal(state.selectedItem.value, null)
  assert.equal(state.items.value.length, 0)
  assert.equal(state.total.value, 0)
})
