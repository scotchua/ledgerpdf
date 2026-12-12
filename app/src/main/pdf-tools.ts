import { lstat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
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

export function registerPdfToolsIpc({ assertTrusted, runEngine, dialog, hiddenDevTest }: Dependencies): void {
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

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

    let source: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_PDF_TOOLS_SOURCE) {
      source = path.resolve(process.env.WPT_DEV_PDF_TOOLS_SOURCE)
    } else {
      const openResult = parent
        ? await dialog.showOpenDialog(parent, { title: 'Choose a PDF', properties: ['openFile'], filters: pdfFilter })
        : await dialog.showOpenDialog({ title: 'Choose a PDF', properties: ['openFile'], filters: pdfFilter })
      if (openResult.canceled || !openResult.filePaths[0]) return null
      source = path.resolve(openResult.filePaths[0])
    }
    if (!source) return null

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
      if (path.extname(output).toLowerCase() !== '.pdf') {
        throw new Error('Choose a new file name ending in .pdf.')
      }
      if (output === source) {
        throw new Error('Choose a new file name; existing files are never replaced.')
      }
      try {
        await lstat(output)
        throw new Error('Choose a new file name; existing files are never replaced.')
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
      }
      const cmd = { sanitize: 'sanitize_copy', compress: 'compress_copy', ocr: 'searchable_copy_batch', stamp: 'stamp_copy' }[kind]
      const result = await runEngine({ ...stampOptions, cmd, path: source, output_path: output })
      if (!result.ok) throw new Error(result.error ?? 'The PDF tool failed.')
      return { kind, output, result: result.result }
    }

    if (kind === 'table') {
      const { dir, name } = path.parse(source)
      const xlsxFilter = [{ name: 'Excel workbook', extensions: ['xlsx'] }]
      const options = { title: 'Save table as Excel', defaultPath: path.join(dir, `${name}-page${tablePage}.xlsx`), filters: xlsxFilter }
      let output: string | null = null
      if (hiddenDevTest && process.env.WPT_DEV_PDF_TOOLS_SAVE) {
        output = path.resolve(process.env.WPT_DEV_PDF_TOOLS_SAVE)
      } else {
        const saveResult = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
        if (saveResult.canceled || !saveResult.filePath) return null
        output = path.resolve(saveResult.filePath)
      }
      if (path.extname(output).toLowerCase() !== '.xlsx') throw new Error('Choose a new file name ending in .xlsx.')
      try {
        await lstat(output)
        throw new Error('Choose a new file name; existing files are never replaced.')
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err
      }
      const result = await runEngine({ cmd: 'table_export', path: source, page: tablePage, output_path: output })
      if (!result.ok) throw new Error(result.error ?? 'The table could not be exported.')
      return { kind, output, result: result.result }
    }

    // kind === 'pages'
    const probeResult = await runEngine({ cmd: 'probe', path: source })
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
    // page_export takes 1-based page numbers.
    const pageIndices = Array.from({ length: count }, (_, i) => i + 1)
    const result = await runEngine({ cmd: 'page_export', path: source, pages: pageIndices, format: 'png', output_dir: folder })
    if (!result.ok) throw new Error(result.error ?? 'The PDF tool failed.')
    return { kind, output: folder, result: result.result }
  })
}
