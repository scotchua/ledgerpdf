import { randomUUID } from 'node:crypto'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type OpenDialogOptions, type WebContents } from 'electron'
import { COMPARE_RANGE_LIMIT, compareDesktopSchema, compareInfoSchema, compareRangeSchema, safeCompareError,
  type ComparePageRequest, type CompareRangeRequest, type CompareSelection, type CompareSide } from '../shared/compare-pages'
import {
  isApplicationPrivateOriginal,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal,
  type VerifiedOpenDocument
} from './open-document-original'

export interface ChosenCompareFile extends CompareSelection {
  chosen: string
  canonical: string
  dev: bigint
  ino: bigint
  openOriginal?: VerifiedOpenDocument
}

export type ReadSelectedPair = <T>(
  event: IpcMainInvokeEvent,
  request: { beforeId: string; afterId: string },
  compare: (before: ChosenCompareFile, after: ChosenCompareFile) => Promise<T>
) => Promise<T>

interface ComparisonFiles {
  before?: ChosenCompareFile
  after?: ChosenCompareFile
  generations: Record<CompareSide, number>
}

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog'>
  hiddenDevTest: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy?: (canonical: string) => boolean
}

function pageIndex(value: unknown, file: ChosenCompareFile): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0 || value >= file.pageCount)
    throw new Error('Choose a physical page within the selected PDF.')
  return value
}

export function registerComparePagesIpc({
  assertTrusted,
  runEngine,
  dialog,
  hiddenDevTest,
  authorizeOriginal,
  isActiveWorkingCopy
}: Dependencies): { readSelectedPair: ReadSelectedPair } {
  const windows = new WeakMap<WebContents, ComparisonFiles>()
  async function engine(request: object, phase: 'info' | 'pages'): Promise<unknown> {
    try {
      const response = await runEngine(request)
      if (!response.ok || !response.result) throw new Error(response.error || '')
      return response.result
    } catch (error) {
      throw new Error(safeCompareError(error, 'desktop', phase))
    }
  }

  async function identity(chosen: string) {
    try {
      const canonical = await realpath(chosen)
      const info = await stat(canonical, { bigint: true })
      if (info.isFile()) return { canonical, ino: info.ino, dev: info.dev }
    } catch { /* The selected name may now be absent or inaccessible. */ }
    throw new Error('The selected PDF is unavailable. Choose it again.')
  }

  ipcMain.handle('comparePages:choose', async (event, side: unknown) => {
    assertTrusted(event)
    if (side !== 'before' && side !== 'after') throw new Error('Choose an earlier or later PDF.')
    const files = windows.get(event.sender) ?? { generations: { before: 0, after: 0 } } as ComparisonFiles
    windows.set(event.sender, files)
    const generation = ++files.generations[side]
    const hidden = hiddenDevTest && process.env[side === 'before' ? 'WPT_DEV_COMPARE_BEFORE' : 'WPT_DEV_COMPARE_AFTER']
    let chosen: string
    if (hidden) chosen = path.resolve(hidden)
    else {
      const options: OpenDialogOptions = { title: side === 'before' ? 'Choose the earlier PDF' : 'Choose the later PDF',
        properties: ['openFile'], filters: [{ name: 'PDF document', extensions: ['pdf'] }] }
      const parent = BrowserWindow.fromWebContents(event.sender)
      const picked = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
      if (picked.canceled || !picked.filePaths[0]) return null
      chosen = path.resolve(picked.filePaths[0])
    }
    const original = await identity(chosen)
    if (isApplicationPrivateOriginal(chosen, original.canonical, isActiveWorkingCopy)) {
      throw new Error('Choose an ordinary saved PDF, not a binder working copy or temporary draft.')
    }
    const info = compareInfoSchema.safeParse(await engine({ cmd: 'compare_pdf_info', path: original.canonical }, 'info'))
    if (!info.success) throw new Error('Could not verify the page count or revision of this PDF.')
    const { sha256, pageCount } = info.data
    const latest = await identity(chosen)
    assertTrusted(event)
    if (latest.canonical !== original.canonical || latest.ino !== original.ino || latest.dev !== original.dev ||
        files.generations[side] !== generation)
      throw new Error('The comparison file selection changed. Choose it again.')
    const selection: CompareSelection = { sourceId: randomUUID(), name: path.basename(chosen), sha256, pageCount }
    files[side] = { ...selection, ...original, chosen }
    return selection
  })

  ipcMain.handle(
    'comparePages:openOriginal',
    async (event, side: unknown, raw: unknown): Promise<CompareSelection & { pageIndex: number }> => {
      assertTrusted(event)
      if (side !== 'before' && side !== 'after') throw new Error('Choose an earlier or later PDF.')
      const files = windows.get(event.sender) ?? ({ generations: { before: 0, after: 0 } } as ComparisonFiles)
      windows.set(event.sender, files)
      const generation = ++files.generations[side]
      const verified = await verifyOpenDocumentOriginal(raw, { authorizeOriginal, isActiveWorkingCopy })
      const info = compareInfoSchema.safeParse(
        await engine({ cmd: 'compare_pdf_info', path: verified.canonical }, 'info')
      )
      if (!info.success) throw new Error('Could not verify the page count or revision of this PDF.')
      const { sha256, pageCount } = info.data
      if (sha256 !== verified.sha256 || pageCount !== verified.pageCount) {
        throw new Error('The original PDF has changed since it was added to the binder. Choose the PDF yourself.')
      }
      await reverifyOpenDocumentOriginal(verified, { authorizeOriginal, isActiveWorkingCopy })
      assertTrusted(event)
      if (files.generations[side] !== generation) {
        throw new Error('The comparison file selection changed. Choose it again.')
      }
      const selection: CompareSelection = {
        sourceId: randomUUID(),
        name: path.basename(verified.chosen),
        sha256,
        pageCount
      }
      files[side] = {
        ...selection,
        chosen: verified.chosen,
        canonical: verified.canonical,
        dev: verified.dev,
        ino: verified.ino,
        openOriginal: verified
      }
      return { ...selection, pageIndex: verified.sourceIndex }
    }
  )

  async function readSelected<T>(event: IpcMainInvokeEvent, request: { beforeId: string; afterId: string },
    compare: (before: ChosenCompareFile, after: ChosenCompareFile) => Promise<T>): Promise<T> {
    assertTrusted(event)
    const files = windows.get(event.sender)
    const before = files?.before
    const after = files?.after
    if (!before || !after || request?.beforeId !== before.sourceId || request.afterId !== after.sourceId)
      throw new Error('Choose both PDFs again before comparing.')
    async function checkFiles(earlier: ChosenCompareFile, later: ChosenCompareFile): Promise<void> {
      const selected = [earlier, later]
      const ids = await Promise.all(selected.map(file => identity(file.chosen)))
      for (const file of selected) {
        if (file.openOriginal) {
          await reverifyOpenDocumentOriginal(file.openOriginal, { authorizeOriginal, isActiveWorkingCopy })
        }
      }
      assertTrusted(event)
      if (files?.before !== earlier || files?.after !== later || ids.some((id, i) =>
        id.canonical !== selected[i].canonical || id.ino !== selected[i].ino || id.dev !== selected[i].dev))
        throw new Error('The comparison file selection changed. Choose it again.')
    }
    await checkFiles(before, after)
    const result = await compare(before, after)
    await checkFiles(before, after)
    return result
  }

  ipcMain.handle('comparePages:read', (event, request: ComparePageRequest) =>
    readSelected(event, request, async (before, after) => {
      const beforePage = pageIndex(request.beforePage, before)
      const afterPage = pageIndex(request.afterPage, after)
      const reply = await engine({ cmd: 'compare_pdf_pages', beforePath: before.canonical,
        afterPath: after.canonical, beforeSha256: before.sha256, afterSha256: after.sha256,
        beforePage, afterPage, includeImages: true }, 'pages')
      const checked = compareDesktopSchema.safeParse(reply)
      if (!checked.success) throw new Error('The engine returned an incomplete page comparison.')
      const result = checked.data
      if (result.beforeSha256 !== before.sha256 || result.afterSha256 !== after.sha256 ||
          result.beforePage !== beforePage || result.afterPage !== afterPage)
        throw new Error('The comparison does not match the selected revisions and pages.')
      return result
    }))

  ipcMain.handle('comparePages:range', (event, request: CompareRangeRequest) =>
    readSelected(event, request, async (before, after) => {
      const { startPage, limit } = request
      const total = Math.max(before.pageCount, after.pageCount)
      if (!Number.isSafeInteger(startPage) || startPage < 0 || startPage >= total ||
          !Number.isSafeInteger(limit) || limit < 1 || limit > COMPARE_RANGE_LIMIT)
        throw new Error('Choose a valid comparison page range.')
      const reply = await engine({ cmd: 'compare_pdf_range', beforePath: before.canonical, afterPath: after.canonical,
        beforeSha256: before.sha256, afterSha256: after.sha256, startPage, limit }, 'pages')
      const parsed = compareRangeSchema.safeParse(reply)
      if (!parsed.success) throw new Error('Could not verify the comparison overview.')
      const result = parsed.data
      if (result.beforeSha256 !== before.sha256 || result.afterSha256 !== after.sha256 ||
          result.beforeCount !== before.pageCount || result.afterCount !== after.pageCount ||
          result.startPage !== startPage || result.rows.length !== Math.min(limit, total - startPage))
        throw new Error('The overview does not match the selected revisions and range.')
      if (hiddenDevTest) {
        const delay = Number(process.env.WPT_DEV_COMPARE_RANGE_DELAY_MS)
        if (Number.isInteger(delay) && delay > 0 && delay <= 5000)
          await new Promise(resolve => setTimeout(resolve, delay))
      }
      return result
    }))

  return { readSelectedPair: readSelected }
}
