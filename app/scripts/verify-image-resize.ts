/**
 * Headless checks for resizing one image use in Edit a copy; no Electron window, no real dialog,
 * no network. The real registerEditCopyIpc handlers run against a small fake engine that really
 * hashes, reads and writes synthetic files, so every refusal below is main's own decision.
 *
 * Build with electron external, since the handlers are registered on a stub ipcMain:
 *   esbuild scripts/verify-image-resize.ts --bundle --platform=node --format=cjs --external:electron \
 *     --outfile=out/verify-image-resize.cjs --log-level=warning && node out/verify-image-resize.cjs
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash } from 'node:crypto'
import { mkdtemp, readFile, readdir, realpath, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import {
  IMAGE_RESIZE_AFTER, IMAGE_RESIZE_BEFORE, IMAGE_RESIZE_MAX_PCT, IMAGE_RESIZE_MIN_PCT, imageResizeProblem,
  isPageRect, parseImageResizePercent, resizedRectMatches,
  type ImageCopyMovePreview, type ImageCopyReplacePreview, type ImageCopyResizePreview, type ImageCopyTargets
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

/** `rect` scaled about its own center by `pct` percent, as the engine would report it. */
function scaled(pct: number, rect: Rect = RECT): Rect {
  const factor = pct / 100
  const cx = (rect[0] + rect[2]) / 2, cy = (rect[1] + rect[3]) / 2
  const halfWidth = (rect[2] - rect[0]) * factor / 2, halfHeight = (rect[3] - rect[1]) * factor / 2
  return [round5(cx - halfWidth), round5(cy - halfHeight), round5(cx + halfWidth), round5(cy + halfHeight)]
}

const shifted = (dx: number, dy: number): Rect =>
  [round5(RECT[0] + dx / PAGE_WIDTH_PT), round5(RECT[1] + dy / PAGE_HEIGHT_PT),
    round5(RECT[2] + dx / PAGE_WIDTH_PT), round5(RECT[3] + dy / PAGE_HEIGHT_PT)]

function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve = (): void => {}
  const promise = new Promise<void>((done) => { resolve = done })
  return { promise, resolve }
}

async function main(): Promise<void> {
  // 1. Shared rules the renderer and main both apply.
  assert.equal(IMAGE_RESIZE_MIN_PCT, 10)
  assert.equal(IMAGE_RESIZE_MAX_PCT, 400)
  assert.equal(IMAGE_RESIZE_BEFORE, 'page image')
  assert.equal(IMAGE_RESIZE_AFTER, 'resized image')
  for (const [text, value] of [['10', 10], ['400', 400], ['150', 150], ['99', 99], ['101', 101], [' 50 ', 50],
    ['25', 25], ['399', 399]] as const)
    assert.equal(parseImageResizePercent(text), value, `parse ${JSON.stringify(text)}`)
  for (const text of ['', '  ', '100', '9', '401', '0', '00', '010', '0150', '50.0', '50.', '.5', '+50', '-50', '−50',
    '50%', '1e2', '0x20', 'abc', '١٥٠', '50 50', 'Infinity', 'NaN', '1000', '4000', '1_00', '５０'])
    assert.equal(parseImageResizePercent(text), null, `accepted ${JSON.stringify(text)}`)
  for (const pct of [10, 11, 50, 99, 101, 150, 399, 400])
    assert.equal(imageResizeProblem(pct), null, `refused ${pct}`)
  assert.match(imageResizeProblem(100)!, /other than 100/)
  for (const pct of [9, 401, 0, -0, -50, 1000])
    assert.match(imageResizeProblem(pct)!, /between 10% and 400%/, `accepted ${pct}`)
  for (const pct of [50.5, 10.01, 399.9])
    assert.match(imageResizeProblem(pct)!, /without decimals/, `accepted ${pct}`)
  for (const bad of [Number.NaN, Infinity, -Infinity, '150', undefined, null, true, [150], { value: 150 }])
    assert.match(imageResizeProblem(bad)!, /whole percentage/, `accepted ${String(bad)}`)

  assert.equal(resizedRectMatches(RECT, scaled(150), 150), true, 'grown about its center')
  assert.equal(resizedRectMatches(RECT, scaled(50), 50), true, 'shrunk about its center')
  assert.equal(resizedRectMatches(RECT, scaled(10), 10), true, 'smallest')
  assert.equal(resizedRectMatches(RECT, scaled(101), 101), true, 'one percent larger')
  assert.equal(resizedRectMatches(RECT, scaled(150), 200), false, 'other percentage')
  assert.equal(resizedRectMatches(RECT, scaled(50), 200), false, 'wrong direction')
  assert.equal(resizedRectMatches(RECT, scaled(150), 50), false, 'grew when asked to shrink')
  assert.equal(resizedRectMatches(RECT, RECT, 150), false, 'not resized')
  assert.equal(resizedRectMatches(RECT, RECT, 100), false, '100% authorizes nothing')
  assert.equal(resizedRectMatches(RECT, scaled(150), 150.5), false, 'fractional percentage')
  assert.equal(resizedRectMatches(RECT, scaled(150), Number.NaN), false, 'NaN percentage')
  assert.equal(resizedRectMatches(RECT, [0.06, 0.075, 0.36, 0.225], 150), false, 'center moved horizontally')
  assert.equal(resizedRectMatches(RECT, [0.05, 0.085, 0.35, 0.235], 150), false, 'center moved vertically')
  assert.equal(resizedRectMatches(RECT, [0.05, 0.1, 0.35, 0.2], 150), false, 'only the width scaled')
  assert.equal(resizedRectMatches(RECT, [0.1, 0.075, 0.3, 0.225], 150), false, 'only the height scaled')
  assert.equal(resizedRectMatches(RECT, [0.1, 0.1, 0.4, 0.25], 150), false, 'scaled from a corner')
  assert.equal(resizedRectMatches(RECT, [-0.2, -0.05, 0.6, 0.35], 400), false, 'off the page')
  assert.equal(resizedRectMatches([0.1, 0.1, 0.3] as unknown as Rect, scaled(150), 150), false, 'bad rect')
  assert.equal(resizedRectMatches(RECT, 'rect' as unknown as Rect, 150), false, 'bad resized rect')
  assert.equal(isPageRect(scaled(150)), true)

  // 2. Main's handlers against a fake engine.
  const root = await mkdtemp(path.join(tmpdir(), 'wpt-image-resize-'))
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
  const sourceBytes = Buffer.from('%PDF-1.7\nsynthetic image resize source\n')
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
    if (command.operation === 'resize') {
      if (refusal) return fail(refusal)
      if ('dxPt' in command || 'dyPt' in command || 'replacementPath' in command) return fail('unexpected field')
      const pct = command.scalePct as number
      const resizedRect = scaled(pct)
      if (!isPageRect(resizedRect)) return fail('The resized image would extend outside the page.')
      result = { sha256: actual, parentSha256: actual, pageIndex: command.pageIndex, targetId: command.targetId,
        operation: 'resize', scalePct: pct, rect: [...RECT], resizedRect,
        before: 'page image', after: 'resized image', affectedLinks: 0,
        previewId: id64(JSON.stringify(['resize', actual, command.pageIndex, command.targetId, pct])),
        provenance: { kind: 'image-resize' } }
      if (command.includeImages === true) Object.assign(result, { beforeImage: 'YmVmb3Jl', afterImage: 'YWZ0ZXI=' })
      if (lie) result = lie(result)
    } else if (command.operation === 'move') {
      if ('scalePct' in command) return fail('unexpected resize field')
      const dx = command.dxPt as number, dy = command.dyPt as number
      result = { sha256: actual, parentSha256: actual, pageIndex: command.pageIndex, targetId: command.targetId,
        operation: 'move', dxPt: dx, dyPt: dy, rect: [...RECT], movedRect: shifted(dx, dy),
        before: 'page image', after: 'moved image', affectedLinks: 0,
        previewId: id64(JSON.stringify(['move', actual, command.pageIndex, command.targetId, dx, dy])) }
      if (command.includeImages === true) Object.assign(result, { beforeImage: 'YmVmb3Jl', afterImage: 'YWZ0ZXI=' })
    } else {
      if (command.operation !== undefined || 'dxPt' in command || 'dyPt' in command || 'scalePct' in command)
        return fail('unexpected operation field')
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
    const bytes = Buffer.concat([await readFile(file),
      Buffer.from(`% ${command.operation ?? 'replace'} ${command.scalePct ?? ''} ${command.dxPt ?? ''} ${command.dyPt ?? ''}\n`)])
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
  const resize = (sha256: string, scalePct: unknown, extra: Record<string, unknown> = {}): Record<string, unknown> =>
    ({ pageIndex: 0, targetId: TARGET, expectedSha256: sha256, operation: 'resize', scalePct, ...extra })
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

    // 3. A reviewed resize previews and saves through the existing image IPC, with main building every field.
    const firstOut = out('resized-1.pdf'), secondOut = out('resized-2.pdf')
    sequence(firstOut, secondOut)
    let id = await open()
    const listed = await targets(id)
    assert.equal(listed.sha256, sourceSha)
    const request = resize(listed.sha256, 150)
    const preview = await call<ImageCopyResizePreview>('imageCopy:preview', id, request)
    const previewCommand = last('image_copy_preview')!
    assert.deepEqual(Object.keys(previewCommand).sort(),
      ['cmd', 'expectedSha256', 'includeImages', 'operation', 'pageIndex', 'path', 'scalePct', 'targetId'])
    assert.equal(previewCommand.operation, 'resize')
    assert.equal(previewCommand.scalePct, 150)
    assert.equal(previewCommand.includeImages, true)
    assert.equal(previewCommand.path, await realpath(source))
    assert.equal(preview.operation, 'resize')
    assert.equal(preview.scalePct, 150)
    assert.deepEqual(preview.rect, RECT)
    assert.deepEqual(preview.resizedRect, scaled(150))
    assert.equal(preview.before, 'page image')
    assert.equal(preview.after, 'resized image')
    assert.ok(preview.beforeImage && preview.afterImage, 'full-page images missing')
    assert.deepEqual(Object.keys(preview).sort(), ['affectedLinks', 'after', 'afterImage', 'before', 'beforeImage',
      'operation', 'pageIndex', 'previewId', 'rect', 'resizedRect', 'scalePct', 'sha256', 'targetId'])

    const saved = await call<Saved>('imageCopy:save', id, request, preview.previewId)
    const applyCommand = last('image_copy_apply')!
    assert.deepEqual(Object.keys(applyCommand).sort(),
      ['actor', 'cmd', 'expectedSha256', 'operation', 'output', 'pageIndex', 'path', 'previewId', 'scalePct', 'targetId'])
    assert.equal(applyCommand.actor, 'user')
    assert.equal(applyCommand.operation, 'resize')
    assert.equal(applyCommand.scalePct, 150)
    assert.equal(applyCommand.previewId, preview.previewId)
    assert.equal(applyCommand.output, firstOut)
    assert.equal(saved.output, firstOut)
    assert.equal(saved.outputSha256, await sha(firstOut))
    assert.match(saved.continueId ?? '', /^[0-9a-f-]{36}$/)
    assert.deepEqual(Object.keys(saved).sort(), ['continueId', 'output', 'outputSha256'])
    assert.deepEqual(await readFile(source), sourceBytes, 'the original changed')
    assert.equal(commands.some((command) => command.operation === 'resize' &&
      ['replacementPath', 'dxPt', 'dyPt', 'who'].some((key) => key in command)), false)

    // The reviewed resize is single use: the same pin cannot write a second copy.
    const filesAfterSave = await names()
    const appliesAfterSave = applies()
    await assert.rejects(call('imageCopy:save', id, request, preview.previewId), /Preview the current image resize before saving/)
    assert.equal(applies(), appliesAfterSave, 'a spent pin reached the engine')
    assert.deepEqual(await names(), filesAfterSave, 'a spent pin wrote a file')

    // Continue from the saved copy; old pins and digests cannot be replayed there.
    const continued = await call<{ sourceId: string; sha256: string }>('editCopy:continue', id, saved.continueId)
    assert.equal(continued.sha256, saved.outputSha256)
    await assert.rejects(call('imageCopy:save', continued.sourceId, request, preview.previewId), /saved copy changed/)
    await assert.rejects(call('imageCopy:preview', continued.sourceId, resize(sourceSha, 50)), /saved copy changed/)
    const again = await call<ImageCopyResizePreview>('imageCopy:preview', continued.sourceId, resize(saved.outputSha256, 50))
    assert.deepEqual(again.resizedRect, scaled(50))
    await assert.rejects(call('imageCopy:save', continued.sourceId, resize(saved.outputSha256, 50), preview.previewId),
      /Preview the current image resize/)
    const secondSaved = await call<Saved>('imageCopy:save', continued.sourceId, resize(saved.outputSha256, 50), again.previewId)
    assert.equal(secondSaved.output, secondOut)
    assert.equal(path.basename(String(last('image_copy_apply')!.path)), 'resized-1.pdf')

    // 3b. A cancelled destination keeps the reviewed resize. Any attempt that reaches the engine spends it,
    // so neither an engine refusal nor a verification refusal can be replayed with the same preview.
    id = await open()
    const shaPin = (await targets(id)).sha256
    const pinned = resize(shaPin, 120)
    delete process.env.WPT_DEV_EDIT_COPY_SAVE_SEQUENCE
    const kept = await call<ImageCopyResizePreview>('imageCopy:preview', id, pinned)
    const cancelsBefore = saveDialogs, appliesBeforeCancel = applies(), filesBeforeCancel = await names()
    assert.equal(await call('imageCopy:save', id, pinned, kept.previewId), null)
    assert.equal(saveDialogs, cancelsBefore + 1, 'the save dialog was skipped')
    assert.equal(applies(), appliesBeforeCancel, 'a cancelled save reached the engine')
    assert.deepEqual(await names(), filesBeforeCancel, 'a cancelled save wrote a file')
    const keptOut = out('resized-after-cancel.pdf')
    sequence(keptOut)
    const keptSaved = await call<Saved>('imageCopy:save', id, pinned, kept.previewId)
    assert.equal(keptSaved.output, keptOut, 'cancel spent the reviewed resize')

    const refusedOut = out('resized-refused.pdf'), retryOut = out('resized-retry.pdf')
    const refusedPin = await call<ImageCopyResizePreview>('imageCopy:preview', id, pinned)
    sequence(refusedOut, retryOut)
    refusal = 'The enlarged footprint is not blank on the rendered page; resize refused. Nothing was changed.'
    await assert.rejects(call('imageCopy:save', id, pinned, refusedPin.previewId), /must be blank/)
    refusal = null
    const appliesAfterRefusal = applies()
    await assert.rejects(call('imageCopy:save', id, pinned, refusedPin.previewId), /Preview the current image resize before saving/)
    assert.equal(applies(), appliesAfterRefusal, 'a refused pin reached the engine again')
    assert.equal(await exists(refusedOut) || await exists(retryOut), false, 'a refused pin wrote a file')

    const existsPin = await call<ImageCopyResizePreview>('imageCopy:preview', id, pinned)
    sequence(firstOut, retryOut)
    await assert.rejects(call('imageCopy:save', id, pinned, existsPin.previewId), /destination already exists/)
    await assert.rejects(call('imageCopy:save', id, pinned, existsPin.previewId), /Preview the current image resize before saving/)
    assert.equal(await exists(retryOut), false, 'a pin refused for its destination wrote elsewhere')

    const verifyPin = await call<ImageCopyResizePreview>('imageCopy:preview', id, pinned)
    sequence(out('resized-unverified.pdf'), retryOut)
    applyLie = (result) => ({ ...result, previewId: 'x' })
    await assert.rejects(call('imageCopy:save', id, pinned, verifyPin.previewId), /could not be verified/)
    applyLie = null
    const filesAfterUnverified = await names(), appliesAfterUnverified = applies()
    await assert.rejects(call('imageCopy:save', id, pinned, verifyPin.previewId), /Preview the current image resize before saving/)
    assert.equal(applies(), appliesAfterUnverified, 'an unverified pin reached the engine again')
    assert.deepEqual(await names(), filesAfterUnverified, 'an unverified pin wrote a second file')
    // A fresh preview of the same resize still saves.
    const fresh = await call<ImageCopyResizePreview>('imageCopy:preview', id, pinned)
    sequence(retryOut)
    assert.equal((await call<Saved>('imageCopy:save', id, pinned, fresh.previewId)).output, retryOut)

    // 4. Malformed, mixed or unsupported requests refuse in main before the engine or a dialog runs.
    id = await open()
    const sha0 = (await targets(id)).sha256
    const reviewed = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha0, 200))
    const before = commands.length, filesBefore = await names(), dialogsBefore = saveDialogs + openDialogs
    const mixed: [Record<string, unknown>, RegExp][] = [
      [resize(sha0, 200, { dxPt: 1 }), /cannot be combined/],
      [resize(sha0, 200, { dyPt: 0 }), /cannot be combined/],
      [resize(sha0, 200, { dxPt: 0, dyPt: 0 }), /cannot be combined/],
      [resize(sha0, 200, { movedRect: scaled(200) }), /cannot be combined/],
      [resize(sha0, 200, { resizedRect: scaled(200) }), /cannot be combined/],
      [resize(sha0, 200, { rect: RECT }), /cannot be combined/],
      [resize(sha0, 200, { width: 80, height: 40 }), /cannot be combined/],
      [resize(sha0, 200, { replacementId: 'png-1' }), /cannot be combined/],
      [resize(sha0, 200, { expectedReplacementSha256: sha0 }), /cannot be combined/],
      [resize(sha0, 200, { replacementPath: png }), /cannot be combined/],
      [resize(sha0, 200, { path: source }), /cannot be combined/],
      [resize(sha0, 200, { output: out('injected.pdf') }), /cannot be combined/],
      [resize(sha0, 200, { actor: 'agent' }), /cannot be combined/],
      [resize(sha0, 200, { actor: 'user' }), /cannot be combined/],
      [resize(sha0, 200, { who: 'someone' }), /cannot be combined/],
      [resize(sha0, 200, { previewId: reviewed.previewId }), /cannot be combined/],
      [resize(sha0, 200, { includeImages: false }), /cannot be combined/],
      [resize(sha0, 200, { fontStrategy: 'substitute-vera' }), /cannot be combined/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, operation: 'resize', dxPt: 1, dyPt: 0 }, /cannot be combined/],
      // scalePct belongs to a resize only.
      [move(sha0, 72, 0, { scalePct: 200 }), /cannot be combined/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, scalePct: 200 }, /No other image operation/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, replacementId: 'png-1', expectedReplacementSha256: sha0,
        scalePct: 200 }, /No other image operation/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, replacementId: 'png-1', expectedReplacementSha256: sha0,
        operation: 'resize', scalePct: 200 }, /cannot be combined/],
      [resize(sha0, 200, { operation: 'Resize' }), /No other image operation/],
      [resize(sha0, 200, { operation: 'scale' }), /No other image operation/],
      [resize(sha0, 200, { operation: 'resize ' }), /No other image operation/],
      [resize(sha0, 200, { operation: 'replace' }), /No other image operation/],
      [resize(sha0, 200, { operation: undefined }), /No other image operation/],
      [resize(sha0, 100), /other than 100/],
      [resize(sha0, 9), /between 10% and 400%/],
      [resize(sha0, 401), /between 10% and 400%/],
      [resize(sha0, 0), /between 10% and 400%/],
      [resize(sha0, -150), /between 10% and 400%/],
      [resize(sha0, 150.5), /without decimals/],
      [resize(sha0, '150'), /whole percentage/],
      [resize(sha0, Number.NaN), /whole percentage/],
      [resize(sha0, Infinity), /whole percentage/],
      [resize(sha0, null), /whole percentage/],
      [resize(sha0, undefined), /whole percentage/],
      [{ pageIndex: 0, targetId: TARGET, expectedSha256: sha0, operation: 'resize' }, /whole percentage/],
      [resize(sha0, 150, { targetId: '' }), /Select an image use to resize/],
      [resize(sha0, 150, { targetId: 7 }), /Select an image use to resize/],
      [resize(sha0, 150, { targetId: 'x'.repeat(257) }), /Select an image use to resize/],
      [resize(sha0, 150, { pageIndex: -1 }), /Invalid page/],
      [resize(sha0, 150, { pageIndex: 0.5 }), /Invalid page/],
      [resize('not-a-hash', 150), /current PDF revision/],
      [[resize(sha0, 150)] as unknown as Record<string, unknown>, /Select an image use/]
    ]
    for (const [bad, message] of mixed) {
      await assert.rejects(call('imageCopy:preview', id, bad), message, `preview accepted ${JSON.stringify(bad)}`)
      await assert.rejects(call('imageCopy:save', id, bad, reviewed.previewId), message, `save accepted ${JSON.stringify(bad)}`)
    }
    assert.equal(commands.length, before, 'a refused request reached the engine')
    assert.equal(saveDialogs + openDialogs, dialogsBefore, 'a refused request opened a dialog')
    assert.deepEqual(await names(), filesBefore, 'a refused request wrote a file')

    // 5. Stale or swapped requests: the pin covers the exact request, percentage, preview id and kind.
    for (const [stale, previewId] of [
      [resize(sha0, 201), reviewed.previewId],
      [resize(sha0, 199), reviewed.previewId],
      [resize(sha0, 200, { targetId: 'b'.repeat(32) }), reviewed.previewId],
      [resize(sha0, 200, { pageIndex: 1 }), reviewed.previewId],
      [resize('f'.repeat(64), 200), reviewed.previewId],
      [resize(sha0, 200), 'not-the-preview'],
      [resize(sha0, 200), undefined],
      [resize(sha0, 200), 7]
    ] as const) await assert.rejects(call('imageCopy:save', id, stale, previewId), /Preview the current image resize before saving/)
    await assert.rejects(callAs({ sender: otherSender }, 'imageCopy:save', id, resize(sha0, 200), reviewed.previewId),
      /Select the saved PDF again/)
    await assert.rejects(callAs({ sender, untrusted: true }, 'imageCopy:save', id, resize(sha0, 200), reviewed.previewId), /untrusted/)
    await assert.rejects(callAs({ sender, untrusted: true }, 'imageCopy:preview', id, resize(sha0, 200)), /untrusted/)
    await assert.rejects(call('imageCopy:save', 'other-source', resize(sha0, 200), reviewed.previewId), /Select the saved PDF again/)
    assert.equal(commands.length, before, 'a stale save reached the engine')
    // A resize preview never authorizes a move or a replacement, nor theirs a resize.
    await assert.rejects(call('imageCopy:save', id, move(sha0, 72, 0), reviewed.previewId), /Preview the current image move/)
    const movePin = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(sha0, 72, 0))
    await assert.rejects(call('imageCopy:save', id, resize(sha0, 200), movePin.previewId), /Preview the current image resize/)
    await assert.rejects(call('imageCopy:save', id, resize(sha0, 200), reviewed.previewId), /Preview the current image resize/,
      'a move preview left the older resize pin usable')
    const resizePin = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha0, 200))
    await assert.rejects(call('imageCopy:save', id, move(sha0, 72, 0), movePin.previewId), /Preview the current image move/,
      'a resize preview left the older move pin usable')
    await assert.rejects(call('imageCopy:save', id, move(sha0, 72, 0), resizePin.previewId), /Preview the current image move/)
    await assert.rejects(call('imageCopy:choose', id, resizePin.previewId), /preview changed/)
    const chosen = await call<{ replacementId: string; sha256: string }>('imageCopy:choose', id)
    const replaceRequest = { pageIndex: 0, targetId: TARGET, expectedSha256: sha0,
      replacementId: chosen.replacementId, expectedReplacementSha256: chosen.sha256 }
    await assert.rejects(call('imageCopy:save', id, resize(sha0, 200), resizePin.previewId), /Preview the current image resize/,
      'choosing a PNG left the resize preview usable')
    const resizePin2 = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha0, 200))
    await assert.rejects(call('imageCopy:save', id, replaceRequest, resizePin2.previewId), /Preview the current image replacement/)
    const replacePreview = await call<ImageCopyReplacePreview>('imageCopy:preview', id, replaceRequest)
    const replaceCommand = last('image_copy_preview')!
    assert.equal(['operation', 'scalePct', 'dxPt', 'dyPt'].some((key) => key in replaceCommand), false,
      'replacement gained an operation field')
    await assert.rejects(call('imageCopy:save', id, resize(sha0, 200), replacePreview.previewId), /Preview the current image resize/)
    await assert.rejects(call('imageCopy:save', id, resize(sha0, 200), resizePin2.previewId), /Preview the current image resize/,
      'a replacement preview left the older resize pin usable')
    // Existing replacement behavior is unchanged and still saves.
    const replaceOut = out('replaced.pdf')
    sequence(replaceOut)
    const replaced = await call<Saved>('imageCopy:save', id, replaceRequest, replacePreview.previewId)
    assert.equal(replaced.output, replaceOut)
    const replaceApply = last('image_copy_apply')!
    assert.equal(replaceApply.replacementPath !== undefined &&
      !['operation', 'scalePct', 'dxPt', 'dyPt'].some((key) => key in replaceApply), true)
    // Existing move behavior is unchanged and still saves.
    id = await open()
    const shaMove = (await targets(id)).sha256
    const movedOut = out('moved.pdf')
    sequence(movedOut)
    const moveOnly = await call<ImageCopyMovePreview>('imageCopy:preview', id, move(shaMove, 36, 0))
    assert.deepEqual(Object.keys(last('image_copy_preview')!).sort(),
      ['cmd', 'dxPt', 'dyPt', 'expectedSha256', 'includeImages', 'operation', 'pageIndex', 'path', 'targetId'])
    assert.equal('resizedRect' in moveOnly || 'scalePct' in moveOnly, false)
    const moved = await call<Saved>('imageCopy:save', id, move(shaMove, 36, 0), moveOnly.previewId)
    assert.equal(moved.output, movedOut)
    assert.equal('scalePct' in last('image_copy_apply')!, false)

    // A newer preview supersedes an older one, even while the older engine call is still running.
    id = await open()
    const sha1 = (await targets(id)).sha256
    const older = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha1, 120))
    const newer = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha1, 130))
    await assert.rejects(call('imageCopy:save', id, resize(sha1, 120), older.previewId), /Preview the current image resize/)
    const gate = pauseNext('image_copy_preview')
    const slow = call('imageCopy:preview', id, resize(sha1, 140))
    await gate.entered
    let latest: ImageCopyResizePreview
    try { latest = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha1, 60)) }
    finally { gate.release() }
    await assert.rejects(slow, /selected PDF or resize changed/)
    await assert.rejects(call('imageCopy:save', id, resize(sha1, 140), latest.previewId), /Preview the current image resize/)
    await assert.rejects(call('imageCopy:save', id, resize(sha1, 130), newer.previewId), /Preview the current image resize/)
    // The source changing after preview refuses at the engine and writes nothing.
    const changedOut = out('changed.pdf')
    sequence(changedOut)
    await writeFile(source, Buffer.concat([sourceBytes, Buffer.from('% changed\n')]))
    await assert.rejects(call('imageCopy:save', id, resize(sha1, 60), latest.previewId), /PDF changed/)
    assert.equal(await exists(changedOut), false)
    await writeFile(source, sourceBytes)

    // 6. A resize result main cannot match to the request is refused and pins nothing.
    id = await open()
    const sha2 = (await targets(id)).sha256
    const lies: [string, (result: Command) => Command][] = [
      ['no operation', ({ operation: _ignored, ...rest }) => rest],
      ['move operation', (result) => ({ ...result, operation: 'move' })],
      ['replacement operation', (result) => ({ ...result, operation: 'replace' })],
      ['other percentage', (result) => ({ ...result, scalePct: 151 })],
      ['percentage as text', (result) => ({ ...result, scalePct: '150' })],
      ['no percentage', ({ scalePct: _ignored, ...rest }) => rest],
      ['move dx', (result) => ({ ...result, dxPt: 0 })],
      ['move dy', (result) => ({ ...result, dyPt: 0 })],
      ['move destination', (result) => ({ ...result, movedRect: scaled(150) })],
      ['replacement digest', (result) => ({ ...result, replacementSha256: sha2 })],
      ['replacement path', (result) => ({ ...result, replacementPath: png })],
      ['moved after', (result) => ({ ...result, after: 'moved image' })],
      ['replacement after', (result) => ({ ...result, after: 'replacement image' })],
      ['other before', (result) => ({ ...result, before: 'old image' })],
      ['not resized', (result) => ({ ...result, resizedRect: [...RECT] })],
      ['center moved', (result) => ({ ...result, resizedRect: [0.06, 0.075, 0.36, 0.225] })],
      ['non-uniform', (result) => ({ ...result, resizedRect: [0.05, 0.1, 0.35, 0.2] })],
      ['corner anchored', (result) => ({ ...result, resizedRect: [0.1, 0.1, 0.4, 0.25] })],
      ['wrong direction', (result) => ({ ...result, resizedRect: scaled(50) })],
      ['other scale', (result) => ({ ...result, resizedRect: scaled(200) })],
      ['off the page', (result) => ({ ...result, resizedRect: [-0.05, 0.075, 0.25, 0.225] })],
      ['no resized area', ({ resizedRect: _ignored, ...rest }) => rest],
      ['bad rect', (result) => ({ ...result, rect: [0.1, 0.1, 0.3] })],
      ['no after image', ({ afterImage: _ignored, ...rest }) => rest],
      ['empty before image', (result) => ({ ...result, beforeImage: '' })],
      ['other target', (result) => ({ ...result, targetId: 'b'.repeat(32) })],
      ['other page', (result) => ({ ...result, pageIndex: 1 })],
      ['other revision', (result) => ({ ...result, sha256: 'f'.repeat(64) })],
      ['no preview id', ({ previewId: _ignored, ...rest }) => rest],
      ['empty preview id', (result) => ({ ...result, previewId: '' })],
      ['bad links', (result) => ({ ...result, affectedLinks: -1 })]
    ]
    for (const [name, change] of lies) {
      lie = change
      await assert.rejects(call('imageCopy:preview', id, resize(sha2, 150)), /no longer matches this image resize/, name)
      lie = null
      const engineId = id64(JSON.stringify(['resize', sha2, 0, TARGET, 150]))
      await assert.rejects(call('imageCopy:save', id, resize(sha2, 150), engineId), /Preview the current image resize/, `${name} pinned`)
    }
    // An apply result that does not match the reviewed resize is not offered as a continuation.
    for (const [name, change] of [
      ['apply without operation', ({ operation: _ignored, ...rest }: Command) => rest],
      ['apply move operation', (result: Command) => ({ ...result, operation: 'move' })],
      ['apply other percentage', (result: Command) => ({ ...result, scalePct: 149 })],
      ['apply other resized area', (result: Command) => ({ ...result, resizedRect: [0.05001, 0.075, 0.35001, 0.225] })],
      ['apply other rect', (result: Command) => ({ ...result, rect: [0.10001, 0.1, 0.30001, 0.2],
        resizedRect: [0.05001, 0.075, 0.35001, 0.225] })],
      ['apply other preview', (result: Command) => ({ ...result, previewId: 'x' })],
      ['apply moved after', (result: Command) => ({ ...result, after: 'moved image' })],
      ['apply move fields', (result: Command) => ({ ...result, dxPt: 0, dyPt: 0 })],
      ['apply other output', (result: Command) => ({ ...result, output: out('elsewhere.pdf') })],
      ['apply bad digest', (result: Command) => ({ ...result, outputSha256: 'not-a-digest' })]
    ] as const) {
      const target = out(`${name.replace(/ /g, '-')}.pdf`)
      sequence(target)
      const reviewedResize = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha2, 150))
      applyLie = change
      await assert.rejects(call('imageCopy:save', id, resize(sha2, 150), reviewedResize.previewId), /could not be verified/, name)
      applyLie = null
      await assert.rejects(call('editCopy:continue', id, 'any-id'), /no longer the latest result/, `${name} continued`)
    }

    // 7. Engine refusals become plain explanations without engine detail.
    const explained: [string, RegExp][] = [
      ['The resized area is not blank.', /must be blank/],
      ['Resizing would expose a drawing beneath the image.', /must be blank/],
      ['Resizing would obscure later text.', /must be blank/],
      ['The resized image would extend outside the page.', /inside the visible page/],
      ['The resized image would leave the visible page; choose a smaller percentage.', /inside the visible page/],
      ['The resize did not visibly change the page; choose a larger percentage.', /larger change in size/],
      ['Rotated pages are not supported for image resizes.', /resized only on upright pages/],
      ['Pages with a non-default UserUnit are not supported.', /resized only on upright pages/],
      ['The image is not an isolated q cm Do Q occurrence.', /simple, isolated placement, so it cannot be resized/],
      ['The image uses a clipping path.', /simple, isolated placement/],
      ['A link annotation overlaps the resized area.', /link, comment or form field .* cannot be resized/],
      ['scalePct must be a whole number.', /whole percentage from 10 to 400/],
      ['This image target changed or is not editable. List targets again.', /PDF changed/],
      ['The image use was not found.', /image use is unavailable/],
      ['Encrypted PDFs are unsupported.', /not supported for resizing/],
      ['Traceback: KeyError at /private/secret/client.pdf', /resize could not be completed/],
      // Specific refusals that end "Nothing was changed." keep their own guidance.
      ['The enlarged footprint is not blank on the rendered page; resize refused. Nothing was changed.', /must be blank/],
      ['Shrinking the image would expose other page content; resize refused. Nothing was changed.', /must be blank/],
      ['Image resizes are limited to upright pages; this page is rotated. Nothing was changed.', /resized only on upright pages/],
      ['An annotation overlaps the image\'s current or new position; resize refused. Nothing was changed.',
        /link, comment or form field .* cannot be resized/],
      ['Only an explicit, isolated q cm Do Q image placement can be resized. Nothing was changed.',
        /simple, isolated placement, so it cannot be resized/],
      ['The resize did not visibly change the page; choose a different percentage. Nothing was changed.', /larger change in size/],
      ['The resized image would leave the visible page; choose a smaller percentage. Nothing was changed.',
        /inside the visible page/],
      ['scalePct must be from 10 to 400 percent. Nothing was changed.', /whole percentage from 10 to 400/],
      ['The image use was not found. Nothing was changed.', /image use is unavailable/],
      ['Encrypted PDFs are unsupported. Nothing was changed.', /not supported for resizing/],
      ['The resize changed the image resource. The original PDF was not changed.', /resize could not be completed/],
      // A changed source still says so, without engine detail.
      ['The PDF changed. sha256 mismatch. Nothing was changed.', /PDF changed/],
      ['The source PDF has changed since the preview. Nothing was changed.', /PDF changed/],
      ['The image occurrence changed during selection. Nothing was changed.', /PDF changed/],
      ['This image target changed or is not resizable. List targets again. Nothing was changed.', /PDF changed/],
      ['The PDF changed at /private/secret/client.pdf. Nothing was changed.', /PDF changed/]
    ]
    for (const [reason, message] of explained) {
      refusal = reason
      const error = await call('imageCopy:preview', id, resize(sha2, 150)).then(() => null, (caught: Error) => caught)
      assert.ok(error, `accepted after ${reason}`)
      assert.match(error.message, message, reason)
      assert.equal(error.message.includes('/private'), false, 'engine detail leaked')
      assert.equal(/move/i.test(error.message), false, `move wording in a resize refusal: ${error.message}`)
    }
    refusal = null
    // A size that would leave the page refuses at the engine with the same plain explanation.
    await assert.rejects(call('imageCopy:preview', id, resize(sha2, 400)), /inside the visible page/)
    crash = true
    await assert.rejects(call('imageCopy:preview', id, resize(sha2, 150)), /resize could not be completed. The original PDF was not changed/)
    crash = false

    // 8. Outside the hidden development build the real dialogs run: a cancelled save writes nothing.
    register(false)
    const opensBefore = openDialogs
    id = await open()
    assert.equal(openDialogs, opensBefore + 1, 'the PDF chooser did not run')
    const sha3 = (await targets(id)).sha256
    const plain = await call<ImageCopyResizePreview>('imageCopy:preview', id, resize(sha3, 75))
    const fileCount = (await names()).length
    const savesBefore = saveDialogs
    assert.equal(await call('imageCopy:save', id, resize(sha3, 75), plain.previewId), null)
    assert.equal(saveDialogs, savesBefore + 1, 'the save dialog was skipped')
    assert.equal(openDialogs, opensBefore + 1, 'a resize opened the PNG chooser')
    assert.equal((await names()).length, fileCount, 'a cancelled save wrote a file')
    assert.deepEqual(await readFile(source), sourceBytes, 'the original changed')

    console.log('PASS image resize IPC fields/pins/swaps/results/refusals checks')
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
