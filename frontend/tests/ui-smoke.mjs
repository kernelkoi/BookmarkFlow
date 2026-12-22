// Run only through tests/ui_smoke.py against the temporary app it creates.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFile } from 'node:fs/promises'

const origin = process.env.BOOKMARKFLOW_UI_TEST_ORIGIN
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/)
const { chromium } = createRequire(import.meta.url)('playwright')
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const page = await browser.newPage({ viewport: { width: 1440, height: 920 }, serviceWorkers: 'block' })
page.setDefaultTimeout(8000)
const errors = []
page.on('pageerror', error => errors.push(error.message))
await page.route('**/*', route => new URL(route.request().url()).origin === origin
  ? route.continue() : route.abort())
const button = name => page.getByRole('button', { name, exact: true })
const tree = key => page.locator(`[data-node-key="${key}"]`)
const title = text => page.locator(`.res-title[title="${text}"]`)
const basket = page.locator('.res-basket')
const visible = locator => locator.waitFor({ state: 'visible' })
const hidden = locator => locator.waitFor({ state: 'hidden' })
const html = (prefix, count) => Buffer.from('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>' +
  Array.from({ length: count }, (_, i) =>
    `<DT><A HREF="https://example.com/${prefix}/${i}">${prefix}-${i}</A>`).join('') + '</DL>')
const file = (name, buffer) => ({ name, mimeType: 'text/html', buffer })
async function upload(buffer) {
  const response = await page.request.post(origin + '/api/sources/import-html', {
    multipart: { files: file('pages.html', buffer) },
  })
  assert.equal(response.status(), 200)
  const [result] = (await response.json()).reports
  assert.equal(result.ok, true)
  return result.source_id
}

try {
  await page.goto(origin + '/')
  await visible(page.locator('.welcome'))
  assert.equal(await page.getByRole('link', { name: '网站监控' }).count(), 0)
  await button('折叠侧边栏').click()
  await page.reload()
  await button('展开侧边栏').click()
  await button('导入 HTML').click()
  await page.locator('.el-dialog:visible input[type=file]').waitFor({ state: 'attached' })
  await page.keyboard.press('Escape')
  await hidden(page.locator('.el-dialog:visible'))
  console.log('PASS welcome, v3 sidebar, persisted collapse and HTML import entry')

  const source = await upload(html('old', 201))
  await page.goto(origin + '/resources?source=' + source)
  await visible(title('old-0'))
  await page.locator('.el-table__row .el-checkbox').first().click()
  await visible(basket)
  await button('导出').click()
  const download = page.waitForEvent('download')
  await page.getByText('所选书签（1）').click()
  const exported = await readFile(await (await download).path(), 'utf8')
  assert.ok(exported.includes('old-0') && !exported.includes('old-1'))
  await visible(page.getByText('已导出 1 项'))
  assert.equal(await upload(html('fresh', 1)), source)
  const conflict = page.waitForResponse(r => r.status() === 409 && r.url().includes('/children?'))
  await button('加载更多').click()
  assert.equal(new URL((await conflict).url()).searchParams.get('expected_revision'), '1')
  await visible(title('fresh-0'))
  await hidden(title('old-0'))
  await hidden(basket)
  await hidden(button('加载更多'))
  console.log('PASS selected download, revision conflict, stale selection cleanup')

  await title('fresh-0').click()
  const input = page.locator('.el-drawer input').first()
  await input.fill('submitted')
  const gate = Promise.withResolvers()
  const received = Promise.withResolvers()
  await page.route('**/api/resources/*', async route => {
    if (route.request().method() !== 'PATCH') return route.fallback()
    const response = await route.fetch()
    received.resolve()
    await gate.promise
    await route.fulfill({ response })
  })
  await button('保存修改').click()
  await received.promise
  await input.fill('next draft')
  gate.resolve()
  await visible(page.getByText('已保存', { exact: true }))
  assert.equal(await input.inputValue(), 'next draft')
  await page.keyboard.press('Escape')
  await hidden(input)
  console.log('PASS late save preserves edits')

  await button('导入').click()
  const dialog = page.locator('.el-dialog:visible')
  const choose = dialog.locator('input[type=file]')
  const submit = dialog.getByRole('button', { name: '导入', exact: true })
  await choose.setInputFiles([file('good.html', html('ok', 1)), file('bad.html', Buffer.from('bad'))])
  await submit.click()
  await visible(dialog.getByText(/不是书签导出文件/))
  const sources = await (await page.request.get(origin + '/api/sources')).json()
  assert.equal(sources.length, 1)
  const failed = { ok: false, name: 'bad.html', source_id: 0, error: '模拟写入失败' }
  await page.route('**/api/sources/import-html', route => route.fulfill({ json: { reports: [failed] } }))
  await choose.setInputFiles(file('bad.html', html('bad', 1)))
  await submit.click()
  await visible(dialog.getByText('全部失败：1 个来源均未导入'))
  await visible(dialog.getByText('模拟写入失败'))
  await dialog.locator('.import-profile .el-checkbox').first().click()
  await submit.click()
  // The synthetic Chrome profile has an unsupported URL; preserve the partial report.
  await visible(dialog.getByText(/跳过 1 条/))
  await visible(dialog.getByText('已新建', { exact: true }))
  await dialog.getByText('查看来源').click()
  await visible(tree('src-2'))
  await title('书签栏').click()
  await visible(title('Example Domain'))
  await page.locator('.el-table__row .el-checkbox').first().click()
  await visible(basket)
  await page.getByRole('link', { name: '导入书签', exact: true }).click()
  const reimport = async () => {
    await page.locator('.el-table__row').filter({ hasText: 'Chrome' }).getByText('重新导入').click()
    await page.locator('.el-message-box .el-button--primary').click()
  }
  await page.route('**/api/sources/scan', route => route.fulfill({ json: { reports: [failed] } }), { times: 1 })
  await reimport()
  await visible(page.locator('.el-message--error').filter({ hasText: '模拟写入失败' }))
  await page.getByRole('link', { name: '全部书签', exact: true }).click()
  await visible(basket)
  await page.getByRole('link', { name: '导入书签', exact: true }).click()
  const scans = []
  await page.route('**/api/sources/scan', route => {
    scans.push(route.request().postDataJSON().allow_empty_replace)
    return route.fulfill({ status: 409, json: { detail: {
      code: 'empty_replace_requires_confirmation', message: '合成空根',
    } } })
  })
  await reimport()
  const emptyPrompt = page.getByRole('dialog', { name: '确认空导入' })
  await visible(emptyPrompt.getByText(/合成空根.*Chrome/))
  await emptyPrompt.getByRole('button', { name: '取消' }).click()
  await hidden(emptyPrompt)
  assert.deepEqual(scans, [false])
  await page.unroute('**/api/sources/scan')
  await reimport()
  await visible(page.locator('.el-message--success').filter({ hasText: '替换' }))
  await page.getByRole('link', { name: '全部书签', exact: true }).click()
  await visible(tree('src-2'))
  await hidden(basket)
  console.log('PASS preflight, failed reports, simulated Chrome scan and workspace re-import')
  const nested = Buffer.from('<DL><DT><H3>Old folder</H3>' + html('nested', 201) + '</DL>')
  assert.equal(await upload(nested), source)
  await page.goto(origin + '/resources?source=' + source)
  await title('Old folder').click()
  await visible(title('nested-0'))
  assert.equal(await upload(html('replacement', 1)), source)
  await button('加载更多').click()
  await visible(title('replacement-0'))
  await hidden(title('nested-0'))
  await hidden(page.getByText('Old folder', { exact: true }).first())
  console.log('PASS vanished folder returns to the refreshed source root')

  await page.unroute('**/api/sources/import-html')
  const extra = await page.request.post(origin + '/api/sources/import-html', {
    multipart: { files: file('second.html', html('second', 1)) },
  })
  const second = (await extra.json()).reports[0].source_id
  const attempts = []
  page.on('request', request => {
    if (request.url().endsWith('/api/sources/import-html')) {
      attempts.push(request.postDataBuffer().toString().includes('true'))
    }
  })
  await button('导入').click()
  const confirm = page.locator('.el-message-box:visible')
  const empty = ['pages.html', 'second.html'].map(name => file(name, html('empty', 0)))
  await choose.setInputFiles(empty)
  await submit.click()
  await visible(confirm.getByText(/将替换已有来源.*pages\.html/))
  await visible(confirm.getByText(/将替换已有来源.*second\.html/))
  await confirm.getByText('取消').click()
  await hidden(confirm)
  assert.deepEqual(attempts, [])
  for (const allow of [false, true]) {
    await submit.click()
    await confirm.getByText('替换并导入').click()
    await visible(confirm.getByText('确认空导入'))
    await visible(emptyPrompt.getByText(/本批次包含.*pages\.html.*second\.html/))
    await page.getByRole('dialog', { name: '确认空导入' })
      .getByRole('button', { name: allow ? '清空并替换' : '取消' }).click()
    if (allow) {
      const successes = dialog.getByText('已替换', { exact: true })
      await visible(successes.nth(1))
      assert.equal(await successes.count(), 2)
    } else await visible(dialog.getByText(/已取消本批次/))
    const current = await (await page.request.get(origin + '/api/sources')).json()
    assert.equal(current.find(s => s.id === source).item_count, allow ? 0 : 1)
    assert.equal(current.find(s => s.id === second).item_count, allow ? 0 : 1)
    if (!allow) await choose.setInputFiles(empty)
  }
  assert.deepEqual(attempts, [false, false, true])
  console.log('PASS replacement prompt, cancellation and explicit empty import retry')

  const dragSource = Buffer.from('<DL><DT><H3>Drag folder</H3>' + html('drag', 1) + '</DL>')
  assert.equal(await upload(dragSource), source)
  await page.goto(origin + '/resources?source=' + source)
  const folder = page.locator('.kind-source-folder').filter({ hasText: 'Drag folder' })
  const workspace = tree('ws')
  await visible(folder)
  await workspace.click()
  const copies = []
  page.on('request', request => {
    if (request.url().endsWith('/api/workspace/nodes/copy-source')) copies.push(request.postDataJSON())
  })
  await folder.dragTo(workspace)
  await visible(title('Drag folder'))
  await visible(folder)
  assert.equal(copies.length, 1)

  // Hover over the same destination, then release outside the tree. No second copy.
  const dest = await workspace.boundingBox()
  const outside = await title('Drag folder').boundingBox()
  await folder.hover()
  await page.mouse.down()
  await page.mouse.move(dest.x + dest.width / 2, dest.y + dest.height / 2, { steps: 12 })
  await visible(page.locator('.el-tree-node.is-drop-inner').filter({ has: workspace }))
  await page.mouse.move(outside.x, outside.y)
  await page.mouse.up()
  await visible(folder)
  assert.equal(copies.length, 1)
  const folders = await (await page.request.get(origin + '/api/workspace/tree')).json()
  assert.deepEqual(folders.map(node => node.name), ['Drag folder'])
  console.log('PASS tree copy preserves the source and releasing outside does not duplicate it')
  await page.locator('.kind-ws-folder').filter({ hasText: 'Drag folder' }).click({ button: 'right' })
  await button('新建子文件夹').click()
  await page.locator('.el-message-box input').fill('Child')
  await page.locator('.el-message-box .el-button--primary').click()
  const child = page.locator('.kind-ws-folder').filter({ hasText: 'Child' })
  await visible(child)
  await page.getByRole('link', { name: '操作记录' }).click()
  await visible(page.getByRole('heading', { name: '操作记录' }))
  await child.click()
  await visible(page.locator('.res-crumb.is-current').filter({ hasText: 'Child' }))
  await page.keyboard.press('Control+k')
  await visible(page.locator('.el-dialog:visible'))
  await page.keyboard.press('Escape')
  await hidden(page.locator('.el-dialog:visible'))
  console.log('PASS subfolder menu, navigation from history and command palette')
  assert.deepEqual(errors, [])
} catch (error) {
  console.error((await page.locator('body').innerText()).slice(0, 650), errors)
  throw error
} finally {
  await browser.close()
}
