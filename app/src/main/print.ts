import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'
import { BrowserWindow, ipcMain, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  /** Throws unless every source in the spec is a file the person opened. */
  assertSourcesAllowed: (spec: Record<string, unknown>) => void
}

const MAX_PRINT_PAGES = 500

/**
 * Print the send-out copy through the system print dialog.
 *
 * Electron cannot print a PDF from a hidden window, so the flattened copy is
 * rendered to 144 DPI page images (the same renderer the page-image export
 * uses) and printed from a plain page of images. Page range, scaling and the
 * printer are the system dialog's.
 */
export function registerPrintIpc({ assertTrusted, runEngine, assertSourcesAllowed }: Dependencies): void {
  ipcMain.handle('print:binder', async (event, spec: unknown) => {
    assertTrusted(event)
    if (typeof spec !== 'object' || spec === null) throw new Error('Nothing to print.')
    const s = spec as Record<string, unknown>
    assertSourcesAllowed(s)
    const folder = await mkdtemp(path.join(os.tmpdir(), 'ledgerpdf-print-'))
    let win: BrowserWindow | null = null
    try {
      const pdf = path.join(folder, 'print.pdf')
      const exported = await runEngine({ cmd: 'export', binder: { ...s, output: pdf, flatten: true, embedSession: false } })
      if (!exported.ok) throw new Error(exported.error ?? 'The copy for printing could not be made.')
      const count = (exported.result as { pages?: number } | undefined)?.pages ?? 0
      if (!count) throw new Error('The binder has no pages to print.')
      if (count > MAX_PRINT_PAGES) throw new Error(`Print at most ${MAX_PRINT_PAGES} pages at a time; save a copy and print it from your PDF viewer.`)
      const images = path.join(folder, 'pages')
      await mkdir(images)
      const rendered = await runEngine({
        cmd: 'page_export', path: pdf, format: 'png', scale: 2, output_dir: images,
        pages: Array.from({ length: count }, (_, i) => i + 1)
      })
      if (!rendered.ok) throw new Error(rendered.error ?? 'The pages could not be prepared for printing.')
      const files = (rendered.result as { files?: string[] } | undefined)?.files ?? []
      if (files.length !== count) throw new Error('The pages could not be prepared for printing.')
      const html = '<!doctype html><html><head><meta charset="utf-8"><style>' +
        '@page{margin:0}html,body{margin:0;padding:0}' +
        'img{display:block;width:100%;height:auto;page-break-after:always;break-after:page}' +
        'img:last-child{page-break-after:auto;break-after:auto}</style></head><body>' +
        files.map((f) => `<img src="${pathToFileURL(f).href}">`).join('') + '</body></html>'
      const page = path.join(folder, 'print.html')
      await writeFile(page, html, 'utf8')
      win = new BrowserWindow({
        show: false,
        webPreferences: { sandbox: true, contextIsolation: true, nodeIntegration: false, javascript: false }
      })
      await win.loadURL(pathToFileURL(page).href)
      const printing = win
      const outcome = await new Promise<{ ok: boolean; reason: string }>((resolve) => {
        printing.webContents.print({ silent: false, printBackground: true }, (ok, reason) => resolve({ ok, reason }))
      })
      if (!outcome.ok && outcome.reason !== 'cancelled') throw new Error(`Printing stopped: ${outcome.reason}`)
      return { printed: outcome.ok, pages: count }
    } finally {
      if (win && !win.isDestroyed()) win.destroy()
      await rm(folder, { recursive: true, force: true })
    }
  })
}
