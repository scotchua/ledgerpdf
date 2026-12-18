import { ipcMain, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  assertReadable: (filePath: string) => void
  assertWritable: (filePath: string) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

export function registerCommentExchangeIpc({ assertTrusted, assertReadable, assertWritable, runEngine }: Dependencies): void {
  ipcMain.handle('comments:read_statuses', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const res = await runEngine({ cmd: 'read_comment_statuses', ...r })
    if (!res.ok) throw new Error(res.error ?? 'Failed to read comment statuses.')
    return res.result
  })

  ipcMain.handle('comments:set_status', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    assertWritable(r.output_path)
    const res = await runEngine({ cmd: 'set_comment_status_copy', ...r, actor_kind: 'human' })
    if (!res.ok) throw new Error(res.error ?? 'Failed to set comment review status.')
    return res.result
  })

  ipcMain.handle('comments:export_xfdf', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    if (typeof r.output_path === 'string' && r.output_path) assertWritable(r.output_path)
    const res = await runEngine({ cmd: 'export_xfdf', ...r })
    if (!res.ok) throw new Error(res.error ?? 'XFDF export failed.')
    return res.result
  })

  ipcMain.handle('comments:import_xfdf', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    if (typeof r.xfdf_path === 'string' && r.xfdf_path) assertReadable(r.xfdf_path)
    assertWritable(r.output_path)
    const res = await runEngine({ cmd: 'import_xfdf', ...r })
    if (!res.ok) throw new Error(res.error ?? 'XFDF import failed.')
    return res.result
  })
}
