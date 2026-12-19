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

export function registerPdfSignaturesIpc({
  assertTrusted,
  assertReadable,
  assertWritable,
  allowInput,
  allowOutput,
  dialog,
  hiddenDevTest = false,
  runEngine
}: Dependencies): void {
  ipcMain.handle('sig:validate', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const res = await runEngine({
      cmd: 'validate_pdf_signatures',
      path: r.path,
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {}),
      ...(typeof r.trust_anchor_pem === 'string' ? { trust_anchor_pem: r.trust_anchor_pem } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'Signature validation failed.')
    return res.result
  })

  ipcMain.handle('sig:sign_copy_save', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || !r.path) throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const stem = path.basename(r.path).replace(/\.pdf$/i, '')
    const outputPath = await pickSeparateSavePath({
      dialog,
      hiddenDevTest,
      sourcePath: r.path,
      title: 'Save signed PDF copy (ephemeral synthetic identity)',
      defaultName: `${stem} (signed).pdf`,
      filterName: 'PDF files',
      extensions: ['pdf'],
      allowOutput
    })
    if (!outputPath) return { cancelled: true as const }
    assertWritable(outputPath)
    const res = await runEngine({
      cmd: 'sign_pdf_copy',
      path: r.path,
      output_path: outputPath,
      actor_kind: 'human',
      ...(typeof r.signer_name === 'string' ? { signer_name: r.signer_name } : {}),
      ...(typeof r.reason === 'string' ? { reason: r.reason } : {}),
      ...(typeof r.field_name === 'string' ? { field_name: r.field_name } : {}),
      ...(typeof r.docmdp_p === 'number' ? { docmdp_p: r.docmdp_p } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'PDF signing failed.')
    if (allowInput) allowInput(outputPath)
    return { cancelled: false as const, result: res.result }
  })

  ipcMain.handle('sig:sign_copy', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    assertWritable(r.output_path)
    const res = await runEngine({
      cmd: 'sign_pdf_copy',
      path: r.path,
      output_path: r.output_path,
      actor_kind: 'human',
      ...(typeof r.signer_name === 'string' ? { signer_name: r.signer_name } : {}),
      ...(typeof r.reason === 'string' ? { reason: r.reason } : {}),
      ...(typeof r.field_name === 'string' ? { field_name: r.field_name } : {}),
      ...(typeof r.docmdp_p === 'number' ? { docmdp_p: r.docmdp_p } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'PDF signing failed.')
    return res.result
  })
}
