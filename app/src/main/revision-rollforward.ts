import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import path from 'node:path'
import { realpath, stat } from 'node:fs/promises'
import type { ReadSelectedPair } from './compare-pages'
import {
  revisionIndexAlignResultSchema,
  revisionDiffPairResultSchema,
  revisionRollforwardPreviewSchema,
  revisionRollforwardApplyResultSchema,
  revisionReportPreviewSchema,
  revisionReportExportResultSchema,
  revisionSessionSaveResultSchema,
  revisionOverridesSchema,
  canonicalJson,
  safeRevisionError,
  type RevisionOverrides,
  type RevisionRollforwardPreview
} from '../shared/revision-rollforward'

interface StoredPreview {
  beforeSha256: string
  afterSha256: string
  priorBinderPath?: string
  preview: RevisionRollforwardPreview
}

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  readSelectedPair: ReadSelectedPair
  hiddenDevTest: boolean
}

export function registerRevisionRollforwardIpc({
  assertTrusted,
  runEngine,
  dialog,
  readSelectedPair,
  hiddenDevTest
}: Dependencies): void {
  const generations = new WeakMap<object, number>()
  const storedPreviews = new WeakMap<object, Map<string, StoredPreview>>()

  function previewMap(sender: object): Map<string, StoredPreview> {
    let m = storedPreviews.get(sender)
    if (!m) {
      m = new Map()
      storedPreviews.set(sender, m)
    }
    return m
  }

  async function callEngine(cmd: Record<string, unknown>): Promise<unknown> {
    try {
      const response = await runEngine(cmd)
      if (!response.ok || response.result === undefined) {
        throw new Error(response.error || 'Revision engine command failed.')
      }
      return response.result
    } catch (error) {
      throw new Error(safeRevisionError(error, 'desktop'))
    }
  }

  async function verifyExistingFile(filePath: string): Promise<string> {
    const canonical = await realpath(filePath)
    const info = await stat(canonical)
    if (!info.isFile()) throw new Error('Choose a readable regular file.')
    return canonical
  }

  function nextGen(sender: object): number {
    const g = (generations.get(sender) ?? 0) + 1
    generations.set(sender, g)
    return g
  }

  ipcMain.handle('revision:cancel', (event) => {
    assertTrusted(event)
    nextGen(event.sender)
    return { cancelled: true }
  })

  ipcMain.handle('revision:indexAlign', (event, request: {
    beforeId: string
    afterId: string
    overrides?: RevisionOverrides
    fastMode?: boolean
    renderVisual?: boolean
  }) =>
    readSelectedPair(event, request, async (before, after) => {
      const gen = nextGen(event.sender)
      const overrides = request.overrides ? revisionOverridesSchema.parse(request.overrides) : undefined
      const raw = await callEngine({
        cmd: 'revision_index_align',
        beforePath: before.canonical,
        afterPath: after.canonical,
        beforeSha256: before.sha256,
        afterSha256: after.sha256,
        overrides,
        fastMode: Boolean(request.fastMode),
        renderVisual: request.renderVisual !== false
      })
      if (generations.get(event.sender) !== gen) {
        throw new Error('RUN_NOT_FOUND: Revision alignment was cancelled.')
      }
      const parsed = revisionIndexAlignResultSchema.parse(raw)
      if (parsed.alignment.beforeSha256 !== before.sha256 || parsed.alignment.afterSha256 !== after.sha256) {
        throw new Error('A selected PDF changed during alignment.')
      }
      // RF-13: invalidate any prior rollforward previews when alignment changes.
      previewMap(event.sender).clear()
      return parsed
    })
  )

  ipcMain.handle('revision:diffPair', (event, request: {
    beforeId: string
    afterId: string
    beforePage: number
    afterPage: number
    suppressScanNoise?: boolean
    suppressBackground?: boolean
    priorWaivers?: unknown[]
    includeImages?: boolean
  }) =>
    readSelectedPair(event, request, async (before, after) => {
      const beforePage = request.beforePage
      const afterPage = request.afterPage
      if (!Number.isSafeInteger(beforePage) || beforePage < 0 || beforePage >= before.pageCount ||
          !Number.isSafeInteger(afterPage) || afterPage < 0 || afterPage >= after.pageCount) {
        throw new Error('Choose a physical page within each selected PDF.')
      }
      const raw = await callEngine({
        cmd: 'revision_diff_pair',
        beforePath: before.canonical,
        afterPath: after.canonical,
        beforePage,
        afterPage,
        suppressScanNoise: request.suppressScanNoise !== false,
        suppressBackground: request.suppressBackground !== false,
        priorWaivers: Array.isArray(request.priorWaivers) ? request.priorWaivers : undefined
      })
      const parsed = revisionDiffPairResultSchema.parse(raw)
      if (parsed.diff.beforeSha256 !== before.sha256 || parsed.diff.afterSha256 !== after.sha256) {
        throw new Error('A selected PDF changed during page comparison.')
      }
      let beforeImage: string | undefined
      let afterImage: string | undefined
      let diffImage: string | undefined
      if (request.includeImages !== false) {
        const imgResp = await runEngine({
          cmd: 'compare_pdf_pages',
          beforePath: before.canonical,
          afterPath: after.canonical,
          beforeSha256: before.sha256,
          afterSha256: after.sha256,
          beforePage,
          afterPage,
          includeImages: true
        })
        if (imgResp.ok && imgResp.result && typeof imgResp.result === 'object') {
          const r = imgResp.result as Record<string, unknown>
          if (typeof r.beforeImage === 'string') beforeImage = r.beforeImage
          if (typeof r.afterImage === 'string') afterImage = r.afterImage
          if (typeof r.diffImage === 'string') diffImage = r.diffImage
        }
      }
      return { ...parsed, beforeImage, afterImage, diffImage }
    })
  )

  ipcMain.handle('revision:sessionSave', async (event, request: { session: Record<string, unknown> }) => {
    assertTrusted(event)
    let destPath: string
    const hiddenOut = hiddenDevTest && process.env.WPT_DEV_REVISION_SESSION_SAVE
    if (hiddenOut) {
      destPath = path.resolve(hiddenOut)
    } else {
      const parent = BrowserWindow.fromWebContents(event.sender)
      const options = {
        title: 'Save comparison session',
        defaultPath: 'revision-comparison.lpdfsession.json',
        filters: [{ name: 'LedgerPDF Comparison Session', extensions: ['json'] }]
      }
      const picked = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
      if (picked.canceled || !picked.filePath) return null
      destPath = path.resolve(picked.filePath)
    }
    const raw = await callEngine({
      cmd: 'revision_session_save',
      session: request.session,
      outputPath: destPath
    })
    return revisionSessionSaveResultSchema.parse(raw)
  })

  ipcMain.handle('revision:sessionLoad', (event, request: { beforeId?: string; afterId?: string }) =>
    (async () => {
      assertTrusted(event)
      let sessionPath: string
      const hiddenIn = hiddenDevTest && process.env.WPT_DEV_REVISION_SESSION_LOAD
      if (hiddenIn) {
        sessionPath = path.resolve(hiddenIn)
      } else {
        const parent = BrowserWindow.fromWebContents(event.sender)
        const options = {
          title: 'Open comparison session',
          properties: ['openFile' as const],
          filters: [{ name: 'LedgerPDF Comparison Session', extensions: ['json'] }]
        }
        const picked = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
        if (picked.canceled || !picked.filePaths[0]) return null
        sessionPath = path.resolve(picked.filePaths[0])
      }
      const verifiedSession = await verifyExistingFile(sessionPath)
      if (request.beforeId && request.afterId) {
        return readSelectedPair(event, { beforeId: request.beforeId, afterId: request.afterId }, async (before, after) => {
          return callEngine({
            cmd: 'revision_session_load',
            sessionPath: verifiedSession,
            beforePath: before.canonical,
            afterPath: after.canonical
          })
        })
      }
      return callEngine({ cmd: 'revision_session_load', sessionPath: verifiedSession })
    })()
  )

  ipcMain.handle('revision:rollforwardPreview', (event, request: {
    beforeId: string
    afterId: string
    alignment: Record<string, unknown>
    changedBeforePages?: number[]
    priorSession?: Record<string, unknown>
    choosePriorBinder?: boolean
  }) =>
    readSelectedPair(event, request, async (before, after) => {
      let priorBinderPath: string | undefined
      if (!request.priorSession) {
        const hiddenPrior = hiddenDevTest && process.env.WPT_DEV_REVISION_PRIOR_BINDER
        if (hiddenPrior) {
          priorBinderPath = await verifyExistingFile(path.resolve(hiddenPrior))
        } else {
          const parent = BrowserWindow.fromWebContents(event.sender)
          const options = {
            title: 'Choose prior working binder PDF',
            properties: ['openFile' as const],
            filters: [{ name: 'PDF document', extensions: ['pdf'] }]
          }
          const picked = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
          if (picked.canceled || !picked.filePaths[0]) return null
          priorBinderPath = await verifyExistingFile(path.resolve(picked.filePaths[0]))
        }
      }
      const raw = await callEngine({
        cmd: 'revision_rollforward_preview',
        alignment: request.alignment,
        priorBinderPath,
        priorSession: request.priorSession,
        beforePath: before.canonical,
        afterPath: after.canonical
      })
      const parsed = revisionRollforwardPreviewSchema.parse(raw)
      // RF-8: retain server-verified preview so apply never trusts caller-supplied payload!
      previewMap(event.sender).set(parsed.previewId, {
        beforeSha256: before.sha256,
        afterSha256: after.sha256,
        priorBinderPath,
        preview: parsed
      })
      return parsed
    })
  )

  ipcMain.handle('revision:rollforwardApply', (event, request: {
    beforeId: string
    afterId: string
    preview?: Record<string, unknown>
    selectedItemIds: string[]
    expectedPreviewId: string
  }) =>
    readSelectedPair(event, request, async (before, after) => {
      const held = previewMap(event.sender).get(request.expectedPreviewId)
      if (!held || held.beforeSha256 !== before.sha256 || held.afterSha256 !== after.sha256) {
        throw new Error(safeRevisionError('PREVIEW_TAMPERED', 'desktop'))
      }
      if (request.preview && canonicalJson(request.preview) !== canonicalJson(held.preview)) {
        throw new Error(safeRevisionError('PREVIEW_TAMPERED', 'desktop'))
      }
      let outputBinderPath: string
      const hiddenOut = hiddenDevTest && process.env.WPT_DEV_REVISION_ROLLFORWARD_OUT
      if (hiddenOut) {
        outputBinderPath = path.resolve(hiddenOut)
      } else {
        const parent = BrowserWindow.fromWebContents(event.sender)
        const options = {
          title: 'Save new rollforward working binder PDF',
          defaultPath: 'rollforward-working-binder.pdf',
          filters: [{ name: 'PDF document', extensions: ['pdf'] }]
        }
        const picked = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
        if (picked.canceled || !picked.filePath) return null
        outputBinderPath = path.resolve(picked.filePath)
      }
      const raw = await callEngine({
        cmd: 'revision_rollforward_apply',
        preview: held.preview,
        revisedAfterPath: after.canonical,
        outputBinderPath,
        selectedItemIds: request.selectedItemIds,
        expectedPreviewId: held.preview.previewId,
        expectedAfterSha256: after.sha256,
        actorKind: 'human',
        priorBinderPath: held.priorBinderPath
      })
      return revisionRollforwardApplyResultSchema.parse(raw)
    })
  )

  ipcMain.handle('revision:reportPreview', async (event, request: {
    alignment: Record<string, unknown>
    financialFindings?: unknown[]
    flaggedYearChecks?: unknown[]
    rollforwardPreviewId?: string
    decisions?: unknown[]
    incompletePairs?: string[]
    comparedPairs?: string[]
  }) => {
    assertTrusted(event)
    let heldPreview: RevisionRollforwardPreview | undefined
    if (request.rollforwardPreviewId) {
      const held = previewMap(event.sender).get(request.rollforwardPreviewId)
      if (!held) throw new Error(safeRevisionError('PREVIEW_TAMPERED', 'desktop'))
      heldPreview = held.preview
    }
    const raw = await callEngine({
      cmd: 'revision_report_preview',
      alignment: request.alignment,
      financialFindings: request.financialFindings,
      flaggedYearChecks: request.flaggedYearChecks,
      rollforwardPreview: heldPreview,
      decisions: request.decisions,
      incompletePairs: request.incompletePairs,
      comparedPairs: request.comparedPairs
    })
    return revisionReportPreviewSchema.parse(raw)
  })

  ipcMain.handle('revision:reportExport', async (event, request: {
    alignment: Record<string, unknown>
    stem?: string
    financialFindings?: unknown[]
    flaggedYearChecks?: unknown[]
    rollforwardPreviewId?: string
    decisions?: unknown[]
    incompletePairs?: string[]
    comparedPairs?: string[]
  }) => {
    assertTrusted(event)
    let heldPreview: RevisionRollforwardPreview | undefined
    if (request.rollforwardPreviewId) {
      const held = previewMap(event.sender).get(request.rollforwardPreviewId)
      if (!held) throw new Error(safeRevisionError('PREVIEW_TAMPERED', 'desktop'))
      heldPreview = held.preview
    }
    let outputDir: string
    const hiddenDir = hiddenDevTest && process.env.WPT_DEV_REVISION_REPORT_DIR
    if (hiddenDir) {
      outputDir = path.resolve(hiddenDir)
    } else {
      const parent = BrowserWindow.fromWebContents(event.sender)
      const options = {
        title: 'Choose folder for PDF, Excel, and JSON revision reports',
        properties: ['openDirectory' as const, 'createDirectory' as const]
      }
      const picked = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
      if (picked.canceled || !picked.filePaths[0]) return null
      outputDir = path.resolve(picked.filePaths[0])
    }
    const raw = await callEngine({
      cmd: 'revision_report_export',
      alignment: request.alignment,
      outputDir,
      stem: request.stem || 'revision-report',
      financialFindings: request.financialFindings,
      flaggedYearChecks: request.flaggedYearChecks,
      rollforwardPreview: heldPreview,
      decisions: request.decisions,
      incompletePairs: request.incompletePairs,
      comparedPairs: request.comparedPairs
    })
    return revisionReportExportResultSchema.parse(raw)
  })
}
