/**
 * Main-process IPC handlers for LedgerPDF's advanced native PDF editor.
 * Enforces sender trust, picked-file identity pinning, preview-pin binding,
 * non-overwrite atomic publication, and opaque handles for the renderer.
 */

import { createHash, randomUUID } from 'node:crypto'
import { createReadStream, realpathSync } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import type {
  NativeEditorAccessibilityReport,
  NativeEditorApplyResult,
  NativeEditorInspectResult,
  NativeEditorOperation,
  NativeEditorPreviewResult
} from '../shared/native-editor'

const MAX_PDF_BYTES = 128 * 1024 * 1024
const MAX_IMAGE_BYTES = 16 * 1024 * 1024

interface PickedFile {
  chosen: string
  canonical: string
  dev: number
  ino: number
}

interface ImagePin extends PickedFile {
  id: string
  name: string
  sha256: string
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
}

interface SourceSession extends PickedFile {
  id: string
  name: string
  pinnedSha256?: string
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

async function fileSha256(filePath: string, maxBytes: number): Promise<string> {
  const info = await stat(filePath)
  if (!info.isFile() || info.size <= 0 || info.size > maxBytes) {
    throw new Error('Selected file is empty, unreadable, or exceeds size limits.')
  }
  return new Promise((resolve, reject) => {
    const hash = createHash('sha256')
    const stream = createReadStream(filePath)
    stream.on('data', (chunk) => hash.update(chunk))
    stream.on('error', reject)
    stream.on('end', () => resolve(hash.digest('hex')))
  })
}

async function pinFile(chosen: string): Promise<PickedFile> {
  const canonical = realpathSync.native(await realpath(chosen))
  const info = await stat(canonical)
  if (!info.isFile()) throw new Error('Select a regular file.')
  return { chosen, canonical, dev: info.dev, ino: info.ino }
}

async function stillSameFile(pin: PickedFile): Promise<boolean> {
  try {
    const canonical = realpathSync.native(await realpath(pin.chosen))
    const info = await stat(canonical)
    return info.isFile() && canonical === pin.canonical && info.dev === pin.dev && info.ino === pin.ino
  } catch {
    return false
  }
}

export function registerNativeEditorIpc(deps: NativeEditorDeps): void {
  const sessions = new Map<string, SourceSession>()

  function requireSession(sourceId: unknown): SourceSession {
    if (typeof sourceId !== 'string' || !sessions.has(sourceId)) {
      throw new Error('Open a PDF in Edit PDF first.')
    }
    return sessions.get(sourceId)!
  }

  async function resolveOperationsForEngine(
    session: SourceSession,
    operations: NativeEditorOperation[]
  ): Promise<Array<Record<string, unknown>>> {
    const resolved: Array<Record<string, unknown>> = []
    for (const op of operations) {
      if (op.kind === 'insert_image') {
        const imgPin = session.images.get(op.imageId)
        if (!imgPin || !(await stillSameFile(imgPin))) {
          throw new Error('The selected image changed or is unavailable. Choose the image again.')
        }
        const sha = await fileSha256(imgPin.canonical, MAX_IMAGE_BYTES)
        if (sha !== imgPin.sha256) {
          throw new Error('The selected image changed on disk. Choose the image again.')
        }
        resolved.push({
          kind: 'insert_image',
          imagePath: imgPin.canonical,
          spec: op.spec,
          refuseOverlap: op.refuseOverlap ?? true
        })
      } else {
        resolved.push(op as unknown as Record<string, unknown>)
      }
    }
    return resolved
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
    await fileSha256(pinned.canonical, MAX_PDF_BYTES)
    const id = randomUUID()
    const name = path.basename(pinned.canonical)
    sessions.set(id, { ...pinned, id, name, previewSeq: 0, images: new Map() })
    return { sourceId: id, name }
  })

  ipcMain.handle('nativeEditor:chooseImage', async (event, sourceId: string): Promise<{ imageId: string; name: string; sha256: string } | null> => {
    deps.assertTrusted(event)
    const session = requireSession(sourceId)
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
    const sha256 = await fileSha256(pinned.canonical, MAX_IMAGE_BYTES)
    const imageId = randomUUID()
    const name = path.basename(pinned.canonical)
    session.images.set(imageId, { ...pinned, id: imageId, name, sha256 })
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
    const session = requireSession(sourceId)
    if (!(await stillSameFile(session))) {
      throw new Error('The selected PDF moved or changed. Open it again.')
    }
    const effectiveSha = expectedSha256 ?? session.pinnedSha256
    const result = await callEngine({
      cmd: 'native_edit_inspect',
      path: session.canonical,
      pageIndex,
      ...(effectiveSha ? { expectedSha256: effectiveSha } : {}),
      includePageImage: true,
      scale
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
    const session = requireSession(sourceId)
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    return callEngine({
      cmd: 'native_edit_inspect_fonts',
      path: session.canonical,
      pageIndex,
      ...(expectedSha256 ? { expectedSha256 } : {})
    })
  })

  ipcMain.handle('nativeEditor:inspectAccessibility', async (
    event,
    sourceId: string,
    expectedSha256?: string
  ): Promise<NativeEditorAccessibilityReport> => {
    deps.assertTrusted(event)
    const session = requireSession(sourceId)
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    return (await callEngine({
      cmd: 'native_edit_inspect_accessibility',
      path: session.canonical,
      ...(expectedSha256 ? { expectedSha256 } : {})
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
    const session = requireSession(sourceId)
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')
    if (session.pinnedSha256 && session.pinnedSha256 !== expectedSha256) {
      throw new Error('The pinned copy revision changed. Reopen it again.')
    }
    const seq = ++session.previewSeq
    const engineOps = await resolveOperationsForEngine(session, operations)
    const result = (await callEngine({
      cmd: 'native_edit_preview',
      path: session.canonical,
      pageIndex,
      expectedSha256,
      operations: engineOps,
      scale
    })) as unknown as NativeEditorPreviewResult

    if (session.previewSeq !== seq) {
      throw new Error('Preview cancelled.')
    }
    session.preview = {
      previewId: result.previewId,
      pageIndex,
      expectedSha256,
      operationsJson: JSON.stringify(operations)
    }
    return result
  })

  ipcMain.handle('nativeEditor:cancelPreview', async (event, sourceId: string): Promise<{ cancelled: boolean }> => {
    deps.assertTrusted(event)
    const session = requireSession(sourceId)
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
    previewId: string
  ): Promise<NativeEditorApplyResult | null> => {
    deps.assertTrusted(event)
    const session = requireSession(sourceId)
    if (!(await stillSameFile(session))) throw new Error('The selected PDF moved or changed. Open it again.')

    const pin = session.preview
    if (
      !pin ||
      pin.previewId !== previewId ||
      pin.pageIndex !== pageIndex ||
      pin.expectedSha256 !== expectedSha256 ||
      pin.operationsJson !== JSON.stringify(operations)
    ) {
      throw new Error('Preview is stale or does not match the current edit. Preview again before saving.')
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

    const engineOps = await resolveOperationsForEngine(session, operations)
    const result = await callEngine({
      cmd: 'native_edit_apply',
      path: session.canonical,
      pageIndex,
      expectedSha256,
      operations: engineOps,
      previewId,
      output: outputPath,
      actor: 'user'
    })

    const savedCanon = realpathSync.native(await realpath(String(result.output)))
    const savedInfo = await stat(savedCanon)
    const verifiedSha = await fileSha256(savedCanon, MAX_PDF_BYTES)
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
    const session = requireSession(sourceId)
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
    sessions.delete(sourceId)
  })
}
