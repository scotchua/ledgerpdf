import { createHash, randomUUID } from 'node:crypto'
import { constants } from 'node:fs'
import { open, realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type OpenDialogOptions, type WebContents } from 'electron'
import { isEditCopyStagePath } from '../mcp/edit-copy-file'
import { isPrivateWorkingPdf } from './persistence'
import { ACCESSIBILITY_DEFAULT_LIMIT, ACCESSIBILITY_MAX_LIMIT, matchesAccessibilityWindow, pdfAccessibilityReportSchema,
  type PdfAccessibilitySelection } from '../shared/pdf-accessibility'
import {
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal
} from './open-document-original'

const MAX_BYTES = 128 * 1024 * 1024
const CHANGED = 'ACCESSIBILITY_SOURCE_CHANGED'
const REFUSED = 'ACCESSIBILITY_OPERATION_REFUSED'

interface Revision {
  canonical: string
  dev: bigint
  ino: bigint
  sha256: string
}
interface InspectionFile extends Revision { chosen: string; id: string; pageCount: number }
interface WindowState { generation: number; file?: InspectionFile }
interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog'>
  hiddenDevTest: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy: (canonical: string) => boolean
}

export function registerPdfAccessibilityIpc({ assertTrusted, runEngine, dialog, hiddenDevTest, authorizeOriginal, isActiveWorkingCopy }: Dependencies): void {
  const windows = new WeakMap<WebContents, WindowState>()
  let inspectionsRunning = 0

  function check(event: IpcMainInvokeEvent): void {
    assertTrusted(event)
    if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame)
      throw new Error(REFUSED)
  }

  function stateFor(sender: WebContents): WindowState {
    const known = windows.get(sender)
    if (known) return known
    const state: WindowState = { generation: 0 }
    const revoke = (): void => { state.generation++; delete state.file }
    sender.on('did-start-navigation', details => { if (details.isMainFrame && !details.isSameDocument) revoke() })
    sender.on('did-navigate', revoke)
    sender.on('render-process-gone', revoke)
    sender.once('destroyed', revoke)
    windows.set(sender, state)
    return state
  }

  async function revision(chosen: string): Promise<Revision> {
    try {
      const canonical = await realpath(chosen)
      if ([chosen, canonical].some(p => path.extname(p).toLowerCase() !== '.pdf' || isEditCopyStagePath(p) || isPrivateWorkingPdf(p))
          || isActiveWorkingCopy(canonical)) throw new Error()
      const file = await open(canonical, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0))
      try {
        const before = await file.stat({ bigint: true })
        if (!before.isFile() || before.size > BigInt(MAX_BYTES)) throw new Error()
        const hash = createHash('sha256')
        const buffer = Buffer.allocUnsafe(256 * 1024)
        let consumed = 0
        while (consumed <= Number(before.size)) {
          const { bytesRead } = await file.read(buffer, 0, Math.min(buffer.length, Number(before.size) + 1 - consumed))
          if (!bytesRead) break
          consumed += bytesRead
          hash.update(buffer.subarray(0, bytesRead))
        }
        const latest = await stat(canonical, { bigint: true })
        if (BigInt(consumed) !== before.size || latest.dev !== before.dev || latest.ino !== before.ino ||
            latest.size !== before.size || latest.mtimeNs !== before.mtimeNs || await realpath(chosen) !== canonical ||
            isActiveWorkingCopy(canonical)) throw new Error()
        return { canonical, dev: before.dev, ino: before.ino, sha256: hash.digest('hex') }
      } finally { await file.close() }
    } catch { throw new Error(CHANGED) }
  }

  function sameRevision(a: Revision, b: Revision): boolean {
    return a.canonical === b.canonical && a.dev === b.dev && a.ino === b.ino && a.sha256 === b.sha256
  }

  async function inspect(file: Revision, start: number, limit: number) {
    if (inspectionsRunning >= 2) throw new Error(REFUSED)
    inspectionsRunning++
    try {
      const response = await runEngine({ cmd: 'inspect_pdf_accessibility', path: file.canonical, source_sha256: file.sha256,
        start_page_index: start, limit }).catch(() => { throw new Error(REFUSED) })
      if (!response.ok) throw new Error(response.error === CHANGED ? CHANGED : REFUSED)
      const report = pdfAccessibilityReportSchema.safeParse(response.result)
      if (!report.success || !matchesAccessibilityWindow(report.data, start, limit, file.sha256))
        throw new Error('ACCESSIBILITY_REPORT_INVALID')
      return report.data
    } finally { inspectionsRunning-- }
  }

  ipcMain.handle('accessibility:choose', async (event): Promise<PdfAccessibilitySelection | null> => {
    check(event)
    const state = stateFor(event.sender)
    const generation = ++state.generation
    delete state.file
    const current = (): void => {
      check(event)
      if (state.generation !== generation) throw new Error(CHANGED)
    }
    let chosen = hiddenDevTest && process.env.WPT_DEV_ACCESSIBILITY_SOURCE
    if (!chosen) {
      const options: OpenDialogOptions = { title: 'Choose a PDF to inspect',
        properties: ['openFile'], filters: [{ name: 'PDF document', extensions: ['pdf'] }] }
      const parent = BrowserWindow.fromWebContents(event.sender)
      const picked = await (parent ? dialog.showOpenDialog(parent, options) : dialog.showOpenDialog(options))
        .catch(() => { throw new Error(REFUSED) })
      current()
      if (picked.canceled || !picked.filePaths[0]) return null
      chosen = picked.filePaths[0]
    }
    chosen = path.resolve(chosen)
    const original = await revision(chosen)
    current()
    const report = await inspect(original, 0, ACCESSIBILITY_DEFAULT_LIMIT)
    current()
    const latest = await revision(chosen)
    current()
    if (!sameRevision(original, latest)) throw new Error(CHANGED)
    const id = randomUUID()
    state.file = { ...original, chosen, id, pageCount: report.page_count }
    return { sourceId: id, name: path.basename(chosen), report }
  })

  ipcMain.handle('accessibility:openOriginal', async (event, raw: unknown): Promise<PdfAccessibilitySelection> => {
    check(event)
    const request = parseOpenDocumentOriginalRequest(raw)
    const state = stateFor(event.sender)
    const generation = ++state.generation
    delete state.file
    const current = (): void => {
      check(event)
      if (state.generation !== generation) throw new Error(CHANGED)
    }
    const verified = await verifyOpenDocumentOriginal(request, {
      authorizeOriginal,
      isActiveWorkingCopy,
      maxBytes: MAX_BYTES
    })
    current()
    const original = await revision(verified.chosen)
    if (
      original.canonical !== verified.canonical ||
      original.dev !== verified.dev ||
      original.ino !== verified.ino ||
      original.sha256 !== verified.sha256
    ) {
      throw new Error(CHANGED)
    }
    current()
    const startPage = Math.floor(verified.sourceIndex / ACCESSIBILITY_DEFAULT_LIMIT) * ACCESSIBILITY_DEFAULT_LIMIT
    const report = await inspect(original, startPage, ACCESSIBILITY_DEFAULT_LIMIT)
    current()
    if (report.page_count !== verified.pageCount) throw new Error(CHANGED)
    const latest = await revision(verified.chosen)
    current()
    if (!sameRevision(original, latest)) throw new Error(CHANGED)
    await reverifyOpenDocumentOriginal(verified, {
      authorizeOriginal,
      isActiveWorkingCopy,
      maxBytes: MAX_BYTES
    })
    current()
    const id = randomUUID()
    state.file = { ...original, chosen: verified.chosen, id, pageCount: report.page_count }
    return { sourceId: id, name: path.basename(verified.chosen), report }
  })

  ipcMain.handle('accessibility:read', async (event, id: unknown, start: number, limit: number = ACCESSIBILITY_DEFAULT_LIMIT) => {
    check(event)
    const state = windows.get(event.sender)
    const file = state?.file
    if (!file || id !== file.id) throw new Error(CHANGED)
    if (!Number.isSafeInteger(start) || start < 0 || start >= file.pageCount ||
        !Number.isSafeInteger(limit) || limit < 1 || limit > ACCESSIBILITY_MAX_LIMIT) throw new Error('ACCESSIBILITY_INVALID_RANGE')
    const recheck = async (): Promise<void> => {
      const latest = await revision(file.chosen)
      check(event)
      if (state.file !== file || !sameRevision(file, latest)) throw new Error(CHANGED)
    }
    await recheck()
    const report = await inspect(file, start, limit)
    await recheck()
    if (report.page_count !== file.pageCount) throw new Error(CHANGED)
    return report
  })

  ipcMain.handle('accessibility:close', (event, id: unknown) => {
    check(event)
    const state = windows.get(event.sender)
    if (state?.file && state.file.id === id) { state.generation++; delete state.file }
  })
}
