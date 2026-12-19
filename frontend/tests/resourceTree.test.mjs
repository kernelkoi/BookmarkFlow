import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import ts from 'typescript'

function loadTsModule(relPath) {
  const fullPath = resolve(process.cwd(), relPath)
  const source = readFileSync(fullPath, 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.ESNext,
      target: ts.ScriptTarget.ES2022,
    },
  })
  const encoded = Buffer.from(outputText, 'utf8').toString('base64')
  return import(`data:text/javascript;base64,${encoded}`)
}

const tree = await loadTsModule('src/views/resourceTree.ts')

test('workspaceNodes and indexTree preserve hierarchy and breadcrumb paths', () => {
  const roots = [
    {
      key: 'ws',
      kind: 'ws',
      label: '工作区',
      count: 3,
      children: tree.workspaceNodes([
        {
          id: 10,
          name: '技术',
          position: 0,
          total: 2,
          children: [{ id: 11, name: 'SQLite', position: 0, total: 1, children: [] }],
        },
      ]),
    },
  ]
  const { index, parents } = tree.indexTree(roots)
  const crumbs = tree.crumbPathOf('ws-11', index, parents).map((n) => n.key)
  assert.deepEqual(crumbs, ['ws', 'ws-10', 'ws-11'])
  assert.equal(tree.isInSubtree('ws-10', index.get('ws-11'), parents), true)
  assert.equal(tree.isInSubtree('ws-11', index.get('ws-10'), parents), false)
})

test('sourceRoot shows placeholder until source tree is cached', () => {
  const src = {
    id: 5,
    name: 'Chrome',
    item_count: 12,
    imported_at: '2026-12-19T00:00:00Z',
    folder_count: 2,
  }
  const unloaded = tree.sourceRoot(src, undefined)
  assert.equal(unloaded.children.length, 1)
  assert.equal(unloaded.children[0].kind, 'placeholder')

  const loaded = tree.sourceRoot(src, [{ id: 1, name: '书签栏', total: 12, children: [] }])
  assert.equal(loaded.children.length, 1)
  assert.equal(loaded.children[0].kind, 'source-folder')
  assert.equal(loaded.children[0].key, 'src-5-1')
})

test('canAcceptRowDrop rejects read-only targets and same-folder workspace drops', () => {
  const wsRoot = { key: 'ws', kind: 'ws', label: '工作区', count: 0, children: [] }
  const wsFolder = { key: 'ws-2', kind: 'ws-folder', label: 'A', count: 0, folderId: 2, position: 0, children: [] }
  const srcRoot = { key: 'src-1', kind: 'source', label: 'Chrome', count: 1, sourceId: 1, importedAt: '', folderCount: 0 }

  assert.equal(tree.canAcceptRowDrop(srcRoot, { context: 'workspace' }, { kind: 'ws', folderId: null }), false)
  assert.equal(tree.canAcceptRowDrop(wsRoot, { context: 'workspace' }, { kind: 'ws', folderId: null }), false)
  assert.equal(tree.canAcceptRowDrop(wsFolder, { context: 'workspace' }, { kind: 'ws', folderId: 2 }), false)
  assert.equal(tree.canAcceptRowDrop(wsFolder, { context: 'workspace' }, { kind: 'ws', folderId: null }), true)
  assert.equal(tree.canAcceptRowDrop(wsRoot, { context: 'source' }, { kind: 'source', sourceId: 1, folderId: null }), true)
})

test('canAllowTreeDrop prevents cyclic folder moves and restricts source drops to inner', () => {
  const roots = [
    {
      key: 'ws',
      kind: 'ws',
      label: '工作区',
      count: 2,
      children: tree.workspaceNodes([
        {
          id: 1,
          name: 'Parent',
          position: 0,
          total: 1,
          children: [{ id: 2, name: 'Child', position: 0, total: 0, children: [] }],
        },
      ]),
    },
    {
      key: 'src-3',
      kind: 'source',
      label: 'Edge',
      count: 5,
      sourceId: 3,
      importedAt: '',
      folderCount: 0,
    },
  ]
  const { index, parents } = tree.indexTree(roots)
  const wsRoot = index.get('ws')
  const parentNode = index.get('ws-1')
  const childNode = index.get('ws-2')
  const srcNode = index.get('src-3')

  // Workspace folder cannot drop into itself or its descendant, nor prev/next of workspace root
  assert.equal(tree.canAllowTreeDrop(parentNode, childNode, 'inner', parents), false)
  assert.equal(tree.canAllowTreeDrop(parentNode, parentNode, 'inner', parents), false)
  assert.equal(tree.canAllowTreeDrop(childNode, wsRoot, 'prev', parents), false)
  assert.equal(tree.canAllowTreeDrop(childNode, wsRoot, 'inner', parents), true)
  assert.equal(tree.canAllowTreeDrop(childNode, parentNode, 'prev', parents), true)

  // Source subtree can only drop inside workspace root/folders, never prev/next or onto source
  assert.equal(tree.canAllowTreeDrop(srcNode, wsRoot, 'inner', parents), true)
  assert.equal(tree.canAllowTreeDrop(srcNode, parentNode, 'prev', parents), false)
  assert.equal(tree.canAllowTreeDrop(srcNode, srcNode, 'inner', parents), false)
})
