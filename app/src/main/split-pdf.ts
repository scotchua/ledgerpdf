/**
 * Electron Main-Process IPC handlers for Split PDF (NAV-05).
 */

import { randomUUID } from 'node:crypto'
import { existsSync, lstatSync } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import { isEditCopyStagePath } from '../mcp/edit-copy-file'
import {
  isApplicationPrivateOriginal,
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal
} from './open-document-original'
import {
  resolveApprovedOutputPath,
  resolveApprovedReadFile,
  sha256File
} from '../shared/production-paths'
import {
  safeSplitErrorMessage,
  splitApplyResultSchema,
  splitInfoSchema,
  splitModeSchema,
  splitPreviewResultSchema,
  type SplitApplyResult,
  type SplitMode,
  type SplitOutputDirSelection,
  type SplitPdfHandoffItem,
  type SplitPdfHandoffView,
  type SplitPdfSelection,
  type SplitPreviewDesktopResponse,
  type SplitPreviewResult
} from '../shared/split-pdf'
import {
  getPidStartTime,
  isSplitHandoffExpired,
  mutateSplitHandoffs,
  reconcileInterruptedSplitHandoffs,
  splitProposalDigest
} from '../shared/split-pdf-handoff'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024
const PREVIEW_TTL_MS = 15 * 60 * 1000

interface PdfGrant {
  chosen: string
  canonical: string
  dev: bigint
  ino: bigint
  sha256: string
  senderId: number
  isActiveBinder: boolean
}

interface DirGrant {
  chosen: string
  canonical: string
  senderId: number
}

interface HeldDesktopPreview {
  desktopPreviewId: string
  senderId: number
  grantId: string
  dirGrantId: string
  canonicalPdf: string
  sourceSha256: string
  dev: bigint
  ino: bigint
  outputDir: string
  mode: SplitMode
  pagesPerPart: number | null
  prefix: string
  enginePreviewId: string
  willStripBinderSession: boolean
  createdAt: number
}

export interface SplitPdfMainDependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog'>
  readApprovedRoots?: () => Promise<string[]>
  hiddenDevTest?: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy?: (canonical: string) => boolean
}

async function resolvePdfGrant(
  chosen: string,
  senderId: number,
  isActiveWorkingCopy?: (canonical: string) => boolean
): Promise<PdfGrant> {
  const canonical = await realpath(chosen)
  const st = await stat(canonical, { bigint: true })
  if (!st.isFile() || st.size > BigInt(MAX_SOURCE_BYTES) || path.extname(canonical).toLowerCase() !== '.pdf') {
    throw new Error('SPLIT_UNSUPPORTED_PDF: Choose a regular PDF file up to 128 MiB.')
  }
  if (isApplicationPrivateOriginal(chosen, canonical, isActiveWorkingCopy) || isEditCopyStagePath(chosen) || isEditCopyStagePath(canonical)) {
    throw new Error('SPLIT_UNSUPPORTED_PDF: Private working copies cannot be split directly.')
  }
  return {
    chosen,
    canonical,
    dev: st.dev,
    ino: st.ino,
    sha256: sha256File(canonical),
    senderId,
    isActiveBinder: Boolean(isActiveWorkingCopy?.(canonical))
  }
}

async function resolveDirGrant(chosen: string, senderId: number): Promise<DirGrant> {
  const lst = lstatSync(chosen)
  if (lst.isSymbolicLink()) {
    throw new Error('SYMLINK_REFUSED: Output folder cannot be a symlink.')
  }
  const canonical = await realpath(chosen)
  const st = await stat(canonical)
  if (!st.isDirectory()) {
    throw new Error('INVALID_OUTPUT: Choose an existing folder.')
  }
  return { chosen, canonical, senderId }
}

async function assertPdfUnchanged(grant: PdfGrant): Promise<void> {
  const canonical = await realpath(grant.chosen)
  const st = await stat(canonical, { bigint: true })
  if (canonical !== grant.canonical || st.dev !== grant.dev || st.ino !== grant.ino) {
    throw new Error('SPLIT_SOURCE_CHANGED: The source PDF changed after selection.')
  }
  if (sha256File(canonical).toLowerCase() !== grant.sha256.toLowerCase()) {
    throw new Error('SPLIT_SOURCE_CHANGED: The source PDF changed after preview.')
  }
}

export function registerSplitPdfIpc(deps: SplitPdfMainDependencies): void {
  const pdfGrants = new Map<string, PdfGrant>()
  const dirGrants = new Map<string, DirGrant>()
  const heldPreviews = new Map<string, HeldDesktopPreview>()
  const shownHandoffs = new Map<string, { digest: string; preview: SplitPreviewResult }>()
  const choices = new Map<number, number>()

  const getPdfGrant = (grantId: string, senderId: number): PdfGrant => {
    const g = pdfGrants.get(grantId)
    if (!g || g.senderId !== senderId) {
      throw new Error('SPLIT_SOURCE_CHANGED: Select the PDF again.')
    }
    return g
  }

  const getDirGrant = (dirGrantId: string, senderId: number): DirGrant => {
    const g = dirGrants.get(dirGrantId)
    if (!g || g.senderId !== senderId) {
      throw new Error('INVALID_OUTPUT: Select an output folder again.')
    }
    return g
  }

  ipcMain.handle('splitPdf:choosePdf', async (event): Promise<SplitPdfSelection | null> => {
    deps.assertTrusted(event)
    const choice = (choices.get(event.sender.id) ?? 0) + 1
    choices.set(event.sender.id, choice)
    let chosen: string | undefined
    if (deps.hiddenDevTest && process.env.WPT_TEST_SPLIT_OPEN_PDF) {
      chosen = process.env.WPT_TEST_SPLIT_OPEN_PDF
    } else {
      const pick = await deps.dialog.showOpenDialog({
        title: 'Choose a PDF to split',
        properties: ['openFile'],
        filters: [{ name: 'PDF files', extensions: ['pdf'] }]
      })
      if (pick.canceled || !pick.filePaths.length) return null
      chosen = pick.filePaths[0]
    }
    deps.assertTrusted(event)
    if (choices.get(event.sender.id) !== choice) {
      throw new Error('The PDF selection changed. Choose it again.')
    }
    if (!chosen || !existsSync(chosen)) {
      throw new Error('SPLIT_SOURCE_CHANGED: The selected PDF does not exist.')
    }
    const grant = await resolvePdfGrant(chosen, event.sender.id, deps.isActiveWorkingCopy)
    const res = await deps.runEngine({ cmd: 'split_pdf_info', path: grant.canonical })
    if (!res.ok) throw new Error(safeSplitErrorMessage(res.error))
    const info = splitInfoSchema.parse(res.result)
    grant.sha256 = info.source_sha256.toLowerCase()
    await assertPdfUnchanged(grant)
    deps.assertTrusted(event)
    if (choices.get(event.sender.id) !== choice) {
      throw new Error('The PDF selection changed. Choose it again.')
    }
    const grantId = `spg_${randomUUID()}`
    pdfGrants.set(grantId, grant)
    return { grantId, name: path.basename(grant.canonical), info }
  })

  ipcMain.handle('splitPdf:openOriginal', async (event, raw: unknown): Promise<SplitPdfSelection> => {
    deps.assertTrusted(event)
    const request = parseOpenDocumentOriginalRequest(raw)
    const choice = (choices.get(event.sender.id) ?? 0) + 1
    choices.set(event.sender.id, choice)
    const verified = await verifyOpenDocumentOriginal(request, {
      authorizeOriginal: deps.authorizeOriginal,
      isActiveWorkingCopy: deps.isActiveWorkingCopy,
      maxBytes: MAX_SOURCE_BYTES
    })
    const grant = await resolvePdfGrant(verified.chosen, event.sender.id, deps.isActiveWorkingCopy)
    if (
      grant.canonical !== verified.canonical ||
      grant.dev !== verified.dev ||
      grant.ino !== verified.ino ||
      grant.sha256.toLowerCase() !== verified.sha256
    ) {
      throw new Error('The original PDF moved or was replaced. Choose the PDF yourself.')
    }
    const res = await deps.runEngine({ cmd: 'split_pdf_info', path: grant.canonical })
    if (!res.ok) throw new Error(safeSplitErrorMessage(res.error))
    const info = splitInfoSchema.parse(res.result)
    if (info.source_sha256.toLowerCase() !== verified.sha256 || info.page_count !== verified.pageCount) {
      throw new Error('The original PDF no longer matches the binder’s record. Choose the PDF yourself.')
    }
    await assertPdfUnchanged(grant)
    await reverifyOpenDocumentOriginal(verified, {
      authorizeOriginal: deps.authorizeOriginal,
      isActiveWorkingCopy: deps.isActiveWorkingCopy,
      maxBytes: MAX_SOURCE_BYTES
    })
    deps.assertTrusted(event)
    if (choices.get(event.sender.id) !== choice) {
      throw new Error('The PDF selection changed. Choose it again.')
    }
    const grantId = `spg_${randomUUID()}`
    pdfGrants.set(grantId, grant)
    return { grantId, name: path.basename(verified.chosen), info }
  })

  ipcMain.handle('splitPdf:chooseOutputDir', async (event): Promise<SplitOutputDirSelection | null> => {
    deps.assertTrusted(event)
    let chosen: string | undefined
    if (deps.hiddenDevTest && process.env.WPT_TEST_SPLIT_OUTPUT_DIR) {
      chosen = process.env.WPT_TEST_SPLIT_OUTPUT_DIR
    } else {
      const pick = await deps.dialog.showOpenDialog({
        title: 'Choose output folder for split PDFs',
        properties: ['openDirectory', 'createDirectory']
      })
      if (pick.canceled || !pick.filePaths.length) return null
      chosen = pick.filePaths[0]
    }
    if (!chosen) return null
    const grant = await resolveDirGrant(chosen, event.sender.id)
    const dirGrantId = `spd_${randomUUID()}`
    dirGrants.set(dirGrantId, grant)
    return { dirGrantId, name: path.basename(grant.canonical) || grant.canonical }
  })

  ipcMain.handle('splitPdf:preview', async (event, payload: {
    grantId: string
    dirGrantId: string
    mode: SplitMode
    pagesPerPart?: number | null
    prefix?: string
  }): Promise<SplitPreviewDesktopResponse> => {
    deps.assertTrusted(event)
    const grant = getPdfGrant(payload.grantId, event.sender.id)
    const dirGrant = getDirGrant(payload.dirGrantId, event.sender.id)
    const mode = splitModeSchema.parse(payload.mode)
    const pagesPerPart = mode === 'every_n' ? Number(payload.pagesPerPart) : null
    const prefix = typeof payload.prefix === 'string' ? payload.prefix.slice(0, 64) : ''
    await assertPdfUnchanged(grant)
    await resolveDirGrant(dirGrant.chosen, event.sender.id)
    const res = await deps.runEngine({
      cmd: 'split_pdf_preview',
      path: grant.canonical,
      source_sha256: grant.sha256,
      mode,
      ...(mode === 'every_n' ? { pages_per_part: pagesPerPart } : {}),
      prefix,
      output_dir: dirGrant.canonical
    })
    if (!res.ok) throw new Error(safeSplitErrorMessage(res.error))
    const preview = splitPreviewResultSchema.parse(res.result)
    const desktopPreviewId = `spprev_${randomUUID()}`
    heldPreviews.set(desktopPreviewId, {
      desktopPreviewId,
      senderId: event.sender.id,
      grantId: payload.grantId,
      dirGrantId: payload.dirGrantId,
      canonicalPdf: grant.canonical,
      sourceSha256: preview.source_sha256.toLowerCase(),
      dev: grant.dev,
      ino: grant.ino,
      outputDir: dirGrant.canonical,
      mode,
      pagesPerPart,
      prefix,
      enginePreviewId: preview.preview_id,
      willStripBinderSession: preview.will_strip_binder_session,
      createdAt: Date.now()
    })
    return {
      ...preview,
      desktopPreviewId,
      outputDirName: path.basename(dirGrant.canonical) || dirGrant.canonical
    }
  })

  ipcMain.handle('splitPdf:apply', async (event, payload: {
    desktopPreviewId: string
    confirmStripSession?: boolean
  }): Promise<SplitApplyResult> => {
    deps.assertTrusted(event)
    const held = heldPreviews.get(payload.desktopPreviewId)
    if (!held || held.senderId !== event.sender.id) {
      throw new Error(safeSplitErrorMessage('PREVIEW_NOT_FOUND'))
    }
    // Single-use: consume BEFORE running
    heldPreviews.delete(payload.desktopPreviewId)
    if (Date.now() - held.createdAt > PREVIEW_TTL_MS) {
      throw new Error(safeSplitErrorMessage('PREVIEW_EXPIRED'))
    }
    if (held.willStripBinderSession && payload.confirmStripSession !== true) {
      throw new Error(safeSplitErrorMessage('SPLIT_CONFIRMATION_REQUIRED'))
    }
    const grant = getPdfGrant(held.grantId, event.sender.id)
    const dirGrant = getDirGrant(held.dirGrantId, event.sender.id)
    await assertPdfUnchanged(grant)
    await resolveDirGrant(dirGrant.chosen, event.sender.id)
    const res = await deps.runEngine({
      cmd: 'split_pdf_apply',
      path: held.canonicalPdf,
      source_sha256: held.sourceSha256,
      mode: held.mode,
      ...(held.mode === 'every_n' ? { pages_per_part: held.pagesPerPart } : {}),
      prefix: held.prefix,
      output_dir: held.outputDir,
      preview_id: held.enginePreviewId,
      confirm_strip_session: payload.confirmStripSession === true
    })
    if (!res.ok) throw new Error(safeSplitErrorMessage(res.error))
    return splitApplyResultSchema.parse(res.result)
  })

  ipcMain.handle('splitPdf:close', async (event, grantId: string): Promise<void> => {
    deps.assertTrusted(event)
    const g = pdfGrants.get(grantId)
    if (g && g.senderId === event.sender.id) {
      pdfGrants.delete(grantId)
    }
    for (const [k, v] of heldPreviews.entries()) {
      if (v.grantId === grantId && v.senderId === event.sender.id) {
        heldPreviews.delete(k)
      }
    }
  })

  ipcMain.handle('splitPdf:handoffList', async (event): Promise<{ ok: boolean; views: SplitPdfHandoffView[]; error?: string }> => {
    deps.assertTrusted(event)
    const read = reconcileInterruptedSplitHandoffs()
    if (!read.ok) return { ok: false, views: [], error: safeSplitErrorMessage(read.error) }
    const roots = deps.readApprovedRoots ? await deps.readApprovedRoots() : []
    const views: SplitPdfHandoffView[] = []
    for (const item of read.items) {
      const expired = isSplitHandoffExpired(item)
      if (item.status !== 'pending' || expired) {
        views.push({ item, expired })
        continue
      }
      try {
        const canonicalPdf = resolveApprovedReadFile(item.params.path, roots)
        const canonicalDir = resolveApprovedOutputPath(item.params.output_dir, roots, 'dir', {
          allowExistingDirSymlink: false
        })
        const resolvedMeta = {
          sourceName: path.basename(canonicalPdf),
          sourcePath: canonicalPdf,
          outputDirName: path.basename(canonicalDir) || canonicalDir,
          outputDirPath: canonicalDir
        }
        const sha = sha256File(canonicalPdf)
        if (sha.toLowerCase() !== item.params.expected_sha256.toLowerCase()) {
          views.push({ item, ...resolvedMeta, expired: false, freshError: safeSplitErrorMessage('SPLIT_SOURCE_CHANGED') })
          continue
        }
        const res = await deps.runEngine({
          cmd: 'split_pdf_preview',
          path: canonicalPdf,
          source_sha256: sha,
          mode: item.params.mode,
          ...(item.params.mode === 'every_n' ? { pages_per_part: item.params.pages_per_part } : {}),
          prefix: item.params.prefix ?? '',
          output_dir: canonicalDir
        })
        if (!res.ok) {
          views.push({ item, ...resolvedMeta, expired: false, freshError: safeSplitErrorMessage(res.error) })
          continue
        }
        const preview = splitPreviewResultSchema.parse(res.result)
        const digest = splitProposalDigest(item, preview)
        shownHandoffs.set(item.id, { digest, preview })
        views.push({ item, ...resolvedMeta, expired: false, freshPreview: preview, freshDigest: digest })
      } catch (err) {
        views.push({ item, expired: false, freshError: safeSplitErrorMessage(err) })
      }
    }
    return { ok: true, views }
  })

  ipcMain.handle('splitPdf:handoffResolve', async (
    event,
    id: string,
    decision: 'approved' | 'rejected' | 'dismiss',
    approvalDigest?: string,
    confirmStripSession?: boolean,
    note?: string
  ): Promise<{ ok: boolean; item?: SplitPdfHandoffItem; result?: SplitApplyResult; error?: string }> => {
    deps.assertTrusted(event)
    if (decision === 'rejected' || decision === 'dismiss') {
      try {
        const updated = mutateSplitHandoffs<SplitPdfHandoffItem | null>((items) => {
          const target = items.find((it) => it.id === id)
          if (!target) return { items, result: null, persist: false }
          if (target.status !== 'pending') {
            throw new Error('PROPOSAL_NOT_PENDING: Proposal is no longer pending.')
          }
          target.status = decision === 'rejected' ? 'rejected' : 'dismissed'
          target.resolvedAt = new Date().toISOString()
          if (note) target.resolutionNote = note.slice(0, 240)
          return { items, result: { ...target } }
        })
        shownHandoffs.delete(id)
        if (!updated) return { ok: false, error: 'Handoff proposal not found.' }
        return { ok: true, item: updated }
      } catch (err) {
        return { ok: false, error: safeSplitErrorMessage(err) }
      }
    }

    const shown = shownHandoffs.get(id)
    if (!shown || !approvalDigest || shown.digest !== approvalDigest) {
      return { ok: false, error: safeSplitErrorMessage('PROPOSAL_TAMPERED') }
    }
    const roots = deps.readApprovedRoots ? await deps.readApprovedRoots() : []
    let claimed: SplitPdfHandoffItem
    let canonicalPdf: string
    let canonicalDir: string
    let freshPreview: SplitPreviewResult
    try {
      const read = reconcileInterruptedSplitHandoffs()
      if (!read.ok) return { ok: false, error: safeSplitErrorMessage(read.error) }
      const current = read.items.find((it) => it.id === id)
      if (!current) return { ok: false, error: 'Handoff proposal not found.' }
      if (current.status !== 'pending') return { ok: false, error: safeSplitErrorMessage('PROPOSAL_NOT_PENDING') }
      if (isSplitHandoffExpired(current)) return { ok: false, error: safeSplitErrorMessage('PROPOSAL_EXPIRED') }

      canonicalPdf = resolveApprovedReadFile(current.params.path, roots)
      canonicalDir = resolveApprovedOutputPath(current.params.output_dir, roots, 'dir', {
        allowExistingDirSymlink: false
      })
      const sha = sha256File(canonicalPdf)
      if (sha.toLowerCase() !== current.params.expected_sha256.toLowerCase()) {
        return { ok: false, error: safeSplitErrorMessage('SPLIT_SOURCE_CHANGED') }
      }
      const freshRes = await deps.runEngine({
        cmd: 'split_pdf_preview',
        path: canonicalPdf,
        source_sha256: sha,
        mode: current.params.mode,
        ...(current.params.mode === 'every_n' ? { pages_per_part: current.params.pages_per_part } : {}),
        prefix: current.params.prefix ?? '',
        output_dir: canonicalDir
      })
      if (!freshRes.ok) return { ok: false, error: safeSplitErrorMessage(freshRes.error) }
      freshPreview = splitPreviewResultSchema.parse(freshRes.result)
      const freshDigest = splitProposalDigest(current, freshPreview)
      if (freshDigest !== approvalDigest) {
        return { ok: false, error: safeSplitErrorMessage('PROPOSAL_TAMPERED') }
      }
      if (freshPreview.will_strip_binder_session && confirmStripSession !== true) {
        return { ok: false, error: safeSplitErrorMessage('SPLIT_CONFIRMATION_REQUIRED') }
      }

      const myStart = getPidStartTime(process.pid)
      claimed = mutateSplitHandoffs<SplitPdfHandoffItem>((items) => {
        const target = items.find((it) => it.id === id)
        if (!target || target.status !== 'pending') {
          throw new Error('PROPOSAL_NOT_PENDING: Proposal is no longer pending.')
        }
        target.status = 'running'
        target.claimedByPid = process.pid
        if (myStart) target.claimedByPidStartTime = myStart
        target.approvalDigest = approvalDigest
        return { items, result: { ...target } }
      })
    } catch (err) {
      return { ok: false, error: safeSplitErrorMessage(err) }
    }

    shownHandoffs.delete(id)
    try {
      const applyRes = await deps.runEngine({
        cmd: 'split_pdf_apply',
        path: canonicalPdf,
        source_sha256: freshPreview.source_sha256,
        mode: claimed.params.mode,
        ...(claimed.params.mode === 'every_n' ? { pages_per_part: claimed.params.pages_per_part } : {}),
        prefix: claimed.params.prefix ?? '',
        output_dir: canonicalDir,
        preview_id: freshPreview.preview_id,
        confirm_strip_session: confirmStripSession === true
      })
      if (!applyRes.ok) throw new Error(applyRes.error ?? 'Split failed.')
      const parsed = splitApplyResultSchema.parse(applyRes.result)
      const done = mutateSplitHandoffs<SplitPdfHandoffItem>((items) => {
        const target = items.find((it) => it.id === id)
        if (target) {
          target.status = 'approved'
          target.resolvedAt = new Date().toISOString()
          target.outputCount = parsed.outputs.length
          if (note) target.resolutionNote = note.slice(0, 240)
        }
        return { items, result: { ...(target ?? claimed) } }
      })
      return { ok: true, item: done, result: parsed }
    } catch (err) {
      const msg = safeSplitErrorMessage(err)
      mutateSplitHandoffs((items) => {
        const target = items.find((it) => it.id === id)
        if (target) {
          target.status = 'failed'
          target.resolvedAt = new Date().toISOString()
          target.resolutionNote = msg.slice(0, 240)
        }
        return { items, result: undefined }
      })
      return { ok: false, error: msg }
    }
  })
}
