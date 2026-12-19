import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import type { DialogLike } from './delivery-dialogs'
import { pickSeparateSavePath } from './delivery-dialogs'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  assertReadable: (filePath: string) => void
  assertWritable: (filePath: string) => void
  allowInput?: (filePath: string) => void
  allowOutput?: (filePath: string) => void
  dialog?: DialogLike
  hiddenDevTest?: boolean
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

export function registerPdfAExportIpc({
  assertTrusted,
  assertReadable,
  assertWritable,
  allowInput,
  allowOutput,
  dialog,
  hiddenDevTest = false,
  runEngine
}: Dependencies): void {
  ipcMain.handle('pdfa:preflight', async (event, req: unknown) => {
    assertTrusted(event)
    if (typeof req !== 'object' || req === null) throw new Error('Invalid PDF/A preflight request.')
    const { path: filePath } = req as { path?: unknown }
    if (typeof filePath !== 'string' || !filePath) throw new Error('Provide a source PDF path.')
    assertReadable(filePath)
    const res = await runEngine({ cmd: 'print_preflight', path: filePath })
    if (!res.ok || !res.result) throw new Error(res.error ?? 'PDF/A preflight inspection failed.')
    const preflight = res.result as { source_sha256: string }
    return {
      path: filePath,
      name: path.basename(filePath),
      source_sha256: preflight.source_sha256,
      preflight
    }
  })

  ipcMain.handle('pdfa:save_copy', async (event, req: unknown) => {
    assertTrusted(event)
    if (typeof req !== 'object' || req === null) throw new Error('Invalid PDF/A export request.')
    const { path: filePath, expectedSha256 } = req as {
      path?: unknown
      expectedSha256?: unknown
    }
    if (typeof filePath !== 'string' || !filePath) throw new Error('Provide a source PDF path.')
    assertReadable(filePath)
    const stem = path.basename(filePath).replace(/\.pdf$/i, '')
    const outputPath = await pickSeparateSavePath({
      dialog,
      hiddenDevTest,
      sourcePath: filePath,
      title: 'Save PDF/A-2b archival copy',
      defaultName: `${stem} (PDF-A-2b).pdf`,
      filterName: 'PDF files',
      extensions: ['pdf'],
      allowOutput
    })
    if (!outputPath) return { cancelled: true as const }
    assertWritable(outputPath)
    const res = await runEngine({
      cmd: 'export_pdfa_copy',
      path: filePath,
      output_path: outputPath,
      ...(typeof expectedSha256 === 'string' && expectedSha256.length === 64 ? { expected_sha256: expectedSha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'PDF/A-2b export failed.')
    if (allowInput) allowInput(outputPath)
    return { cancelled: false as const, result: res.result }
  })

  // Low-level handler retained for existing callers.
  ipcMain.handle('pdfa:export', async (event, req: unknown) => {
    assertTrusted(event)
    if (typeof req !== 'object' || req === null) throw new Error('Invalid PDF/A export request.')
    const { path: filePath, outputPath, expectedSha256 } = req as {
      path?: unknown
      outputPath?: unknown
      expectedSha256?: unknown
    }
    if (typeof filePath !== 'string' || !filePath) throw new Error('Provide a source PDF path.')
    if (typeof outputPath !== 'string' || !outputPath) throw new Error('Provide an output PDF path.')
    assertReadable(filePath)
    assertWritable(outputPath)
    const res = await runEngine({
      cmd: 'export_pdfa_copy',
      path: filePath,
      output_path: outputPath,
      ...(typeof expectedSha256 === 'string' && expectedSha256.length === 64 ? { expected_sha256: expectedSha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'PDF/A-2b export failed.')
    return res.result
  })
}
