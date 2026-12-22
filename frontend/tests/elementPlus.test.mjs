import assert from 'node:assert/strict'
import { globSync, readFileSync } from 'node:fs'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { resolveConfig } from 'vite'
import { camelize, capitalize, createApp } from 'vue'
import { compileScript, compileTemplate, parse } from 'vue/compiler-sfc'
import { installElementPlus } from '../src/elementPlus.ts'
import config from '../vite.config.ts'

const src = fileURLToPath(new URL('../src/', import.meta.url))
const entry = readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8')
const styles = new Set(Array.from(
  entry.matchAll(/import ['"]element-plus\/es\/components\/([\w-]+)\/style\/css['"]/g),
  ([, name]) => name,
))

test('service imports resolve to the component entry without the full installer', async () => {
  const build = await resolveConfig({
    ...config, root: fileURLToPath(new URL('../', import.meta.url)), configFile: false, envFile: false,
  }, 'build')
  const resolve = build.createResolver()
  const components = await resolve('element-plus/es/components/index.mjs')
  assert.ok(components)
  assert.equal(await resolve('element-plus'), components)
  assert.ok(await resolve('element-plus/es/locale/lang/zh-cn'))
  assert.doesNotMatch(entry, /element-plus\/dist\/index\.css|import \* as \w+ from ['"]@element-plus\/icons-vue/)
})

test('lazy views resolve their global components, directives and styles', () => {
  const app = createApp({}).use(installElementPlus)
  const files = globSync('**/*.vue', { cwd: src })
  assert.ok(files.length)
  for (const filename of files) {
    const { descriptor } = parse(readFileSync(src + filename, 'utf8'), { filename })
    const { bindings } = compileScript(descriptor, { id: filename })
    // The compiler excludes locally imported components and icons from this list.
    const { ast, errors } = compileTemplate({
      filename, id: filename, source: descriptor.template.content,
      compilerOptions: { bindingMetadata: bindings },
    })
    assert.deepEqual(errors, [], filename)
    for (const tag of ast.components) {
      const name = capitalize(camelize(tag))
      if (name === 'RouterLink' || name === 'RouterView') continue
      assert.ok(app.component(name), `${filename}: unresolved ${tag}`)
      assert.ok(styles.has(tag.slice(3)), `${filename}: missing style for ${tag}`)
    }
    for (const directive of ast.directives) {
      assert.ok(app.directive(directive), `${filename}: unresolved v-${directive}`)
    }
  }
})

test('loading and message services register global methods and styles', () => {
  const app = createApp({}).use(installElementPlus)
  for (const name of ['$loading', '$message', '$confirm', '$prompt']) {
    assert.equal(typeof app.config.globalProperties[name], 'function', name)
  }
  for (const style of ['loading', 'message', 'message-box']) assert.ok(styles.has(style), style)
})

test('source files avoid runtime barrel imports from element-plus root', () => {
  const files = globSync('**/*.{ts,vue}', { cwd: src })
  assert.ok(files.length)
  const runtimeRootImport =
    /^\s*import\s+(?!type\b)(?:\{[^}]*\}|\*\s+as\s+\w+|\w+(?:\s*,\s*\{[^}]*\})?)\s+from\s+['"]element-plus['"]/m
  for (const filename of files) {
    const content = readFileSync(src + filename, 'utf8')
    assert.doesNotMatch(content, runtimeRootImport, `${filename}: use element-plus subpath import`)
  }
})
