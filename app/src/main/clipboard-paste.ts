import { existsSync } from 'node:fs'
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { app, clipboard, ipcMain, type IpcMainInvokeEvent } from 'electron'
import { isSourcePath } from '../shared/source-types'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  authorize: (absolutePath: string) => void
}

/** Copied files first (Finder or Explorer), then a copied picture saved as a PNG. */
export function registerClipboardPasteIpc({ assertTrusted, authorize }: Dependencies): void {
  ipcMain.handle('clipboard:pasteSources', async (event) => {
    assertTrusted(event)
    const copied = copiedFilePaths()
    if (copied.length) {
      const ok = copied.filter((p) => isSourcePath(p) && existsSync(p))
      if (!ok.length) throw new Error('The copied file is not a PDF, image, spreadsheet or document LedgerPDF can add.')
      for (const p of ok) authorize(p)
      return ok
    }
    const image = clipboard.readImage()
    if (image.isEmpty()) throw new Error('The clipboard has no picture or file to paste.')
    // Pasted pictures need a lasting home: the binder refers to its sources by path.
    const folder = path.join(app.getPath('userData'), 'Pasted pages')
    await mkdir(folder, { recursive: true })
    const stamp = new Date().toISOString().replace(/[:.]/g, '-')
    const target = path.join(folder, `pasted-${stamp}.png`)
    await writeFile(target, image.toPNG(), { flag: 'wx' })
    authorize(target)
    return [target]
  })
}

function copiedFilePaths(): string[] {
  const found: string[] = []
  if (process.platform === 'darwin') {
    const url = clipboard.read('public.file-url')
    if (url.startsWith('file://')) {
      try { found.push(path.resolve(fileURLToPath(url))) } catch { /* not a local file */ }
    }
  } else if (process.platform === 'win32') {
    // CF_HDROP is not exposed; Explorer also offers the path list as FileNameW.
    const raw = clipboard.readBuffer('FileNameW')
    const name = raw.toString('ucs2').replace(/\0+$/, '')
    if (name) found.push(path.resolve(name))
  }
  return found
}
