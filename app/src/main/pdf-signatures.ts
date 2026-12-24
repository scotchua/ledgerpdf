import { randomUUID } from 'node:crypto'
import { statSync } from 'node:fs'
import path from 'node:path'
import { ipcMain, type IpcMainInvokeEvent } from 'electron'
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

function scrubSecret(message: string, secret: string | undefined): string {
  if (!secret || secret.length === 0) return message
  return message.split(secret).join('[redacted]')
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
  const pinnedCertsBySender = new Map<number, Map<string, string>>()
  const attachedSenders = new Set<number>()

  function getSenderCertMap(event: IpcMainInvokeEvent): Map<string, string> {
    const wc = event.sender as { id?: number; once?: (ev: string, fn: () => void) => void }
    const id = typeof wc?.id === 'number' ? wc.id : 0
    let map = pinnedCertsBySender.get(id)
    if (!map) {
      map = new Map()
      pinnedCertsBySender.set(id, map)
    }
    if (!attachedSenders.has(id) && typeof wc?.once === 'function') {
      attachedSenders.add(id)
      wc.once('destroyed', () => {
        pinnedCertsBySender.delete(id)
        attachedSenders.delete(id)
      })
    }
    return map
  }

  ipcMain.handle('sig:choose_certificate', async (event) => {
    assertTrusted(event)
    let picked: string | null = null
    if (hiddenDevTest && process.env.WPT_DEV_CERT_PATH) {
      picked = process.env.WPT_DEV_CERT_PATH
    } else {
      if (!dialog) throw new Error('File picker is unavailable.')
      const res = await (dialog as {
        showOpenDialog: (opts: unknown) => Promise<{ canceled: boolean; filePaths: string[] }>
      }).showOpenDialog({
        title: 'Choose signing certificate (.p12 or .pfx)',
        properties: ['openFile'],
        filters: [{ name: 'PKCS#12 certificates', extensions: ['p12', 'pfx'] }]
      })
      if (res.canceled || !res.filePaths?.[0]) return null
      picked = res.filePaths[0]
    }
    const ext = path.extname(picked).toLowerCase()
    if (ext !== '.p12' && ext !== '.pfx') {
      throw new Error('Choose a PKCS#12 certificate file (.p12 or .pfx).')
    }
    const st = statSync(picked)
    if (!st.isFile() || st.size === 0 || st.size > 4 * 1024 * 1024) {
      throw new Error('The selected certificate file is empty, not a regular file, or exceeds 4 MB.')
    }
    const resolved = path.resolve(picked)
    const certificateId = `cert_${randomUUID()}`
    getSenderCertMap(event).set(certificateId, resolved)
    return { certificateId, name: path.basename(resolved) }
  })

  ipcMain.handle('sig:clear_certificates', async (event) => {
    assertTrusted(event)
    getSenderCertMap(event).clear()
  })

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
    let certPath: string | undefined
    if (typeof r.certificate_id === 'string' && r.certificate_id) {
      certPath = getSenderCertMap(event).get(r.certificate_id)
      if (!certPath) throw new Error('Selected certificate is no longer available. Choose the certificate file again.')
    }
    let password = typeof r.certificate_password === 'string' ? r.certificate_password : undefined
    const useRealCert = Boolean(certPath)
    const stem = path.basename(r.path).replace(/\.pdf$/i, '')
    try {
      const outputPath = await pickSeparateSavePath({
        dialog,
        hiddenDevTest,
        sourcePath: r.path,
        title: useRealCert ? 'Save signed PDF copy' : 'Save signed PDF copy (ephemeral synthetic identity)',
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
        ...(certPath ? { certificate_path: certPath } : {}),
        ...(password !== undefined ? { certificate_password: password } : {}),
        ...(typeof r.signer_name === 'string' ? { signer_name: r.signer_name } : {}),
        ...(typeof r.reason === 'string' ? { reason: r.reason } : {}),
        ...(typeof r.field_name === 'string' && r.field_name.trim() ? { field_name: r.field_name.trim() } : {}),
        ...(typeof r.docmdp_p === 'number' ? { docmdp_p: r.docmdp_p } : {}),
        ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
      })
      if (!res.ok) throw new Error(scrubSecret(res.error ?? 'PDF signing failed.', password))
      if (allowInput) allowInput(outputPath)
      return { cancelled: false as const, result: res.result }
    } catch (err) {
      throw new Error(scrubSecret((err as Error).message, password))
    } finally {
      password = undefined
    }
  })

  ipcMain.handle('sig:sign_copy', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    assertWritable(r.output_path)
    let certPath: string | undefined
    if (typeof r.certificate_id === 'string' && r.certificate_id) {
      certPath = getSenderCertMap(event).get(r.certificate_id)
      if (!certPath) throw new Error('Selected certificate is no longer available. Choose the certificate file again.')
    }
    let password = typeof r.certificate_password === 'string' ? r.certificate_password : undefined
    try {
      const res = await runEngine({
        cmd: 'sign_pdf_copy',
        path: r.path,
        output_path: r.output_path,
        actor_kind: 'human',
        ...(certPath ? { certificate_path: certPath } : {}),
        ...(password !== undefined ? { certificate_password: password } : {}),
        ...(typeof r.signer_name === 'string' ? { signer_name: r.signer_name } : {}),
        ...(typeof r.reason === 'string' ? { reason: r.reason } : {}),
        ...(typeof r.field_name === 'string' && r.field_name.trim() ? { field_name: r.field_name.trim() } : {}),
        ...(typeof r.docmdp_p === 'number' ? { docmdp_p: r.docmdp_p } : {}),
        ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
      })
      if (!res.ok) throw new Error(scrubSecret(res.error ?? 'PDF signing failed.', password))
      return res.result
    } catch (err) {
      throw new Error(scrubSecret((err as Error).message, password))
    } finally {
      password = undefined
    }
  })
}
