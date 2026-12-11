import { lstat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
}

export function registerPdfToolsIpc({ assertTrusted, runEngine, dialog, hiddenDevTest }: Dependencies): void {
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  ipcMain.handle('pdfTools:run', async (event, kind: unknown) => {
    assertTrusted(event)
    if (kind !== 'sanitize' && kind !== 'compress' && kind !== 'ocr' && kind !== 'pages') {
      throw new Error('Unknown PDF tool.')
    }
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

    if (kind === 'sanitize' || kind === 'compress' || kind === 'ocr') {
      const { dir, name } = path.parse(source)
      const suffix = { sanitize: '-safe.pdf', compress: '-small.pdf', ocr: '-searchable.pdf' }[kind]
      const title = { sanitize: 'Save safe copy', compress: 'Save smaller copy', ocr: 'Save searchable copy' }[kind]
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
      const cmd = { sanitize: 'sanitize_copy', compress: 'compress_copy', ocr: 'searchable_copy_batch' }[kind]
      const result = await runEngine({ cmd, path: source, output_path: output })
      if (!result.ok) throw new Error(result.error ?? 'The PDF tool failed.')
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
