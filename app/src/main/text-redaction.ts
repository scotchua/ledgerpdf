import { ipcMain, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  assertReadable: (filePath: string) => void
  assertWritable: (filePath: string) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

export function registerTextRedactionIpc({ assertTrusted, assertReadable, assertWritable, runEngine }: Dependencies): void {
  ipcMain.handle('redact:search_text', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const res = await runEngine({ cmd: 'search_sensitive_text', ...r })
    if (!res.ok) throw new Error(res.error ?? 'Sensitive text search failed.')
    return res.result
  })

  ipcMain.handle('redact:preview_text', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const res = await runEngine({ cmd: 'redact_sensitive_text_preview', ...r })
    if (!res.ok) throw new Error(res.error ?? 'Redaction preview failed.')
    return res.result
  })

  ipcMain.handle('redact:apply_text', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    assertWritable(r.output_path)
    const res = await runEngine({ cmd: 'redact_sensitive_text_apply', ...r })
    if (!res.ok) throw new Error(res.error ?? 'Redaction apply failed.')
    return res.result
  })
}
