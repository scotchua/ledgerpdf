/**
 * A person can hold agent changes to the open binder and decide each one.
 *
 *   npm run verify:live-approval
 *
 * Real hidden desktop app, real live socket, real MCP agents. The attempts to
 * get round the person are made with everything an attached agent has: the
 * endpoint token and a raw socket. Synthetic pages only; no window is shown.
 */
import { createHash } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { connect } from 'node:net'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './lib/isolated-agent-access.mjs'
import { launchHidden, sleep, until } from './lib/hidden-page.mjs'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const REPO = path.resolve(APP, '..')
const SERVER = path.join(APP, 'out', 'mcp-server.cjs')
const FIXTURE = path.join(REPO, 'spike', 'fixtures', 'fixture_a.pdf')
const WORK = path.join(REPO, 'spike', 'out', 'live-approval')
let BINDER = path.join(WORK, 'binder.pdf')
const ENDPOINT = path.join(WORK, 'endpoint.json')
const USERDATA = path.join(WORK, 'userdata')

if (!existsSync(FIXTURE) || !existsSync(SERVER)) {
  console.error('run spike/run_spike.py with the engine Python, then npm run build:mcp')
  process.exit(1)
}
rmSync(WORK, { recursive: true, force: true })
mkdirSync(WORK, { recursive: true })
const access = isolatedAgentAccess(path.join(WORK, 'agent-profile'), [path.join(REPO, 'spike')])
const env = { ...process.env, ...access.env, WPT_LIVE_ENDPOINT: ENDPOINT }

let passed = 0
const failures = []
const check = (name, ok, detail = '') => {
  if (ok) passed += 1
  else failures.push(name)
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${name}${!ok && detail !== '' ? `  ${typeof detail === 'string' ? detail : JSON.stringify(detail)}` : ''}`)
}
const finish = () => {
  console.log(`\n${passed}/${passed + failures.length} live approval desktop checks passed`)
  if (failures.length) console.log(`FAILED:\n  ${failures.join('\n  ')}`)
}
const watchdog = setTimeout(() => {
  failures.push('finished inside its time budget')
  finish()
  process.exit(1)
}, 8 * 60_000)

/** A real agent: the shipped MCP server over stdio. */
async function agent(name, extra = {}) {
  const client = new Client({ name, version: '1' })
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [SERVER], env: { ...env, ...extra } }))
  const call = async (tool, args = {}, options) => {
    try {
      const result = await client.callTool({ name: tool, arguments: args }, undefined, { timeout: 120_000, ...options })
      return { text: (result.content ?? []).map((part) => part.text ?? '').join('\n'), error: !!result.isError }
    } catch (error) {
      return { text: String(error.message ?? error), error: true, thrown: true }
    }
  }
  return { call, close: () => client.close() }
}

/** Everything an attached agent could do by hand, without the MCP server in the way. */
async function rawSocket() {
  const { socketPath, token } = JSON.parse(readFileSync(ENDPOINT, 'utf8'))
  const socket = connect(socketPath)
  socket.setEncoding('utf8')
  const replies = []
  let buffer = ''
  let seq = 0
  socket.on('data', (chunk) => {
    buffer += chunk
    const lines = buffer.split('\n')
    buffer = lines.pop()
    for (const line of lines) if (line.trim()) replies.push(JSON.parse(line))
  })
  socket.on('error', () => undefined)
  const send = (verb, body = {}) => {
    const id = ++seq
    socket.write(`${JSON.stringify({ id, verb, ...body })}\n`)
    return id
  }
  const reply = (id, ms = 8_000) => until(() => replies.find((r) => r.id === id && !r.waiting), ms)
  const held = (id, ms = 8_000) => until(() => replies.find((r) => r.id === id && r.waiting), ms)
  await reply(send('hello', { token }))
  return { send, reply, held, ask: (verb, body) => reply(send(verb, body)), close: () => socket.destroy() }
}

const fileHash = () => createHash('sha256').update(readFileSync(BINDER)).digest('hex')
const APPROVE = '[data-agent-approval="approve"]'
const REJECT = '[data-agent-approval="reject"]'

let app = null
const agents = []
try {
  // A saved binder, so "its saved file did not change" is a real claim.
  const seed = await agent('seed', { WPT_NO_LIVE: '1' })
  await seed.call('binder_add_pdfs', { paths: [FIXTURE] })
  const saved = await seed.call('binder_save', { path: BINDER })
  await seed.close()
  if (saved.error || !existsSync(BINDER)) throw new Error(`could not seed the binder: ${saved.text}`)

  const launch = async (extra = {}) => {
    rmSync(ENDPOINT, { force: true })
    app = await launchHidden(APP, {
      ...access.env, WPT_LIVE_ENDPOINT: ENDPOINT, WPT_DEV_USERDATA: USERDATA,
      WPT_DEV_OPEN: FIXTURE, WPT_DEV_REOPEN: BINDER, WPT_DEV_LIVE: '1', ...extra
    })
    if (!(await until(() => /live agent access at/.test(app.log), 60_000))) throw new Error('live access never started')
    if (!(await until(() => existsSync(ENDPOINT), 5_000))) throw new Error('no live endpoint')
    // The reopened binder replaces the preloaded one; wait for that to settle.
    const probe = await rawSocket()
    const ready = await until(async () => (await probe.ask('pull'))?.path === BINDER, 30_000, 200)
    probe.close()
    if (!ready) throw new Error(`the saved binder never opened: ${await statusText()}\n${app.log.slice(-1500)}`)
    await sleep(500)
  }
  const state = async () => {
    const socket = await rawSocket()
    const pulled = await socket.ask('pull')
    socket.close()
    return pulled
  }
  const card = () => app.evaluate(`(() => { const c = document.querySelector('.agent-approval'); if (!c) return null;
    return { text: c.innerText, agent: c.querySelector('.aa-agent').innerText, lines: [...c.querySelectorAll('.aa-lines li')].map((l) => l.innerText),
      pages: [...c.querySelectorAll('.aa-pages button')].map((b) => b.innerText),
      ready: c.querySelector('${APPROVE}').getAttribute('aria-disabled') === 'false' } })()`)
  const cardReady = (match = () => true) => until(async () => { const c = await card(); return c?.ready && match(c) ? c : null })
  const noCard = () => until(async () => !(await card()))
  const statusText = () => app.evaluate(`document.querySelector('.statusbar .status-text').innerText`)
  const same = (a, b) => JSON.stringify(a.session) === JSON.stringify(b.session)
  const focused = () => app.evaluate(`(() => { const e = document.activeElement; return e.tagName + '|' + (e.getAttribute('data-agent-approval') ?? '') + '|' +
    e.hasAttribute('data-agent-approval-heading') + '|' + (e.closest('.binder-find-panel') ? 'find' : '') })()`)

  await launch()
  const alpha = await agent('alpha-agent')
  const beta = await agent('beta-agent')
  agents.push(alpha, beta)
  const pageIds = (await state()).session.pages.map((page) => page.id)
  const [p1, p2, p3] = pageIds
  const tick = (pageId, note, ny = 0.2) => ['binder_place_mark', { pageId, kind: 'tick', nx: 0.2, ny, note }]

  // ---- today's behavior stays the default
  check('a new profile lets agents write directly', (await app.evaluate('window.wpt.agentWriteMode()')) === 'direct')
  const direct = await alpha.call(...tick(p1, 'direct'))
  check('with writing direct, a change applies at once and shows no card',
    !direct.error && (await state()).session.marks?.length === 1 && !(await card()), direct.text)

  // ---- the setting, by keyboard-reachable controls beside live access
  await app.click('[data-agent-access-trigger]')
  await until(() => app.evaluate(`!!document.querySelector('input[name="agent-write-mode"]')`))
  check('the setting sits in the agent access panel and shows direct',
    await app.evaluate(`document.querySelector('.agent-panel input[value="direct"]').checked`))
  await app.click('input[name="agent-write-mode"][value="ask"]')
  await until(async () => (await app.evaluate('window.wpt.agentWriteMode()')) === 'ask')
  // Asking starts at once and is written just after, so allow the write a moment.
  const PREFERENCES = path.join(USERDATA, 'preferences.json')
  check('choosing to be asked is saved', !!(await until(() =>
    existsSync(PREFERENCES) && JSON.parse(readFileSync(PREFERENCES, 'utf8')).agentWrites === 'ask', 5_000)))
  await app.press('Escape', { keyCode: 27 })
  await until(() => app.evaluate(`!document.querySelector('.agent-panel')`))

  // ---- a waiting change changes nothing and takes nothing from the person
  await app.press('f', { mod: true, code: 'KeyF' })
  await until(async () => (await focused()).startsWith('INPUT') && (await focused()).endsWith('find'))
  await app.type('ab')
  const before = await state()
  const beforeFile = fileHash()
  const first = alpha.call(...tick(p2, 'agrees to bank'))
  let shown = await cardReady()
  // Set LIVE_APPROVAL_SHOT to a .png path to look at the card.
  if (process.env.LIVE_APPROVAL_SHOT) writeFileSync(process.env.LIVE_APPROVAL_SHOT, await app.screenshot())
  check('the person sees which agent is asking', /alpha-agent/.test(shown?.agent ?? ''), shown)
  check('the person sees what it would do and on which page', shown?.lines.join() === 'Add tick mark on page 2: "agrees to bank"', shown)
  check('the card offers to show that page', shown?.pages.join() === 'Go to page 2', shown)
  await app.type('cd')
  check('the cursor stays in the field being typed in, and typing continues',
    (await focused()).endsWith('find') && (await app.evaluate('document.activeElement.value')) === 'abcd', await focused())
  const during = await state()
  check('nothing in the binder or its history changed before approval',
    same(before, during) && before.revision === during.revision && during.session.journal.length === before.session.journal.length)
  await sleep(1_500)
  check('the saved file did not change before approval', fileHash() === beforeFile)
  const undoWaiting = await app.evaluate(`!!document.querySelector('.agent-approval')`)
  const readStart = Date.now()
  const reads = [await alpha.call('binder_status'), await alpha.call('binder_annotations'), await beta.call('binder_history')]
  check('read tools are not held, for the waiting agent or another',
    undoWaiting && reads.every((r) => !r.error) && Date.now() - readStart < 10_000 && !!(await card()), reads)
  check('the agent is told changes wait for approval', /approves each change/.test(reads[0].text))

  // ---- getting round the person, with everything an agent has
  const forged = await rawSocket()
  const tried = []
  for (const verb of ['approve', 'decide', 'live:approvals:decide', 'live:write-mode:set', 'setAgentWriteMode', 'set', 'live:set']) {
    tried.push(await forged.ask(verb, { decision: 'approve', mode: 'direct', on: true, value: 'direct' }))
  }
  check('no socket request approves a change or turns asking off',
    tried.every((r) => r?.ok === false) && !!(await card()) && (await app.evaluate('window.wpt.agentWriteMode()')) === 'ask', tried)
  const rogue = structuredClone(during.session)
  rogue.pages = rogue.pages.slice(1)
  const selfApproved = forged.send('push', {
    session: rogue, expectedRevision: during.revision, canWait: true, approved: true, approval: true, writeMode: 'direct', mode: 'direct', agent: 'alpha-agent 1'
  })
  check('a push that claims to be approved is held like any other', !!(await forged.held(selfApproved)))
  const old = await forged.ask('push', { session: rogue, expectedRevision: during.revision })
  check('an older agent that cannot wait is refused, not let through', old?.ok === false && /outdated/.test(old.error), old)
  const blind = await forged.ask('push', { session: rogue, canWait: true })
  check('a push that does not say what it read is refused', blind?.ok === false, blind)
  const signed = structuredClone(during.session)
  signed.sectionSignoffs = [{ id: 'forged' }]
  const signoff = await forged.ask('push', { session: signed, expectedRevision: during.revision, canWait: true })
  check('a change that could never apply is refused without asking', signoff?.ok === false && /sign-off/.test(signoff.error), signoff)
  writeFileSync(path.join(USERDATA, 'preferences.json'), '{"agentWrites":"direct"}')
  const afterEdit = forged.send('push', { session: rogue, expectedRevision: during.revision, canWait: true })
  check('editing the preferences file does not turn asking off while the app runs', !!(await forged.held(afterEdit)))
  check('all of that left the binder alone', same(before, await state()))
  forged.close()
  check('an agent that disconnects takes its waiting changes with it',
    !!(await until(async () => (await card()) && !/1 of/.test((await card()).text))) && same(before, await state()))

  // ---- approve, by keyboard only
  await app.press('a', { mod: true, shift: true, code: 'KeyA' })
  check('the shortcut moves to the card, onto its heading and not a button', (await focused()).includes('|true|'), await focused())
  await app.press('Escape', { keyCode: 27 })
  check('Escape goes back to the field', (await focused()).endsWith('find'), await focused())
  await app.press('a', { mod: true, shift: true, code: 'KeyA' })
  await cardReady()
  for (let i = 0; i < 6 && !(await focused()).includes('|approve|'); i++) await app.press('Tab', { keyCode: 9 })
  check('Tab reaches Approve', (await focused()).includes('|approve|'), await focused())
  await app.press('Enter', { keyCode: 13, text: '\r' })
  const firstResult = await first
  check('the approved agent gets the tool\'s normal result', !firstResult.error && /tick/i.test(firstResult.text), firstResult)
  const applied = await state()
  check('exactly the approved change is in the binder', applied.session.marks.length === 2 &&
    applied.session.marks.at(-1).note === 'agrees to bank' && applied.session.pages.length === pageIds.length)
  check('the approved change is attributed and journalled as agent work', applied.session.marks.at(-1).by === 'agent' &&
    applied.session.journal.length > before.session.journal.length)
  check('the card is gone', !!(await noCard()))
  await app.press('Escape', { keyCode: 27 })
  await app.evaluate(`document.activeElement.blur()`)
  await app.press('z', { mod: true, code: 'KeyZ' })
  await until(async () => (await state()).session.marks.length === 1)
  check('one undo takes back exactly that one change', same(before, await state()))

  // ---- reject
  const beforeReject = await state()
  const refused = alpha.call(...tick(p3, 'no thanks'))
  await cardReady()
  await app.click(REJECT)
  const refusedResult = await refused
  check('the rejected agent gets a plain reason', refusedResult.error && /person at the keyboard rejected this change/.test(refusedResult.text), refusedResult)
  await sleep(500)
  check('a rejected change never applies', same(beforeReject, await state()) && fileHash() === beforeFile)

  // ---- every writing tool that can be driven here waits, and rejecting it leaves nothing
  const setup = async (tool, args) => {
    const pending = alpha.call(tool, args)
    await cardReady()
    await app.click(APPROVE)
    const result = await pending
    if (result.error) throw new Error(`setup ${tool}: ${result.text}`)
    await noCard()
    return result
  }
  const PNG = path.join(REPO, 'spike', 'out', 'live-approval', 'stamp.png')
  writeFileSync(PNG, Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64'))
  await setup('binder_add_tape', { pageId: p1, nx: 0.6, ny: 0.6, entries: [100, 250], title: 'Held' })
  const ready = await state()
  const runs = (await alpha.call('binder_history')).text.match(/run_\d+/)?.[0]
  const key = (await alpha.call('binder_bookmarks')).text.match(/\b(?:src|ub|bm|user)[^\s\]]*/)?.[0]
  const tools = [
    ['binder_add_pdfs', { paths: [FIXTURE] }],
    ['binder_add_folder', { path: path.join(REPO, 'spike', 'fixtures') }],
    ['binder_move_pages', { pageIds: [p3], beforeIndex: 0 }],
    ['binder_rotate_pages', { pageIds: [p1], degrees: 90 }],
    ['binder_crop_pages', { pageIds: [p1], top: 2, bottom: 2 }],
    ['binder_delete_pages', { pageIds: [p1, p2] }],
    ['binder_add_bookmark', { pageId: p2, title: 'Extra' }],
    ['binder_add_section', { pageId: p1, title: 'Receivables' }],
    ['binder_rename_bookmark', { key: key ?? 'k', title: 'Renamed' }],
    ['binder_set_reviewer', { initials: 'ZZ' }],
    tick(p1, 'held'),
    ['binder_place_connector', { pageId: p1, nx: 0.3, ny: 0.3 }],
    ['binder_legend', { token: 'TB', meaning: 'Agrees to trial balance' }],
    ['binder_import_graphic_stamp', { path: PNG, label: 'Seal', meaning: 'Synthetic' }],
    ['binder_draw', { pageId: p1, kind: 'rect', nx: 0.1, ny: 0.1, nx2: 0.3, ny2: 0.3 }],
    ['binder_calculator_memory', { action: 'add', expected: null, amount: '5.00' }],
    ['binder_remove_marks', { markIds: [ready.session.marks[0].id] }],
    ['binder_add_tape', { pageId: p2, nx: 0.5, ny: 0.5, entries: [1, 2] }],
    ['binder_add_note', { pageId: p2, note: 'Look here', nx: 0.4, ny: 0.4 }],
    ['binder_set_status', { pageId: p2, status: 'reviewed' }],
    ['binder_export', { output: path.join(WORK, 'export.pdf') }],
    ['binder_add_cover', { path: path.join(WORK, 'cover.md') }],
    ['binder_revert_run', { run: runs ?? 'run_0' }]
  ]
  const slipped = []
  for (const [tool, args] of tools) {
    let answered = null
    const pending = alpha.call(tool, args).then((r) => (answered = r))
    const seen = await until(async () => answered || (await cardReady()), 60_000)
    if (answered) { slipped.push(`${tool} was not held: ${answered.text.slice(0, 160)}`); continue }
    if (!seen.lines.length || /No visible change/.test(seen.lines[0])) slipped.push(`${tool} was shown without words`)
    if (!same(ready, await state())) slipped.push(`${tool} changed the binder while waiting`)
    await app.click(REJECT)
    await pending
    if (!answered.error || !/rejected this change/.test(answered.text)) slipped.push(`${tool} was not told it was rejected`)
    if (!same(ready, await state())) slipped.push(`${tool} changed the binder after rejection`)
    if (tool === 'binder_export' && !/separate file .* already saved/.test(answered.text)) slipped.push('binder_export did not mention its separate file')
    await noCard()
  }
  check(`${tools.length} writing tools, batch and run undo included, all wait and leave nothing when rejected`, slipped.length === 0, slipped)
  check('the saved file is still untouched', fileHash() === beforeFile)

  // ---- new, open and save cannot be used as a way round
  const refusals = [await alpha.call('binder_new'), await alpha.call('binder_open', { path: BINDER }), await alpha.call('binder_save', { path: BINDER })]
  check('new, open and save still refuse on the open binder', refusals.every((r) => r.error) && same(ready, await state()), refusals)

  // ---- two agents, in order, never mixed
  const one = alpha.call(...tick(p1, 'from alpha', 0.4))
  await cardReady((c) => /alpha/.test(c.agent))
  const two = beta.call(...tick(p2, 'from beta', 0.5))
  shown = await until(async () => { const c = await card(); return /1 of 2/.test(c?.text ?? '') ? c : null })
  check('a second agent stands in line behind the first', /alpha-agent/.test(shown?.agent ?? '') && /from alpha/.test(shown.lines[0]), shown)
  check('and joining the line does not switch off the buttons someone is about to press', shown?.ready === true, shown)
  await app.press('a', { mod: true, shift: true, code: 'KeyA' })
  for (let i = 0; i < 6 && !(await focused()).includes('|reject|'); i++) await app.press('Tab', { keyCode: 9 })
  await app.press('Enter', { keyCode: 13, text: '\r' })
  // The same key, still held down, lands on whatever is shown next.
  for (let i = 0; i < 5; i++) await app.press('Enter', { keyCode: 13, text: '\r', repeat: true })
  shown = await cardReady((c) => /beta/.test(c.agent))
  check('rejecting the first leaves the second waiting, under its own name', /beta-agent/.test(shown?.agent ?? '') && /from beta/.test(shown.lines[0]), shown)
  check('a held key does not decide the next one', (await focused()).includes('|true|') && same(ready, await state()), await focused())
  check('only the first agent was told no', /rejected/.test((await one).text))
  await app.click(APPROVE)
  const twoResult = await two
  const afterTwo = await state()
  check('approving the second applies only the second', !twoResult.error &&
    afterTwo.session.marks.some((m) => m.note === 'from beta') && !afterTwo.session.marks.some((m) => m.note === 'from alpha'), twoResult)

  const three = alpha.call(...tick(p1, 'alpha again', 0.6))
  await cardReady((c) => /alpha/.test(c.agent))
  const four = beta.call(...tick(p2, 'beta again', 0.7))
  await until(async () => /1 of 2/.test((await card())?.text ?? ''))
  await app.click(APPROVE)
  const [threeResult, fourResult] = [await three, await four]
  const afterThree = await state()
  check('approving one never approves another made against the earlier binder', !threeResult.error && fourResult.error &&
    /binder changed/i.test(fourResult.text) && !afterThree.session.marks.some((m) => m.note === 'beta again'), fourResult)
  const alphaMark = afterThree.session.marks.find((m) => m.note === 'alpha again')
  const betaMark = afterThree.session.marks.find((m) => m.note === 'from beta')
  check('the two agents\' work is in different runs', alphaMark?.run && betaMark?.run && alphaMark.run !== betaMark.run, [alphaMark, betaMark])

  // ---- one agent's own queue: the later write waits its turn, then reads afresh
  const five = alpha.call('binder_set_status', { pageId: p1, status: 'open' })
  await cardReady()
  const six = alpha.call('binder_set_status', { pageId: p2, status: 'open' })
  await sleep(400)
  check('one agent asks for one change at a time', !/1 of/.test((await card()).text))
  await app.click(APPROVE)
  await five
  shown = await cardReady((c) => /page 2/.test(c.lines[0]))
  if (shown) await app.click(APPROVE)
  const sixResult = await six
  const bothStatuses = (await state()).session.statuses
  check('its next change is offered after that, on the current binder', !!shown && !sixResult.error && !!bothStatuses[p1] && !!bothStatuses[p2], sixResult)

  // ---- the person changes the binder while something waits
  const stale = alpha.call('binder_delete_pages', { pageIds: [p3] })
  await cardReady()
  await app.evaluate(`document.activeElement.blur()`)
  await app.press('z', { mod: true, code: 'KeyZ' })
  const staleResult = await stale
  check('a waiting change is refused when the person changes the binder first',
    staleResult.error && /binder changed/i.test(staleResult.text) && (await state()).session.pages.length === pageIds.length, staleResult)
  check('the person is told why the request went away', !!(await noCard()) && /binder changed/i.test(await statusText()), await statusText())

  // ---- the agent gives up
  const abort = new AbortController()
  const beforeCancel = await state()
  const cancelled = alpha.call('binder_delete_pages', { pageIds: [p3] }, { signal: abort.signal })
  await cardReady()
  abort.abort()
  await cancelled
  check('a change the agent cancelled leaves the line and never applies', !!(await noCard()) && same(beforeCancel, await state()))

  // ---- the window is still applying an approved change when main stops waiting for it
  await app.evaluate(`(() => { const real = JSON.stringify; JSON.stringify = function (value, ...rest) {
    if (value?.marks?.some?.((m) => m.note === 'slow landing')) {
      JSON.stringify = real
      const end = performance.now() + 16000
      while (performance.now() < end) { /* a very large binder */ }
    }
    return real.call(this, value, ...rest) } })()`)
  const slow = alpha.call(...tick(p1, 'slow landing', 0.8))
  await cardReady((c) => /slow landing/.test(c.text))
  await app.click(APPROVE)
  const slowResult = await slow
  const afterSlow = await state()
  check('a change that lands after main stops waiting is in the binder', afterSlow.session.marks.some((m) => m.note === 'slow landing'))
  check('and the agent is told it may have been applied, not that it failed',
    slowResult.error && /may or may not have been applied/.test(slowResult.text), slowResult)
  check('and so is the person', /may or may not be in it/.test(await statusText()), await statusText())

  // ---- live access stopped while something waits
  const cut = alpha.call('binder_delete_pages', { pageIds: [p3] })
  await cardReady()
  await app.click('.live-toggle')
  const cutResult = await cut
  check('stopping live access refuses the waiting change with a reason',
    cutResult.error && /Live access to this binder ended/.test(cutResult.text) && !!(await noCard()), cutResult)
  check('and the pages are still there', await app.evaluate(`document.querySelector('.counts b').innerText === '${pageIds.length}'`))
  await Promise.all(agents.splice(0).map((a) => a.close()))
  app.detach()
  await app.stop()
  app = null

  // ---- next launch: the choice held, nobody answers, then the app quits
  writeFileSync(path.join(USERDATA, 'preferences.json'), '{"agentWrites":"ask"}')
  // Its own copy of the saved binder. Off macOS the first app is ended rather
  // than quit, so it leaves its lock (held for 30 seconds, by design) and its
  // autosave beside the first one, and the app rightly refuses or asks.
  const reopened = path.join(WORK, 'reopened.pdf')
  copyFileSync(BINDER, reopened)
  BINDER = reopened
  // Longer than the 8 seconds Windows waits before it ends a hidden app, or the
  // last request below would expire before the app quits.
  await launch({ WPT_DEV_APPROVAL_TIMEOUT_MS: '14000' })
  check('the choice to be asked survives a restart', (await app.evaluate('window.wpt.agentWriteMode()')) === 'ask')
  const gamma = await agent('gamma-agent')
  agents.push(gamma)
  const quiet = await state()
  const quietFile = fileHash()
  const ignored = gamma.call('binder_delete_pages', { pageIds: [p1] })
  await cardReady()
  const expiredId = (await app.evaluate('window.wpt.liveApprovals()')).current.id
  const ignoredResult = await ignored
  check('a change nobody answers expires with a clear answer', ignoredResult.error && /expired/.test(ignoredResult.text), ignoredResult)
  const late = await app.evaluate(`window.wpt.decideLiveApproval(${JSON.stringify(expiredId)}, 'approve')`)
  check('an expired change cannot be approved afterwards', !late.ok && same(quiet, await state()), late)
  const quitting = gamma.call('binder_delete_pages', { pageIds: [p1] })
  await cardReady()
  app.detach()
  await app.stop()
  app = null
  const quitResult = await quitting
  check('quitting answers the waiting agent and applies nothing', quitResult.error &&
    /ended|closed/i.test(quitResult.text) && fileHash() === quietFile, quitResult)
} catch (error) {
  failures.push(`the check ran to the end: ${error.message}`)
  console.error(error)
} finally {
  clearTimeout(watchdog)
  await Promise.allSettled(agents.map((a) => a.close()))
  if (app) await app.stop()
}
finish()
process.exit(failures.length ? 1 : 0)
