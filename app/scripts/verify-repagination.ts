import assert from 'node:assert/strict'
import { newSession, movePages, type Session } from '../src/renderer/src/session'
import { applyRepagination, createRepaginationTemplate, parseRepaginationTemplate,
  previewRepagination, repaginationPreviewIsStale } from '../src/renderer/src/repagination'

function fixture(sha: string, prefix = 'p'): Session {
  const pages = Array.from({ length: 5 }, (_, index) => ({ id: `${prefix}${index + 1}`, source: 'source', index, rotate: 0 }))
  return { ...newSession(), sources: [{ id: 'source', path: '/synthetic.pdf', name: 'synthetic.pdf',
    nPages: 5, kind: 'pdf', fingerprint: { sha256: sha.repeat(64), size: 1, mtime_ns: 1 }, outline: [] }],
    pages, bookmarks: [
      { id: 'a', page: pages[0].id, title: 'January', depth: 0 },
      { id: 'b', page: pages[2].id, title: 'February', depth: 0 },
      { id: 'c', page: pages[4].id, title: 'March', depth: 0 }
    ] }
}

const source = fixture('a')
const created = createRepaginationTemplate(source, 'Months', ['u:b', 'u:a'])
assert.ok('template' in created, 'ordered bookmarks create a template')
const template = created.template
assert.deepEqual(template.sections.map((section) => section.pageIds), [['p3', 'p4'], ['p1', 'p2']])
assert.ok('template' in parseRepaginationTemplate(JSON.parse(JSON.stringify(template))), 'plain JSON round trips')
assert.ok('error' in parseRepaginationTemplate({ ...template, command: 'delete' }), 'unsupported fields are rejected')

const before = JSON.stringify(source)
const preview = previewRepagination(source, template)
assert.equal(JSON.stringify(source), before, 'preview has no session side effects')
assert.equal(preview.ok, true)
assert.deepEqual(preview.targetPageIds, ['p3', 'p4', 'p1', 'p2', 'p5'])
assert.deepEqual(preview.unfiledPageIds, ['p5'])
assert.deepEqual(preview.moves.map((move) => [move.pageId, move.oldPosition, move.newPosition]),
  [['p3', 3, 1], ['p4', 4, 2], ['p1', 1, 3], ['p2', 2, 4], ['p5', 5, 5]])
assert.equal(new Set(preview.targetPageIds).size, source.pages.length, 'every page occurs exactly once')

const withArtifacts = { ...source, marks: [{ id: 'mark', page: 'p3' }],
  links: [{ id: 'link', page: 'p1', target_page: 'p3' }] } as unknown as Session
const applied = applyRepagination(withArtifacts, preview)
assert.ok('session' in applied)
assert.deepEqual(applied.session.pages.map((page) => page.id), preview.targetPageIds)
assert.equal(applied.session.marks, withArtifacts.marks, 'marks stay anchored to page ids')
assert.equal(applied.session.links, withArtifacts.links, 'links stay anchored to page ids')
assert.equal(applied.session.bookmarks, withArtifacts.bookmarks, 'bookmarks retain stable ids')

const changed = movePages(source, ['p5'], 0)
assert.equal(repaginationPreviewIsStale(changed, preview), true)
assert.ok('error' in applyRepagination(changed, preview), 'stale preview cannot apply')
const regrouped = movePages(source, ['p2'], source.pages.length)
const explicit = previewRepagination(regrouped, template)
assert.equal(explicit.ok, true, 'same-binder template keeps explicit stable page groups after reorder')
assert.deepEqual(explicit.groups.map((group) => group.pageIds), [['p3', 'p4'], ['p1', 'p2']])
assert.deepEqual(explicit.unfiledPageIds, ['p5'])
const movedAnchor = { ...source, bookmarks: source.bookmarks!.map((bookmark) =>
  bookmark.id === 'b' ? { ...bookmark, page: 'p2' } : bookmark) }
const currentSections = previewRepagination(movedAnchor, template)
assert.equal(currentSections.ok, true, 'moved anchor resolves to current bookmark sections')
assert.deepEqual(currentSections.groups.map((group) => group.pageIds), [['p2', 'p3', 'p4'], ['p1']],
  'the moved anchor and its neighboring section both use current boundaries')
assert.deepEqual(currentSections.targetPageIds, ['p2', 'p3', 'p4', 'p1', 'p5'])
assert.ok(currentSections.issues.some((issue) => issue.kind === 'moved-anchor'))
assert.equal(currentSections.moves[0].matchedSection, 'February')
assert.equal(currentSections.moves[0].sourcePage, 'synthetic.pdf · source p.2')
assert.match(currentSections.issues.find((issue) => issue.kind === 'unfiled')!.message, /go to the end/)
const renamed = { ...source, bookmarks: source.bookmarks!.map((bookmark) =>
  bookmark.id === 'a' ? { ...bookmark, title: 'January revised' } : bookmark) }
assert.ok(repaginationPreviewIsStale(renamed, preview), 'bookmark title change invalidates preview')

const portable = fixture('b', 'q')
const crossBinder = previewRepagination(portable, template)
assert.equal(crossBinder.ok, true, 'portable title paths resolve across binders')
assert.deepEqual(crossBinder.targetPageIds, ['q3', 'q4', 'q1', 'q2', 'q5'])

const duplicate = { ...portable, bookmarks: portable.bookmarks!.map((bookmark) => ({ ...bookmark })) }
duplicate.bookmarks![2].title = 'January'
const ambiguous = previewRepagination(duplicate, template)
assert.equal(ambiguous.ok, false)
assert.ok(ambiguous.issues.some((issue) => issue.kind === 'ambiguous-path'))
const mapped = previewRepagination(duplicate, template, { section_2: 'u:a' })
assert.equal(mapped.ok, true, 'explicit mapping resolves duplicate path')

const missing = { ...portable, bookmarks: portable.bookmarks!.filter((bookmark) => bookmark.id !== 'a') }
assert.ok(previewRepagination(missing, template).issues.some((issue) => issue.kind === 'missing-anchor'))
const conflict = previewRepagination(portable, template, { section_1: 'u:a', section_2: 'u:a' })
assert.equal(conflict.ok, false, 'two groups cannot claim one anchor or page')
assert.ok(conflict.issues.some((issue) => issue.kind === 'conflict'))

console.log('repagination model: passed')
