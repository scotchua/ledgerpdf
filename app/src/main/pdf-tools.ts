import { lstat, realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import {
  MAX_OPEN_ORIGINAL_BYTES,
  isApplicationPrivateOriginal,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal,
  type VerifiedOpenDocument
} from './open-document-original'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy?: (canonical: string) => boolean
}

type Slots = { left?: string; center?: string; right?: string }

function pickSlots(value: unknown): Slots | undefined {
  if (!value || typeof value !== 'object') return undefined
  const out: Slots = {}
  for (const key of ['left', 'center', 'right'] as const) {
    const text = (value as Record<string, unknown>)[key]
    if (typeof text === 'string' && text.trim()) out[key] = text.slice(0, 200)
  }
  return Object.keys(out).length ? out : undefined
}

/** Copy only the stamp fields the engine knows, with the right types. */
function pickStampOptions(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object') throw new Error('Stamp options are missing.')
  const v = value as Record<string, unknown>
  const out: Record<string, unknown> = {}
  const header = pickSlots(v.header)
  const footer = pickSlots(v.footer)
  if (header) out.header = header
  if (footer) out.footer = footer
  if (typeof v.watermark === 'string' && v.watermark.trim()) out.watermark = v.watermark.slice(0, 60)
  if (typeof v.bates_prefix === 'string' && v.bates_prefix.trim()) {
    out.bates_prefix = v.bates_prefix.trim().slice(0, 20)
    if (Number.isInteger(v.bates_start)) out.bates_start = v.bates_start
  }
  return out
}

export function registerPdfToolsIpc({ assertTrusted, runEngine, dialog, hiddenDevTest, authorizeOriginal, isActiveWorkingCopy }: Dependencies): void {
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]
  const choices = new WeakMap<WebContents, number>()

  ipcMain.handle('pdfTools:run', async (event, kind: unknown, options?: unknown) => {
    assertTrusted(event)
    if (kind !== 'sanitize' && kind !== 'compress' && kind !== 'ocr' && kind !== 'pages' && kind !== 'stamp' &&
        kind !== 'table') {
      throw new Error('Unknown PDF tool.')
    }
    // Table to Excel: one 1-based page number, checked again by the engine against the page count.
    const tablePage = kind === 'table' ? (options as { page?: unknown } | undefined)?.page : undefined
    if (kind === 'table' && (!Number.isInteger(tablePage) || (tablePage as number) < 1 || (tablePage as number) > 100_000))
      throw new Error('Enter the page number of the table.')
    // Header, footer, Bates and watermark text. Only known keys pass; the
    // engine validates every value and refuses an empty stamp.
    const stampOptions = kind === 'stamp' ? pickStampOptions(options) : {}
    const parent = BrowserWindow.fromWebContents(event.sender)
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    const assertCurrent = (): void => {
      assertTrusted(event)
      if (choices.get(event.sender) !== choice) {
        throw new Error('The PDF selection changed. Choose it again.')
      }
    }

    const rawOriginal =
      options && typeof options === 'object' && 'original' in (options as Record<string, unknown>)
        ? (options as { original?: unknown }).original
        : undefined
    let verified: VerifiedOpenDocument | null = null
    let source: string | null = null
    let canonicalSource: string | null = null

    if (rawOriginal !== undefined) {
      verified = await verifyOpenDocumentOriginal(rawOriginal, {
        authorizeOriginal,
        isActiveWorkingCopy,
        maxBytes: MAX_OPEN_ORIGINAL_BYTES
      })
      assertCurrent()
      source = verified.chosen
      canonicalSource = verified.canonical
    } else if (hiddenDevTest && process.env.WPT_DEV_PDF_TOOLS_SOURCE) {
      source = path.resolve(process.env.WPT_DEV_PDF_TOOLS_SOURCE)
    } else {
      const openResult = parent
        ? await dialog.showOpenDialog(parent, { title: 'Choose a PDF', properties: ['openFile'], filters: pdfFilter })
        : await dialog.showOpenDialog({ title: 'Choose a PDF', properties: ['openFile'], filters: pdfFilter })
      if (openResult.canceled || !openResult.filePaths[0]) return null
      source = path.resolve(openResult.filePaths[0])
    }
    if (!source) return null
    assertCurrent()

    if (!canonicalSource) {
      let info: Awaited<ReturnType<typeof stat>>
      try {
        canonicalSource = await realpath(source)
        info = await stat(canonicalSource)
      } catch {
        throw new Error('Choose an available saved PDF.')
      }
      if (!info.isFile() || info.size > MAX_OPEN_ORIGINAL_BYTES || path.extname(source).toLowerCase() !== '.pdf' || path.extname(canonicalSource).toLowerCase() !== '.pdf') {
        throw new Error('Choose a saved PDF up to 128 MiB.')
      }
      if (isApplicationPrivateOriginal(source, canonicalSource, isActiveWorkingCopy)) {
        throw new Error('Choose an ordinary saved PDF, not a binder working copy or temporary draft.')
      }
    }

    // The engine reads the file itself, so it is told which file this must be.
    const pinned = verified ? { expected_sha256: verified.sha256 } : {}

    if (kind === 'sanitize' || kind === 'compress' || kind === 'ocr' || kind === 'stamp') {
      const { dir, name } = path.parse(source)
      const suffix = { sanitize: '-safe.pdf', compress: '-small.pdf', ocr: '-searchable.pdf', stamp: '-stamped.pdf' }[kind]
      const title = {
        sanitize: 'Save safe copy', compress: 'Save smaller copy', ocr: 'Save searchable copy', stamp: 'Save stamped copy'
      }[kind]
      const defaultPath = path.join(dir, name + suffix)
      let output: string | null = null
      if (hiddenDevTest && process.env.WPT_DEV_PDF_TOOLS_SAVE) {
        output = path.resolve(process.env.WPT_DEV_PDF_TOOLS_SAVE)
      } else {
        const saveResult = parent
          ? await dialog.showSaveDialog(parent, { title, defaultPath, filters: pdfFilter })
          : await dialog.showSaveDialog({ title, defaultPath, filters: pdfFilter })
        if (saveResult.canceled || !saveResult.filePath) return null
        output = path.resolve(saveResult.filePath)
      }
      if (!output) return null
      assertCurrent()
      if (path.extname(output).toLowerCase() !== '.pdf') {
        throw new Error('Choose a new file name ending in .pdf.')
      }
      if (output === source || output === canonicalSource) {
        throw new Error('Choose a new file name; existing files are never replaced.')
      }
      try {
        await lstat(output)
        throw new Error('Choose a new file name; existing files are never replaced.')
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
      }
      if (verified) {
        await reverifyOpenDocumentOriginal(verified, {
          authorizeOriginal,
          isActiveWorkingCopy,
          maxBytes: MAX_OPEN_ORIGINAL_BYTES
        })
        assertCurrent()
      }
      const cmd = { sanitize: 'sanitize_copy', compress: 'compress_copy', ocr: 'searchable_copy_batch', stamp: 'stamp_copy' }[kind]
      const result = await runEngine({ ...stampOptions, cmd, path: canonicalSource, output_path: output, ...pinned })
      if (!result.ok) throw new Error(result.error ?? 'The PDF tool failed.')
      return { kind, output, result: result.result }
    }

    if (kind === 'table') {
      if (verified && (tablePage as number) > verified.pageCount) {
        throw new Error(`Choose a page number from 1 to ${verified.pageCount}.`)
      }
      const { dir, name } = path.parse(source)
      const xlsxFilter = [{ name: 'Excel workbook', extensions: ['xlsx'] }]
      const saveOptions = { title: 'Save table as Excel', defaultPath: path.join(dir, `${name}-page${tablePage}.xlsx`), filters: xlsxFilter }
      let output: string | null = null
      if (hiddenDevTest && process.env.WPT_DEV_PDF_TOOLS_SAVE) {
        output = path.resolve(process.env.WPT_DEV_PDF_TOOLS_SAVE)
      } else {
        const saveResult = parent ? await dialog.showSaveDialog(parent, saveOptions) : await dialog.showSaveDialog(saveOptions)
        if (saveResult.canceled || !saveResult.filePath) return null
        output = path.resolve(saveResult.filePath)
      }
      assertCurrent()
      if (path.extname(output).toLowerCase() !== '.xlsx') throw new Error('Choose a new file name ending in .xlsx.')
      try {
        await lstat(output)
        throw new Error('Choose a new file name; existing files are never replaced.')
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
      }
      if (verified) {
        await reverifyOpenDocumentOriginal(verified, {
          authorizeOriginal,
          isActiveWorkingCopy,
          maxBytes: MAX_OPEN_ORIGINAL_BYTES
        })
        assertCurrent()
      }
      const result = await runEngine({ cmd: 'table_export', path: canonicalSource, page: tablePage, output_path: output, ...pinned })
      if (!result.ok) throw new Error(String(result.error ?? 'The table could not be exported.').replace(/^TableExportRefusal: /, ''))
      return { kind, output, result: result.result }
    }

    // kind === 'pages'
    const probeResult = await runEngine({ cmd: 'probe', path: canonicalSource })
    if (!probeResult.ok) throw new Error(probeResult.error ?? 'Could not read the PDF.')
    // The engine replies with the probe beside ok, not inside result.
    const pages = (probeResult as { probe?: { pages?: unknown[] } }).probe?.pages
    const count = Array.isArray(pages) ? pages.length : 0
    if (!count) throw new Error('Could not read the pages of that PDF.')
    if (count > 500) throw new Error('That PDF has more than 500 pages; export it in parts with the agent tool.')
    let folder: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_PDF_TOOLS_FOLDER) {
      folder = path.resolve(process.env.WPT_DEV_PDF_TOOLS_FOLDER)
    } else {
      const folderResult = parent
        ? await dialog.showOpenDialog(parent, { title: 'Choose a folder for the page images', properties: ['openDirectory', 'createDirectory'] })
        : await dialog.showOpenDialog({ title: 'Choose a folder for the page images', properties: ['openDirectory', 'createDirectory'] })
      if (folderResult.canceled || !folderResult.filePaths[0]) return null
      folder = path.resolve(folderResult.filePaths[0])
    }
    if (!folder) return null
    assertCurrent()
    if (verified) {
      await reverifyOpenDocumentOriginal(verified, {
        authorizeOriginal,
        isActiveWorkingCopy,
        maxBytes: MAX_OPEN_ORIGINAL_BYTES
      })
      assertCurrent()
    }
    // page_export takes 1-based page numbers.
    const pageIndices = Array.from({ length: count }, (_, i) => i + 1)
    const result = await runEngine({ cmd: 'page_export', path: canonicalSource, pages: pageIndices, format: 'png', output_dir: folder, ...pinned })
    if (!result.ok) throw new Error(result.error ?? 'The PDF tool failed.')
    return { kind, output: folder, result: result.result }
  })
}
