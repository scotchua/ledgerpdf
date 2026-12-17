/**
 * Headless checks for moving one image use in Edit a copy; no Electron window, no real dialog,
 * no network. The real registerEditCopyIpc handlers run against a small fake engine that really
 * hashes, reads and writes synthetic files, so every refusal below is main's own decision.
 *
 * Build with electron external, since the handlers are registered on a stub ipcMain:
 *   esbuild scripts/verify-image-move.ts --bundle --platform=node --format=cjs --external:electron \
 *     --outfile=out/verify-image-move.cjs --log-level=warning && node out/verify-image-move.cjs
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { mkdtemp, readFile, readdir, realpath, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import {
  IMAGE_MOVE_MAX_PT, imageMoveProblem, isPageRect, movedRectMatches, parseImageMoveDistance,
  type ImageCopyMovePreview, type ImageCopyReplacePreview, type ImageCopyTargets
} from '../src/shared/edit-copy'

type Rect = [number, number, number, number]
type Command = Record<string, unknown>
type Response = { ok: boolean; error?: string; result?: unknown }
type Handler = (event: object, ...args: unknown[]) => Promise<unknown>
interface Saved { output: string; outputSha256: string; continueId?: string }

const PAGE_WIDTH_PT = 612
const PAGE_HEIGHT_PT = 792
const RECT: Rect = [0.1, 0.1, 0.3, 0.2]
const TARGET = 'a'.repeat(32)
const round5 = (value: number): number => Math.round(value * 1e5) / 1e5
const sha = async (file: string): Promise<string> => createHash('sha256').update(await readFile(file)).digest('hex')
const id64 = (value: string): string => createHash('sha256').update(value).digest('hex')
const exists = (file: string): Promise<boolean> => stat(file).then(() => true, () => false)

function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve = (): void => {}
  const promise = new Promise<void>((done) => { resolve = done })
  return { promise, resolve }
}

async function main(): Promise<void> {
  // 1. Shared rules the renderer and main both apply.
  assert.equal(IMAGE_MOVE_MAX_PT, 1440)
  for (const [text, value] of [['', 0], ['  ', 0], ['36', 36], ['-12.5', -12.5], ['+7', 7], ['−3', -3],
    ['.5', 0.5], ['12.', 12], ['1440', 1440], [' 0.25 ', 0.25]] as const)
    assert.equal(parseImageMoveDistance(text), value, `parse ${JSON.stringify(text)}`)
  for (const text of ['1e3', 'abc', '1,000', '0x10', 'Infinity', 'NaN', '--1', '1-', '1.2.3', '+', '.', '9'.repeat(17)])
    assert.equal(parseImageMoveDistance(text), null, `accepted ${JSON.stringify(text)}`)
  for (const [dx, dy] of [[36, 0], [0, -12.5], [-1440, 1440], [0.01, -0.01], [1439.99, 0]])
    assert.equal(imageMoveProblem(dx, dy), null, `refused ${dx}, ${dy}`)
  assert.match(imageMoveProblem(0, 0)!, /other than zero/)
  assert.match(imageMoveProblem(-0, 0)!, /other than zero/)
  assert.match(imageMoveProblem(1440.01, 0)!, /at most 1440 points .* left or right/)
  assert.match(imageMoveProblem(0, -1441)!, /at most 1440 points .* up or down/)
  assert.match(imageMoveProblem(1.234, 0)!, /two decimal places for the horizontal/)
  assert.match(imageMoveProblem(0, 0.005)!, /two decimal places for the vertical/)
  for (const bad of [Number.NaN, Infinity, -Infinity, '1', undefined, null, true, [1], { value: 1 }])
    assert.match(imageMoveProblem(bad, 1)!, /horizontal move as a number/, `accepted ${String(bad)}`)
  assert.match(imageMoveProblem(1, Number.NaN)!, /vertical move as a number/)
  const shifted = (dx: number, dy: number): Rect =>
    [round5(RECT[0] + dx / PAGE_WIDTH_PT), round5(RECT[1] + dy / PAGE_HEIGHT_PT),
      round5(RECT[2] + dx / PAGE_WIDTH_PT), round5(RECT[3] + dy / PAGE_HEIGHT_PT)]
  assert.equal(isPageRect(RECT), true)
  for (const bad of [[0, 0, 0, 1], [-0.1, 0, 0.5, 0.5], [0, 0, 1.1, 1], [0.5, 0.5, 0.4, 0.6], [0, 0, 1], [0, 0, 1, Number.NaN], 'rect'])
    assert.equal(isPageRect(bad), false, JSON.stringify(bad))
  assert.equal(movedRectMatches(RECT, shifted(36, -12.5), 36, -12.5), true)
  assert.equal(movedRectMatches(RECT, shifted(-36, 0), -36, 0), true)
  assert.equal(movedRectMatches(RECT, shifted(0.01, 0), 0.01, 0), true, 'a tiny move may round away')
  assert.equal(movedRectMatches(RECT, shifted(36, 0), -36, 0), false, 'wrong horizontal direction')
  assert.equal(movedRectMatches(RECT, shifted(0, 36), 0, -36), false, 'wrong vertical direction')
  assert.equal(movedRectMatches(RECT, shifted(36, 0), 0, 36), false, 'moved on the wrong axis')
  assert.equal(movedRectMatches(RECT, RECT, 36, 0), false, 'a real move must change position')
  assert.equal(movedRectMatches(RECT, [0.2, 0.1, 0.45, 0.2], 36, 0), false, 'resized')
  assert.equal(movedRectMatches(RECT, [0.9, 0.1, 1.1, 0.2], 400, 0), false, 'off the page')

  // 2. Main's handlers against a fake engine.
  const root = await mkdtemp(path.join(tmpdir(), 'wpt-image-move-'))
  const handlers = new Map<string, Handler>()
  const NodeModule = require('node:module') as {
    _load: (this: unknown, request: string, parent: unknown, isMain: boolean) => unknown
  }
  const originalLoad = NodeModule._load
  NodeModule._load = function (request, parent, isMain) {
    if (request === 'electron') return { ipcMain: { handle: (channel: string, fn: Handler) => handlers.set(channel, fn) } }
    return originalLoad.call(this, request, parent, isMain)
  }
  const { registerEditCopyIpc } = require('../src/main/edit-copy') as typeof import('../src/main/edit-copy')
  NodeModule._load = originalLoad

  const sender = new EventEmitter()
  const otherSender = new EventEmitter()
  const event = { sender }
  const source = path.join(root, 'source.pdf')
  const png = path.join(root, 'replacement.png')
  const sourceBytes = Buffer.from('%PDF-1.7\nsynthetic image move source\n')
  const commands: Command[] = []
  const pauses = new Map<string, () => Promise<void>>()
  let lie: ((result: Command) => Command) | null = null
  let applyLie: ((result: Command) => Command) | null = null
  let refusal: string | null = null
  let crash = false
  let openDialogs = 0
  let saveDialogs = 0

  function pauseNext(cmd: string): { entered: Promise<void>; release: () => void } {
    const entered = deferred()
    const blocked = deferred()
    pauses.set(cmd, () => { entered.resolve(); return blocked.promise })
    return { entered: entered.promise, release: blocked.resolve }
  }

  async function fakeEngine(raw: unknown): Promise<Response> {
    const command = raw as Command
    const pause = pauses.get(String(command.cmd))
    if (pause) {
      pauses.delete(String(command.cmd))
      await pause()
    }
    commands.push(command)
    if (crash) throw new Error('engine process exited')
    const fail = (error: string): Response => ({ ok: false, error })
    const file = String(command.path)
    if (command.cmd === 'image_copy_targets' || command.cmd === 'edit_copy_targets') {
      const actual = await sha(file)
      if (command.expectedSha256 && command.expectedSha256 !== actual) return fail('The PDF changed. sha256 mismatch')
      return { ok: true, result: { sha256: actual, pageIndex: command.pageIndex, pageCount: 1, targetCount: 1, capped: false,
        targets: command.cmd === 'image_copy_targets' ? [{ id: TARGET, rect: RECT, width: 40, height: 20 }] : [],
        ...(command.includePageImage ? { pageImage: 'cGFnZQ==' } : {}) } }
    }
    if (command.cmd !== 'image_copy_preview' && command.cmd !== 'image_copy_apply') throw new Error(`unexpected ${command.cmd}`)
    const actual = await sha(file)
    if (actual !== command.expectedSha256) return fail('The PDF changed. sha256 mismatch')
    if (command.targetId !== TARGET) return fail('This image target changed or is not editable. List targets again.')
    const apply = command.cmd === 'image_copy_apply'
    let result: Command
    if (command.operation === 'move') {
      if (refusal) return fail(refusal)
      const dx = command.dxPt as number, dy = command.dyPt as number
      result = { sha256: actual, parentSha256: actual, pageIndex: command.pageIndex, targetId: command.targetId,
        operation: 'move', dxPt: dx, dyPt: dy, rect: [...RECT], movedRect: shifted(dx, dy),
        before: 'page image', after: 'moved image', affectedLinks: 0,
        previewId: id64(JSON.stringify(['move', actual, command.pageIndex, command.targetId, dx, dy])),
        provenance: { kind: 'image-move' } }
      if (command.includeImages === true) Object.assign(result, { beforeImage: 'YmVmb3Jl', afterImage: 'YWZ0ZXI=' })
      if (lie) result = lie(result)
    } else {
      if (command.operation !== undefined || 'dxPt' in command || 'dyPt' in command) return fail('unexpected move field')
      const replacementSha = await sha(String(command.replacementPath))
      if (replacementSha !== command.expectedReplacementSha256) return fail('The replacement PNG changed. sha256 mismatch')
      result = { sha256: actual, pageIndex: command.pageIndex, targetId: command.targetId, rect: [...RECT],
        before: 'page image', after: 'replacement image', affectedLinks: 0, replacementSha256: replacementSha,
        previewId: id64(JSON.stringify(['replace', actual, command.targetId, replacementSha])) }
    }
    if (!apply) return { ok: true, result }
    if (command.previewId !== result.previewId) return fail('The preview changed. Preview the image edit again before applying it.')
    const output = String(command.output)
    if (await exists(output)) return fail('That destination already exists. Choose a new filename.')
    const bytes = Buffer.concat([await readFile(file), Buffer.from(`% ${command.operation ?? 'replace'} ${command.dxPt ?? ''} ${command.dyPt ?? ''}\n`)])
    await writeFile(output, bytes)
    let applied: Command = { ...result, output, outputSha256: createHash('sha256').update(bytes).digest('hex') }
    if (applyLie) applied = applyLie(applied)
    return { ok: true, result: applied }
  }

  function register(hiddenDevTest: boolean): void {
    registerEditCopyIpc({
      assertTrusted: (ev) => { if ((ev as unknown as { untrusted?: boolean }).untrusted) throw new Error('untrusted sender') },
      runEngine: fakeEngine,
      dialog: {
        showOpenDialog: async () => { openDialogs++; return { canceled: false, filePaths: [source] } },
        showSaveDialog: async () => { saveDialogs++; return { canceled: true, filePath: '' } }
      } as never,
      defaultDir: async () => root, hiddenDevTest
    })
  }

  const handler = (name: string): Handler => {
    const found = handlers.get(name)
    if (!found) throw new Error(`No ${name} handler. Bundle this script with --external:electron.`)
    return found
  }
  const call = <T = unknown>(name: string, ...args: unknown[]): Promise<T> => handler(name)(event, ...args) as Promise<T>
  const callAs = <T = unknown>(ev: object, name: string, ...args: unknown[]): Promise<T> => handler(name)(ev, ...args) as Promise<T>
  const out = (name: string): string => path.join(root, name)
  const names = async (): Promise<string[]> => (await readdir(root)).sort()
  const sequence = (...files: string[]): void => { process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE = JSON.stringify(files) }
  const open = async (): Promise<string> => (await call<{ sourceId: string }>('editCopy:open', 'image')).sourceId
  const targets = (id: string): Promise<ImageCopyTargets> => call<ImageCopyTargets>('imageCopy:targets', id, 0)
  const move = (sha256: string, dxPt: unknown, dyPt: unknown, extra: Record<string, unknown> = {}): Record<string, unknown> =>
    ({ pageIndex: 0, targetId: TARGET, expectedSha256: sha256, operation: 'move', dxPt, dyPt, ...extra })
  const last = (cmd: string): Command | undefined => [...commands].reverse().find((command) => command.cmd === cmd)
  const applies = (): number => commands.filter((command) => command.cmd === 'image_copy_apply').length

  try {
    await writeFile(source, sourceBytes)
    await writeFile(png, Buffer.from('synthetic replacement, only its identity is checked here'))
    process.env.WPT_DEV_EDIT_COPY_SOURCE = source
    process.env.WPT_DEV_IMAGE_COPY_PNG = png
    const sourceSha = await sha(source)
    register(true)

    // 3. A reviewed move previews and saves through the existing image IPC, with main building every field.
    const firstOut = out('moved-1.pdf'), secondOut = out('moved-2.pdf')
    sequence(firstOut, secondOut)
    let id = await open()
    const listed = await targets(id)
    assert.equal(listed.sha256, sourceSha)
    const request = move(listed.sha256, 36, -12.5)
    const preview = await call<ImageCopyMovePreview>('imageCopy:preview', id, request)
    const previewCommand = last('image_copy_preview')!
    assert.deepEqual(Object.keys(previewCommand).sort(),
      ['cmd', 'dxPt', 'dyPt', 'expectedSha256', 'includeImages', 'operation', 'pageIndex', 'path', 'targetId'])
    assert.equal(previewCommand.operation, 'move')
    assert.equal(previewCommand.includeImages, true)
    assert.equal(previewCommand.path, await realpath(source))
    assert.equal(preview.operation, 'move')
    assert.equal(preview.dxPt, 36)
    assert.equal(preview.dyPt, -12.5)
    assert.deepEqual(preview.rect, RECT)
    assert.deepEqual(preview.movedRect, shifted(36, -12.5))
    assert.equal(preview.before, 'page image')
    assert.equal(preview.after, 'moved image')
    assert.equal('replacementSha256' in preview, false)
    assert.ok(preview.beforeImage && preview.afterImage, 'full-page images missing')
    assert.deepEqual(Object.keys(preview).sort(), ['affectedLinks', 'after', 'afterImage', 'before', 'beforeImage',
      'dxPt', 'dyPt', 'movedRect', 'operation', 'pageIndex', 'previewId', 'rect', 'sha256', 'targetId'])

    const saved = await call<Saved>('imageCopy:save', id, request, preview.previewId)
    const applyCommand = last('image_copy_apply')!
    assert.deepEqual(Object.keys(applyCommand).sort(),
      ['actor', 'cmd', 'dxPt', 'dyPt', 'expectedSha256', 'operation', 'output', 'pageIndex', 'path', 'previewId', 'targetId'])
    assert.equal(applyCommand.actor, 'user')
    assert.equal(applyCommand.previewId, preview.previewId)
    assert.equal(applyCommand.output, firstOut)
    assert.equal(saved.output, firstOut)
    assert.equal(saved.outputSha256, await sha(firstOut))
    assert.match(saved.continueId ?? '', /^[0-9a-f-]{36}$/)
    assert.deepEqual(await readFile(source), sourceBytes, 'the original changed')
    assert.equal(commands.some((command) => 'replacementPath' in command && command.operation === 'move'), false)

    // The reviewed move is single use: the same pin cannot write a second copy.
    const filesAfterSave = await names()
    const appliesAfterSave = applies()
    await assert.rejects(call('imageCopy:save', id, request, preview.previewId), /Preview the current image move before saving/)
    assert.equal(applies(), appliesAfterSave, 'a spent pin reached the engine')
    assert.deepEqual(await names(), filesAfterSave, 'a spent pin wrote a file')

    // Continue from the saved copy; old pins and digests cannot be replayed there.
    const continued = await call<{ sourceId: string; sha256: string }>('editCopy:continue', id, saved.continueId)
    assert.equal(continued.sha256, saved.outputSha256)
    await assert.rejects(call('imageCopy:save', continued.sourceId, request, preview.previewId), /saved copy changed/)
    await assert.rejects(call('imageCopy:preview', continued.sourceId, move(sourceSha, 10, 0)), /saved copy changed/)
    const again = await call<ImageCopyMovePreview>('imageCopy:preview', continued.sourceId, move(saved.outputSha256, -10, 0))
    await assert.rejects(call('imageCopy:save', continued.sourceId, move(saved.outputSha256, -10, 0), preview.previewId),
      /Preview the current image move/)
    const secondSaved = await call<Saved>('imageCopy:save', continued.sourceId, move(saved.outputSha256, -10, 0), again.previewId)
    assert.equal(secondSaved.output, secondOut)
    assert.equal(path.basename(String(last('image_copy_apply')!.path)), 'moved-1.pdf')

    // 3b. A cancelled destination keeps the reviewed move. Any attempt that reaches the engine spends it,
    // so neither an engine refusal nor a verification refusal can be replayed with the same preview.
    id = await open()
    const shaPin = (await targets(id)).sha256
    const pinned = move(shaPin, 24, 0)
    delete process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE
    const kept = await call<ImageCopyMovePreview>('imageCopy:preview', id, pinned)
    const cancelsBefore = saveDialogs, appliesBeforeCancel = applies(), filesBeforeCancel = await names()
    assert.equal(await call('imageCopy:save', id, pinned, kept.previewId), null)
    assert.equal(saveDialogs, cancelsBefore + 1, 'the save dialog was skipped')
    assert.equal(applies(), appliesBeforeCancel, 'a cancelled save reached the engine')
    assert.deepEqual(await names(), filesBeforeCancel, 'a cancelled save wrote a file')
    const keptOut = out('moved-after-cancel.pdf')
    sequence(keptOut)
    const keptSaved = await call<Saved>('imageCopy:save', id, pinned, kept.previewId)
    assert.equal(keptSaved.output, keptOut, 'cancel spent the reviewed move')

    const refusedOut = out('moved-refused.pdf'), retryOut = out('moved-retry.pdf')
    const refusedPin = await call<ImageCopyMovePreview>('imageCopy:preview', id, pinned)
    sequence(refusedOut, retryOut)
    refusal = 'The destination is not blank on the rendered page; move refused. Nothing was changed.'
    await assert.rejects(call('imageCopy:save', id, pinned, refusedPin.previewId), /must be blank/)
    refusal = null
    const appliesAfterRefusal = applies()
    await assert.rejects(call('imageCopy:save', id, pinned, refusedPin.previewId), /Preview the current image move before saving/)
    assert.equal(applies(), appliesAfterRefusal, 'a refused pin reached the engine again')
    assert.equal(await exists(refusedOut) || await exists(retryOut), false, 'a refused pin wrote a file')

    const existsPin = await call<ImageCopyMovePreview>('imageCopy:preview', id, pinned)
    sequence(firstOut, retryOut)
    await assert.rejects(call('imageCopy:save', id, pinned, existsPin.previewId), /destination already exists/)
    await assert.rejects(call('imageCopy:save', id, pinned, existsPin.previewId), /Preview the current image move before saving/)
    assert.equal(await exists(retryOut), false, 'a pin refused for its destination wrote elsewhere')

    const verifyPin = await call<ImageCopyMovePreview>('imageCopy:preview', id, pinned)
    sequence(out('moved-unverified.pdf'), retryOut)
    applyLie = (result) => ({ ...result, previewId: 'x' })
    await assert.rejects(call('imageCopy:save', id, pinned, verifyPin.previewId), /could not be verified/)
    applyLie = null
    const filesAfterUnverified = await names(), appliesAfterUnverified = applies()
    await assert.rejects(call('imageCopy:save', id, pinned, verifyPin.previewId), /Preview the current image move before saving/)
    assert.equal(applies(), appliesAfterUnverified, 'an unverified pin reached the engine again')
    assert.deepEqual(await names(), filesAfterUnverified, 'an unverified pin wrote a second file')
    await assert.rejects(call('editCopy:continue', id, 'any-id'), /no longer the latest result/)
    // A fresh preview of the same move still saves.
    const fresh = await call<ImageCopyMovePreview>('imageCopy:preview', id, pinned)
    sequence(retryOut)
    assert.equal((await call<Saved>('imageCopy:save', id, pinned, fresh.previewId)).output, retryOut)

    // 4. Malformed, mixed or unsupported requests refuse in main before the engine or a dialog runs.
    id = await open()
    const sha0 = (await targets(id)).sha256
    const reviewed = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha0, 72, 0))
    const before = commands.length, filesBefore = await names(), dialogsBefore = saveDialogs + openDialogs
    const mixed: [Record<string, unknown>, RegExp][] = [
      [move(sha0, 72, 0, { replacementId: 'png-1' }), /cannot be combined/],
      [move(sha0, 72, 0, { expectedReplacementSha256: sha0 }), /cannot be combined/],
      [move(sha0, 72, 0, { replacementPath: png }), /cannot be combined/],
      [move(sha0, 72, 0, { path: source }), /cannot be combined/],
      [move(sha0, 72, 0, { output: out('injected.pdf') }), /cannot be combined/],
      [move(sha0, 72, 0, { actor: 'agent' }), /cannot be combined/],
      [move(sha0, 72, 0, { who: 'someone' }), /cannot be combined/],
      [move(sha0, 72, 0, { previewId: reviewed.previewId }), /cannot be combined/],
      [move(sha0, 72, 0, { includeImages: false }), /cannot be combined/],
      [move(sha0, 72, 0, { operation: 'replace' }), /No other image operation/],
      [move(sha0, 72, 0, { operation: 'rotate' }), /No other image operation/],
      [move(sha0, 72, 0, { operation: undefined }), /No other image operation/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, dxPt: 72, dyPt: 0 }, /No other image operation/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, replacementId: 'png-1', expectedReplacementSha256: sha0, dxPt: 1 },
        /No other image operation/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, replacementId: 'png-1', expectedReplacementSha256: sha0,
        operation: 'move', dxPt: 1, dyPt: 0 }, /cannot be combined/],
      [move(sha0, 0, 0), /other than zero/],
      [move(sha0, -0, 0), /other than zero/],
      [move(sha0, 1440.5, 0), /at most 1440/],
      [move(sha0, 0, -2000), /at most 1440/],
      [move(sha0, 1.005, 0), /two decimal/],
      [move(sha0, Number.NaN, 0), /number of points/],
      [move(sha0, Infinity, 0), /number of points/],
      [move(sha0, '36', 0), /number of points/],
      [move(sha0, 36, undefined), /number of points/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, operation: 'move', dxPt: 36 }, /number of points/],
      [move(sha0, 36, 0, { targetId: '' }), /Select an image use to move/],
      [move(sha0, 36, 0, { targetId: 7 }), /Select an image use to move/],
      [move(sha0, 36, 0, { pageIndex: -1 }), /Invalid page/],
      [move('not-a-hash', 36, 0), /current PDF revision/],
      [[move(sha0, 36, 0)] as unknown as Record<string, unknown>, /Select an image use/]
    ]
    for (const [bad, message] of mixed) {
      await assert.rejects(call('imageCopy:preview', id, bad), message, `preview accepted ${JSON.stringify(bad)}`)
      await assert.rejects(call('imageCopy:save', id, bad, reviewed.previewId), message, `save accepted ${JSON.stringify(bad)}`)
    }
    assert.equal(commands.length, before, 'a refused request reached the engine')
    assert.equal(saveDialogs + openDialogs, dialogsBefore, 'a refused request opened a dialog')
    assert.deepEqual(await names(), filesBefore, 'a refused request wrote a file')

    // 5. Stale or swapped requests: the pin covers the exact request, preview id and kind.
    for (const [stale, previewId] of [
      [move(sha0, 73, 0), reviewed.previewId],
      [move(sha0, 72, 0.01), reviewed.previewId],
      [move(sha0, 72, 0, { targetId: 'b'.repeat(32) }), reviewed.previewId],
      [move(sha0, 72, 0), 'not-the-preview'],
      [move(sha0, 72, 0), undefined],
      [move(sha0, 72, 0), 7]
    ] as const) await assert.rejects(call('imageCopy:save', id, stale, previewId), /Preview the current image move before saving/)
    await assert.rejects(callAs({ sender: otherSender }, 'imageCopy:save', id, move(sha0, 72, 0), reviewed.previewId),
      /Select the saved PDF again/)
    await assert.rejects(callAs({ sender, untrusted: true }, 'imageCopy:save', id, move(sha0, 72, 0), reviewed.previewId), /untrusted/)
    await assert.rejects(call('imageCopy:save', 'other-source', move(sha0, 72, 0), reviewed.previewId), /Select the saved PDF again/)
    // A move preview never authorizes a replacement, nor a replacement preview a move.
    const chosen = await call<{ replacementId: string; sha256: string }>('imageCopy:choose', id)
    const replaceRequest = { pageIndex: 0, targetId: TARGET, expectedSha256: sha0,
      replacementId: chosen.replacementId, expectedReplacementSha256: chosen.sha256 }
    await assert.rejects(call('imageCopy:save', id, move(sha0, 72, 0), reviewed.previewId), /Preview the current image move/,
      'choosing a PNG left the move preview usable')
    const movePin = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha0, 72, 0))
    await assert.rejects(call('imageCopy:save', id, replaceRequest, movePin.previewId), /Preview the current image replacement/)
    await assert.rejects(call('imageCopy:choose', id, movePin.previewId), /preview changed/)
    const replacePreview = await call<ImageCopyReplacePreview>('imageCopy:preview', id, replaceRequest)
    assert.equal('operation' in last('image_copy_preview')!, false, 'replacement gained an operation')
    await assert.rejects(call('imageCopy:save', id, move(sha0, 72, 0), replacePreview.previewId), /Preview the current image move/)
    await assert.rejects(call('imageCopy:save', id, move(sha0, 72, 0), movePin.previewId), /Preview the current image move/,
      'a replacement preview left the older move pin usable')
    // Existing replacement behavior is unchanged and still saves.
    const replaceOut = out('replaced.pdf')
    sequence(replaceOut)
    const replaced = await call<Saved>('imageCopy:save', id, replaceRequest, replacePreview.previewId)
    assert.equal(replaced.output, replaceOut)
    const replaceApply = last('image_copy_apply')!
    assert.equal(replaceApply.replacementPath !== undefined && !('operation' in replaceApply) && !('dxPt' in replaceApply), true)

    // A newer preview supersedes an older one, even while the older engine call is still running.
    id = await open()
    const sha1 = (await targets(id)).sha256
    const older = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha1, 10, 0))
    const newer = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha1, 20, 0))
    await assert.rejects(call('imageCopy:save', id, move(sha1, 10, 0), older.previewId), /Preview the current image move/)
    const gate = pauseNext('image_copy_preview')
    const slow = call('imageCopy:preview', id, move(sha1, 30, 0))
    await gate.entered
    let latest: ImageCopyMovePreview
    try { latest = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha1, 40, 0)) }
    finally { gate.release() }
    await assert.rejects(slow, /selected PDF or move changed/)
    await assert.rejects(call('imageCopy:save', id, move(sha1, 20, 0), newer.previewId), /Preview the current image move/)
    // The source changing after preview refuses at the engine and writes nothing.
    const changedOut = out('changed.pdf')
    sequence(changedOut)
    await writeFile(source, Buffer.concat([sourceBytes, Buffer.from('% changed\n')]))
    await assert.rejects(call('imageCopy:save', id, move(sha1, 40, 0), latest.previewId), /PDF changed/)
    assert.equal(await exists(changedOut), false)
    await writeFile(source, sourceBytes)

    // 6. A move result main cannot match to the request is refused and pins nothing.
    id = await open()
    const sha2 = (await targets(id)).sha256
    const lies: [string, (result: Command) => Command][] = [
      ['no operation', ({ operation: _ignored, ...rest }) => rest],
      ['replacement operation', (result) => ({ ...result, operation: 'replace' })],
      ['other dx', (result) => ({ ...result, dxPt: 37 })],
      ['other dy', (result) => ({ ...result, dyPt: 1 })],
      ['replacement digest', (result) => ({ ...result, replacementSha256: sha2 })],
      ['replacement path', (result) => ({ ...result, replacementPath: png })],
      ['replacement after', (result) => ({ ...result, after: 'replacement image' })],
      ['other before', (result) => ({ ...result, before: 'old image' })],
      ['resized', (result) => ({ ...result, movedRect: [0.16, 0.1, 0.5, 0.2] })],
      ['wrong direction', (result) => ({ ...result, movedRect: shifted(-36, 0) })],
      ['off the page', (result) => ({ ...result, movedRect: [0.9, 0.1, 1.1, 0.2] })],
      ['not moved', (result) => ({ ...result, movedRect: [...RECT] })],
      ['no destination', ({ movedRect: _ignored, ...rest }) => rest],
      ['no after image', ({ afterImage: _ignored, ...rest }) => rest],
      ['empty before image', (result) => ({ ...result, beforeImage: '' })],
      ['other target', (result) => ({ ...result, targetId: 'b'.repeat(32) })],
      ['other page', (result) => ({ ...result, pageIndex: 1 })],
      ['other revision', (result) => ({ ...result, sha256: 'f'.repeat(64) })],
      ['no preview id', ({ previewId: _ignored, ...rest }) => rest],
      ['bad links', (result) => ({ ...result, affectedLinks: -1 })]
    ]
    for (const [name, change] of lies) {
      lie = change
      await assert.rejects(call('imageCopy:preview', id, move(sha2, 36, 0)), /no longer matches this image move/, name)
      lie = null
      const engineId = id64(JSON.stringify(['move', sha2, 0, TARGET, 36, 0]))
      await assert.rejects(call('imageCopy:save', id, move(sha2, 36, 0), engineId), /Preview the current image move/, `${name} pinned`)
    }
    // An apply result that does not match the reviewed move is not offered as a continuation.
    for (const [name, change] of [
      ['apply without operation', ({ operation: _ignored, ...rest }: Command) => rest],
      ['apply other destination', (result: Command) => ({ ...result, movedRect: shifted(36, 1) })],
      ['apply other preview', (result: Command) => ({ ...result, previewId: 'x' })],
      ['apply replacement after', (result: Command) => ({ ...result, after: 'replacement image' })],
      ['apply other output', (result: Command) => ({ ...result, output: out('elsewhere.pdf') })]
    ] as const) {
      const target = out(`${name.replace(/ /g, '-')}.pdf`)
      sequence(target)
      const reviewedMove = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha2, 36, 0))
      applyLie = change
      await assert.rejects(call('imageCopy:save', id, move(sha2, 36, 0), reviewedMove.previewId), /could not be verified/, name)
      applyLie = null
    }

    // 7. Engine refusals become plain explanations without engine detail.
    const explained: [string, RegExp][] = [
      ['The destination area is not blank.', /must be blank/],
      ['Moving would expose a drawing beneath the image.', /must be blank/],
      ['Moving would obscure later text.', /must be blank/],
      ['The moved image would extend outside the page.', /inside the visible page/],
      ['The moved image would leave the visible page; choose a smaller distance.', /inside the visible page/],
      ['The move did not visibly change the page; choose a larger distance.', /larger distance/],
      ['Rotated pages are not supported for image moves.', /upright pages/],
      ['Pages with a non-default UserUnit are not supported.', /upright pages/],
      ['The image is not an isolated q cm Do Q occurrence.', /simple, isolated placement/],
      ['The image uses a clipping path.', /simple, isolated placement/],
      ['A link annotation overlaps the destination.', /link, comment or form field/],
      ['This image target changed or is not editable. List targets again.', /PDF changed/],
      ['The image use was not found.', /image use is unavailable/],
      ['Encrypted PDFs are unsupported.', /not supported for moving/],
      ['Traceback: KeyError at /private/secret/client.pdf', /could not be completed/],
      // Specific refusals that end "Nothing was changed." keep their own guidance.
      ['The destination is not blank on the rendered page; move refused. Nothing was changed.', /must be blank/],
      ['Moving the image would expose other page content; move refused. Nothing was changed.', /must be blank/],
      ['Image moves are limited to upright pages; this page is rotated. Nothing was changed.', /upright pages/],
      ['An annotation overlaps the image\'s current or new position; move refused. Nothing was changed.',
        /link, comment or form field/],
      ['Only an explicit, isolated q cm Do Q image placement can be moved. Nothing was changed.', /simple, isolated placement/],
      ['The move did not visibly change the page; choose a larger distance. Nothing was changed.', /larger distance/],
      ['The moved image would leave the visible page; choose a smaller distance. Nothing was changed.', /inside the visible page/],
      ['dxPt must be at most 1440 points in either direction. Nothing was changed.', /at most 1440 points/],
      ['The image use was not found. Nothing was changed.', /image use is unavailable/],
      ['Encrypted PDFs are unsupported. Nothing was changed.', /not supported for moving/],
      ['The move changed other drawing instructions. The original PDF was not changed.', /move could not be completed/],
      // A changed source still says so, without engine detail.
      ['The PDF changed. sha256 mismatch. Nothing was changed.', /PDF changed/],
      ['The source PDF has changed since the preview. Nothing was changed.', /PDF changed/],
      ['The image occurrence changed during selection. Nothing was changed.', /PDF changed/],
      ['This image target changed or is not movable. List targets again. Nothing was changed.', /PDF changed/],
      ['The PDF changed at /private/secret/client.pdf. Nothing was changed.', /PDF changed/]
    ]
    for (const [reason, message] of explained) {
      refusal = reason
      const error = await call('imageCopy:preview', id, move(sha2, 36, 0)).then(() => null, (caught: Error) => caught)
      assert.ok(error, `accepted after ${reason}`)
      assert.match(error.message, message, reason)
      assert.equal(error.message.includes('/private'), false, 'engine detail leaked')
    }
    refusal = null
    crash = true
    await assert.rejects(call('imageCopy:preview', id, move(sha2, 36, 0)), /could not be completed. The original PDF was not changed/)
    crash = false

    // 8. Outside the hidden development build the real dialogs run: a cancelled save writes nothing.
    register(false)
    const opensBefore = openDialogs
    id = await open()
    assert.equal(openDialogs, opensBefore + 1, 'the PDF chooser did not run')
    const sha3 = (await targets(id)).sha256
    const plain = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha3, 0, 18))
    const fileCount = (await names()).length
    const savesBefore = saveDialogs
    assert.equal(await call('imageCopy:save', id, move(sha3, 0, 18), plain.previewId), null)
    assert.equal(saveDialogs, savesBefore + 1, 'the save dialog was skipped')
    assert.equal(openDialogs, opensBefore + 1, 'a move opened the PNG chooser')
    assert.equal((await names()).length, fileCount, 'a cancelled save wrote a file')
    assert.deepEqual(await readFile(source), sourceBytes, 'the original changed')

    console.log('PASS image move IPC fields/pins/swaps/results/refusals checks')
  } finally {
    for (const key of ['WPT_DEV_EDIT_COPY_SOURCE', 'WPT_DEV_EDIT_COPY_SAVE_SEQUENCE', 'WPT_DEV_IMAGE_COPY_PNG'])
      delete process.env[key]
    await rm(root, { recursive: true, force: true })
  }
}

main().catch((error: unknown) => {
  console.error(error)
  process.exit(1)
})
