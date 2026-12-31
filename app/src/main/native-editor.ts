/**
 * Main-process IPC handlers for LedgerPDF's advanced native PDF editor.
 * Enforces sender trust, webContents lifecycle cleanup, picked-file identity & content pinning,
 * strict zod operation validation, preview-pin binding across dialogs, and non-overwrite atomic publication.
 */

import { createHash, randomUUID } from 'node:crypto'
import { lstat, readFile, realpath, stat } from 'node:fs/promises'
import { readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import { z } from 'zod'
import {
  isNativeEditorHandoffExpired,
  mutateNativeEditorHandoffs,
  nativeEditorApprovalDigest,
  readNativeEditorHandoffsStrict,
  reconcileInterruptedNativeEditorHandoffs,
  type NativeEditorHandoffItem,
  type NativeEditorHandoffView
} from '../shared/native-editor-handoff'
import { getPidStartTime } from '../shared/production-handoff'
import { resolveApprovedOutputPath, resolveApprovedReadFile, sha256File } from '../shared/production-paths'
import { documentFileName, EDITS_FOLDER_UNUSABLE } from '../shared/document-edit'
import { nativeEditorFontQuestion } from '../shared/native-editor'
import type {
  NativeEditorAccessibilityReport,
  NativeEditorApplyResult,
  NativeEditorInspectResult,
  NativeEditorOperation,
  NativeEditorPreviewReply,
  NativeEditorPreviewResult
} from '../shared/native-editor'
import {
  isApplicationPrivateOriginal,
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal
} from './open-document-original'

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
  /** Engine-reported digest of the previewed edited bytes (lowercase hex). Never taken from the renderer. */
  editedSha256: string
  operationsJson: string
  requiresEvidenceAcknowledgment: boolean
}

/** Returns the lowercase digest when the engine reply carries a strict 64-hex SHA-256 string, else null. */
function pinnableEditedSha256(value: unknown): string | null {
  return typeof value === 'string' && /^[0-9a-f]{64}$/i.test(value) ? value.toLowerCase() : null
}

interface SourceSession extends PickedFile {
  id: string
  ownerWebContentsId: number
  name: string
  pinnedSha256: string
  preview?: PreviewPin
  previewSeq: number
  images: Map<string, ImagePin>
  /** Opened as the document in the window, so a change goes back into it. */
  inDocument?: boolean
  produced?: ProducedCopy
}

/** Main's hold on the private files the open document is made of. */
export interface DocumentFiles {
  /** Whether this canonical path is the file an open document is showing. */
  isCurrent: (canonical: string) => boolean
  /** Reserve a private file for the next version of `near`. */
  create: (near: string) => Promise<string>
  /** The version is complete: let the window read it. */
  accept: (file: string) => Promise<void>
  discard: (files: readonly string[]) => Promise<void>
  /** The file a person opened that this version was made from, or the path itself. */
  origin: (canonical: string) => string
}

export interface NativeEditorDeps {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; code?: string; details?: unknown; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  defaultDir: () => Promise<string | undefined>
  hiddenDevTest: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy?: (canonical: string) => boolean
  readApprovedRoots?: () => Promise<string[]>
  /** The open document's own files. Without it, only separate copies can be made. */
  document?: DocumentFiles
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
  const choices = new Map<number, number>()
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
        choices.delete(wcId)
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
    throw Object.assign(new Error(msg), { details: res.details, code: res.code })
  }

  ipcMain.handle('nativeEditor:choosePdf', async (event): Promise<{ sourceId: string; name: string } | null> => {
    deps.assertTrusted(event)
    const wcId = trackWebContents(event)
    const choice = (choices.get(wcId) ?? 0) + 1
    choices.set(wcId, choice)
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
    deps.assertTrusted(event)
    if (choices.get(wcId) !== choice) throw new Error('The PDF selection changed. Choose it again.')
    const pinned = await pinFile(chosen)
    if (deps.isActiveWorkingCopy?.(pinned.canonical) || isApplicationPrivateOriginal(chosen, pinned.canonical, deps.isActiveWorkingCopy)) {
      throw new Error('Save the binder first, then choose the saved PDF instead of an active working copy.')
    }
    const pinnedSha256 = await fileSha256(pinned.canonical, MAX_PDF_BYTES)
    deps.assertTrusted(event)
    if (choices.get(wcId) !== choice) throw new Error('The PDF selection changed. Choose it again.')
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

  ipcMain.handle(
    'nativeEditor:openOriginal',
    async (event, raw: unknown, inDocument?: unknown): Promise<{ sourceId: string; name: string; pageIndex: number; sha256: string }> => {
      deps.assertTrusted(event)
      const wcId = trackWebContents(event)
      const request = parseOpenDocumentOriginalRequest(raw)
      const document = inDocument === true ? deps.document : undefined
      const boundary = {
        authorizeOriginal: deps.authorizeOriginal,
        isActiveWorkingCopy: deps.isActiveWorkingCopy,
        maxBytes: MAX_PDF_BYTES,
        ...(document ? { isDocumentFile: document.isCurrent } : {})
      }
      const choice = (choices.get(wcId) ?? 0) + 1
      choices.set(wcId, choice)
      const verified = await verifyOpenDocumentOriginal(request, boundary)
      const pinned = await pinFile(verified.chosen)
      if (!samePath(pinned.canonical, verified.canonical) || pinned.dev !== verified.dev || pinned.ino !== verified.ino) {
        throw new Error('The original PDF moved or was replaced. Choose the PDF yourself.')
      }
      if (!document?.isCurrent(pinned.canonical) &&
          isApplicationPrivateOriginal(verified.chosen, pinned.canonical, deps.isActiveWorkingCopy)) {
        throw new Error('This page is stored in the binder’s own working PDF, not an original. Choose the original PDF yourself.')
      }
      const pinnedSha256 = await fileSha256(pinned.canonical, MAX_PDF_BYTES)
      if (pinnedSha256 !== verified.sha256) {
        throw new Error('The original PDF has changed since it was added to the binder. Choose the PDF yourself.')
      }
      await reverifyOpenDocumentOriginal(verified, boundary)
      deps.assertTrusted(event)
      if (choices.get(wcId) !== choice) throw new Error('The PDF selection changed. Choose it again.')
      const id = randomUUID()
      const name = document ? documentFileName(verified.chosen) : path.basename(verified.chosen)
      sessions.set(id, {
        ...pinned,
        id,
        ownerWebContentsId: wcId,
        name,
        ...(document ? { inDocument: true } : {}),
        pinnedSha256,
        previewSeq: 0,
        images: new Map()
      })
      return { sourceId: id, name, pageIndex: verified.sourceIndex, sha256: pinnedSha256 }
    }
  )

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
  ): Promise<NativeEditorPreviewReply> => {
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
    let result: NativeEditorPreviewResult
    try {
      result = (await callEngine({
        cmd: 'native_edit_preview',
        path: session.canonical,
        pageIndex: safePage,
        expectedSha256: safeSha,
        operations: engineOps,
        scale: safeScale
      })) as unknown as NativeEditorPreviewResult
    } catch (error) {
      const fontQuestion = nativeEditorFontQuestion((error as { details?: unknown }).details, operations)
      if (fontQuestion && session.previewSeq === seq) return { fontQuestion }
      throw error
    }

    if (session.previewSeq !== seq) {
      throw new Error('Preview cancelled.')
    }
    const editedSha256 = pinnableEditedSha256((result as { editedSha256?: unknown }).editedSha256)
    if (!editedSha256) {
      // Without the engine's digest the save cannot be bound to what was previewed, so nothing may be saved from it.
      session.preview = undefined
      throw new Error('The editor returned a preview that cannot be verified for saving. Preview again.')
    }
    session.preview = {
      previewId: result.previewId,
      pageIndex: safePage,
      expectedSha256: safeSha,
      editedSha256,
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
    acknowledgeEvidenceImpact?: boolean,
    toDocument?: boolean
  ): Promise<NativeEditorApplyResult | null> => {
    deps.assertTrusted(event)
    const session = requireSession(event, sourceId)
    const document = toDocument === true ? deps.document : undefined
    if (toDocument === true && (!document || !session.inDocument)) {
      throw new Error('This PDF is not the open document. Save the change as a copy instead.')
    }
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
    if (document) {
      try {
        outputPath = await document.create(session.canonical)
      } catch {
        throw new Error(EDITS_FOLDER_UNUSABLE)
      }
    } else if (testSave) {
      outputPath = testSave
    } else {
      const suggested = path.join(path.dirname(session.canonical), `${path.parse(session.name).name} (edited).pdf`)
      const picked = await deps.dialog.showSaveDialog({
        title: 'Save Edited PDF Copy',
        defaultPath: suggested,
        filters: [{ name: 'PDF files', extensions: ['pdf'] }]
      })
      if (picked.canceled || !picked.filePath) return null
      outputPath = picked.filePath
    }

    // A private file that never became part of the document must not stay behind.
    const reserved = document ? outputPath : undefined
    try {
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
      let result: Record<string, unknown>
      try {
        result = await callEngine({
          cmd: 'native_edit_apply',
          path: session.canonical,
          pageIndex: safePage,
          expectedSha256: safeSha,
          operations: freshResolved.engineOps,
          previewId: pin.previewId,
          expectedEditedSha256: pin.editedSha256,
          output: canonOut,
          actor: 'user',
          ...(pin.requiresEvidenceAcknowledgment ? { acknowledgeEvidenceImpact: true } : {})
        })
      } catch (error) {
        if ((error as { code?: unknown }).code === 'PREVIEW_MISMATCH') {
          // Drop only the preview that was refused. A newer preview may already have replaced it.
          if (session.preview === pin) session.preview = undefined
          throw new Error(
            'The saved PDF would not match the preview you reviewed (for example, installed fonts changed). Nothing was saved. Preview again, review the result, then save.'
          )
        }
        throw error
      }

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
      try {
        await document?.accept(savedCanon)
      } catch {
        throw new Error(EDITS_FOLDER_UNUSABLE)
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
        output: savedCanon,
        continueId,
        outputName: document ? session.name : path.basename(savedCanon)
      }
    } catch (error) {
      if (reserved) await document!.discard([reserved])
      throw error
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
    const inDocument = session.inDocument === true && deps.document?.isCurrent(prod.canonical) === true
    const name = inDocument ? session.name : path.basename(prod.canonical)
    sessions.set(nextId, {
      id: nextId,
      ownerWebContentsId: session.ownerWebContentsId,
      name,
      ...(inDocument ? { inDocument: true } : {}),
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

  // ---- Agent-to-desktop handoff queue (human review + fresh desktop preview + approvalDigest) ----
  const shownHandoffs = new Map<string, {
    approvalDigest: string
    source: string
    sourceSha256: string
    output: string
    pageIndex: number
    enginePreviewId: string
    editedSha256: string
    engineOps: Array<Record<string, unknown>>
    inputHashes: Record<string, string>
    requiredConfirmations: string[]
  }>()

  const prepareHandoffOps = (rawOps: Array<Record<string, unknown>>, roots: string[]) => {
    const engineOps: Array<Record<string, unknown>> = []
    const inputHashes: Record<string, string> = {}
    for (const op of rawOps) {
      if (op.kind === 'insert_image') {
        const rawImg = String(op.imagePath ?? '')
        const resolvedImg = resolveApprovedReadFile(rawImg, roots)
        const st = statSync(resolvedImg)
        if (!st.isFile() || st.size <= 0 || st.size > MAX_IMAGE_BYTES) {
          throw new Error('INVALID_IMAGE_SIZE: Image file is empty or exceeds 16 MiB limit.')
        }
        const buf = readFileSync(resolvedImg)
        const imgSha = createHash('sha256').update(buf).digest('hex')
        inputHashes[resolvedImg] = imgSha
        const rest = { ...op }
        delete rest.imagePath
        engineOps.push({ ...rest, imageBase64: buf.toString('base64'), imageSha256: imgSha })
      } else {
        engineOps.push({ ...op })
      }
    }
    return { engineOps, inputHashes }
  }

  function handoffOperationLine(op: Record<string, unknown>): string {
    const font = typeof op.approvedSubstitution === 'string' ? op.approvedSubstitution.slice(0, 40) : ''
    const note = font ? `${font} replaces characters the PDF's font lacks. ` : ''
    return note + summarizeHandoffOperation(op).slice(0, 160)
  }

  function summarizeHandoffOperation(op: Record<string, unknown>): string {
    const kind = String(op.kind ?? 'edit')
    const excerpt = (val: unknown): string => {
      const s = String(val ?? '').replace(/\s+/g, ' ').trim()
      return s.length > 90 ? `${s.slice(0, 87)}...` : s
    }
    const spec = (op.spec && typeof op.spec === 'object' ? op.spec : null) as Record<string, unknown> | null
    const patch = (op.patch && typeof op.patch === 'object' ? op.patch : null) as Record<string, unknown> | null
    if (kind === 'replace_paragraph' || kind === 'insert_in_paragraph') {
      return `${kind}: "${excerpt(op.text)}"`
    }
    if (kind === 'insert_textbox' && spec) {
      return `${kind}: "${excerpt(spec.text)}"`
    }
    if (kind === 'update_textbox' && patch && typeof patch.text === 'string') {
      return `${kind} (${String(op.objectId ?? '')}): "${excerpt(patch.text)}"`
    }
    if (kind === 'insert_vector' && spec) {
      return `${kind}: ${String(spec.shape ?? 'shape')}`
    }
    if (kind === 'insert_image') {
      return `${kind}: ${path.basename(String(op.imagePath ?? 'image'))}`
    }
    if (kind === 'align_objects' || kind === 'distribute_objects') {
      const ids = Array.isArray(op.objectIds) ? op.objectIds.length : 0
      return `${kind}: ${ids} object(s) (${String(op.alignment ?? op.axis ?? '')})`
    }
    if (typeof op.objectId === 'string') return `${kind}: ${op.objectId}`
    if (typeof op.paragraphId === 'string') return `${kind}: ${op.paragraphId}`
    return kind
  }

  ipcMain.handle('nativeEditor:handoffList', async (event): Promise<NativeEditorHandoffView[]> => {
    deps.assertTrusted(event)
    const strict = reconcileInterruptedNativeEditorHandoffs()
    if (!strict.ok) throw new Error(strict.error)
    const roots = deps.readApprovedRoots ? await deps.readApprovedRoots() : []
    const views: NativeEditorHandoffView[] = []
    const wcId = getSenderId(event)

    for (const item of strict.items) {
      if (!item || typeof item !== 'object' || typeof item.id !== 'string' || typeof item.status !== 'string') {
        continue
      }
      const baseMeta = {
        sourceName: path.basename(item.sourcePath || ''),
        outputName: path.basename(item.outputPath || ''),
        operationSummaries: (Array.isArray(item.operations) ? item.operations : []).map((op) =>
          handoffOperationLine((op && typeof op === 'object' ? op : {}) as Record<string, unknown>)
        )
      }
      if (item.status !== 'pending') {
        views.push({ ...item, ...baseMeta, expired: item.status === 'expired' })
        continue
      }
      if (isNativeEditorHandoffExpired(item)) {
        views.push({ ...item, ...baseMeta, expired: true, previewError: 'Proposal expired (older than 7 days).' })
        continue
      }
      try {
        const source = resolveApprovedReadFile(item.sourcePath, roots)
        const sourceSha = sha256File(source).toLowerCase()
        const output = resolveApprovedOutputPath(item.outputPath, roots, 'file')
        if (output === source) throw new Error('OVERWRITE_REFUSED: Output matches source.')
        const { engineOps, inputHashes } = prepareHandoffOps(item.operations, roots)
        inputHashes[source] = sourceSha

        const storedKeys = Object.keys(item.inputHashes || {}).sort()
        const freshKeys = Object.keys(inputHashes).sort()
        if (
          storedKeys.length === 0 ||
          storedKeys.length !== freshKeys.length ||
          storedKeys.some((k, i) => k !== freshKeys[i] || (item.inputHashes[k] || '').toLowerCase() !== (inputHashes[k] || '').toLowerCase())
        ) {
          throw new Error('SOURCE_CHANGED: Input files or hashes changed since the agent proposed this edit.')
        }

        const prevRes = await callEngine({
          cmd: 'native_edit_preview',
          path: source,
          expectedSha256: sourceSha,
          pageIndex: item.pageIndex,
          operations: engineOps,
          scale: 1.0
        })
        const impact = (prevRes.evidenceImpact ?? {}) as { invalidatedLinkCount?: number; invalidatedLinks?: Array<Record<string, unknown>> }
        const invalidatedCount = Number(impact.invalidatedLinkCount ?? 0)
        const freshWarnings = invalidatedCount > 0 ? [`Edit overlaps ${invalidatedCount} linked accounting evidence item(s).`] : []
        const freshLosses = invalidatedCount > 0 ? [`${invalidatedCount} linked evidence reference(s) overlap edit`] : []
        const freshRequired = invalidatedCount > 0 ? ['acknowledge_evidence_impact'] : []
        const approvalDigest = nativeEditorApprovalDigest({
          id: item.id,
          pageIndex: item.pageIndex,
          operations: item.operations,
          inputHashes: item.inputHashes,
          destination: output,
          willChange: item.willChange ?? [],
          potentialLosses: freshLosses,
          warnings: freshWarnings,
          requiredConfirmations: freshRequired,
          proposedAt: item.proposedAt,
          reason: item.reason
        })
        shownHandoffs.set(`${wcId}:${item.id}`, {
          approvalDigest,
          source,
          sourceSha256: sourceSha,
          output,
          pageIndex: item.pageIndex,
          enginePreviewId: String(prevRes.previewId ?? ''),
          editedSha256: String(prevRes.editedSha256 ?? ''),
          engineOps,
          inputHashes,
          requiredConfirmations: freshRequired
        })
        views.push({
          ...item,
          ...baseMeta,
          sourcePath: source,
          sourceName: path.basename(source),
          outputPath: output,
          outputName: path.basename(output),
          warnings: freshWarnings,
          potentialLosses: freshLosses,
          requiredConfirmations: freshRequired,
          invalidatedLinkCount: invalidatedCount,
          invalidatedLinks: impact.invalidatedLinks ?? [],
          beforePngDataUrl: typeof prevRes.beforePngDataUrl === 'string' ? prevRes.beforePngDataUrl : undefined,
          afterPngDataUrl: typeof prevRes.afterPngDataUrl === 'string' ? prevRes.afterPngDataUrl : undefined,
          approvalDigest,
          expired: false
        })
      } catch (err) {
        shownHandoffs.delete(`${wcId}:${item.id}`)
        views.push({ ...item, ...baseMeta, previewError: String((err as Error)?.message ?? err) })
      }
    }
    return views
  })

  ipcMain.handle(
    'nativeEditor:handoffResolve',
    async (
      event,
      id: string,
      decision: 'approved' | 'rejected' | 'dismiss',
      note?: string,
      approvalDigest?: string,
      acknowledgeEvidenceImpact?: boolean
    ) => {
      deps.assertTrusted(event)
      const wcId = getSenderId(event)
      const key = `${wcId}:${id}`

      if (decision === 'dismiss') {
        return mutateNativeEditorHandoffs<{ ok: boolean; error?: string; item?: NativeEditorHandoffItem }>((items) => {
          const target = items.find((i) => i && i.id === id)
          if (!target) return { items, result: { ok: false, error: 'Handoff proposal not found.' }, persist: false }
          if (target.status !== 'interrupted') {
            return { items, result: { ok: false, error: `Only interrupted proposals can be dismissed (status: '${target.status}').` }, persist: false }
          }
          target.status = 'dismissed'
          target.resolvedAt = new Date().toISOString()
          target.resolutionNote = (note || 'Dismissed after interruption.').slice(0, 300)
          shownHandoffs.delete(key)
          return { items, result: { ok: true, item: target } }
        })
      }

      if (decision === 'rejected') {
        return mutateNativeEditorHandoffs<{ ok: boolean; error?: string; item?: NativeEditorHandoffItem }>((items) => {
          const target = items.find((i) => i && i.id === id)
          if (!target) return { items, result: { ok: false, error: 'Handoff proposal not found.' }, persist: false }
          if (target.status !== 'pending') {
            return { items, result: { ok: false, error: 'Proposal has already been resolved or claimed.' }, persist: false }
          }
          target.status = 'rejected'
          target.resolvedAt = new Date().toISOString()
          if (note) target.resolutionNote = note.slice(0, 300)
          shownHandoffs.delete(key)
          return { items, result: { ok: true, item: target } }
        })
      }

      const shown = shownHandoffs.get(key)
      if (!approvalDigest || typeof approvalDigest !== 'string') {
        return { ok: false, error: 'APPROVAL_DIGEST_REQUIRED: Review the fresh desktop preview before approving.' }
      }
      if (!shown || shown.approvalDigest !== approvalDigest) {
        return { ok: false, error: 'PROPOSAL_TAMPERED: Displayed approval digest does not match the desktop preview.' }
      }
      if (shown.requiredConfirmations.includes('acknowledge_evidence_impact') && acknowledgeEvidenceImpact !== true) {
        return { ok: false, error: 'CONFIRMATION_REQUIRED: Acknowledge evidence link impact before approving.' }
      }

      const roots = deps.readApprovedRoots ? await deps.readApprovedRoots() : []
      if (!roots.length) return { ok: false, error: 'NO_APPROVED_ROOTS: No approved agent folders are configured.' }

      const preStrict = readNativeEditorHandoffsStrict()
      if (!preStrict.ok) return { ok: false, error: preStrict.error }
      const preTarget = preStrict.items.find((i) => i && i.id === id)
      if (!preTarget) return { ok: false, error: 'Handoff proposal not found.' }
      if (preTarget.status !== 'pending') return { ok: false, error: `ALREADY_CLAIMED: Proposal status is '${preTarget.status}'.` }
      if (isNativeEditorHandoffExpired(preTarget)) return { ok: false, error: 'PROPOSAL_EXPIRED: Proposal is older than 7 days.' }

      // Recompute canonical digest against the persisted record on disk before claiming
      const persistedDigest = nativeEditorApprovalDigest({
        id: preTarget.id,
        pageIndex: preTarget.pageIndex,
        operations: preTarget.operations,
        inputHashes: preTarget.inputHashes,
        destination: shown.output,
        willChange: preTarget.willChange ?? [],
        potentialLosses: preTarget.potentialLosses ?? [],
        warnings: preTarget.warnings ?? [],
        requiredConfirmations: preTarget.requiredConfirmations ?? [],
        proposedAt: preTarget.proposedAt,
        reason: preTarget.reason
      })
      if (persistedDigest !== shown.approvalDigest) {
        return { ok: false, error: 'PROPOSAL_TAMPERED: Stored handoff proposal changed after preview.' }
      }

      const liveSource = resolveApprovedReadFile(preTarget.sourcePath, roots)
      const liveSha = sha256File(liveSource).toLowerCase()
      const liveOutput = resolveApprovedOutputPath(preTarget.outputPath, roots, 'file')
      if (liveSource !== shown.source || liveSha !== shown.sourceSha256 || liveOutput !== shown.output) {
        return { ok: false, error: 'SOURCE_CHANGED: Source, digest, or destination changed since preview.' }
      }

      const claimed = mutateNativeEditorHandoffs<{ ok: boolean; error?: string }>((items) => {
        const target = items.find((i) => i && i.id === id)
        if (!target || target.status !== 'pending') {
          return { items, result: { ok: false, error: 'ALREADY_CLAIMED: Proposal already claimed or resolved.' }, persist: false }
        }
        target.status = 'running'
        target.claimedByPid = process.pid
        target.claimedByPidStartTime = getPidStartTime(process.pid)
        return { items, result: { ok: true } }
      })
      if (!claimed.ok) return claimed
      shownHandoffs.delete(key)

      try {
        const applied = await callEngine({
          cmd: 'native_edit_apply',
          path: liveSource,
          expectedSha256: liveSha,
          pageIndex: shown.pageIndex,
          operations: shown.engineOps,
          previewId: shown.enginePreviewId,
          output: liveOutput,
          approved_output_roots: roots,
          actor: 'agent',
          expectedEditedSha256: shown.editedSha256,
          ...(acknowledgeEvidenceImpact === true ? { acknowledgeEvidenceImpact: true } : {})
        })
        const outSha = String(applied.outputSha256 ?? '')
        mutateNativeEditorHandoffs((items) => {
          const target = items.find((i) => i && i.id === id)
          if (target) {
            target.status = 'completed'
            target.resolvedAt = new Date().toISOString()
            target.outputSha256 = outSha
            if (note) target.resolutionNote = note.slice(0, 300)
          }
          return { items, result: undefined }
        })
        return { ok: true, output: liveOutput, outputSha256: outSha }
      } catch (err) {
        const msg = String((err as Error)?.message ?? err)
        mutateNativeEditorHandoffs((items) => {
          const target = items.find((i) => i && i.id === id)
          if (target) {
            target.status = 'failed'
            target.resolvedAt = new Date().toISOString()
            target.resolutionNote = msg.slice(0, 300)
          }
          return { items, result: undefined }
        })
        return { ok: false, error: msg }
      }
    }
  )
}
