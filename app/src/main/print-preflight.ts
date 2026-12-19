import { ipcMain, type IpcMainInvokeEvent } from 'electron'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  assertReadable: (filePath: string) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

export function registerPrintPreflightIpc({ assertTrusted, assertReadable, runEngine }: Dependencies): void {
  ipcMain.handle('print:preflight', async (event, req: unknown) => {
    assertTrusted(event)
    if (typeof req !== 'object' || req === null) throw new Error('Invalid preflight request.')
    const { path: filePath, expectedSha256 } = req as { path?: unknown; expectedSha256?: unknown }
    if (typeof filePath !== 'string' || !filePath) throw new Error('Provide a PDF file path.')
    assertReadable(filePath)
    const cmd: Record<string, unknown> = { cmd: 'print_preflight', path: filePath }
    if (typeof expectedSha256 === 'string' && expectedSha256.length === 64) {
      cmd.expected_sha256 = expectedSha256
    }
    const res = await runEngine(cmd)
    if (!res.ok) throw new Error(res.error ?? 'Print preflight failed.')
    return res.result
  })
}
