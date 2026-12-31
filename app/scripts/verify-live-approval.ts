/**
 * Approval of live agent changes: the waiting line, the plain words, the saved
 * setting, and the rule that no tool reaches the open binder unsorted.
 *
 *   npm run verify:live-approval
 *
 * The desktop half (real window, real sockets, real agents) is
 * scripts/live-approval-check.mjs.
 */
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { ApprovalQueue, MAX_WAITING_PER_CONNECTION, type Approval, type ApprovalRequest } from '../src/main/live-approval'
import { readAgentWriteMode, readPreparerInitials, writeAgentWriteMode, writePreparerInitials } from '../src/main/preferences'
import { DAMAGED_CHANGE, describeLiveChange as describeWith, isDamagedBinder, normalizeAgentWriteMode, plainText, type LiveApprovalView } from '../src/shared/live-approval'
import { LIVE_WRITE_TOOLS, REFUSED_WHEN_LIVE, WRITES_FILE_BEFORE_APPROVAL } from '../src/mcp/live-write-tools'
import { addTape, cropPages, deletePages, newSession, rotatePages, type Session } from '../src/renderer/src/session'

const describeLiveChange = (before: Session, after: Session) => describeWith(before, after, { rotatePages, cropPages, deletePages })

let passed = 0
const failures: string[] = []
const check = (name: string, ok: boolean, detail: unknown = ''): void => {
  if (ok) passed += 1
  else failures.push(name)
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}${!ok && detail !== '' ? `  ${JSON.stringify(detail)}` : ''}`)
}

// ------------------------------------------------------------ the waiting line

interface Seen { result?: 'approved'; error?: string; approval?: Approval }
function line(): {
  queue: ApprovalQueue
  views: LiveApprovalView[]
  clock: { now: number }
  ask: (over?: Partial<ApprovalRequest>) => Seen
} {
  const views: LiveApprovalView[] = []
  const clock = { now: 1_000 }
  const queue = new ApprovalQueue((view) => views.push(view), () => clock.now)
  const ask = (over: Partial<ApprovalRequest> = {}): Seen => {
    const seen: Seen = {}
    queue.request({
      connection: 1, agent: 'Agent one', revision: 5, documentId: 'doc', lines: ['x'], pages: [], ...over
    }).then(
      (approval) => { seen.result = 'approved'; seen.approval = approval },
      (error: Error) => { seen.error = error.message }
    )
    return seen
  }
  return { queue, views, clock, ask }
}
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve))
const head = (queue: ApprovalQueue): string => queue.view().current?.id ?? ''

async function queueChecks(): Promise<void> {
  {
    const { queue, ask } = line()
    const first = ask()
    const second = ask({ connection: 2, agent: 'Agent two' })
    await settle()
    check('a request waits until someone decides', !first.result && !first.error && queue.view().waiting === 2)
    check('the oldest request is offered first, with its own agent', queue.view().current?.agent === 'Agent one')
    const firstId = head(queue)
    const deciding = queue.decide(firstId, 'approve')
    await settle()
    check('approving one does not approve the next', first.result === 'approved' && !second.result && !second.error)
    check('nothing is offered while the approved change is landing', queue.view().current === null && queue.view().waiting === 1)
    check('a second decision is refused while the first is landing', !(await queue.decide(firstId, 'approve')).ok)
    first.approval?.finish()
    check('the decision reports that the change landed', (await deciding).ok)
    check('the next request is then offered', queue.view().current?.agent === 'Agent two')
    check('a used approval cannot be used again', !(await queue.decide(firstId, 'approve')).ok && !second.result)
    const secondId = head(queue)
    await queue.decide(secondId, 'reject')
    await settle()
    check('a rejected request says a person rejected it', /rejected this change/.test(second.error ?? ''), second.error)
    check('a rejected request can never be approved later', !(await queue.decide(secondId, 'approve')).ok && !second.result)
  }
  {
    const { queue, ask } = line()
    ask()
    const later = ask({ connection: 2 })
    await settle()
    const waiting = (queue as unknown as { line: Array<{ item: { id: string } }> }).line
    check('a request behind the first cannot be decided out of turn',
      !(await queue.decide(waiting[1].item.id, 'approve')).ok && !later.result)
    check('an unknown or malformed decision does nothing',
      !(await queue.decide('nope', 'approve')).ok && !(await queue.decide(head(queue), 'yes')).ok &&
      !(await queue.decide(head(queue), true)).ok && queue.view().waiting === 2)
    queue.close('Test over.')
  }
  {
    const { queue, ask } = line()
    const landed = ask()
    await settle()
    const deciding = queue.decide(head(queue), 'approve')
    await settle()
    landed.approval?.finish('the binder said no')
    const result = await deciding
    check('an approved change that did not land is reported as not applied', !result.ok && result.error === 'the binder said no')
  }
  {
    const { queue, ask, clock, views } = line()
    const slept = ask({ timeoutMs: 60_000 })
    await settle()
    const id = head(queue)
    clock.now += 60_000
    check('an expired request cannot be approved even if its timer is late', !(await queue.decide(id, 'approve')).ok)
    await settle()
    check('an expired request says so and never applies', /expired/.test(slept.error ?? '') && !slept.result, slept.error)
    check('the person is told a request expired', /expired/.test(views.at(-1)?.notice ?? ''))
    const timed = ask({ timeoutMs: 20 })
    await new Promise((resolve) => setTimeout(resolve, 80))
    check('a request nobody answers expires by itself', /expired/.test(timed.error ?? '') && queue.view().waiting === 0)
  }
  {
    const { queue, ask } = line()
    const stale = ask()
    const current = ask({ connection: 2, revision: 6 })
    await settle()
    queue.binderChanged(6, 'doc')
    await settle()
    check('a request made against an earlier binder is refused', /binder changed/.test(stale.error ?? ''), stale.error)
    check('a request made against the current binder keeps waiting', !current.error && queue.view().waiting === 1)
    queue.binderChanged(6, 'another document')
    await settle()
    check('a request for another document is refused', /binder changed/.test(current.error ?? ''))
  }
  {
    const { queue, ask } = line()
    const mine = ask()
    const theirs = ask({ connection: 2 })
    await settle()
    queue.withdraw(1)
    await settle()
    check('an agent that stops waiting takes back only its own request',
      /withdrawn/.test(mine.error ?? '') && !theirs.error && queue.view().waiting === 1)
    queue.close('Live access to this binder ended.')
    await settle()
    check('ending live access refuses everything still waiting', /ended/.test(theirs.error ?? '') && queue.view().waiting === 0)
  }
  {
    const { queue, ask } = line()
    const many = Array.from({ length: MAX_WAITING_PER_CONNECTION + 1 }, () => ask())
    const other = ask({ connection: 2 })
    await settle()
    check('one agent cannot fill the line', /Too many/.test(many.at(-1)?.error ?? '') && !many[0].error && !other.error)
    queue.close('Test over.')
  }
}

// ------------------------------------------------------------- the plain words

const base = (): Session => ({
  ...newSession(),
  sources: [{ id: 'src_1', name: 'bank.pdf', path: '/synthetic/bank.pdf', kind: 'pdf' }],
  pages: ['a', 'b', 'c', 'd'].map((id, index) => ({ id, source: 'src_1', index, rotate: 0, width: 612, height: 792 })),
  seq: 20,
  journal: [{ id: 'j1', action: 'add_note', what: 'earlier', by: 'agent' }]
}) as unknown as Session
const words = (change: (session: Session) => unknown): string => {
  const before = base()
  const after = structuredClone(before)
  const result = describeLiveChange(before, (change(after) as Session | undefined) ?? after)
  return result.lines.join(' | ')
}
const any = (session: Session): Record<string, any> => session as unknown as Record<string, any>

function wordChecks(): void {
  const says = (name: string, expected: RegExp, change: (session: Session) => unknown): void => {
    const text = words(change)
    check(`says: ${name}`, expected.test(text), text)
  }
  says('deleted pages by number', /^Delete pages 2-3$/, (s) => { s.pages = s.pages.filter((p) => !['b', 'c'].includes(p.id)) })
  says('added pages and their file', /Add 1 page from "bank\.pdf" as page 5/, (s) => { s.pages.push({ ...s.pages[0], id: 'e' }) })
  says('a new page order', /page order: .*page 4 becomes page 1/, (s) => { s.pages.unshift(s.pages.pop()!) })
  says('a turned page', /Turn page 2 90 degrees right/, (s) => { s.pages[1].rotate = 90 })
  says('a page pointed at something else', /Change what page 2 shows/, (s) => { any(s).pages[1].index = 9 })
  says('a new mark, its page and its note', /Add tick mark on page 1: "agreed"/, (s) => {
    any(s).marks = [{ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0, note: 'agreed', by: 'agent' }]
  })
  says('an unlabelled mark', /not labelled as agent work/, (s) => {
    any(s).marks = [{ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0 }]
  })
  says('a tape with its amounts', /calculator tape "Rent" on page 3: 2 lines \(\+ 1,200\.00, - 50\.25\)/, (s) => {
    any(s).tapes = [{ id: 'tp', page: 'c', title: 'Rent', by: 'agent', entries: [{ op: '+', value: 1200, addedBy: 'agent' }, { op: '-', value: 50.25, addedBy: 'agent' }] }]
  })
  says('a status by its label or id', /Set the status of page 1 to "/, (s) => { any(s).statuses = { a: { status: 'reviewed' } } })
  says('reviewer initials', /Set the reviewer initials to "ZZ"/, (s) => { s.reviewer = 'ZZ' })
  says('a run being undone', /Undo agent run "run_7"/, (s) => {
    s.journal!.push({ id: 'j2', action: 'revert_run', reverted: 'run_7', what: 'undone', by: 'agent' } as never)
  })
  says('rewritten history', /Rewrite or remove earlier entries in the binder history/, (s) => { any(s).journal = [] })
  says('a history entry in the person\'s name', /recorded as yours/, (s) => {
    s.journal!.push({ id: 'j2', action: 'x', what: 'y' } as never)
  })
  says('a part this version has no words for', /Change other binder data \(brandNewPart\)/, (s) => { any(s).brandNewPart = 1 })
  says('an empty change', /No visible change/, () => undefined)

  const flood = (s: Session): void => {
    any(s).marks = Array.from({ length: 400 }, (_, i) => ({ id: `m${i}`, kind: 'tick', page: 'a', nx: 0, ny: 0, by: 'agent' }))
    any(s).shapes = Array.from({ length: 400 }, (_, i) => ({ id: `s${i}`, kind: 'rect', page: 'b', by: 'agent' }))
    any(s).marks.push({ id: 'mine', kind: 'tick', page: 'd', nx: 0, ny: 0, note: 'forged' })
    any(s).journal = [{ id: 'jx', action: 'x', what: 'not me' }]
    s.journal!.push({ id: 'jy', action: 'x', what: 'forged entry' } as never)
    any(s).calculatorMemoryCents = 5
    s.reviewer = 'ZZ'
    any(s).brandNewPart = 1
    s.seq = 0
  }
  const flooded = words(flood)
  for (const [name, expected] of Object.entries({
    'rewritten history': /Rewrite or remove earlier/, 'an entry recorded as yours': /recorded as yours: "forged entry"/,
    'an unlabelled mark': /"forged" \(not labelled as agent work\)/, 'the calculator memory': /calculator memory/,
    'reviewer initials': /reviewer initials/, 'an unknown part': /brandNewPart/, 'reset numbering': /Reset the numbering/,
    'how many marks are left out': /And \d+ more changes to marks not listed/, 'how many shapes are left out': /And \d+ more changes to shapes not listed/
  })) check(`a flood of ordinary changes cannot hide ${name}`, expected.test(flooded), flooded.slice(-900))
  const shown = flooded.split(' | ')
  const leftOut = shown.reduce((sum, text) => sum + Number(/^And (\d+) more (?:change|warning)/.exec(text)?.[1] ?? 0), 0)
  check('a shortened list stays short and its counts add up', shown.length <= 215 && shown.filter((t) => !/^And \d+ more/.test(t)).length + leftOut === 807,
    [shown.length, leftOut])

  // Many warnings at once: ordinary lines give way first, and a cut warning is called one.
  const crowded = words((s) => {
    const forged = (id: string): object => ({ id, kind: 'tick', page: 'a', nx: 0, ny: 0 })
    any(s).marks = Array.from({ length: 101 }, (_, i) => forged(`f${i}`))
    any(s).shapes = Array.from({ length: 100 }, (_, i) => ({ id: `h${i}`, kind: 'rect', page: 'b', by: 'agent' }))
  }).split(' | ')
  check('101 warnings all stay on the card beside 100 ordinary changes',
    crowded.filter((t) => /not labelled as agent work/.test(t)).length === 101 && crowded.includes('And 1 more change to shapes not listed here'),
    crowded.slice(-3))
  const swamped = words((s) => {
    any(s).marks = Array.from({ length: 150 }, (_, i) => ({ id: `m${i}`, kind: 'tick', page: 'a', nx: 0, ny: 0, by: 'agent' }))
    any(s).journal = [...(s.journal ?? []), ...Array.from({ length: 250 }, (_, i) => ({ id: `f${i}`, by: 'reviewer', what: `forged ${i}` }))]
  }).split(' | ')
  check('warnings past the limit are counted as warnings, ahead of ordinary changes',
    swamped.filter((t) => /recorded as yours/.test(t)).length === 200 &&
    swamped.indexOf('And 50 more warnings about the binder history not listed here') === 200 &&
    swamped.at(-1) === 'And 150 more changes to marks not listed here', swamped.slice(-3))

  const change = (from: (s: Session) => void, to: (s: Session) => void): string => {
    const [x, y] = [base(), base()]
    from(x)
    to(y)
    return describeLiveChange(x, y).lines.join(' | ')
  }
  const status = (agent?: boolean, id = 'reviewed') => (s: Session): void => {
    any(s).statuses = { a: { status: id, by: 'CB', ...(agent ? { agent } : {}) } }
  }
  const nothing = (): void => undefined
  for (const [name, text, expected] of [
    ['a new status with no agent label', change(nothing, status()), /page 1 to ".*" \(not labelled as agent work\)/],
    ['a status stripped of its agent label', change(status(true), status()), /no longer labelled as agent work/],
    ['a person\'s status taken over by an agent', change(status(), status(true)), /now labelled as agent work/],
    ['a person\'s status changed in their name', change(status(), status(false, 'open')), /\(not labelled as agent work\)/],
    ['an ordinary agent status, with no warning', change(nothing, status(true)), /^Set the status of page 1 to "[^"]*"$/]
  ] as Array<[string, string, RegExp]>) check(`says: ${name}`, expected.test(text), text)

  const tape = (...entries: object[]) => (s: Session): void => {
    any(s).tapes = [{ id: 'tp', page: 'a', nx: 0, ny: 0, title: 'Rent', entries }]
  }
  const mine = { op: '+', value: 10 }
  const theirs = { op: '+', value: 20, addedBy: 'agent' }
  for (const [name, text, expected] of [
    ['a tape line stripped of its agent label', change(tape(mine, theirs), tape(mine, { op: '+', value: 20 })), /\(1 line no longer labelled as agent work\)/],
    ['a person\'s tape line claimed by an agent', change(tape(mine), tape({ ...mine, addedBy: 'agent' })), /\(1 line now labelled as agent work\)/],
    ['a new tape line with no agent label', change(tape(mine), tape(mine, { op: '+', value: 5 })), /\(1 new or changed line not labelled as agent work\)/],
    ['an ordinary agent tape line, with no warning', change(tape(mine), tape(mine, theirs)), /^Change calculator tape "Rent"[^|]*2 lines \(\+ 10\.00, \+ 20\.00\)$/]
  ] as Array<[string, string, RegExp]>) check(`says: ${name}`, expected.test(text), text)

  // One rule: anything new or changed that is not clearly agent work is a warning.
  const quiet = (text: string): boolean => !/labelled as agent work/.test(text)
  const agentTape = (...entries: object[]) => (s: Session): void => {
    any(s).tapes = [{ id: 'tp', page: 'a', nx: 0, ny: 0, title: 'Rent', by: 'agent', entries }]
  }
  const printed = { page: 'a', rect: [0.1, 0.2, 0.3, 0.4], text: '10.00' }
  const swappedKeys = { text: '10.00', rect: [0.1, 0.2, 0.3, 0.4], page: 'a' }
  const status2 = (agent: unknown) => (s: Session): void => { any(s).statuses = { a: { status: 'reviewed', agent } } }
  for (const [name, text, expected] of [
    ['an unlabelled line inside a new agent tape', change(nothing, agentTape(theirs, mine)), /^Add [^|]*\(1 new or changed line not labelled as agent work\)$/],
    ['a new tape with no label at all', change(nothing, tape(mine)), /not labelled as agent work/],
    ['a new unlabelled tape with only labelled lines', change(nothing, tape(theirs)), /^Add [^|]*\(not labelled as agent work\)$/],
    ['an unlabelled line added to an agent tape', change(agentTape(theirs), agentTape(theirs, mine)), /\(1 new or changed line not labelled/],
    ['a tape line label that is not exactly agent', change(nothing, agentTape({ ...mine, addedBy: 'Agent' })), /\(1 new or changed line not labelled/],
    ['a person\'s tape moved', change(tape(mine), (s) => { tape(mine)(s); any(s).tapes[0].nx = 0.5 }), /position or settings[^|]*\(not labelled as agent work\)$/],
    ['a person\'s tape line removed', change(tape(mine, { op: '+', value: 7 }), tape(mine)), /\(not labelled as agent work\)$/],
    ['a person\'s tape lines put in another order', change(tape(mine, { op: '+', value: 7 }), tape({ op: '+', value: 7 }, mine)), /\(not labelled as agent work\)$/],
    ['a stripped line even when its source keys are in another order',
      change(tape({ ...mine, source: printed, addedBy: 'agent' }), tape({ ...mine, source: swappedKeys })), /\(1 line no longer labelled as agent work\)/],
    ['a status label that is not exactly true', change(nothing, status2('false')), /not labelled as agent work/],
    ['a status label of 1', change(nothing, status2(1)), /not labelled as agent work/],
    ['a person\'s mark edited but left in their name', change(
      (s) => { any(s).marks = [{ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0, note: 'x' }] },
      (s) => { any(s).marks = [{ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0, note: 'y' }] }), /^Change [^|]*\(not labelled as agent work\)$/],
    ['a second item under a used id', change(
      (s) => { any(s).marks = [{ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0 }] },
      (s) => { any(s).marks = [0, 1].map(() => ({ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0 })); s.reviewer = 'ZZ' }), /Add tick mark on page 1 \(not labelled/]
  ] as Array<[string, string, RegExp]>) check(`says: ${name}`, expected.test(text), text)

  const finding = (over: object = {}) => (s: Session): void => {
    any(s).footingExceptions = [{ id: 'fx', page: 'a', detail: 'Off by 5', created: 'then', actor: 'human', followUps: [], ...over }]
  }
  const person = { actor: 'human', by: 'CB', reason: 'ok', at: 'now' }
  const robot = { ...person, actor: 'agent', run: 'r1' }
  for (const [name, text, expected] of [
    ['an exception record filed in a person\'s name', change(nothing, finding()), /not labelled as agent work/],
    ['an exception closed in a person\'s name', change(finding(), finding({ disposition: { ...person, decision: 'waived' } })), /closing decision is not labelled as agent work/],
    ['a follow-up filed in a person\'s name', change(finding(), finding({ followUps: [person] })), /\(1 new or changed entry not labelled as agent work\)/],
    ['two follow-ups filed in a person\'s name', change(finding(), finding({ followUps: [person, person] })), /\(2 new or changed entries not labelled/],
    ['an earlier follow-up removed', change(finding({ followUps: [person] }), finding()), /earlier entries in it are rewritten or removed/],
    ['a section sign-off made by an agent', change(nothing, (s) => { any(s).sectionSignoffs = [{ id: 'so' }] }), /Change section sign-offs \(not labelled as agent work\)/],
    ['an ordinary agent exception, with no warning', change(nothing, finding({ actor: 'agent', run: 'r1' })), /^Add a footing exception record on page 1$/],
    ['an ordinary agent follow-up and proposal, with no warning',
      change(finding(), finding({ followUps: [robot], proposals: [{ ...robot, decision: 'resolved' }] })), /^Change the position or settings of a footing exception record on page 1$/],
    ['a deleted page that had an exception, with no false warning', change(finding(), (s) => {
      finding({ removedPage: { pageNumber: 1, label: '1' } })(s)
      s.pages = s.pages.slice(1)
    }), /^Delete page 1 \| Keep 1 footing exception record from the deleted page$/]
  ] as Array<[string, string, RegExp]>) check(`says: ${name}`, expected.test(text), text)

  // The note a deleted page leaves on its exceptions must be the one the app writes.
  const badNote = /footing exception record[^|]*\(its deleted page note is wrong or missing\)/
  let realDelete = base()
  for (const actor of ['human', 'agent']) {
    const without = base()
    const withFinding = base()
    finding({ actor })(withFinding)
    realDelete = deletePages(withFinding, ['a'])
    // The exception is either there already, or made in the same change that deletes its page.
    for (const [kind, start] of [['an earlier', withFinding], ['a new', without]] as const) {
      const real = describeLiveChange(start, realDelete).lines.join(' | ')
      check(`a real page deletion keeps the note on ${kind} ${actor} exception without a warning about it`,
        /Delete page 1/.test(real) && !badNote.test(real) && (quiet(real) || (kind === 'a new' && actor === 'human')), real)
      for (const [name, removedPage] of [
        ['page number', { pageNumber: 99, label: '1' }], ['page label', { pageNumber: 1, label: 'FAKE' }], ['note at all', undefined]
      ] as const) {
        const forgedDelete = structuredClone(realDelete)
        any(forgedDelete).footingExceptions[0].removedPage = removedPage
        const text = describeLiveChange(start, forgedDelete).lines.join(' | ')
        check(`warns when a deleted page leaves ${kind} ${actor} exception the wrong ${name}`, badNote.test(text), text)
      }
      const live = structuredClone(withFinding)
      any(live).footingExceptions[0].removedPage = { pageNumber: 1, label: '1' }
      const text = describeLiveChange(start, live).lines.join(' | ')
      check(`warns when ${kind} ${actor} exception says its page is deleted and it is not`, badNote.test(text), text)
    }
  }

  // Damaged data is refused whole, and never by a crash.
  const refusal = (from: (s: Session) => void, to: (s: Session) => void): string => {
    try {
      return `accepted: ${change(from, to)}`
    } catch (error) {
      return (error as Error).message
    }
  }
  for (const key of ['pages', 'sources', 'marks', 'tapes', 'shapes', 'links', 'bookmarks', 'graphicStamps',
    'footingExceptions', 'sectionSignoffs', 'statusDefs', 'journal']) {
    for (const bad of [null, 'text', 7, [], {}]) {
      const text = refusal(nothing, (s) => { any(s)[key] = [...(any(s)[key] ?? []), bad] })
      check(`refuses ${JSON.stringify(bad)} in the list of ${key}`, text === DAMAGED_CHANGE, text)
    }
    const text = refusal(nothing, (s) => { any(s)[key] = { length: 1 } })
    check(`refuses ${key} that is not a list`, text === DAMAGED_CHANGE, text)
  }
  for (const [name, to] of [
    ['a follow-up that is not a list', finding({ followUps: { ...person } })],
    ['proposals that are not a list', finding({ proposals: 'resolved' })],
    ['a damaged follow-up', finding({ followUps: [null] })],
    ['a damaged closing decision', finding({ disposition: 'waived' })],
    ['a damaged tape line', agentTape('20.00' as unknown as object)],
    ['a tape line with no usable amount', agentTape({ op: '+', value: '20.00', addedBy: 'agent' })],
    ['a tape with no lines list', (s: Session) => { agentTape()(s); any(s).tapes[0].entries = null }],
    ['a page status that is not a record', (s: Session) => { any(s).statuses = { a: 'reviewed' } }],
    ['page statuses in a list', (s: Session) => { any(s).statuses = [] }],
    ['two pages with one id', (s: Session) => { s.pages = [...s.pages, s.pages[0]] }],
    ['a page turned by a word', (s: Session) => { any(s).pages[0].rotate = 'left' }]
  ] as Array<[string, (s: Session) => void]>) {
    const text = refusal(nothing, to)
    check(`refuses ${name}`, text === DAMAGED_CHANGE, text)
  }
  const mine2 = refusal((s) => { any(s).marks = [null] }, nothing)
  check('an open binder that is already damaged says so', /open binder holds damaged data/.test(mine2), mine2)
  const stamped = base()
  any(stamped).graphicStamps = [{ label: 'Paid', meaning: 'Paid', assetId: 'x' }]
  check('a stamp design, which has a label and no id, is not called damaged', !isDamagedBinder(stamped))
  check('a new binder and one with everything on it are not called damaged',
    !isDamagedBinder(JSON.parse(JSON.stringify(newSession()))) && !isDamagedBinder(JSON.parse(JSON.stringify(realDelete))))

  const reordered = change(tape({ ...mine, source: printed }), tape({ ...mine, source: swappedKeys }, theirs))
  check('the same line with its keys in another order gives no false warning', quiet(reordered), reordered)
  const run = (s: Session): Session => ({ ...s, activeRun: 'run_1' })
  const made = describeLiveChange(base(), addTape(run(base()), { page: 'a', nx: 0, ny: 0, title: 'Rent', entries: [{ op: '+', value: 5 }] }).session).lines.join(' | ')
  check('a tape made by the app\'s own agent tool gives no warning', /Add calculator tape/.test(made) && quiet(made), made)
  const byHand = addTape(base(), { page: 'a', nx: 0, ny: 0, entries: [{ op: '+', value: 5 }] }).session.tapes![0]
  check('a person\'s own tape is never labelled as agent work', byHand.by === undefined && byHand.entries[0].addedBy === undefined, byHand)

  const drawn = base()
  Object.assign(any(drawn), {
    marks: [{ id: 'mk', kind: 'tick', page: 'b', nx: 0.137, ny: 0.713 }],
    shapes: [{ id: 'sh', kind: 'rect', page: 'b', nx: 0.1, ny: 0.2, nx2: 0.33, ny2: 0.47 }],
    links: [{ id: 'ln', page: 'b', target: 'a', rect: [0.1, 0.2, 0.3, 0.4] }],
    tapes: [{ id: 'tp', page: 'b', nx: 0.21, ny: 0.37, entries: [{ op: '+', value: 1, source: { ...printed, page: 'b' } }] }]
  })
  const once = describeLiveChange(drawn, rotatePages(drawn, ['b'], 90)).lines.join(' | ')
  const twice = describeLiveChange(drawn, rotatePages(rotatePages(drawn, ['b'], 90), ['b'], 90)).lines.join(' | ')
  check('turning a page does not warn about each mark that turns with it',
    once === 'Turn page 2 90 degrees right' && twice === 'Turn page 2 180 degrees right', [once, twice])
  const shifted = rotatePages(drawn, ['b'], 90)
  any(shifted).marks[0].nx += 0.01
  const alsoMoved = describeLiveChange(drawn, shifted).lines.join(' | ')
  check('a mark moved while its page is turned still warns', /position or settings of tick mark on page 2 \(not labelled/.test(alsoMoved), alsoMoved)
  const left = rotatePages(drawn, ['b'], 90)
  any(left).marks = structuredClone(any(drawn).marks)
  const leftBehind = describeLiveChange(drawn, left).lines.join(' | ')
  check('a mark left behind when its page is turned still warns', /position or settings of tick mark on page 2 \(not labelled/.test(leftBehind), leftBehind)

  const kept: [number, number, number, number] = [0.05, 0.05, 0.95, 0.9]
  const cut = (s: Session, crop?: typeof kept): Session => {
    const res = cropPages(s, [{ id: 'b', ...(crop ? { crop } : {}) }])
    if ('error' in res) throw new Error(res.error)
    return res.session
  }
  const cropLine = describeLiveChange(drawn, cut(drawn, kept)).lines.join(' | ')
  check('cropping a page is one plain line, not a warning for each mark on it',
    cropLine === 'Crop page 2, hiding these points: 30.6 left, 39.6 top, 30.6 right, 79.2 bottom', cropLine)
  const uncropLine = describeLiveChange(cut(drawn, kept), cut(cut(drawn, kept))).lines.join(' | ')
  check('removing a crop is one plain line', uncropLine === 'Remove the crop from page 2', uncropLine)
  const both = describeLiveChange(drawn, cut(rotatePages(drawn, ['b'], 90), kept)).lines.join(' | ')
  check('a page turned and cropped at once says both and nothing else',
    /^Turn page 2 90 degrees right \| Crop page 2, hiding [^|]+$/.test(both), both)
  const dragged = cut(drawn, kept)
  any(dragged).marks[0].nx += 0.01
  const alsoDragged = describeLiveChange(drawn, dragged).lines.join(' | ')
  check('a mark moved while its page is cropped still warns', /position or settings of tick mark on page 2 \(not labelled/.test(alsoDragged), alsoDragged)
  const hiding = structuredClone(drawn)
  any(hiding).pages[1].crop = [0.5, 0.5, 1, 1]
  const hidden = describeLiveChange(drawn, hiding).lines.join(' | ')
  check('a crop that hides a mark is a warning', /Hide work with a crop: 1 .* on page 2 would be cut off or hidden\./.test(hidden) && !/Nothing was cropped|Crop less/.test(hidden), hidden)
  const gone = structuredClone(hiding)
  any(gone).marks = []
  const goneLines = describeLiveChange(drawn, gone).lines.join(' | ')
  check('a crop does not warn about work the same change deletes', !/Hide work with a crop: [^|]*mark/.test(goneLines), goneLines)
  check('a crop that leaves marks where they were is still named', /Crop page 2, hiding/.test(hidden), hidden)
  any(hiding).pages[1].crop = [0.5, 0.5, 0.5, 1]
  let refusedCrop = ''
  try { describeLiveChange(drawn, hiding) } catch (error) { refusedCrop = (error as Error).message }
  check('a damaged crop is refused', /damaged binder/.test(refusedCrop), refusedCrop)

  const relabel = (from: string | undefined, to: string | undefined): string => {
    const make = (by: string | undefined): Session => {
      const s = base()
      any(s).marks = [{ id: 'mk', kind: 'tick', page: 'a', nx: 0, ny: 0, ...(by ? { by } : {}) }]
      return s
    }
    return describeLiveChange(make(from), make(to)).lines.join(' | ')
  }
  check('says: agent work passed off as the person\'s', /no longer labelled as agent work/.test(relabel('agent', undefined)), relabel('agent', undefined))
  check('says: the person\'s work claimed by an agent', /now labelled as agent work/.test(relabel(undefined, 'agent')), relabel(undefined, 'agent'))

  // Any field of a saved session that changes must produce a line of its own.
  const samples: Record<string, unknown> = {
    sources: [], pages: [], titles: { k: 'x' }, bookmarks: [{ id: 'b', page: 'a', title: 't' }], bookmarkPages: { k: 'b' },
    marks: [{ id: 'm', page: 'a', kind: 'tick' }], graphicAssets: { a: {} }, graphicStamps: [{ label: 'g' }],
    links: [{ id: 'l', page: 'a', target: 'b' }], reviewer: 'QQ', stamps: ['TB'], legend: { TB: 'trial balance' },
    tapes: [{ id: 't', page: 'a', entries: [] }], calculatorMemoryCents: 5, footingExceptions: [{ id: 'f', followUps: [] }],
    sectionSignoffs: [{ id: 's' }], shapes: [{ id: 'h', page: 'a', kind: 'rect' }], statusDefs: [{ id: 'z', label: 'Z' }],
    statuses: { a: { status: 'z' } }, statusParts: { label: false }, numbering: { on: true }, handoff: { a: 1 }, cover: { path: 'x' },
    originals: ['0'.repeat(64)], originalPaths: ['/synthetic/Original.pdf']
  }
  const silent = Object.entries(samples).filter(([key, value]) =>
    /No visible change/.test(words((s) => { any(s)[key] = value }))).map(([key]) => key)
  check('no part of the binder can change without being named', silent.length === 0, silent)
  const source = readFileSync('src/renderer/src/session.ts', 'utf8')
  const body = source.slice(source.indexOf('export interface Session {'))
  const fields = [...body.slice(0, body.indexOf('\n}')).matchAll(/^ {2}(\w+)\??:/gm)].map((m) => m[1])
  const unsampled = fields.filter((key) => !(key in samples) && !['formatVersion', 'seq', 'journal', 'activeRun'].includes(key))
  check('every saved field of a session is covered by that check', fields.length > 20 && unsampled.length === 0, unsampled)

  check('agent text cannot break or reorder its line', plainText('ok\n\u202eevil\u200b\u0007 x') === 'ok evil x', plainText('ok\n\u202eevil\u200b\u0007 x'))
  check('the Arabic letter mark is stripped too', plainText('a\u061cb') === 'ab')
  const pages = describeLiveChange(base(), { ...base(), pages: base().pages.slice(1) }).pages
  check('the page of a deletion is offered to look at', pages.some((page) => page.id === 'a' && page.number === 1))
}

// ----------------------------------------------------------------- the setting

async function settingChecks(): Promise<void> {
  const dir = mkdtempSync(path.join(tmpdir(), 'ledgerpdf-approval-'))
  try {
    check('a first run keeps today\'s behavior: agents write directly', (await readAgentWriteMode(dir)) === 'direct')
    await writePreparerInitials(dir, 'ab')
    check('an existing profile without the setting is unchanged', (await readAgentWriteMode(dir)) === 'direct')
    await writeAgentWriteMode(dir, 'ask')
    check('asking is remembered beside the other preferences',
      (await readAgentWriteMode(dir)) === 'ask' && (await readPreparerInitials(dir)) === 'AB')
    await writeAgentWriteMode(dir, 'direct')
    check('writing directly is remembered', (await readAgentWriteMode(dir)) === 'direct')
    writeFileSync(path.join(dir, 'preferences.json'), '{"agentWrites":"dir')
    check('a damaged preferences file asks rather than writes', (await readAgentWriteMode(dir)) === 'ask')
    check('an unknown saved value asks rather than writes',
      normalizeAgentWriteMode('sometimes') === 'ask' && normalizeAgentWriteMode(null) === 'ask' && normalizeAgentWriteMode(false) === 'ask')
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

// ------------------------------------------------------------------- the tools

/**
 * Every tool that does not change the open binder. A new tool belongs in this
 * list or in LIVE_WRITE_TOOLS, decided by reading what it does.
 */
const NOT_LIVE_WRITES = `
binder_annotations binder_bookmark_index_preview binder_bookmarks binder_capture_bookmark_template binder_comments
binder_comments_export binder_connector_peer binder_current_page binder_exception_register_preview
binder_export_bookmark_template binder_export_exception_register binder_export_stamp_library binder_find
binder_graphic_stamps binder_history binder_import_bookmark_template binder_inventory binder_mark_inventory
binder_preview_repagination binder_read_cells binder_read_page binder_recipient_page_preview binder_review_queue
binder_status binder_summary binder_tape_grand_total binder_tape_rows
comment_reply_apply comment_reply_info comment_reply_preview compare_pdf_info compare_pdf_pages compare_pdf_range
crop_page_apply crop_page_info crop_page_preview
document_analyze document_batch_status document_batch_submit document_classify_pages document_convert_to_pdf
document_export_excel document_export_pptx document_export_universal document_export_word document_extract_by_mode
document_extraction_audit document_financial_classify document_financial_parse_amount document_financial_validate
document_get_ir document_layout_reconstruct document_ocr_correct_word document_ocr_quality_report document_ocr_region
document_ocr_run document_ocr_searchable_pdf document_separation_detect document_separation_export
document_tables_correct document_tables_extract document_tables_save_config document_tax_recognize
document_template_apply document_template_batch_excel document_template_match document_workpaper_create_tape
document_workpaper_sync_exceptions
edit_copy_apply edit_copy_preview edit_copy_restore edit_copy_targets extract_apply extract_info extract_preview
form_author_apply form_author_preview form_batch_apply form_batch_preview form_calc_preview form_fields
form_fill_apply form_fill_preview image_copy_apply image_copy_preview image_copy_targets image_move_apply
image_move_preview image_resize_apply image_resize_preview inspect_document_properties_for_copy
inspect_pdf_accessibility native_note_apply native_note_info native_note_preview
pdf_apply_insert_object pdf_apply_insert_text_box pdf_apply_paragraph_edit pdf_compare_edited_copy
pdf_handoff_list pdf_handoff_propose pdf_inspect_accessibility_structure pdf_inspect_editable_content
pdf_inspect_fonts pdf_preview_insert_object pdf_preview_insert_text_box pdf_preview_paragraph_edit
pdf_compress_copy
pdf_export_pdfa_copy pdf_export_xfdf pdf_import_xfdf pdf_ocr_batch_copy pdf_page_export pdf_print_preflight
pdf_read_comment_statuses pdf_redact_sensitive_text_apply pdf_redact_sensitive_text_preview pdf_sanitize_copy
pdf_search_sensitive_text pdf_set_comment_status pdf_stamp_copy pdf_table_to_excel pdf_validate_signatures
preview_document_properties_copy probe_pdf production_a11y_audit production_a11y_tree
production_attachments_inspect production_cleanup_blanks production_cleanup_classify production_cleanup_preview
production_handoff_list production_handoff_propose production_marks_preview production_operation_apply
production_operation_preview production_page_boxes_inspect production_preflight_profile production_space_analyze
production_standards_inspect production_workflows_list redaction_batch_apply redaction_batch_preview
redaction_copy_apply redaction_copy_info redaction_copy_preview revision_compare_cancel revision_compare_evidence
revision_compare_page revision_compare_propose_mapping revision_compare_start revision_compare_status
revision_report_export revision_report_preview revision_rollforward_apply revision_rollforward_preview
save_document_properties_copy searchable_copy_apply searchable_copy_info searchable_copy_preview
split_pdf_apply split_pdf_handoff_list split_pdf_handoff_propose split_pdf_info split_pdf_preview
text_highlight_apply text_highlight_find text_highlight_preview`.trim().split(/\s+/)

async function toolChecks(): Promise<void> {
  const client = new Client({ name: 'approval-coverage', version: '1' })
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [path.resolve('out/mcp-server.cjs')],
    env: { ...(process.env as Record<string, string>), WPT_NO_LIVE: '1', LEDGERPDF_TOOLS: '' }
  }))
  const registered = (await client.listTools()).tools.map((tool) => tool.name)
  await client.close()

  const sorted = new Set([...LIVE_WRITE_TOOLS, ...REFUSED_WHEN_LIVE, ...NOT_LIVE_WRITES])
  const unsorted = registered.filter((name) => !sorted.has(name))
  check(`every one of the ${registered.length} agent tools is sorted as changing the open binder or not`, unsorted.length === 0, unsorted)
  const gone = [...sorted].filter((name) => !registered.includes(name))
  check('the lists name no tool that is gone', gone.length === 0, gone)
  const twice = [...LIVE_WRITE_TOOLS].filter((name) => REFUSED_WHEN_LIVE.has(name) || NOT_LIVE_WRITES.includes(name))
  check('no tool is sorted twice', twice.length === 0, twice)
  check('tools that also write a file are live write tools', [...WRITES_FILE_BEFORE_APPROVAL].every((name) => LIVE_WRITE_TOOLS.has(name)))

  // What the tools do must agree with how they are sorted.
  const server = readFileSync('src/mcp/server.ts', 'utf8')
  const bodies = server.split(/\nregisterTool\(/).slice(1)
  const writing = bodies.filter((body) => /\bmutating\(|(^|[^.\w])session = /m.test(body))
    .map((body) => body.match(/'([a-z_0-9]+)'/)?.[1] ?? '')
  const wrong = writing.filter((name) => !LIVE_WRITE_TOOLS.has(name) && !REFUSED_WHEN_LIVE.has(name))
  check('every tool whose code changes the binder is on the write list', writing.length > 25 && wrong.length === 0, wrong)
  const idle = [...LIVE_WRITE_TOOLS].filter((name) => !writing.includes(name))
  check('every tool on the write list really changes the binder', idle.length === 0, idle)
  const open = [...REFUSED_WHEN_LIVE].filter((name) =>
    !/if \(owner\)/.test(bodies.find((body) => body.includes(`'${name}'`)) ?? ''))
  check('new, open and save still refuse on the open binder', open.length === 0, open)

  // One way in: a second one would be a way round the person.
  const count = (file: string, pattern: RegExp): number => [...readFileSync(file, 'utf8').matchAll(pattern)].length
  check('the agent server publishes to the open binder in one place', count('src/mcp/server.ts', /\.push\(changed,/g) === 1 &&
    count('src/mcp/server.ts', /owner\.push\(/g) === 0)
  check('the app hands an agent change to the window in one place', count('src/main/index.ts', /askRenderer\('push'/g) === 1 &&
    count('src/main/index.ts', /send\('live:request'/g) === 1)
  const host = readFileSync('src/main/live-host.ts', 'utf8')
  const verbs = [...host.matchAll(/verb [!=]== '(\w+)'/g)].map((m) => m[1]).sort()
  check('the agent socket has no verb for approving or for the setting',
    JSON.stringify([...new Set(verbs)]) === JSON.stringify(['hello', 'pull', 'push', 'withdraw']), verbs)
}

async function main(): Promise<void> {
  await queueChecks()
  wordChecks()
  await settingChecks()
  await toolChecks()
  console.log(`\n${passed}/${passed + failures.length} live approval checks passed`)
  if (failures.length) {
    console.log(`FAILED:\n  ${failures.join('\n  ')}`)
    process.exit(1)
  }
}
void main().catch((error) => {
  console.error(error)
  process.exit(1)
})
