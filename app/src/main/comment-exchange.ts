import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent } from 'electron'
import { pickSeparateSavePath, pickXfdfOpenPath, type DialogLike } from './delivery-dialogs'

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

export function registerCommentExchangeIpc({
  assertTrusted,
  assertReadable,
  assertWritable,
  allowInput,
  allowOutput,
  dialog,
  hiddenDevTest = false,
  runEngine
}: Dependencies): void {
  ipcMain.handle('comments:read_statuses', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const res = await runEngine({
      cmd: 'read_comment_statuses',
      path: r.path,
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok || !res.result) throw new Error(res.error ?? 'Failed to read comment statuses.')
    const base = res.result as {
      source_sha256: string
      latestStatusByParent: Record<string, string>
      historyByParent: Record<string, unknown[]>
    }

    const parentComments: Array<{
      id: string
      pageIndex: number
      author: string
      contents: string
      kind: string
    }> = []

    if (r.includeParents === true) {
      const infoRes = await runEngine({ cmd: 'info', path: r.path })
      const pageCount = Math.min(
        25,
        typeof (infoRes.result as { pages?: number } | undefined)?.pages === 'number'
          ? (infoRes.result as { pages: number }).pages
          : 1
      )
      const pages = Array.from({ length: Math.max(0, pageCount) }, (_, i) => i)
      if (pages.length > 0) {
        const scRes = await runEngine({
          cmd: 'source_comments',
          path: r.path,
          expected_sha256: base.source_sha256,
          pages
        })
        if (scRes.ok && scRes.result) {
          const scPages = ((scRes.result as { pages?: unknown[] }).pages ?? []) as Array<{
            index: number
            rows?: Array<{
              id: string
              kind?: string
              author?: string
              contents?: string
              reply_to?: string | null
            }>
          }>
          for (const pg of scPages) {
            for (const row of pg.rows ?? []) {
              if (!row.reply_to) {
                parentComments.push({
                  id: row.id,
                  pageIndex: pg.index,
                  author: row.author ?? '',
                  contents: row.contents ?? '',
                  kind: row.kind ?? 'Text'
                })
              }
            }
          }
        }
      }
    }

    return {
      ...base,
      ...(r.includeParents === true ? { parentComments } : {})
    }
  })

  ipcMain.handle('comments:set_status_save', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || !r.path) throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const stem = path.basename(r.path).replace(/\.pdf$/i, '')
    const outputPath = await pickSeparateSavePath({
      dialog,
      hiddenDevTest,
      sourcePath: r.path,
      title: 'Save PDF copy with review status reply',
      defaultName: `${stem} (status).pdf`,
      filterName: 'PDF files',
      extensions: ['pdf'],
      allowOutput
    })
    if (!outputPath) return { cancelled: true as const }
    assertWritable(outputPath)
    const res = await runEngine({
      cmd: 'set_comment_status_copy',
      path: r.path,
      output_path: outputPath,
      actor_kind: 'human',
      ...(typeof r.page_index === 'number' ? { page_index: r.page_index } : {}),
      ...(typeof r.parent_id === 'string' ? { parent_id: r.parent_id } : {}),
      ...(typeof r.parent_name === 'string' ? { parent_name: r.parent_name } : {}),
      ...(typeof r.status === 'string' ? { status: r.status } : {}),
      ...(typeof r.author === 'string' ? { author: r.author } : {}),
      ...(typeof r.contents === 'string' ? { contents: r.contents } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'Failed to set comment review status.')
    if (allowInput) allowInput(outputPath)
    return { cancelled: false as const, result: res.result }
  })

  ipcMain.handle('comments:export_xfdf_save', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || !r.path) throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const stem = path.basename(r.path).replace(/\.pdf$/i, '')
    const outputPath = await pickSeparateSavePath({
      dialog,
      hiddenDevTest,
      sourcePath: r.path,
      title: 'Export XFDF comments',
      defaultName: `${stem}.xfdf`,
      filterName: 'XFDF files',
      extensions: ['xfdf'],
      allowOutput
    })
    if (!outputPath) return { cancelled: true as const }
    assertWritable(outputPath)
    const res = await runEngine({
      cmd: 'export_xfdf',
      path: r.path,
      output_path: outputPath,
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'XFDF export failed.')
    return { cancelled: false as const, result: res.result }
  })

  ipcMain.handle('comments:import_xfdf_save', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || !r.path) throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    let xfdfPath = typeof r.xfdf_path === 'string' && r.xfdf_path ? r.xfdf_path : null
    if (!xfdfPath) {
      xfdfPath = await pickXfdfOpenPath({ dialog, hiddenDevTest, allowInput })
      if (!xfdfPath) return { cancelled: true as const }
    } else {
      assertReadable(xfdfPath)
    }
    const stem = path.basename(r.path).replace(/\.pdf$/i, '')
    const outputPath = await pickSeparateSavePath({
      dialog,
      hiddenDevTest,
      sourcePath: r.path,
      title: 'Save PDF copy with imported XFDF comments',
      defaultName: `${stem} (xfdf-imported).pdf`,
      filterName: 'PDF files',
      extensions: ['pdf'],
      allowOutput
    })
    if (!outputPath) return { cancelled: true as const }
    assertWritable(outputPath)
    const res = await runEngine({
      cmd: 'import_xfdf',
      path: r.path,
      xfdf_path: xfdfPath,
      output_path: outputPath,
      ...(typeof r.strict === 'boolean' ? { strict: r.strict } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'XFDF import failed.')
    if (allowInput) allowInput(outputPath)
    return { cancelled: false as const, result: res.result }
  })

  ipcMain.handle('comments:set_status', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string' || typeof r.output_path !== 'string') {
      throw new Error('Provide source and output PDF paths.')
    }
    assertReadable(r.path)
    assertWritable(r.output_path)
    const res = await runEngine({
      cmd: 'set_comment_status_copy',
      path: r.path,
      output_path: r.output_path,
      actor_kind: 'human',
      ...(typeof r.page_index === 'number' ? { page_index: r.page_index } : {}),
      ...(typeof r.parent_id === 'string' ? { parent_id: r.parent_id } : {}),
      ...(typeof r.parent_name === 'string' ? { parent_name: r.parent_name } : {}),
      ...(typeof r.status === 'string' ? { status: r.status } : {}),
      ...(typeof r.author === 'string' ? { author: r.author } : {}),
      ...(typeof r.contents === 'string' ? { contents: r.contents } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'Failed to set comment review status.')
    return res.result
  })

  ipcMain.handle('comments:export_xfdf', async (event, req: unknown) => {
    assertTrusted(event)
    const r = req as Record<string, unknown>
    if (!r || typeof r.path !== 'string') throw new Error('Provide a source PDF path.')
    assertReadable(r.path)
    const outPath = typeof r.output_path === 'string' && r.output_path ? r.output_path : undefined
    if (outPath) assertWritable(outPath)
    const res = await runEngine({
      cmd: 'export_xfdf',
      path: r.path,
      ...(outPath ? { output_path: outPath } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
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
    const xfdfPath = typeof r.xfdf_path === 'string' && r.xfdf_path ? r.xfdf_path : undefined
    if (xfdfPath) assertReadable(xfdfPath)
    assertWritable(r.output_path)
    const res = await runEngine({
      cmd: 'import_xfdf',
      path: r.path,
      output_path: r.output_path,
      ...(xfdfPath ? { xfdf_path: xfdfPath } : {}),
      ...(typeof r.xfdf_xml === 'string' ? { xfdf_xml: r.xfdf_xml } : {}),
      ...(typeof r.strict === 'boolean' ? { strict: r.strict } : {}),
      ...(typeof r.expected_sha256 === 'string' ? { expected_sha256: r.expected_sha256 } : {})
    })
    if (!res.ok) throw new Error(res.error ?? 'XFDF import failed.')
    return res.result
  })
}
