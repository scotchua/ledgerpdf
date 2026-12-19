/**
 * Section sign-off through the real engine: Save, Edit a copy (text and image),
 * reopen. Every changed page ID comes from the engine's own open_binder; none
 * is injected. Synthetic PDFs in a temporary folder. No GUI or network.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  addSource, newSession, parseSession, rebindToBinder, toExportSpec, type ProbeWire, type Session
} from '../src/renderer/src/session'
import { sectionSignoffSummary, signSection, signoffSections } from '../src/renderer/src/section-signoff'
import { reviewSnapshot } from '../src/renderer/src/review'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.join(path.dirname(APP), 'engine')
const PYTHON = process.env.WPT_BUILD_PYTHON ?? path.join(ENGINE, '.venv',
  ...(process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']))
const dir = mkdtempSync(path.join(tmpdir(), 'wpt-signoff-engine-'))
const file = (name: string): string => path.join(dir, name)
const TODAY = '2026-12-17'

function python(args: string[], input?: string): string {
  const run = spawnSync(PYTHON, args, { cwd: ENGINE, input, encoding: 'utf8', timeout: 120_000 })
  assert.equal(run.status, 0, String(run.error ?? run.stderr ?? run.stdout))
  return run.stdout
}
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function engine(cmd: Record<string, unknown>): any {
  const result = JSON.parse(python(['-m', 'workpaper_engine.cli'], JSON.stringify(cmd)))
  assert.equal(result.ok, true, result.error)
  return result
}
const sha = (name: string): string => createHash('sha256').update(readFileSync(name)).digest('hex')

/** The app's open: engine read, de-marked working copy, probe, rebind with the engine's changed pages. */
function open(binder: string): { session: Session; changed: string[]; linked: string[] } {
  const info = engine({ cmd: 'open_binder', path: binder }).binder
  assert.ok(info.found && info.payload_intact && info.geometry_matches, JSON.stringify(info))
  const parsed = parseSession(info.session)
  assert.ok('session' in parsed, 'error' in parsed ? parsed.error : '')
  const working = binder.replace(/\.pdf$/, '.working.pdf')
  engine({ cmd: 'clean_copy', path: binder, output: working })
  const probe = engine({ cmd: 'probe', path: working }).probe as ProbeWire
  const rebound = rebindToBinder(parsed.session, probe, working, path.basename(binder), info.changed_evidence_page_ids)
  assert.equal(rebound.error, undefined)
  return { session: rebound.session, changed: info.changed_evidence_page_ids, linked: info.changed_linked_evidence_page_ids }
}
const save = (session: Session, output: string): void => {
  engine({ cmd: 'export', binder: toExportSpec(session, output, { embedSession: true }) })
}
const states = (session: Session): Record<string, string> =>
  Object.fromEntries(sectionSignoffSummary(session).views.map((view) => [view.record.id, view.state]))
const readinessKinds = (session: Session): string[] => reviewSnapshot(session).readiness.map((item) => item.kind)
const sign = (session: Session, title: string, role: string, initials: string, supersedes?: string[]): Session => {
  const section = signoffSections(session).find((candidate) => candidate.title === title)
  assert.ok(section, `section ${title}`)
  const result = signSection(session, { sectionKey: section.key, role, initials, date: '2026-12-15',
    seenToken: section.token, today: TODAY, ...(supersedes ? { supersedes } : {}) })
  assert.ok('session' in result, 'error' in result ? result.error : '')
  return result.session
}

try {
  python(['-c', `
import sys
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
root = sys.argv[1]
Image.new('RGB', (100, 50), (210, 25, 25)).save(root + '/logo.png')
Image.new('RGB', (200, 100), (20, 60, 215)).save(root + '/new.png')
for name, rows in [('lead', [('Cash lead', '1,250.00', False), ('Cash detail', '8,175.00', True)]),
                   ('schedule', [('Schedule', '400.00', False), ('Support', '75.00', False)])]:
    canvas = Canvas(root + '/' + name + '.pdf', pagesize=(500, 400), invariant=1)
    for label, amount, image in rows:
        canvas.setFont('Helvetica', 15)
        canvas.drawString(40, 330, label)
        canvas.drawString(360, 330, amount)
        if image:
            canvas.drawImage(ImageReader(root + '/logo.png'), 40, 120, width=100, height=50)
        canvas.showPage()
    canvas.save()
`, dir])

  // ---------------------------------------------------------------- sign and save
  let session = addSource(addSource(newSession(), engine({ cmd: 'probe', path: file('lead.pdf') }).probe),
    engine({ cmd: 'probe', path: file('schedule.pdf') }).probe)
  const [lead1, lead2, sched1, sched2] = session.pages.map((page) => page.id)
  const imported = session
  const origin = new Map(imported.pages.map((page) => [page.id, {
    fingerprint: imported.sources.find((source) => source.id === page.source)!.fingerprint!.sha256,
    sourceIndex: page.index
  }]))
  assert.equal(origin.get(lead1!)!.fingerprint, sha(file('lead.pdf')), 'the source identity is its raw bytes')
  session = sign(session, 'lead', 'preparer', 'PR')
  session = sign(session, 'lead', 'reviewer', 'RV')
  session = sign(session, 'schedule', 'preparer', 'PR')
  const [leadPrep, leadRev, schedPrep] = session.sectionSignoffs!.map((record) => record.id)
  assert.equal(session.tapes?.length ?? 0, 0, 'no page is tape-linked')
  save(session, file('binder.pdf'))

  // ------------------------------------- unchanged reopen and second save: identities preserved
  let reopened = open(file('binder.pdf'))
  assert.deepEqual([reopened.changed, reopened.linked], [[], []])
  for (const page of reopened.session.pages) {
    assert.deepEqual(page.evidenceOrigin, origin.get(page.id), `${page.id} keeps its original evidence identity`)
  }
  assert.deepEqual(states(reopened.session), { [leadPrep!]: 'current', [leadRev!]: 'current', [schedPrep!]: 'current' })
  assert.deepEqual(reopened.session.sectionSignoffs, session.sectionSignoffs)
  assert.ok(!readinessKinds(reopened.session).includes('section-signoffs-changed'))
  save(reopened.session, file('binder-2.pdf'))
  const second = open(file('binder-2.pdf'))
  assert.deepEqual(second.changed, [])
  for (const page of second.session.pages) assert.deepEqual(page.evidenceOrigin, origin.get(page.id))
  assert.deepEqual(states(second.session), states(reopened.session))

  // ------------------------------------- Edit a copy: printed text on a signed, unlinked page
  const listing = engine({ cmd: 'edit_copy_targets', path: file('binder-2.pdf'), pageIndex: 2 }).result
  const target = listing.targets.find((item: { text: string }) => item.text === '400.00')
  const edit = { path: file('binder-2.pdf'), pageIndex: 2, targetId: target.id, expectedSha256: listing.sha256, replacement: '450.00' }
  const preview = engine({ cmd: 'edit_copy_preview', ...edit }).result
  engine({ cmd: 'edit_copy_apply', ...edit, previewId: preview.previewId, output: file('edited.pdf') })
  const edited = open(file('edited.pdf'))
  assert.deepEqual(edited.changed, [sched1], 'only the edited signed page is reported')
  assert.deepEqual(edited.linked, [], 'no source jump is affected')
  assert.notDeepEqual(edited.session.pages[2]!.evidenceOrigin, origin.get(sched1!))
  for (const id of [lead1, lead2, sched2]) {
    assert.deepEqual(edited.session.pages.find((page) => page.id === id)!.evidenceOrigin, origin.get(id!))
  }
  assert.deepEqual(states(edited.session), { [leadPrep!]: 'current', [leadRev!]: 'current', [schedPrep!]: 'evidence-changed' })
  const editedSummary = sectionSignoffSummary(edited.session)
  assert.deepEqual(editedSummary.views.find((view) => view.record.id === schedPrep)!.changedPageIds, [sched1])
  const leadSection = editedSummary.sections.find((section) => section.title === 'lead')!
  assert.ok(leadSection.preparer && leadSection.reviewer, 'unrelated sign-offs stay current')
  const attention = reviewSnapshot(edited.session).readiness.filter((item) => item.kind === 'section-signoffs-changed')
  assert.deepEqual(attention.map((item) => [item.level, item.count]), [['attention', 1]])
  assert.ok(!readinessKinds(edited.session).includes('footing-exceptions'), 'no phantom footing exception')

  // Saving the changed binder keeps the sign-off changed; re-signing names it and clears it.
  save(edited.session, file('edited-saved.pdf'))
  const persisted = open(file('edited-saved.pdf'))
  assert.deepEqual(persisted.changed, [], 'the edited page is now the evidence of record')
  assert.equal(states(persisted.session)[schedPrep!], 'evidence-changed', 'a save does not quietly revalidate a signature')
  const resigned = sign(persisted.session, 'schedule', 'preparer', 'PR', [schedPrep!])
  save(resigned, file('resigned.pdf'))
  const afterResign = open(file('resigned.pdf'))
  const newest = afterResign.session.sectionSignoffs!.at(-1)!.id
  assert.equal(states(afterResign.session)[schedPrep!], 'superseded')
  assert.equal(states(afterResign.session)[newest], 'current')
  assert.ok(!readinessKinds(afterResign.session).includes('section-signoffs-changed'))

  // ------------------------------------- Edit a copy: image replacement on a signed page
  const images = engine({ cmd: 'image_copy_targets', path: file('binder-2.pdf'), pageIndex: 1 }).result
  assert.equal(images.targets.length, 1)
  const replace = { path: file('binder-2.pdf'), pageIndex: 1, targetId: images.targets[0].id,
    expectedSha256: images.sha256, replacementPath: file('new.png'), expectedReplacementSha256: sha(file('new.png')) }
  const imagePreview = engine({ cmd: 'image_copy_preview', ...replace }).result
  engine({ cmd: 'image_copy_apply', ...replace, previewId: imagePreview.previewId, output: file('image.pdf') })
  const imaged = open(file('image.pdf'))
  assert.deepEqual([imaged.changed, imaged.linked], [[lead2], []])
  assert.deepEqual(states(imaged.session), { [leadPrep!]: 'evidence-changed', [leadRev!]: 'evidence-changed', [schedPrep!]: 'current' })
  assert.deepEqual(reviewSnapshot(imaged.session).readiness.find((item) => item.kind === 'section-signoffs-changed')?.count, 2)

  console.log('section sign-off engine: unchanged save/reopen keeps identities; text and image edits flag only the affected sign-offs')
} finally {
  if (process.env.WPT_KEEP_SIGNOFF_FIXTURE === '1') console.log('Synthetic binder directory:', dir)
  else rmSync(dir, { recursive: true, force: true })
}
