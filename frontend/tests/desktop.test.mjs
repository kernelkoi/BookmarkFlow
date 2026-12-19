import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { compileFunction } from 'node:vm'
import axios from 'axios'
import ts from 'typescript'
import * as vue from 'vue'

// Run the production interceptor and IPC bridge against a synthetic clock and a recording adapter.
function compile(path) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8')
  return compileFunction(ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, ['require', 'exports', 'window', 'Date'])
}
const loadDesktop = compile('../src/utils/desktop.ts')
const loadClient = compile('../src/api/client.ts')

function fixture(invoke, hostname = 'tauri.localhost') {
  let time = 0
  const clock = { now: () => time }
  const window = {
    location: { hostname },
    __TAURI_INTERNALS__: invoke && { invoke },
    setTimeout: (cb, delay) => setImmediate(() => { time += delay; cb() }),
    clearTimeout: clearImmediate,
  }
  const desktop = {}
  const client = {}
  const modules = { vue, axios: { default: axios }, '../utils/desktop': desktop }
  loadDesktop((key) => modules[key], desktop, window, clock)
  loadClient((key) => modules[key], client, window, clock)
  const sent = []
  client.http.defaults.adapter = async (config) => {
    sent.push(client.http.getUri(config))
    return { data: {}, status: 200, config }
  }
  return { desktop, http: client.http, sent, window }
}

function ready(port) {
  const api_base = `http://127.0.0.1:${port}`
  return { state: 'running', port, api_base, mcp_url: api_base + '/agent/mcp' }
}

test('web API requests stay relative', async () => {
  const { http, sent } = fixture(undefined, 'localhost')
  await http.get('/api/stats')
  assert.deepEqual(sent, ['/api/stats'])
})

test('concurrent requests wait for IPC and share a single cold start', async () => {
  let calls = 0
  const { http, sent, desktop } = fixture(async () => {
    assert.deepEqual(sent, [])
    if (++calls === 1) throw new Error('transient IPC error')
    return calls === 2 ? { state: 'starting' } : ready(41231)
  })
  await Promise.all([http.get('/api/stats'), http.get('/api/history')])
  assert.equal(calls, 3)
  assert.deepEqual(sent, ['http://127.0.0.1:41231/api/stats', 'http://127.0.0.1:41231/api/history'])
  assert.equal(desktop.desktopMcpUrl.value, 'http://127.0.0.1:41231/agent/mcp')
})

test('a stalled or absent bridge fails closed and the next request can recover', async () => {
  const { http, sent, window } = fixture()
  await assert.rejects(http.get('/api/stats'), { code: 'desktop_timeout' })
  window.__TAURI_INTERNALS__ = { invoke: () => new Promise(() => {}) }
  await assert.rejects(http.get('/api/stats'), { code: 'desktop_timeout' })
  assert.deepEqual(sent, [])
  window.__TAURI_INTERNALS__.invoke = () => ready(8001)
  await http.get('/api/stats')
  assert.deepEqual(sent, ['http://127.0.0.1:8001/api/stats'])
})

test('a restart invalidates outstanding status and never replays the write', async () => {
  const old = Promise.withResolvers()
  const started = Promise.withResolvers()
  const statuses = [old.promise, { state: 'restarting' }, ready(43434)]
  const { desktop, http, sent } = fixture((command) => {
    if (command === 'restart_backend') return { state: 'restarting' }
    started.resolve()
    return statuses.shift()
  })
  const write = http.post('/api/workspace/items')
  await started.promise
  await desktop.restartBackend()
  old.resolve(ready(8000))
  await write
  assert.deepEqual(sent, ['http://127.0.0.1:43434/api/workspace/items'])
  assert.equal(desktop.desktopMcpUrl.value, ready(43434).mcp_url)
})

test('crashed or mismatched status leaves neither API nor MCP pointed at a stale server', async () => {
  const statuses = [
    ready(8000), { state: 'crashed' }, { ...ready(8000), port: 8001 },
    { ...ready(8000), mcp_url: 'http://tauri.localhost/agent/mcp' }, ready(65536),
  ]
  const { desktop, http, sent } = fixture(() => statuses.shift())
  await http.get('/api/stats')
  while (statuses.length) {
    await assert.rejects(http.get('/api/stats'))
    assert.equal(desktop.desktopMcpUrl.value, '')
  }
  assert.deepEqual(sent, ['http://127.0.0.1:8000/api/stats'])
})
