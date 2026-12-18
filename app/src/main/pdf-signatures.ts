import { ipcMain, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  assertReadable: (filePath: string) => void
  assertWritable: (filePath: string) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

export function registerPdfSignaturesIpc({ assertTrusted, assertReadable, assertWritable, runEngine }: Dependencies): void {
  ipcMain.handle('sig:validate', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const res = await runEngine({ cmd: 'validate_pdf_signatures', ...r })
    if (!res.ok) throw new Error(res.error ?? 'Signature validation failed.')
    return res.result
  })

  ipcMain.handle('sig:sign_copy', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    assertWritable(r.output_path)
    const res = await runEngine({ cmd: 'sign_pdf_copy', ...r, actor_kind: 'human' })
    if (!res.ok) throw new Error(res.error ?? 'PDF signing failed.')
    return res.result
  })
}
