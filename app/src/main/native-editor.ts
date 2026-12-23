/**
 * Main-process IPC handlers for LedgerPDF's advanced native PDF editor.
 * Enforces sender trust, webContents lifecycle cleanup, picked-file identity & content pinning,
 * strict zod operation validation, preview-pin binding across dialogs, and non-overwrite atomic publication.
 */

import { createHash, randomUUID } from 'node:crypto'
import { lstat, readFile, realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import { z } from 'zod'
import type {
  NativeEditorAccessibilityReport,
  NativeEditorApplyResult,
  NativeEditorInspectResult,
  NativeEditorOperation,
  NativeEditorPreviewResult
} from '../shared/native-editor'

const MAX_PDF_BYTES = 128 * 1024 * 1024
const MAX_IMAGE_BYTES = 16 * 1024 * 1024

const shaSchema = z.string().regex(/^[0-9a-f]{64}$/i, 'Expected 64-character hex SHA-256')
const pageIndexSchema = z.number().int().min(0).max(50_000)
const scaleSchema = z.number().finite().min(0.25).max(4)
const rectTupleSchema = z
  .tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()])
  .refine(([l, t, r, b]) => l < r && t < b, 'Bounding box must have left < right and top < bottom')
const cropTupleSchema = z
  .tuple([
    z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1)
  ])
  .refine(([l, t, r, b]) => l < r && t < b, 'Crop box must have left < right and top < bottom')
const rgbTupleSchema = z.tuple([
  z.number().finite().min(0).max(1),
  z.number().finite().min(0).max(1),
  z.number().finite().min(0).max(1)
])

const textBoxSpecSchema = z.strictObject({
  text: z.string().min(1).max(100_000),
  bbox: rectTupleSchema,
  fontFamily: z.enum(['Liberation Sans', 'Bitstream Vera Sans']),
  fontSizePt: z.number().finite().min(4).max(288),
  bold: z.boolean().optional(),
  italic: z.boolean().optional(),
  underline: z.boolean().optional(),
  strikethrough: z.boolean().optional(),
  colorRgb: rgbTupleSchema.optional(),
  alpha: z.number().finite().min(0.05).max(1).optional(),
  alignment: z.enum(['left', 'center', 'right', 'justify']).optional(),
  lineSpacing: z.number().finite().min(0.8).max(3).optional(),
  listStyle: z.enum(['none', 'bullet', 'numbered']).optional(),
  rotationDeg: z.number().finite().min(-360).max(360).optional()
})

const ipcOperationSchema = z.discriminatedUnion('kind', [
  z.strictObject({
    kind: z.literal('replace_paragraph'),
    paragraphId: z.string().min(1).max(256),
    text: z.string().max(100_000),
    alignment: z.enum(['left', 'center', 'right', 'justify']).optional(),
    leadingPt: z.number().finite().positive().max(200).optional(),
    approvedSubstitution: z.string().max(256).optional(),
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('split_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    approvedSubstitution: z.string().max(256).optional()
  }),
  z.strictObject({
    kind: z.literal('join_paragraphs'),
    firstParagraphId: z.string().min(1).max(256),
    secondParagraphId: z.string().min(1).max(256),
    approvedSubstitution: z.string().max(256).optional()
  }),
  z.strictObject({
    kind: z.literal('insert_textbox'),
    spec: textBoxSpecSchema,
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('update_textbox'),
    objectId: z.string().min(1).max(256),
    patch: z.strictObject({
      text: z.string().min(1).max(100_000).optional(),
      bbox: rectTupleSchema.optional(),
      xPt: z.number().finite().optional(),
      yPt: z.number().finite().optional(),
      widthPt: z.number().finite().positive().optional(),
      heightPt: z.number().finite().positive().optional(),
      fontFamily: z.enum(['Liberation Sans', 'Bitstream Vera Sans']).optional(),
      fontSizePt: z.number().finite().min(4).max(288).optional(),
      bold: z.boolean().optional(),
      italic: z.boolean().optional(),
      underline: z.boolean().optional(),
      strikethrough: z.boolean().optional(),
      colorRgb: rgbTupleSchema.optional(),
      alpha: z.number().finite().min(0.05).max(1).optional(),
      alignment: z.enum(['left', 'center', 'right', 'justify']).optional(),
      lineSpacing: z.number().finite().min(0.8).max(3).optional(),
      listStyle: z.enum(['none', 'bullet', 'numbered']).optional(),
      rotationDeg: z.number().finite().min(-360).max(360).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('delete_textbox'),
    objectId: z.string().min(1).max(256)
  }),
  z.strictObject({
    kind: z.literal('duplicate_textbox'),
    objectId: z.string().min(1).max(256),
    dxPt: z.number().finite().min(-2000).max(2000).optional(),
    dyPt: z.number().finite().min(-2000).max(2000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('insert_image'),
    imageId: z.string().min(1).max(256),
    spec: z.strictObject({
      bbox: rectTupleSchema,
      keepAspectRatio: z.boolean().optional(),
      rotationDeg: z.number().finite().min(-360).max(360).optional(),
      flipH: z.boolean().optional(),
      flipV: z.boolean().optional(),
      alpha: z.number().finite().min(0.05).max(1).optional(),
      altText: z.string().max(2000).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('transform_image'),
    objectId: z.string().min(1).max(256),
    patch: z.strictObject({
      bbox: rectTupleSchema.optional(),
      crop: cropTupleSchema.optional(),
      rotationDeg: z.number().finite().min(-360).max(360).optional(),
      flipH: z.boolean().optional(),
      flipV: z.boolean().optional(),
      alpha: z.number().finite().min(0.05).max(1).optional(),
      altText: z.string().max(2000).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('insert_vector'),
    spec: z.strictObject({
      shape: z.enum(['rectangle', 'rounded_rectangle', 'circle', 'ellipse', 'line', 'polygon']),
      bbox: rectTupleSchema.optional(),
      x1Pt: z.number().finite().optional(),
      y1Pt: z.number().finite().optional(),
      x2Pt: z.number().finite().optional(),
      y2Pt: z.number().finite().optional(),
      strokeRgb: rgbTupleSchema.optional(),
      fillRgb: rgbTupleSchema.optional(),
      lineWidth: z.number().finite().min(0.1).max(72).optional(),
      alpha: z.number().finite().min(0.05).max(1).optional(),
      rotationDeg: z.number().finite().min(-360).max(360).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('delete_object'),
    objectId: z.string().min(1).max(256)
  }),
  z.strictObject({
    kind: z.literal('duplicate_object'),
    objectId: z.string().min(1).max(256),
    dxPt: z.number().finite().min(-2000).max(2000).optional(),
    dyPt: z.number().finite().min(-2000).max(2000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('align_objects'),
    objectIds: z.array(z.string().min(1).max(256)).min(2).max(100),
    alignment: z.enum(['left', 'center', 'right', 'top', 'middle', 'bottom'])
  }),
  z.strictObject({
    kind: z.literal('distribute_objects'),
    objectIds: z.array(z.string().min(1).max(256)).min(3).max(100),
    axis: z.enum(['horizontal', 'vertical'])
  }),
  z.strictObject({
    kind: z.literal('reorder_object'),
    objectId: z.string().min(1).max(256),
    action: z.enum(['bring_forward', 'send_backward', 'bring_to_front', 'send_to_back'])
  })
])

const operationsArraySchema = z.array(ipcOperationSchema).min(1).max(64)

interface PickedFile {
  chosen: string
  canonical: string
  dev: bigint
  ino: bigint
}

interface ImagePin extends PickedFile {
  id: string
  name: string
  sha256: string
  base64: string
}

interface ProducedCopy extends PickedFile {
  id: string
  sha256: string
}

interface PreviewPin {
  previewId: string
  pageIndex: number
  expectedSha256: string
  operationsJson: string
  requiresEvidenceAcknowledgment: boolean
}

interface SourceSession extends PickedFile {
  id: string
  ownerWebContentsId: number
  name: string
  pinnedSha256: string
  preview?: PreviewPin
  previewSeq: number
  images: Map<string, ImagePin>
  produced?: ProducedCopy
}

export interface NativeEditorDeps {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; code?: string; details?: unknown; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  defaultDir: () => Promise<string | undefined>
  hiddenDevTest: boolean
  isActiveWorkingCopy?: (canonical: string) => boolean
}

function samePath(a: string, b: string): boolean {
  if (process.platform === 'darwin' || process.platform === 'win32') {
    return a.toLowerCase() === b.toLowerCase()
  }
  return a === b
}

async function readBoundedBytesAndSha(filePath: string, maxBytes: number): Promise<{ bytes: Buffer; sha256: string }> {
  const info = await stat(filePath)
  if (!info.isFile() || info.size <= 0 || info.size > maxBytes) {
    throw new Error('Selected file is empty, unreadable, or exceeds size limits.')
  }
  const bytes = await readFile(filePath)
  if (bytes.length <= 0 || bytes.length > maxBytes) {
    throw new Error('Selected file is empty or exceeds size limits.')
  }
  const sha = createHash('sha256').update(bytes).digest('hex')
  return { bytes, sha256: sha }
}

async function fileSha256(filePath: string, maxBytes: number): Promise<string> {
  const res = await readBoundedBytesAndSha(filePath, maxBytes)
  return res.sha256
}

async function pinFile(chosen: string): Promise<PickedFile> {
  const canonical = await realpath(chosen)
  const info = await stat(canonical, { bigint: true })
  if (!info.isFile()) throw new Error('Select a regular file.')
  return { chosen, canonical, dev: info.dev, ino: info.ino }
}

async function stillSameFile(pin: PickedFile): Promise<boolean> {
  try {
    const canonical = await realpath(pin.chosen)
    const info = await stat(canonical, { bigint: true })
    return info.isFile() && samePath(canonical, pin.canonical) && info.dev === pin.dev && info.ino === pin.ino
  } catch {
    return false
  }
}

async function canonicalDestination(requestedOutput: string, sourceCanonical: string, isActiveWorkingCopy?: (c: string) => boolean): Promise<string> {
  const trimmed = requestedOutput.trim()
  if (!trimmed) throw new Error('Output path is required.')
  const parentCanon = await realpath(path.dirname(trimmed))
  const outCanon = path.join(parentCanon, path.basename(trimmed))
  if (samePath(outCanon, sourceCanonical)) {
    throw new Error('Edited output path must differ from the source PDF.')
  }
  if (isActiveWorkingCopy?.(outCanon)) {
    throw new Error('Cannot save over an open binder working copy. Choose a new destination path.')
  }
  let exists = false
  try {
    await lstat(outCanon)
    exists = true
  } catch {
    exists = false
  }
  if (exists) {
    throw new Error('Destination file already exists. Choose a new PDF filename.')
  }
  return outCanon
}

export function registerNativeEditorIpc(deps: NativeEditorDeps): void {
  const sessions = new Map<string, SourceSession>()
  const trackedWebContents = new Set<number>()

  function getSenderId(event: IpcMainInvokeEvent): number {
    return typeof event?.sender?.id === 'number' ? event.sender.id : 0
  }

  function trackWebContents(event: IpcMainInvokeEvent): number {
    const wcId = getSenderId(event)
    if (!trackedWebContents.has(wcId) && typeof event?.sender?.once === 'function') {
      trackedWebContents.add(wcId)
      event.sender.once('destroyed', () => {
        trackedWebContents.delete(wcId)
        for (const [sid, sess] of sessions.entries()) {
          if (sess.ownerWebContentsId === wcId) {
            sessions.delete(sid)
          }
        }
      })
    }
    return wcId
  }

  function requireSession(event: IpcMainInvokeEvent, sourceId: unknown): SourceSession {
    const wcId = getSenderId(event)
    if (typeof sourceId !== 'string' || !sessions.has(sourceId)) {
      throw new Error('Open a PDF in Edit PDF first.')
    }
    const session = sessions.get(sourceId)!
    if (session.ownerWebContentsId !== wcId) {
      throw new Error('Session does not belong to this window.')
    }
    return session
  }

  async function resolveOperationsForEngine(
    session: SourceSession,
    rawOperations: unknown
  ): Promise<{ validatedOps: NativeEditorOperation[]; engineOps: Array<Record<string, unknown>> }> {
    const parsed = operationsArraySchema.parse(rawOperations)
    const validatedOps = parsed as NativeEditorOperation[]
    const engineOps: Array<Record<string, unknown>> = []
    for (const op of parsed) {
      if (op.kind === 'insert_image') {
        const imgPin = session.images.get(op.imageId)
        if (!imgPin || !(await stillSameFile(imgPin))) {
          throw new Error('The selected image changed or is unavailable. Choose the image again.')
        }
        const sha = await fileSha256(imgPin.canonical, MAX_IMAGE_BYTES)
        if (sha !== imgPin.sha256) {
          throw new Error('The selected image changed on disk. Choose the image again.')
        }
        engineOps.push({
          kind: 'insert_image',
          imageBase64: imgPin.base64,
          imageSha256: imgPin.sha256,
          spec: op.spec,
          refuseOverlap: op.refuseOverlap ?? true
        })
      } else {
        engineOps.push({ ...op })
      }
    }
    return { validatedOps, engineOps }
  }

  async function callEngine(command: Record<string, unknown>): Promise<Record<string, unknown>> {
    const res = await deps.runEngine(command)
    if (res.ok && res.result && typeof res.result === 'object') {
      return res.result as Record<string, unknown>
    }
    const msg = res.error || 'The native PDF editing operation could not be completed.'
    throw new Error(msg)
  }

  ipcMain.handle('nativeEditor:choosePdf', async (event): Promise<{ sourceId: string; name: string } | null> => {
    deps.assertTrusted(event)
    const wcId = trackWebContents(event)
    let chosen: string | undefined
    const testPick = deps.hiddenDevTest ? process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF : undefined
    if (testPick) {
      chosen = testPick
    } else {
      const picked = await deps.dialog.showOpenDialog({
        title: 'Open PDF for Native Editing',
        defaultPath: await deps.defaultDir(),
        filters: [{ name: 'PDF files', extensions: ['pdf'] }],
        properties: ['openFile']
      })
      if (picked.canceled || !picked.filePaths[0]) return null
      chosen = picked.filePaths[0]
    }
    const pinned = await pinFile(chosen)
    if (deps.isActiveWorkingCopy?.(pinned.canonical)) {
      throw new Error('Save the binder first, then choose the saved PDF instead of an active working copy.')
    }
    const pinnedSha256 = await fileSha256(pinned.canonical, MAX_PDF_BYTES)
    const id = randomUUID()
    const name = path.basename(pinned.canonical)
    sessions.set(id, {
      ...pinned,
      id,
      ownerWebContentsId: wcId,
      name,
      pinnedSha256,
      previewSeq: 0,
      images: new Map()
    })
    return { sourceId: id, name }
  })

  ipcMain.handle('nativeEditor:chooseImage', async (event, sourceId: string): Promise<{ imageId: string; name: string; sha256: string } | null> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    let chosen: string | undefined
    const testPick = deps.hiddenDevTest ? process.env.WPT_TEST_NATIVE_EDIT_IMAGE : undefined
    if (testPick) {
      chosen = testPick
    } else {
      const picked = await deps.dialog.showOpenDialog({
        title: 'Insert PNG or JPEG Image',
        defaultPath: await deps.defaultDir(),
        filters: [{ name: 'Images (PNG, JPEG)', extensions: ['png', 'jpg', 'jpeg'] }],
        properties: ['openFile']
      })
      if (picked.canceled || !picked.filePaths[0]) return null
      chosen = picked.filePaths[0]
    }
    const pinned = await pinFile(chosen)
    const { bytes, sha256 } = await readBoundedBytesAndSha(pinned.canonical, MAX_IMAGE_BYTES)
    const imageId = randomUUID()
    const name = path.basename(pinned.canonical)
    session.images.set(imageId, {
      ...pinned,
      id: imageId,
      name,
      sha256,
      base64: bytes.toString('base64')
    })
    return { imageId, name, sha256 }
  })

  ipcMain.handle('nativeEditor:inspect', async (
    event,
    sourceId: string,
    pageIndex: number,
    expectedSha256?: string,
    scale = 1.5
  ): Promise<NativeEditorInspectResult> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const safePage = pageIndexSchema.parse(pageIndex)
    const safeScale = scaleSchema.parse(scale)
    const safeSha = expectedSha256 !== undefined ? shaSchema.parse(expectedSha256).toLowerCase() : session.pinnedSha256
    if (safeSha !== session.pinnedSha256) {
      throw new Error('The pinned copy revision changed. Reopen it again.')
    }
    if (!(await stillSameFile(session))) {
      throw new Error('The selected PDF moved or changed. Open it again.')
    }
    const result = await callEngine({
      cmd: 'native_edit_inspect',
      path: session.canonical,
      pageIndex: safePage,
      expectedSha256: safeSha,
      includePageImage: true,
      scale: safeScale
    })
    return {
      ...(result as unknown as Omit<NativeEditorInspectResult, 'sourceId' | 'name'>),
      sourceId: session.id,
      name: session.name
    }
  })

  ipcMain.handle('nativeEditor:inspectFonts', async (
    event,
    sourceId: string,
    pageIndex: number,
    expectedSha256?: string
  ) => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const safePage = pageIndexSchema.parse(pageIndex)
    const safeSha = expectedSha256 !== undefined ? shaSchema.parse(expectedSha256).toLowerCase() : session.pinnedSha256
    if (safeSha !== session.pinnedSha256) {
      throw new Error('The pinned copy revision changed. Reopen it again.')
    }
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    return callEngine({
      cmd: 'native_edit_inspect_fonts',
      path: session.canonical,
      pageIndex: safePage,
      expectedSha256: safeSha
    })
  })

  ipcMain.handle('nativeEditor:inspectAccessibility', async (
    event,
    sourceId: string,
    expectedSha256?: string
  ): Promise<NativeEditorAccessibilityReport> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const safeSha = expectedSha256 !== undefined ? shaSchema.parse(expectedSha256).toLowerCase() : session.pinnedSha256
    if (safeSha !== session.pinnedSha256) {
      throw new Error('The pinned copy revision changed. Reopen it again.')
    }
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    return (await callEngine({
      cmd: 'native_edit_inspect_accessibility',
      path: session.canonical,
      expectedSha256: safeSha
    })) as unknown as NativeEditorAccessibilityReport
  })

  ipcMain.handle('nativeEditor:preview', async (
    event,
    sourceId: string,
    pageIndex: number,
    expectedSha256: string,
    operations: NativeEditorOperation[],
    scale = 1.5
  ): Promise<NativeEditorPreviewResult> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const safePage = pageIndexSchema.parse(pageIndex)
    const safeScale = scaleSchema.parse(scale)
    const safeSha = shaSchema.parse(expectedSha256).toLowerCase()
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    if (session.pinnedSha256 !== safeSha) {
      throw new Error('The pinned copy revision changed. Reopen it again.')
    }
    const seq = ++session.previewSeq
    const { validatedOps, engineOps } = await resolveOperationsForEngine(session, operations)
    const opsSnapshot = JSON.stringify(validatedOps)
    const result = (await callEngine({
      cmd: 'native_edit_preview',
      path: session.canonical,
      pageIndex: safePage,
      expectedSha256: safeSha,
      operations: engineOps,
      scale: safeScale
    })) as unknown as NativeEditorPreviewResult

    if (session.previewSeq !== seq) {
      throw new Error('Preview cancelled.')
    }
    session.preview = {
      previewId: result.previewId,
      pageIndex: safePage,
      expectedSha256: safeSha,
      operationsJson: opsSnapshot,
      requiresEvidenceAcknowledgment: result.evidenceImpact.invalidatedLinks.length > 0
    }
    return result
  })

  ipcMain.handle('nativeEditor:cancelPreview', async (event, sourceId: string): Promise<{ cancelled: boolean }> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    session.previewSeq += 1
    session.preview = undefined
    return { cancelled: true }
  })

  ipcMain.handle('nativeEditor:apply', async (
    event,
    sourceId: string,
    pageIndex: number,
    expectedSha256: string,
    operations: NativeEditorOperation[],
    previewId: string,
    acknowledgeEvidenceImpact?: boolean
  ): Promise<NativeEditorApplyResult | null> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const safePage = pageIndexSchema.parse(pageIndex)
    const safeSha = shaSchema.parse(expectedSha256).toLowerCase()
    const safePreviewId = String(previewId || '').toLowerCase()
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    if (session.pinnedSha256 !== safeSha) {
      throw new Error('The pinned copy revision changed. Reopen it again.')
    }

    const { validatedOps, engineOps } = await resolveOperationsForEngine(session, operations)
    const opsJson = JSON.stringify(validatedOps)
    const startSeq = session.previewSeq
    const pin = session.preview
    if (
      !pin ||
      pin.previewId.toLowerCase() !== safePreviewId ||
      pin.pageIndex !== safePage ||
      pin.expectedSha256 !== safeSha ||
      pin.operationsJson !== opsJson
    ) {
      throw new Error('Preview is stale or does not match the current edit. Preview again before saving.')
    }
    if (pin.requiresEvidenceAcknowledgment && acknowledgeEvidenceImpact !== true) {
      throw new Error('Acknowledge that affected evidence links must be re-verified before saving.')
    }

    const assertCurrentPreview = (): void => {
      if (session.previewSeq !== startSeq || session.preview !== pin) {
        throw new Error('Preview was cancelled or superseded while choosing a destination. Preview again before saving.')
      }
    }

    let outputPath: string | undefined
    const testSave = deps.hiddenDevTest ? process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS : undefined
    if (testSave) {
      outputPath = testSave
    } else {
      const parsed = path.parse(session.canonical)
      const suggested = path.join(parsed.dir, `${parsed.name} (edited).pdf`)
      const picked = await deps.dialog.showSaveDialog({
        title: 'Save Edited PDF Copy',
        defaultPath: suggested,
        filters: [{ name: 'PDF files', extensions: ['pdf'] }]
      })
      if (picked.canceled || !picked.filePath) return null
      outputPath = picked.filePath
    }

    // Re-check preview pin after dialog return to prevent cancel/supersede race
    assertCurrentPreview()
    if (!(await stillSameFile(session))) {
      throw new Error('The source PDF changed while choosing a destination. Reopen and preview again.')
    }
    const canonOut = await canonicalDestination(outputPath, session.canonical, deps.isActiveWorkingCopy)

    // Re-verify immutable image inputs right before apply
    const freshResolved = await resolveOperationsForEngine(session, validatedOps)
    if (freshResolved.engineOps.length !== engineOps.length) {
      throw new Error('Edit operations changed before save.')
    }
    assertCurrentPreview()
    const result = await callEngine({
      cmd: 'native_edit_apply',
      path: session.canonical,
      pageIndex: safePage,
      expectedSha256: safeSha,
      operations: freshResolved.engineOps,
      previewId: pin.previewId,
      output: canonOut,
      actor: 'user',
      ...(pin.requiresEvidenceAcknowledgment ? { acknowledgeEvidenceImpact: true } : {})
    })

    const savedCanon = await realpath(String(result.output || ''))
    if (!samePath(savedCanon, canonOut)) {
      throw new Error('Engine output path did not match the confirmed destination.')
    }
    const savedInfo = await stat(savedCanon, { bigint: true })
    const verifiedSha = await fileSha256(savedCanon, MAX_PDF_BYTES)
    const engineOutSha = String(result.outputSha256 || '').toLowerCase()
    if (!engineOutSha || verifiedSha !== engineOutSha) {
      throw new Error('Saved PDF digest verification failed.')
    }

    // Consume preview pin once apply succeeds
    session.preview = undefined
    session.previewSeq += 1

    const continueId = randomUUID()
    session.produced = {
      id: continueId,
      chosen: savedCanon,
      canonical: savedCanon,
      dev: savedInfo.dev,
      ino: savedInfo.ino,
      sha256: verifiedSha
    }

    return {
      ...(result as unknown as Omit<NativeEditorApplyResult, 'continueId' | 'outputName'>),
      continueId,
      outputName: path.basename(savedCanon)
    }
  })

  ipcMain.handle('nativeEditor:continueCopy', async (
    event,
    sourceId: string,
    continueId: string
  ): Promise<{ sourceId: string; name: string; sha256: string }> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const prod = session.produced
    if (!prod || prod.id !== continueId) {
      throw new Error('That saved copy is no longer the latest result in this window.')
    }
    if (!(await stillSameFile(prod))) {
      throw new Error('The saved copy is missing or moved. Open it again manually.')
    }
    const currentSha = await fileSha256(prod.canonical, MAX_PDF_BYTES)
    if (currentSha !== prod.sha256) {
      throw new Error('The saved copy changed after it was saved. Open it again manually.')
    }
    const nextId = randomUUID()
    const name = path.basename(prod.canonical)
    sessions.set(nextId, {
      id: nextId,
      ownerWebContentsId: session.ownerWebContentsId,
      name,
      chosen: prod.chosen,
      canonical: prod.canonical,
      dev: prod.dev,
      ino: prod.ino,
      pinnedSha256: prod.sha256,
      previewSeq: 0,
      images: new Map()
    })
    return { sourceId: nextId, name, sha256: prod.sha256 }
  })

  ipcMain.handle('nativeEditor:close', (event, sourceId: string): void => {
    deps.assertTrusted(event)
    const wcId = getSenderId(event)
    if (typeof sourceId === 'string') {
      const existing = sessions.get(sourceId)
      if (!existing || existing.ownerWebContentsId === wcId) {
        sessions.delete(sourceId)
      }
    }
  })
}
