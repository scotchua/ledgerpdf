import { createHash } from 'node:crypto'
import { statSync } from 'node:fs'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import {
  assertLiveEndpointUnchanged,
  assertNoActiveLiveEndpoint,
  cleanupEditCopyStage,
  createEditCopyStage,
  publishEditCopyStage,
  sha256FileSync
} from './edit-copy-file'
import { runEngine } from './engine'

export interface NativeEditorMcpDeps {
  registerTool: McpServer['registerTool']
  sourcePath: (requested: string) => string
  assetPath: (requested: string, purpose: string) => string
  outputPath: (requested: string, source: string) => string
  live: () => boolean
}

const pdfPathSchema = z.string().min(1).max(4096)
const shaSchema = z.string().regex(/^[0-9a-f]{64}$/i, 'Expected 64-character hex SHA-256')
const previewIdSchema = z.string().regex(/^[0-9a-f]{16,64}$/i, 'Expected valid previewId')
const pageNumberSchema = z.number().int().min(1).max(50_000)

const rectTupleSchema = z.tuple([z.number(), z.number(), z.number(), z.number()])
const rgbTupleSchema = z.tuple([
  z.number().min(0).max(1),
  z.number().min(0).max(1),
  z.number().min(0).max(1)
])

const paragraphOpSchema = z.discriminatedUnion('kind', [
  z.object({
    kind: z.literal('replace_paragraph'),
    paragraphId: z.string().min(1).max(256),
    text: z.string().max(100_000),
    alignment: z.enum(['left', 'right', 'center', 'justify']).optional(),
    leadingPt: z.number().positive().max(200).optional(),
    approvedSubstitution: z.string().max(256).optional(),
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('insert_in_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    text: z.string().max(100_000),
    approvedSubstitution: z.string().max(256).optional(),
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('delete_in_paragraph'),
    paragraphId: z.string().min(1).max(256),
    startOffset: z.number().int().min(0).max(100_000),
    endOffset: z.number().int().min(0).max(100_000),
    approvedSubstitution: z.string().max(256).optional(),
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('split_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    approvedSubstitution: z.string().max(256).optional()
  }),
  z.object({
    kind: z.literal('join_paragraphs'),
    firstParagraphId: z.string().min(1).max(256),
    secondParagraphId: z.string().min(1).max(256),
    approvedSubstitution: z.string().max(256).optional()
  })
])

const textBoxSpecSchema = z.object({
  bbox: rectTupleSchema.optional(),
  xPt: z.number().optional(),
  yPt: z.number().optional(),
  widthPt: z.number().positive().optional(),
  heightPt: z.number().positive().optional(),
  text: z.string().min(1).max(100_000),
  fontFamily: z.string().min(1).max(200).optional(),
  fontSizePt: z.number().min(4).max(288).optional(),
  bold: z.boolean().optional(),
  italic: z.boolean().optional(),
  underline: z.boolean().optional(),
  strikethrough: z.boolean().optional(),
  colorRgb: rgbTupleSchema.optional(),
  alpha: z.number().min(0.05).max(1).optional(),
  alignment: z.enum(['left', 'right', 'center', 'justify']).optional(),
  lineSpacing: z.number().min(0.8).max(3).optional(),
  paragraphSpacingPt: z.number().min(0).max(72).optional(),
  indentPt: z.number().min(0).max(180).optional(),
  listStyle: z.enum(['none', 'bullet', 'numbered']).optional(),
  tabStopsPt: z.array(z.number().positive()).max(32).optional(),
  rotationDeg: z.number().min(-360).max(360).optional()
})

const textBoxOpSchema = z.discriminatedUnion('kind', [
  z.object({
    kind: z.literal('insert_textbox'),
    spec: textBoxSpecSchema,
    role: z.enum(['P', 'H1', 'H2', 'H3', 'Span']).optional(),
    readingOrderIndex: z.number().int().min(0).max(50_000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('update_textbox'),
    objectId: z.string().min(1).max(256),
    patch: textBoxSpecSchema.partial(),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('duplicate_textbox'),
    objectId: z.string().min(1).max(256),
    dxPt: z.number().min(-2000).max(2000).optional(),
    dyPt: z.number().min(-2000).max(2000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('delete_textbox'),
    objectId: z.string().min(1).max(256)
  })
])

const objectOpSchema = z.discriminatedUnion('kind', [
  z.object({
    kind: z.literal('insert_image'),
    imagePath: pdfPathSchema,
    bbox: rectTupleSchema.optional(),
    xPt: z.number().optional(),
    yPt: z.number().optional(),
    widthPt: z.number().positive().optional(),
    heightPt: z.number().positive().optional(),
    keepAspectRatio: z.boolean().optional(),
    crop: rectTupleSchema.optional(),
    rotationDeg: z.number().min(-360).max(360).optional(),
    flipH: z.boolean().optional(),
    flipV: z.boolean().optional(),
    alpha: z.number().min(0.05).max(1).optional(),
    altText: z.string().max(2000).optional(),
    readingOrderIndex: z.number().int().min(0).max(50_000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('transform_image'),
    objectId: z.string().min(1).max(256),
    patch: z.object({
      bbox: rectTupleSchema.optional(),
      crop: rectTupleSchema.optional(),
      rotationDeg: z.number().min(-360).max(360).optional(),
      flipH: z.boolean().optional(),
      flipV: z.boolean().optional(),
      alpha: z.number().min(0.05).max(1).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('insert_vector'),
    spec: z.object({
      shape: z.enum(['rectangle', 'rounded_rectangle', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'path']),
      bbox: rectTupleSchema.optional(),
      points: z.array(z.tuple([z.number(), z.number()])).max(500).optional(),
      strokeRgb: rgbTupleSchema.optional(),
      fillRgb: rgbTupleSchema.optional(),
      strokeWidthPt: z.number().min(0.1).max(72).optional(),
      lineWidth: z.number().min(0.1).max(72).optional(),
      alpha: z.number().min(0.05).max(1).optional(),
      rotationDeg: z.number().min(-360).max(360).optional(),
      cornerRadiusPt: z.number().min(0).max(100).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('align_objects'),
    objectIds: z.array(z.string().min(1).max(256)).min(2).max(100),
    alignment: z.enum(['left', 'center', 'right', 'top', 'middle', 'bottom'])
  }),
  z.object({
    kind: z.literal('distribute_objects'),
    objectIds: z.array(z.string().min(1).max(256)).min(3).max(100),
    axis: z.enum(['horizontal', 'vertical'])
  }),
  z.object({
    kind: z.literal('reorder_object'),
    objectId: z.string().min(1).max(256),
    action: z.enum(['bring_to_front', 'send_to_back', 'bring_forward', 'send_backward'])
  }),
  z.object({
    kind: z.literal('duplicate_object'),
    objectId: z.string().min(1).max(256),
    dxPt: z.number().min(-2000).max(2000).optional(),
    dyPt: z.number().min(-2000).max(2000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.object({
    kind: z.literal('delete_object'),
    objectId: z.string().min(1).max(256)
  })
])

function okText(payload: unknown) {
  return { content: [{ type: 'text' as const, text: JSON.stringify({ ok: true, result: payload }, null, 2) }] }
}

function failText(message: string) {
  return { isError: true, content: [{ type: 'text' as const, text: JSON.stringify({ ok: false, error: message }) }] }
}

function safeErrorMessage(error: unknown): string {
  const msg = String((error as Error)?.message ?? error ?? 'Unknown error')
  return msg.split('\n')[0].slice(0, 400)
}

function stripImages(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object') return {}
  const out: Record<string, unknown> = {}
  for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
    if (key === 'beforePngDataUrl' || key === 'afterPngDataUrl' || key === 'diffPngDataUrl' || key === 'imageDataUrl') {
      continue
    }
    if (key === 'page' && val && typeof val === 'object') {
      const pageCopy: Record<string, unknown> = {}
      for (const [pk, pv] of Object.entries(val as Record<string, unknown>)) {
        if (pk === 'imageDataUrl') continue
        pageCopy[pk] = pv
      }
      out[key] = pageCopy
      continue
    }
    out[key] = val
  }
  return out
}

export function computeApprovalBinding(expectedSha256: string, previewId: string, canonicalOutputPath: string): string {
  return createHash('sha256')
    .update(`${expectedSha256.toLowerCase()}:${previewId}:${canonicalOutputPath}`, 'utf8')
    .digest('hex')
}

function sameIdentity(file: string, dev: number, ino: number): boolean {
  const info = statSync(file)
  return info.dev === dev && info.ino === ino
}

export function registerNativeEditorTools({
  registerTool,
  sourcePath,
  assetPath,
  outputPath,
  live
}: NativeEditorMcpDeps): void {
  const LIVE_REFUSAL = 'Native PDF editing is unavailable while live desktop binder access is active.'

  async function runValidatedPreview(
    requestedPath: string,
    pageNumber: number,
    expectedSha256: string,
    operations: Array<Record<string, unknown>>
  ) {
    const source = sourcePath(requestedPath)
    const expected = expectedSha256.toLowerCase()
    const info = statSync(source)
    if (sha256FileSync(source) !== expected) {
      throw new Error('Source PDF changed since inspection. Inspect again before previewing.')
    }
    const res = await runEngine({
      cmd: 'native_edit_preview',
      path: source,
      expectedSha256: expected,
      pageIndex: pageNumber - 1,
      operations
    })
    if (!res.ok) throw new Error(res.error || 'Native preview failed')
    if (sourcePath(requestedPath) !== source || !sameIdentity(source, info.dev, info.ino) || sha256FileSync(source) !== expected) {
      throw new Error('Source PDF changed during preview. Inspect again.')
    }
    return stripImages(res.result)
  }

  async function runConfirmedApply(opts: {
    requestedPath: string
    pageNumber: number
    expectedSha256: string
    previewId: string
    requestedOutput: string
    userApproved: boolean
    approvalBinding: string
    operations: Array<Record<string, unknown>>
  }) {
    if (live()) throw new Error(LIVE_REFUSAL)
    if (opts.userApproved !== true) {
      throw new Error('Explicit user approval (userApproved=true) bound to this exact edit is required.')
    }
    const source = sourcePath(opts.requestedPath)
    const destination = outputPath(opts.requestedOutput, source)
    const expected = opts.expectedSha256.toLowerCase()
    const expectedBinding = computeApprovalBinding(expected, opts.previewId, destination)
    if (opts.approvalBinding.toLowerCase() !== expectedBinding) {
      throw new Error(
        'approvalBinding mismatch: confirmation must bind expectedSha256, previewId, and exact canonical output path.'
      )
    }
    const sourceInfo = statSync(source)
    if (sha256FileSync(source) !== expected) {
      throw new Error('Source PDF changed since preview. Run preview again.')
    }

    await assertNoActiveLiveEndpoint()
    const stage = createEditCopyStage(destination)
    let result: Record<string, unknown>
    let cleaned = false
    try {
      const res = await runEngine({
        cmd: 'native_edit_apply',
        path: source,
        expectedSha256: expected,
        pageIndex: opts.pageNumber - 1,
        operations: opts.operations,
        previewId: opts.previewId,
        output: stage.file,
        actor: 'agent'
      })
      if (!res.ok) throw new Error(res.error || 'Native apply failed')
      result = stripImages(res.result)
      const outputSha256 = String(result.outputSha256 ?? '')
      if (!/^[0-9a-f]{64}$/i.test(outputSha256)) {
        throw new Error('Engine returned invalid output digest')
      }
      if (String(result.previewId ?? '') !== opts.previewId || String(result.sha256 ?? '').toLowerCase() !== expected) {
        throw new Error('Engine preview or source digest mismatch')
      }
      const liveSnapshot = await assertNoActiveLiveEndpoint()
      publishEditCopyStage(stage, destination, outputSha256, () => {
        if (live()) throw new Error(LIVE_REFUSAL)
        const current = sourcePath(opts.requestedPath)
        if (current !== source || !sameIdentity(source, sourceInfo.dev, sourceInfo.ino) || sha256FileSync(source) !== expected) {
          throw new Error('Source PDF changed while publishing edited copy. Preview again.')
        }
        if (outputPath(opts.requestedOutput, source) !== destination) {
          throw new Error('Destination path changed while publishing edited copy.')
        }
        assertLiveEndpointUnchanged(liveSnapshot)
      })
    } finally {
      cleaned = cleanupEditCopyStage(stage)
    }
    return {
      ...result,
      output: destination,
      cleanupComplete: cleaned
    }
  }

  registerTool(
    'pdf_inspect_editable_content',
    {
      title: 'Inspect native editable content on a PDF page',
      description:
        'Inspect native paragraphs, lines, text runs, images, vector shapes, annotations, and page geometry on a 1-based page of a PDF in an approved folder. Returns source SHA-256 and persistent object IDs without mutating any file or returning raster page images.',
      inputSchema: {
        path: pdfPathSchema.describe('Existing PDF path in an approved folder'),
        pageNumber: pageNumberSchema.describe('1-based page number'),
        expectedSha256: shaSchema.optional().describe('Optional source SHA-256 to reject stale revisions')
      }
    },
    async ({ path: p, pageNumber, expectedSha256 }) => {
      try {
        const source = sourcePath(p)
        const res = await runEngine({
          cmd: 'native_edit_inspect',
          path: source,
          pageIndex: pageNumber - 1,
          ...(expectedSha256 ? { expectedSha256: expectedSha256.toLowerCase() } : {}),
          includePageImage: false
        })
        if (!res.ok) return failText(res.error || 'Inspect failed')
        return okText(stripImages(res.result))
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_inspect_fonts',
    {
      title: 'Inspect embedded fonts and extension eligibility on a PDF page',
      description:
        'Inspect embedded fonts, subsets, encodings, OS/2 embedding permissions, verified matching local font resources, and substitution requirements on a 1-based PDF page.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema.optional()
      }
    },
    async ({ path: p, pageNumber, expectedSha256 }) => {
      try {
        const source = sourcePath(p)
        const res = await runEngine({
          cmd: 'native_edit_inspect_fonts',
          path: source,
          pageIndex: pageNumber - 1,
          ...(expectedSha256 ? { expectedSha256: expectedSha256.toLowerCase() } : {})
        })
        if (!res.ok) return failText(res.error || 'Font inspect failed')
        return okText(stripImages(res.result))
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_inspect_accessibility_structure',
    {
      title: 'Inspect PDF structure tree and accessibility metadata',
      description:
        'Inspect PDF structure tree, ParentTree, MCID mapping, reading order, alt-text status, and before/after validation diagnostics without modifying the file.',
      inputSchema: {
        path: pdfPathSchema,
        expectedSha256: shaSchema.optional()
      }
    },
    async ({ path: p, expectedSha256 }) => {
      try {
        const source = sourcePath(p)
        const res = await runEngine({
          cmd: 'native_edit_inspect_accessibility',
          path: source,
          ...(expectedSha256 ? { expectedSha256: expectedSha256.toLowerCase() } : {})
        })
        if (!res.ok) return failText(res.error || 'Accessibility inspect failed')
        return okText(stripImages(res.result))
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_preview_paragraph_edit',
    {
      title: 'Preview native paragraph edit or reflow',
      description:
        'Preview replacing, inserting into, deleting inside, splitting, or joining native PDF paragraphs on a 1-based page. Checks font support, overlap, overflow, and accounting evidence impact without writing any file. Returns previewId for user confirmation.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        operation: paragraphOpSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation }) => {
      try {
        const preview = await runValidatedPreview(p, pageNumber, expectedSha256, [operation])
        return okText(preview)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_apply_paragraph_edit',
    {
      title: 'Apply confirmed paragraph edit to a new PDF copy',
      description:
        'Write a confirmed paragraph edit to a new absent PDF path in an approved folder. Requires matching expectedSha256, previewId, explicit userApproved=true, and approvalBinding=sha256(expectedSha256+":"+previewId+":"+canonicalOutputPath). Never overwrites existing files or mutates the source.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        previewId: previewIdSchema,
        operation: paragraphOpSchema,
        output: pdfPathSchema,
        userApproved: z.boolean(),
        approvalBinding: shaSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, previewId, operation, output, userApproved, approvalBinding }) => {
      try {
        const applied = await runConfirmedApply({
          requestedPath: p,
          pageNumber,
          expectedSha256,
          previewId,
          requestedOutput: output,
          userApproved,
          approvalBinding,
          operations: [operation]
        })
        return okText(applied)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_preview_insert_text_box',
    {
      title: 'Preview inserting, updating, duplicating, or removing a text box',
      description:
        'Preview inserting a formatted editable text box (or updating/duplicating/deleting one) on a 1-based PDF page without mutating any file. Returns previewId and overlap/evidence diagnostics.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        operation: textBoxOpSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation }) => {
      try {
        const preview = await runValidatedPreview(p, pageNumber, expectedSha256, [operation])
        return okText(preview)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_apply_insert_text_box',
    {
      title: 'Apply confirmed text box operation to a new PDF copy',
      description:
        'Write a confirmed editable text box insertion/update/duplicate/deletion to a new absent PDF path in an approved folder. Requires userApproved=true and exact approvalBinding=sha256(expectedSha256+":"+previewId+":"+canonicalOutputPath).',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        previewId: previewIdSchema,
        operation: textBoxOpSchema,
        output: pdfPathSchema,
        userApproved: z.boolean(),
        approvalBinding: shaSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, previewId, operation, output, userApproved, approvalBinding }) => {
      try {
        const applied = await runConfirmedApply({
          requestedPath: p,
          pageNumber,
          expectedSha256,
          previewId,
          requestedOutput: output,
          userApproved,
          approvalBinding,
          operations: [operation]
        })
        return okText(applied)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  function sanitizeObjectOp(op: z.infer<typeof objectOpSchema>): Record<string, unknown> {
    if (op.kind === 'insert_image') {
      const resolvedImage = assetPath(op.imagePath, 'embedding an image into a PDF copy')
      return { ...op, imagePath: resolvedImage }
    }
    return { ...op }
  }

  registerTool(
    'pdf_preview_insert_object',
    {
      title: 'Preview inserting or manipulating an image or vector object',
      description:
        'Preview inserting a PNG/JPEG image (from an approved folder) or vector shape, or transforming, aligning, distributing, reordering, duplicating, or deleting an existing object without modifying any file.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        operation: objectOpSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation }) => {
      try {
        const sanitized = sanitizeObjectOp(operation)
        const preview = await runValidatedPreview(p, pageNumber, expectedSha256, [sanitized])
        return okText(preview)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_apply_insert_object',
    {
      title: 'Apply confirmed image or vector object edit to a new PDF copy',
      description:
        'Write a confirmed image/vector insertion or object edit to a new absent PDF path in an approved folder. Requires userApproved=true and exact approvalBinding=sha256(expectedSha256+":"+previewId+":"+canonicalOutputPath).',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        previewId: previewIdSchema,
        operation: objectOpSchema,
        output: pdfPathSchema,
        userApproved: z.boolean(),
        approvalBinding: shaSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, previewId, operation, output, userApproved, approvalBinding }) => {
      try {
        const sanitized = sanitizeObjectOp(operation)
        const applied = await runConfirmedApply({
          requestedPath: p,
          pageNumber,
          expectedSha256,
          previewId,
          requestedOutput: output,
          userApproved,
          approvalBinding,
          operations: [sanitized]
        })
        return okText(applied)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_compare_edited_copy',
    {
      title: 'Compare an edited PDF copy with its source page',
      description:
        'Compare an edited PDF copy against a source PDF on a 1-based page. Returns pixel change counts, before/after text summaries, provenance metadata, and retained-history disclosure without changing any files.',
      inputSchema: {
        sourcePath: pdfPathSchema,
        editedPath: pdfPathSchema,
        pageNumber: pageNumberSchema
      }
    },
    async ({ sourcePath: srcReq, editedPath: dstReq, pageNumber }) => {
      try {
        const source = sourcePath(srcReq)
        const edited = sourcePath(dstReq)
        const res = await runEngine({
          cmd: 'native_edit_compare',
          sourcePath: source,
          editedPath: edited,
          pageIndex: pageNumber - 1
        })
        if (!res.ok) return failText(res.error || 'Compare failed')
        return okText(stripImages(res.result))
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )
}
