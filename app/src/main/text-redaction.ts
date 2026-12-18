import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import { pickSeparateSavePath, type DialogLike } from './delivery-dialogs'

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

export function registerTextRedactionIpc({
  assertTrusted,
  assertReadable,
  assertWritable,
  allowInput,
  allowOutput,
  dialog,
  hiddenDevTest = false,
  runEngine
}: Dependencies): void {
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

  ipcMain.handle('redact:save_copy', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || !r.path) throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const stem = path.basename(r.path).replace(/\.pdf$/i, '')
    const outputPath = await pickSeparateSavePath({
      dialog,
      hiddenDevTest,
      sourcePath: r.path,
      title: 'Save redacted PDF copy',
      defaultName: `${stem} (redacted).pdf`,
      filterName: 'PDF files',
      extensions: ['pdf'],
      allowOutput
    })
    if (!outputPath) return { cancelled: true as const }
    assertWritable(outputPath)
    const res = await runEngine({ cmd: 'redact_sensitive_text_apply', ...r, output_path: outputPath })
    if (!res.ok) throw new Error(res.error ?? 'Redaction apply failed.')
    if (allowInput) allowInput(outputPath)
    return { cancelled: false as const, result: res.result }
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
