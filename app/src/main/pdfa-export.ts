import { ipcMain, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  assertReadable: (filePath: string) => void
  assertWritable: (filePath: string) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

export function registerPdfAExportIpc({ assertTrusted, assertReadable, assertWritable, runEngine }: Dependencies): void {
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
