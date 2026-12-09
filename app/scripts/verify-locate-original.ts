/**
 * Locate original, headless. Synthetic data only.
 *
 * Covers the pure decision (what may be adopted, and that nothing else changes),
 * the way App wires it to its undo and redo stacks, save and reopen of the result,
 * and the wiring that makes the control reachable and the dev chooser seam
 * private. When the engine venv and spike fixtures exist it also moves a real
 * file, proves Save refuses while it is gone, relocates, saves and reopens.
 *
 *   npm run verify:locate-original
 */
import { spawn } from 'node:child_process'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, renameSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import {
  commitRelocation, locatableSources, locateRefusalFor, locateRefusalMessage, relocateHistory, relocateSource,
  sameRecordedSource, settleCommittedRelocation, type LocateRefusal, type LocateTicket, type RelocateResult
} from '../src/renderer/src/locate-original'
import {
  addMark, addSource, newSession, parseSession, toExportSpec, toSaved,
  type ProbeWire, type Session
} from '../src/renderer/src/session'

const results: Array<[string, boolean]> = []
function check(name: string, ok: boolean): void {
  results.push([name, ok])
}

const sha = (digit: string): string => digit.repeat(64)
const A_OLD = '/synthetic/old-folder/Source A.pdf'
const A_NEW = '/synthetic/new-folder/Renamed Source A.pdf'
const B_PATH = '/synthetic/old-folder/Source B.pdf'

function probe(file: string, over: Partial<ProbeWire> & { digest?: string; size?: number } = {}): ProbeWire {
  const { digest = sha('a'), size = 1000, ...rest } = over
  const pages = Array.from({ length: rest.n_pages ?? 2 }, (_, index) => (
    { index, rotate: 0, mediabox: [0, 0, 612, 792], cropbox: null }))
  return {
    path: file, n_pages: 2, pages, outline: [],
    fingerprint: { sha256: digest, size, mtime_ns: 1 },
    ...rest
  }
}

const frozen = (value: unknown): string => JSON.stringify(value)

// ---- a binder with two reviewed sources, annotations and a real history
let s0 = addSource(newSession(), probe(A_OLD))
s0 = addSource(s0, probe(B_PATH, { n_pages: 1, digest: sha('b'), size: 2000 }))
const [sourceA, sourceB] = s0.sources
const aPages = s0.pages.filter((page) => page.source === sourceA.id).map((page) => page.id)
const s1 = addMark(s0, { page: aPages[0], kind: 'tick', nx: 0.1, ny: 0.2, size: 24 }).session
const s2 = addMark(s1, { page: aPages[1], kind: 'cross', nx: 0.3, ny: 0.4, size: 24 }).session
const s3 = addMark(s2, { page: aPages[0], kind: 'tick', nx: 0.5, ny: 0.6, size: 24 }).session
// s2 on screen after one undo: past [s0, s1], future [s3]
const live = s2

check('two reviewed sources are listed in binder order with identity',
  locatableSources(live).map((entry) => entry.id).join() === `${sourceA.id},${sourceB.id}` &&
  locatableSources(live).every((entry) => entry.canLocate) &&
  locatableSources(live)[0].pageCount === 2 && locatableSources(live)[1].pageCount === 1)
check('a source with no pages in the binder is not offered',
  locatableSources({ ...live, pages: live.pages.filter((page) => page.source !== sourceB.id) })
    .every((entry) => entry.id === sourceA.id))

// ---- refusals leave nothing to apply
const before = frozen(live)
function refused(name: string, result: RelocateResult, reason: LocateRefusal): void {
  check(`${name} is refused as ${reason} and nothing is returned to apply`,
    !result.ok && result.reason === reason && !('session' in result))
}
refused('a different document', relocateSource(live, sourceA.id, probe(A_NEW, { digest: sha('c') })), 'wrong-source')
refused('same digest but different size', relocateSource(live, sourceA.id, probe(A_NEW, { size: 1001 })), 'wrong-source')
refused('same digest and size but another kind', relocateSource(live, sourceA.id, probe(A_NEW, { kind: 'image' })), 'wrong-source')
refused('same digest and size but another page count', relocateSource(live, sourceA.id, probe(A_NEW, { n_pages: 3 })), 'wrong-source')
refused('an unknown kind', relocateSource(live, sourceA.id, probe(A_NEW, { kind: 'mystery' })), 'wrong-source')
refused('a candidate with no fingerprint', relocateSource(live, sourceA.id, { ...probe(A_NEW), fingerprint: undefined }), 'unreadable-candidate')
refused('a candidate with a malformed digest', relocateSource(live, sourceA.id, probe(A_NEW, { digest: sha('A') })), 'unreadable-candidate')
refused('an unreadable candidate', relocateSource(live, sourceA.id, null), 'unreadable-candidate')
refused('a source that is not in the binder', relocateSource(live, 'src_999', probe(A_NEW)), 'unknown-source')
refused('the file already linked', relocateSource(live, sourceA.id, probe(A_OLD)), 'same-location')
check('matching name, size and date alone never adopt a file',
  !relocateSource(live, sourceA.id, probe(A_NEW, { digest: sha('d'), size: 1000 })).ok &&
  !relocateSource(live, sourceA.id, probe(path.join('/elsewhere', 'Source A.pdf'), { digest: sha('d') })).ok)
check('refusals never changed the session', frozen(live) === before)

const legacy: Session = { ...live, sources: live.sources.map((source) =>
  source.id === sourceA.id ? { ...source, fingerprint: undefined } : source) }
check('a source with no saved identity is listed but cannot be located',
  locatableSources(legacy)[0].canLocate === false && locateRefusalFor(legacy, sourceA.id) === 'missing-identity')
refused('a source with no saved identity', relocateSource(legacy, sourceA.id, probe(A_NEW)), 'missing-identity')
const badIdentity = (fingerprint: unknown): Session => ({ ...live, sources: live.sources.map((source) =>
  source.id === sourceA.id ? { ...source, fingerprint: fingerprint as never } : source) })
for (const [name, fingerprint] of [
  ['an uppercase digest', { sha256: sha('A'), size: 1000, mtime_ns: 1 }],
  ['a short digest', { sha256: 'abc', size: 1000, mtime_ns: 1 }],
  ['a missing size', { sha256: sha('a'), mtime_ns: 1 }]
] as const) {
  refused(`a saved identity with ${name}`, relocateSource(badIdentity(fingerprint), sourceA.id, probe(A_NEW)), 'missing-identity')
}
const working: Session = {
  ...live,
  sources: [{ id: 'binder', path: '/synthetic/.working.pdf', name: 'Binder.pdf', nPages: 3, kind: 'pdf',
    fingerprint: { sha256: sha('e'), size: 5, mtime_ns: 1 }, outline: [] }],
  pages: live.pages.map((page) => ({ ...page, source: 'binder' }))
}
check('the reopened binder private working snapshot is never offered', locatableSources(working).length === 0)
refused('the private working snapshot', relocateSource(working, 'binder', probe('/synthetic/other.pdf', { digest: sha('e'), size: 5, n_pages: 3 })), 'working-copy')

// ---- success changes one path and nothing else
const moved = probe(A_NEW)
const result = relocateSource(live, sourceA.id, moved)
check('the exact same document is adopted', result.ok)
if (!result.ok) throw new Error('relocation should have been accepted')
const relocated = result.session
const newA = relocated.sources.find((source) => source.id === sourceA.id)!
check('only the matching source path changed',
  newA.path === A_NEW && frozen({ ...newA, path: A_OLD }) === frozen(sourceA) &&
  relocated.sources.find((source) => source.id === sourceB.id) === sourceB &&
  relocated.sources.length === live.sources.length)
check('pages, marks, annotations, counters and logical ids are carried by identity',
  relocated.pages === live.pages && relocated.marks === live.marks && relocated.seq === live.seq &&
  relocated.formatVersion === live.formatVersion &&
  frozen({ ...relocated, sources: [] }) === frozen({ ...live, sources: [] }))
check('the source keeps its logical id, display name and recorded identity',
  newA.id === sourceA.id && newA.name === sourceA.name && newA.fingerprint === sourceA.fingerprint)

// ---- history: App wiring, mirrored
class Binder {
  session: Session
  past: Session[]
  future: Session[]
  lastSaved: string
  constructor(session: Session, past: Session[], future: Session[]) {
    this.session = session
    this.past = past
    this.future = future
    this.lastSaved = frozen(session)
  }
  get dirty(): boolean { return frozen(this.session) !== this.lastSaved }
  /** The same pure commit and committed-state settle App.locateOriginal uses. */
  locate(sourceId: string, candidate: ProbeWire | null): boolean {
    const held = this.session.sources.find((source) => source.id === sourceId)
    if (!held || !candidate) return false
    const ticket: LocateTicket = { documentId: 'doc', sourceId, before: held, probe: candidate }
    const next = commitRelocation(this.session, ticket, 'doc')
    if (next === this.session) return false
    const settled = settleCommittedRelocation(this.session, next, ticket, 'doc', { past: this.past, future: this.future })
    if (!settled) return false
    this.past = settled.past
    this.future = settled.future
    this.session = next
    return true
  }
  undo(): void {
    const previous = this.past.pop()
    if (!previous) return
    this.future = [...this.future, this.session]
    this.session = previous
  }
  redo(): void {
    const next = this.future.pop()
    if (!next) return
    this.past = [...this.past, this.session]
    this.session = next
  }
}
const pathOfA = (session: Session): string | undefined => session.sources.find((source) => source.id === sourceA.id)?.path

const failing = new Binder(live, [s0, s1], [s3])
const pastBefore = failing.past
const futureBefore = failing.future
const failures: Array<[string, ProbeWire | null]> = [
  ['wrong document', probe(A_NEW, { digest: sha('c') })],
  ['cancelled or unreadable', null],
  ['wrong kind', probe(A_NEW, { kind: 'sheet' })]
]
for (const [name, candidate] of failures) {
  check(`a ${name} choice leaves the session, undo and redo untouched`,
    !failing.locate(sourceA.id, candidate) && failing.session === live &&
    failing.past === pastBefore && failing.future === futureBefore &&
    failing.past.every((entry, index) => entry === [s0, s1][index]) && failing.future[0] === s3 && !failing.dirty)
}

const binder = new Binder(live, [s0, s1], [s3])
check('a verified choice relocates the live session', binder.locate(sourceA.id, moved) && pathOfA(binder.session) === A_NEW)
check('relocation is unsaved until Save and adds no undo entry', binder.dirty && binder.past.length === 2 && binder.future.length === 1)
check('every earlier snapshot points at the relocated source and keeps its own edits',
  binder.past.every((entry) => pathOfA(entry) === A_NEW) && binder.future.every((entry) => pathOfA(entry) === A_NEW) &&
  binder.past[0].marks === s0.marks && binder.past[1].marks === s1.marks && binder.future[0].marks === s3.marks &&
  binder.past.every((entry) => entry.sources.find((source) => source.id === sourceB.id)?.path === B_PATH))
binder.undo()
check('undo of an earlier edit stays usable on the relocated source',
  binder.session.marks?.length === 1 && pathOfA(binder.session) === A_NEW && binder.future.length === 2)
binder.undo()
check('undo reaches the first state without bringing the old path back',
  binder.session.marks === undefined || binder.session.marks.length === 0)
check('the old path never returns', pathOfA(binder.session) === A_NEW)
binder.redo()
binder.redo()
binder.redo()
check('redo replays every edit on the relocated source',
  binder.session.marks?.length === 3 && pathOfA(binder.session) === A_NEW && binder.future.length === 0)

const foreign: Session = { ...s1, sources: s1.sources.map((source) =>
  source.id === sourceA.id ? { ...source, fingerprint: { sha256: sha('f'), size: 1000, mtime_ns: 1 } } : source) }
check('a snapshot holding a different document under that id is left alone',
  relocateHistory([foreign], result)[0] === foreign)
check('a snapshot that never had the source is left alone',
  relocateHistory([newSession()], result)[0].sources.length === 0)

// ---- commit behavior: a held queued updater, replayed against the newest state
/**
 * The window's state, mirrored. `setSession` only queues; `flush` runs queued
 * updaters in order against the newest state (as React does at commit) and then
 * runs the same committed-state settle step App's layout effect runs. Stacks are
 * frozen so any history write from inside an updater would throw.
 */
class Window {
  session: Session
  committed: Session
  past: readonly Session[]
  future: readonly Session[]
  documentId = 'doc-1'
  queue: Array<(prev: Session) => Session> = []
  ticket: LocateTicket | null = null
  settled: LocateTicket | null = null
  constructor(session: Session, past: Session[], future: Session[]) {
    this.session = session
    this.committed = session
    this.past = Object.freeze([...past])
    this.future = Object.freeze([...future])
  }
  setSession(updater: (prev: Session) => Session): void { this.queue.push(updater) }
  /** What App.locateOriginal does after the chooser and probe: set the ticket, queue the pure updater. */
  begin(sourceId: string, candidate: ProbeWire): { ticket: LocateTicket; updater: (prev: Session) => Session } {
    const before = this.session.sources.find((source) => source.id === sourceId)!
    const ticket: LocateTicket = { documentId: this.documentId, sourceId, before, probe: candidate }
    this.ticket = ticket
    this.settled = null
    const updater = (prev: Session): Session => commitRelocation(prev, ticket, this.documentId)
    this.setSession(updater)
    return { ticket, updater }
  }
  flush(): void {
    const before = this.committed
    let next = this.session
    for (const updater of this.queue) next = updater(next)
    this.queue = []
    this.session = next
    this.committed = next
    if (!this.ticket) return
    const settled = settleCommittedRelocation(before, next, this.ticket, this.documentId, { past: this.past, future: this.future })
    if (!settled) return
    this.past = Object.freeze(settled.past)
    this.future = Object.freeze(settled.future)
    this.settled = this.ticket
    this.ticket = null
  }
  /** The announcement App makes after the synchronous flush: only a settled ticket is success. */
  announce(ticket: LocateTicket): 'success' | 'stale' {
    const ok = this.settled === ticket
    this.ticket = null
    return ok ? 'success' : 'stale'
  }
}
const pathIn = (session: Session, id = sourceA.id): string | undefined => session.sources.find((source) => source.id === id)?.path
const withPath = (session: Session, file: string): Session => ({ ...session, sources: session.sources.map((source) =>
  source.id === sourceA.id ? { ...source, path: file } : source) })
const COMPETING = '/synthetic/other-folder/Competing Source A.pdf'

// the normal commit
const plain = new Window(live, [s0, s1], [s3])
const plainRun = plain.begin(sourceA.id, moved)
plain.flush()
check('a committed locate changes the path, carries history and is announced as success',
  pathIn(plain.session) === A_NEW && plain.announce(plainRun.ticket) === 'success' &&
  plain.past.every((entry) => pathOfA(entry) === A_NEW) && plain.future.every((entry) => pathOfA(entry) === A_NEW) &&
  plain.past.length === 2 && plain.future.length === 1)

// the updater is replayable: pure, same answer twice, never touches a stack or a ref
const replay = new Window(live, [s0, s1], [s3])
const replayRun = replay.begin(sourceA.id, moved)
const replayPast = replay.past
const replayFuture = replay.future
const firstReplay = replayRun.updater(live)
const secondReplay = replayRun.updater(live)
check('replaying the updater (React may run it twice) is pure and leaves history alone',
  frozen(firstReplay) === frozen(secondReplay) && pathIn(firstReplay) === A_NEW && pathIn(live) === A_OLD &&
  replay.past === replayPast && replay.future === replayFuture && replay.past.every((entry) => pathOfA(entry) === A_OLD))

// competing relink with the same bytes but a different path, committed after the chooser
const competing = new Window(live, [s0, s1], [s3])
const competingRun = competing.begin(sourceA.id, moved)
const newest = withPath(live, COMPETING)
const competingResult = competingRun.updater(newest)
check('a competing same-byte relink to another path is not overwritten (same object returned)',
  competingResult === newest && pathIn(competingResult) === COMPETING)
competing.session = newest
competing.committed = newest
competing.flush()
check('the competing relink keeps its path, history is untouched and no success is announced',
  pathIn(competing.session) === COMPETING && competing.announce(competingRun.ticket) === 'stale' &&
  competing.past.every((entry) => pathOfA(entry) === A_OLD) && competing.future.every((entry) => pathOfA(entry) === A_OLD))

// a newly opened document with the same source ids and bytes
const switched = new Window(live, [s0, s1], [s3])
const switchedRun = switched.begin(sourceA.id, moved)
const reopened2 = addMark(live, { page: aPages[1], kind: 'tick', nx: 0.7, ny: 0.7, size: 24 }).session
const reopenedPast = Object.freeze([s0])
const reopenedFuture = Object.freeze([s1])
switched.documentId = 'doc-2'
switched.session = reopened2
switched.committed = reopened2
switched.past = reopenedPast
switched.future = reopenedFuture
switched.flush()
check('a newly opened document with matching ids and bytes is not modified, nor its undo and redo',
  switchedRun.updater(reopened2) === reopened2 && switched.session === reopened2 && pathOfA(switched.session) === A_OLD &&
  switched.past === reopenedPast && switched.future === reopenedFuture &&
  pathOfA(reopenedPast[0]) === A_OLD && pathOfA(reopenedFuture[0]) === A_OLD && switched.announce(switchedRun.ticket) === 'stale')

// the source removed while the chooser was open: nothing changes and nothing is announced as success
const removedSession: Session = { ...live, sources: live.sources.filter((source) => source.id !== sourceA.id),
  pages: live.pages.filter((page) => page.source !== sourceA.id) }
const removed = new Window(live, [s0, s1], [s3])
const removedRun = removed.begin(sourceA.id, moved)
check('a removed source is refused by the updater with the same object',
  removedRun.updater(removedSession) === removedSession)
removed.session = removedSession
removed.committed = removedSession
removed.flush()
check('removing the source leaves state and history alone and the window does not announce success',
  removed.session === removedSession && removed.announce(removedRun.ticket) === 'stale' &&
  removed.past.every((entry) => pathOfA(entry) === A_OLD) && removed.future.every((entry) => pathOfA(entry) === A_OLD))

// a source still present but no longer eligible (identity lost) or with other bytes
const ineligible = new Window(live, [s0, s1], [s3])
const ineligibleRun = ineligible.begin(sourceA.id, moved)
const lostIdentity: Session = { ...live, sources: live.sources.map((source) =>
  source.id === sourceA.id ? { ...source, fingerprint: undefined } : source) }
const otherBytes: Session = { ...live, sources: live.sources.map((source) =>
  source.id === sourceA.id ? { ...source, fingerprint: { sha256: sha('9'), size: 1000, mtime_ns: 1 } } : source) }
check('a source that lost its identity, or now records other bytes, is refused at commit',
  ineligibleRun.updater(lostIdentity) === lostIdentity && ineligibleRun.updater(otherBytes) === otherBytes)
const wrongCandidate = new Window(live, [], [])
check('a candidate that is not the exact same document is refused at commit',
  wrongCandidate.begin(sourceA.id, probe(A_NEW, { digest: sha('c') })).updater(live) === live)

// allowed unrelated edits commit around the locate and are kept
const unrelated = new Window(live, [s0, s1], [s3])
const unrelatedRun = unrelated.begin(sourceA.id, moved)
const edited = addMark(live, { page: aPages[1], kind: 'cross', nx: 0.8, ny: 0.1, size: 24 }).session
unrelated.session = edited
unrelated.flush()
check('an unrelated edit made while choosing is kept and the locate still commits',
  pathIn(unrelated.session) === A_NEW && unrelated.session.marks === edited.marks &&
  unrelated.announce(unrelatedRun.ticket) === 'success' &&
  unrelated.past.every((entry) => pathOfA(entry) === A_NEW) && unrelated.future.every((entry) => pathOfA(entry) === A_NEW))

// the committed-state step claims only this ticket's own relocation
const bystander = new Window(live, [s0], [s3])
const bystanderRun = bystander.begin(sourceA.id, moved)
check('a commit that is not the relocation settles nothing',
  settleCommittedRelocation(live, edited, bystanderRun.ticket, 'doc-1', { past: [s0], future: [s3] }) === null &&
  settleCommittedRelocation(live, live, bystanderRun.ticket, 'doc-1', { past: [s0], future: [s3] }) === null &&
  settleCommittedRelocation(live, withPath(live, COMPETING), bystanderRun.ticket, 'doc-1', { past: [s0], future: [s3] }) === null &&
  settleCommittedRelocation(live, result.session, bystanderRun.ticket, 'doc-2', { past: [s0], future: [s3] }) === null &&
  settleCommittedRelocation(live, result.session, bystanderRun.ticket, 'doc-1', { past: [s0], future: [s3] }) !== null)

// ---- save, reopen and the data an agent reads back
const spec = toExportSpec(relocated, '/synthetic/out.pdf', { embedSession: true })
const oldSpec = toExportSpec(live, '/synthetic/out.pdf', { embedSession: true })
check('Save reads the relocated path and the recorded fingerprint',
  spec.sources[sourceA.id] === A_NEW && spec.sources[sourceB.id] === B_PATH &&
  spec.source_fingerprints?.[sourceA.id]?.sha256 === sha('a') &&
  frozen(spec.pages) === frozen(oldSpec.pages))
const reopened = parseSession(JSON.parse(JSON.stringify(toSaved(relocated))))
check('the saved session reads back with the same ids, evidence and relocated path',
  'session' in reopened && reopened.session.sources.find((source) => source.id === sourceA.id)?.path === A_NEW &&
  frozen(reopened.session.pages) === frozen(live.pages) && frozen(reopened.session.marks) === frozen(live.marks))

// ---- stale checks, and diagnostics that stay out of the new flow
check('a source that changed while the chooser was open is detected',
  sameRecordedSource(sourceA, sourceA) && !sameRecordedSource(sourceA, newA) && !sameRecordedSource(sourceA, undefined) &&
  !sameRecordedSource(sourceA, { ...sourceA, fingerprint: undefined }) &&
  !sameRecordedSource(sourceA, { ...sourceA, nPages: 3 }))
const reasons: LocateRefusal[] = ['unknown-source', 'working-copy', 'missing-identity', 'unreadable-candidate', 'wrong-source', 'same-location']
check('no message names a path, a digest or the chosen file',
  reasons.every((reason) => {
    const text = locateRefusalMessage(reason, 'Source A.pdf')
    return !/[\\/]/.test(text) && !/[0-9a-f]{32}/i.test(text) && !text.includes('Renamed') && !text.includes('—') &&
      text.includes('The binder was not changed.')
  }))

// ---- reachability and the private chooser seam
const appRoot = path.resolve(__dirname, '..')
const read = (...parts: string[]): string => readFileSync(path.join(appRoot, ...parts), 'utf8')
const appSource = read('src', 'renderer', 'src', 'App.tsx')
const mainSource = read('src', 'main', 'index.ts')
check('Locate original is a real button on screen with pages, for keyboard, mouse and touch, not tied to a Save error',
  /className: 'locate-original-trigger',[\s\S]*?attributes: \{ 'data-locate-original-trigger': '' \},\s*onSelect: startLocateOriginal/.test(appSource) &&
  /<PdfToolsMenu\s+triggerAttributes=\{\{ 'data-locate-original-trigger': '' \}\}/.test(appSource) &&
  /<button type="button" className="touch-locate-original-menu"[^>]*onClick=\{startLocateOriginal\}/.test(appSource) &&
  !/isChangedSourceStatus\(status\)[^\n]*startLocateOriginal/.test(appSource))
const locateBody = appSource.split('const locateOriginal = useCallback')[1]?.split('const startLocateOriginal')[0] ?? ''
check('the new flow reuses the relink chooser and the probe, with no save, autosave or undo-entry call',
  locateBody.includes('window.wpt.relinkSource(') && locateBody.includes('window.wpt.probe(') &&
  !/writeBinder|saveBinder|autosaveBinder|exportBinder|\bapply\(|applyWith\(|lastSaved/.test(locateBody) &&
  !locateBody.includes('past.current.push') && !locateBody.includes('[...past.current'))
const updaterText = locateBody.match(/setSession\(\(prev\) => ([^\n]*)\)\)/)?.[1] ?? ''
check('App queues only the pure commitRelocation updater, with no stack or ref write inside it',
  updaterText.startsWith('commitRelocation(prev, ticket, liveDocumentId.current)') &&
  !/past|future|tapeGesture|\.current\s*=/.test(updaterText) &&
  !/past\.current|future\.current|tapeGesture/.test(locateBody))
check('App commits synchronously and announces success only after the commit effect settled this ticket',
  locateBody.includes('flushSync(() => setSession(') &&
  locateBody.indexOf('locateSettled.current === ticket') > locateBody.indexOf('flushSync(') &&
  locateBody.indexOf('Located the original') > locateBody.indexOf('if (!committed) return setStatus(stale)') &&
  locateBody.split('Located the original').length === 2)
const settleEffect = appSource.split('const locateCommitted = useRef(session)')[1]?.split('}, [session])')[0] ?? ''
check('the commit effect owns the history rewrite and consumes the ticket only when the relocation committed',
  /useLayoutEffect\(/.test(settleEffect) && settleEffect.includes('settleCommittedRelocation(') &&
  settleEffect.includes('past.current = settled.past') && settleEffect.includes('future.current = settled.future') &&
  settleEffect.indexOf('if (!settled) return') < settleEffect.indexOf('locateTicket.current = null'))
const seam = mainSource.split('const scriptedRelinkAnswers')[1]?.split('ipcMain.handle')[0] ?? ''
check('the scripted chooser exists only behind the private background guard',
  /isDev && backgroundTest && process\.env\.WPT_DEV_RELINK_SOURCE !== undefined/.test(seam) &&
  (mainSource.match(/WPT_DEV_RELINK_SOURCE/g) ?? []).length === 2)
const handler = mainSource.split("ipcMain.handle('dialog:relinkSource'")[1]?.split("ipcMain.handle('session:confirmDiscard'")[0] ?? ''
check('a scripted answer still passes the source type check and the path grant',
  handler.indexOf('isSourcePath(target)') > 0 && handler.indexOf('authorizeOpenedInput(target)') > handler.indexOf('isSourcePath(target)'))

// ---- real engine: move a file, Save refuses while it is gone, relocate, Save, reopen
const ENGINE = path.resolve(appRoot, '..', 'engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts' : 'bin', process.platform === 'win32' ? 'python.exe' : 'python')
const FIXTURES = path.resolve(appRoot, '..', 'spike', 'fixtures')

function runEngine(command: unknown): Promise<any> {
  return new Promise((resolve, reject) => {
    const child = spawn(PY, ['-m', 'workpaper_engine.cli'], { cwd: ENGINE, env: { ...process.env, PYTHONPATH: ENGINE } })
    let out = ''
    let err = ''
    child.stdout.on('data', (data) => (out += data))
    child.stderr.on('data', (data) => (err += data))
    child.on('error', reject)
    child.on('close', () => {
      try { resolve(JSON.parse(out.trim())) } catch { reject(new Error(`engine gave no JSON: ${err.slice(0, 200)}`)) }
    })
    child.stdin.write(JSON.stringify(command))
    child.stdin.end()
  })
}

async function engineRoundTrip(): Promise<void> {
  const fixtureA = path.join(FIXTURES, 'fixture_a.pdf')
  const fixtureB = path.join(FIXTURES, 'fixture_b.pdf')
  if (!existsSync(PY) || !existsSync(fixtureA) || !existsSync(fixtureB)) {
    console.log('[skip] engine round trip: engine venv or spike fixtures are missing')
    return
  }
  const dir = mkdtempSync(path.join(tmpdir(), 'locate-original-'))
  try {
    const original = path.join(dir, 'Reviewed source.pdf')
    const decoy = path.join(dir, 'Decoy.pdf')
    copyFileSync(fixtureA, original)
    copyFileSync(fixtureB, decoy)
    const first = await runEngine({ cmd: 'probe', path: original })
    check('engine probes the reviewed source', first.ok === true)
    let session = addSource(newSession(), first.probe as ProbeWire)
    const id = session.sources[0].id
    session = addMark(session, { page: session.pages[0].id, kind: 'tick', nx: 0.2, ny: 0.2, size: 24 }).session
    const moved = path.join(dir, 'Renamed after review.pdf')
    renameSync(original, moved)
    const missing = await runEngine({ cmd: 'export', binder: toExportSpec(session, path.join(dir, 'blocked.pdf'), { embedSession: true }) })
    check('Save does not succeed while the source is missing', missing.ok === false && !existsSync(path.join(dir, 'blocked.pdf')))

    const wrong = await runEngine({ cmd: 'probe', path: decoy })
    check('a real wrong document is refused by the real probe',
      wrong.ok === true && !relocateSource(session, id, wrong.probe as ProbeWire).ok)
    const right = await runEngine({ cmd: 'probe', path: moved })
    const located = relocateSource(session, id, right.probe as ProbeWire)
    check('the real moved file is adopted', right.ok === true && located.ok)
    if (!located.ok) return
    const out = path.join(dir, 'Binder.pdf')
    const saved = await runEngine({ cmd: 'export', binder: toExportSpec(located.session, out, { embedSession: true }) })
    check('explicit Save works on the relocated source', saved.ok === true && existsSync(out))
    const opened = await runEngine({ cmd: 'open_binder', path: out })
    const parsed = parseSession(opened.binder?.session)
    check('reopen reads the saved session with the same page ids and marks',
      opened.ok === true && opened.binder.found === true && opened.binder.payload_intact === true &&
      'session' in parsed && frozen(parsed.session.pages.map((page) => page.id)) === frozen(session.pages.map((page) => page.id)) &&
      parsed.session.marks?.length === 1 && parsed.session.sources[0].path === moved)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

async function main(): Promise<number> {
  try {
    await engineRoundTrip()
  } catch (error) {
    check(`engine round trip completed (${error instanceof Error ? error.message : String(error)})`, false)
  }
  let failed = 0
  for (const [name, ok] of results) {
    if (!ok) failed += 1
    console.log(`${ok ? '[PASS]' : '[FAIL]'} ${name}`)
  }
  console.log(failed ? `${failed} of ${results.length} locate-original checks failed` : `locate original ok (${results.length} checks)`)
  return failed ? 1 : 0
}

main().then((code) => process.exit(code), (error) => { console.error(error); process.exit(1) })
