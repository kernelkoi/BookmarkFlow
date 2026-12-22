import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { compileFunction } from 'node:vm'
import ts from 'typescript'
import * as vue from 'vue'

const source = readFileSync(new URL('../src/composables/insights.ts', import.meta.url), 'utf8')
const load = compileFunction(
  ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText,
  ['require', 'exports'],
)

function createInsightsModule(defaultFetcher) {
  const exports = {}
  const modules = {
    vue,
    '../api': { api: { insights: { status: defaultFetcher } } },
  }
  load((name) => {
    if (!(name in modules)) throw new Error('unexpected import ' + name)
    return modules[name]
  }, exports)
  return exports
}

test('concurrent ensureInsightsStatus calls share one fetch and cache state', async () => {
  let calls = 0
  let resolveFetch
  const fetcher = () => {
    calls += 1
    return new Promise((resolve) => {
      resolveFetch = resolve
    })
  }
  const { useInsightsStatus, resetInsightsStatus } = createInsightsModule(fetcher)
  resetInsightsStatus()

  const first = useInsightsStatus()
  const second = useInsightsStatus()

  const p1 = first.ensureInsightsStatus()
  const p2 = second.ensureInsightsStatus()
  assert.equal(calls, 1)

  resolveFetch({ enabled: true, schema_version: 4 })
  const [r1, r2] = await Promise.all([p1, p2])
  assert.equal(r1, true)
  assert.equal(r2, true)
  assert.equal(first.insightsEnabled.value, true)
  assert.equal(second.schemaVersion.value, 4)

  const r3 = await second.ensureInsightsStatus()
  assert.equal(r3, true)
  assert.equal(calls, 1)
})

test('failed insights status falls back to false and supports forced refresh', async () => {
  let calls = 0
  const { useInsightsStatus, resetInsightsStatus } = createInsightsModule(() => {
    calls += 1
    return Promise.reject(new Error('offline'))
  })
  resetInsightsStatus()

  const state = useInsightsStatus()
  assert.equal(await state.ensureInsightsStatus(), false)
  assert.equal(state.insightsEnabled.value, false)
  assert.equal(state.schemaVersion.value, null)
  assert.equal(calls, 1)

  const recovering = useInsightsStatus(async () => {
    calls += 1
    return { enabled: true, schema_version: 4 }
  })
  assert.equal(await recovering.ensureInsightsStatus(true), true)
  assert.equal(recovering.insightsEnabled.value, true)
  assert.equal(recovering.schemaVersion.value, 4)
  assert.equal(calls, 2)
})
