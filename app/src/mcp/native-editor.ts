import { createHash } from 'node:crypto'
import { readFileSync, statSync } from 'node:fs'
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
const previewIdSchema = z
  .string()
  .regex(/^[0-9a-f]{16,64}$/i, 'Expected valid previewId')
  .transform((v) => v.toLowerCase())
const pageNumberSchema = z.number().int().min(1).max(50_000)

const rectTupleSchema = z
  .tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()])
  .refine(([l, t, r, b]) => l < r && t < b, 'Bounding box must have left < right and top < bottom')
const cropTupleSchema = z
  .tuple([
    z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1),
    z.number().finite().min(0).max(1)
  ])
  .refine(([l, t, r, b]) => l < r && t < b, 'Crop box must have left < right and top < bottom')
const rgbTupleSchema = z.tuple([
  z.number().finite().min(0).max(1),
  z.number().finite().min(0).max(1),
  z.number().finite().min(0).max(1)
])

const paragraphOpSchema = z.discriminatedUnion('kind', [
  z.strictObject({
    kind: z.literal('replace_paragraph'),
    paragraphId: z.string().min(1).max(256),
    text: z.string().max(100_000),
    alignment: z.enum(['left', 'right', 'center', 'justify']).optional(),
    leadingPt: z.number().finite().positive().max(200).optional(),
    approvedSubstitution: z.string().max(256).optional(),
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('insert_in_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    text: z.string().max(100_000),
    approvedSubstitution: z.string().max(256).optional(),
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z
    .strictObject({
      kind: z.literal('delete_in_paragraph'),
      paragraphId: z.string().min(1).max(256),
      startOffset: z.number().int().min(0).max(100_000),
      endOffset: z.number().int().min(0).max(100_000),
      approvedSubstitution: z.string().max(256).optional(),
      allowExpandIntoClearSpace: z.boolean().optional()
    })
    .refine((v) => v.startOffset <= v.endOffset, 'startOffset must be <= endOffset'),
  z.strictObject({
    kind: z.literal('split_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    approvedSubstitution: z.string().max(256).optional()
  }),
  z.strictObject({
    kind: z.literal('join_paragraphs'),
    firstParagraphId: z.string().min(1).max(256),
    secondParagraphId: z.string().min(1).max(256),
    approvedSubstitution: z.string().max(256).optional()
  })
])

const textBoxSpecShape = {
  bbox: rectTupleSchema.optional(),
  xPt: z.number().finite().optional(),
  yPt: z.number().finite().optional(),
  widthPt: z.number().finite().positive().optional(),
  heightPt: z.number().finite().positive().optional(),
  text: z.string().min(1).max(100_000),
  fontFamily: z.string().min(1).max(200).optional(),
  fontSizePt: z.number().finite().min(4).max(288).optional(),
  bold: z.boolean().optional(),
  italic: z.boolean().optional(),
  underline: z.boolean().optional(),
  strikethrough: z.boolean().optional(),
  colorRgb: rgbTupleSchema.optional(),
  alpha: z.number().finite().min(0.05).max(1).optional(),
  alignment: z.enum(['left', 'right', 'center', 'justify']).optional(),
  lineSpacing: z.number().finite().min(0.8).max(3).optional(),
  paragraphSpacingPt: z.number().finite().min(0).max(72).optional(),
  indentPt: z.number().finite().min(0).max(180).optional(),
  listStyle: z.enum(['none', 'bullet', 'numbered']).optional(),
  tabStopsPt: z.array(z.number().finite().positive()).max(32).optional(),
  rotationDeg: z.number().finite().min(-360).max(360).optional()
}

const textBoxSpecSchema = z
  .strictObject(textBoxSpecShape)
  .refine(
    (s) => !(s.bbox !== undefined && (s.xPt !== undefined || s.yPt !== undefined || s.widthPt !== undefined || s.heightPt !== undefined)),
    'Specify either bbox or xPt/yPt/widthPt/heightPt, not both'
  )

const textBoxPatchSchema = z
  .strictObject({
    bbox: rectTupleSchema.optional(),
    xPt: z.number().finite().optional(),
    yPt: z.number().finite().optional(),
    widthPt: z.number().finite().positive().optional(),
    heightPt: z.number().finite().positive().optional(),
    text: z.string().min(1).max(100_000).optional(),
    fontFamily: z.string().min(1).max(200).optional(),
    fontSizePt: z.number().finite().min(4).max(288).optional(),
    bold: z.boolean().optional(),
    italic: z.boolean().optional(),
    underline: z.boolean().optional(),
    strikethrough: z.boolean().optional(),
    colorRgb: rgbTupleSchema.optional(),
    alpha: z.number().finite().min(0.05).max(1).optional(),
    alignment: z.enum(['left', 'right', 'center', 'justify']).optional(),
    lineSpacing: z.number().finite().min(0.8).max(3).optional(),
    paragraphSpacingPt: z.number().finite().min(0).max(72).optional(),
    indentPt: z.number().finite().min(0).max(180).optional(),
    listStyle: z.enum(['none', 'bullet', 'numbered']).optional(),
    tabStopsPt: z.array(z.number().finite().positive()).max(32).optional(),
    rotationDeg: z.number().finite().min(-360).max(360).optional()
  })
  .refine(
    (s) => !(s.bbox !== undefined && (s.xPt !== undefined || s.yPt !== undefined || s.widthPt !== undefined || s.heightPt !== undefined)),
    'Specify either bbox or xPt/yPt/widthPt/heightPt, not both'
  )

const textBoxOpSchema = z.discriminatedUnion('kind', [
  z.strictObject({
    kind: z.literal('insert_textbox'),
    spec: textBoxSpecSchema,
    role: z.enum(['P', 'H1', 'H2', 'H3', 'Span']).optional(),
    readingOrderIndex: z.number().int().min(0).max(50_000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('update_textbox'),
    objectId: z.string().min(1).max(256),
    patch: textBoxPatchSchema,
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('duplicate_textbox'),
    objectId: z.string().min(1).max(256),
    dxPt: z.number().finite().min(-2000).max(2000).optional(),
    dyPt: z.number().finite().min(-2000).max(2000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('delete_textbox'),
    objectId: z.string().min(1).max(256)
  })
])

const objectOpSchema = z.discriminatedUnion('kind', [
  z
    .strictObject({
      kind: z.literal('insert_image'),
      imagePath: pdfPathSchema,
      bbox: rectTupleSchema.optional(),
      xPt: z.number().finite().optional(),
      yPt: z.number().finite().optional(),
      widthPt: z.number().finite().positive().optional(),
      heightPt: z.number().finite().positive().optional(),
      keepAspectRatio: z.boolean().optional(),
      crop: cropTupleSchema.optional(),
      rotationDeg: z.number().finite().min(-360).max(360).optional(),
      flipH: z.boolean().optional(),
      flipV: z.boolean().optional(),
      alpha: z.number().finite().min(0.05).max(1).optional(),
      altText: z.string().max(2000).optional(),
      readingOrderIndex: z.number().int().min(0).max(50_000).optional(),
      refuseOverlap: z.boolean().optional()
    })
    .refine(
      (s) => !(s.bbox !== undefined && (s.xPt !== undefined || s.yPt !== undefined || s.widthPt !== undefined || s.heightPt !== undefined)),
      'Specify either bbox or xPt/yPt/widthPt/heightPt, not both'
    ),
  z.strictObject({
    kind: z.literal('transform_image'),
    objectId: z.string().min(1).max(256),
    patch: z.strictObject({
      bbox: rectTupleSchema.optional(),
      crop: cropTupleSchema.optional(),
      rotationDeg: z.number().finite().min(-360).max(360).optional(),
      flipH: z.boolean().optional(),
      flipV: z.boolean().optional(),
      alpha: z.number().finite().min(0.05).max(1).optional(),
      altText: z.string().max(2000).optional()
    }),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('insert_vector'),
    spec: z
      .strictObject({
        shape: z.enum(['rectangle', 'rounded_rectangle', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'path']),
        bbox: rectTupleSchema.optional(),
        x1Pt: z.number().finite().optional(),
        y1Pt: z.number().finite().optional(),
        x2Pt: z.number().finite().optional(),
        y2Pt: z.number().finite().optional(),
        points: z.array(z.tuple([z.number().finite(), z.number().finite()])).max(500).optional(),
        strokeRgb: rgbTupleSchema.optional(),
        fillRgb: rgbTupleSchema.optional(),
        strokeWidthPt: z.number().finite().min(0.1).max(72).optional(),
        lineWidth: z.number().finite().min(0.1).max(72).optional(),
        alpha: z.number().finite().min(0.05).max(1).optional(),
        rotationDeg: z.number().finite().min(-360).max(360).optional(),
        cornerRadiusPt: z.number().finite().min(0).max(100).optional()
      })
      .refine((s) => !(s.strokeWidthPt !== undefined && s.lineWidth !== undefined && s.strokeWidthPt !== s.lineWidth), 'strokeWidthPt and lineWidth conflict'),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('align_objects'),
    objectIds: z.array(z.string().min(1).max(256)).min(2).max(100),
    alignment: z.enum(['left', 'center', 'right', 'top', 'middle', 'bottom'])
  }),
  z.strictObject({
    kind: z.literal('distribute_objects'),
    objectIds: z.array(z.string().min(1).max(256)).min(3).max(100),
    axis: z.enum(['horizontal', 'vertical'])
  }),
  z.strictObject({
    kind: z.literal('reorder_object'),
    objectId: z.string().min(1).max(256),
    action: z.enum(['bring_to_front', 'send_to_back', 'bring_forward', 'send_backward'])
  }),
  z.strictObject({
    kind: z.literal('duplicate_object'),
    objectId: z.string().min(1).max(256),
    dxPt: z.number().finite().min(-2000).max(2000).optional(),
    dyPt: z.number().finite().min(-2000).max(2000).optional(),
    refuseOverlap: z.boolean().optional()
  }),
  z.strictObject({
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

function stripImagesValue(val: unknown): unknown {
  if (typeof val === 'string') {
    if (/^data:image\/(png|jpe?g|webp);base64,/i.test(val)) return undefined
    return val
  }
  if (Array.isArray(val)) {
    return val.map((item) => stripImagesValue(item)).filter((item) => item !== undefined)
  }
  if (!val || typeof val !== 'object') return val
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(val as Record<string, unknown>)) {
    if (k === 'beforePngDataUrl' || k === 'afterPngDataUrl' || k === 'diffPngDataUrl' || k === 'imageDataUrl' || k === 'imageBase64') {
      continue
    }
    const cleaned = stripImagesValue(v)
    if (cleaned !== undefined) out[k] = cleaned
  }
  return out
}

function stripImages(value: unknown): Record<string, unknown> {
  const cleaned = stripImagesValue(value)
  return cleaned && typeof cleaned === 'object' && !Array.isArray(cleaned) ? (cleaned as Record<string, unknown>) : {}
}

export function computeApprovalBinding(expectedSha256: string, previewId: string, canonicalOutputPath: string): string {
  return createHash('sha256')
    .update(`${expectedSha256.toLowerCase()}:${previewId.toLowerCase()}:${canonicalOutputPath}`, 'utf8')
    .digest('hex')
}

function sameIdentity(file: string, dev: number, ino: number): boolean {
  const info = statSync(file)
  return info.dev === dev && info.ino === ino
}

const MAX_MCP_IMAGE_BYTES = 16 * 1024 * 1024

interface PreviewRecord {
  previewId: string
  expectedSha256: string
  pageNumber: number
  editedSha256: string
  imageSha256s: string[]
  used: boolean
}

export function registerNativeEditorTools({
  registerTool,
  sourcePath,
  assetPath,
  outputPath,
  live
}: NativeEditorMcpDeps): void {
  const LIVE_REFUSAL = 'Native PDF editing is unavailable while live desktop binder access is active.'
  const issuedPreviews = new Map<string, PreviewRecord>()

  async function runValidatedPreview(
    requestedPath: string,
    pageNumber: number,
    expectedSha256: string,
    operations: Array<Record<string, unknown>>,
    acknowledgeEvidenceImpact = false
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
      operations,
      ...(acknowledgeEvidenceImpact ? { acknowledgeEvidenceImpact: true } : {})
    })
    if (!res.ok || !res.result || typeof res.result !== 'object') {
      throw new Error(res.error || 'Native preview failed')
    }
    const cleaned = stripImages(res.result)
    const previewId = String(cleaned.previewId ?? '').toLowerCase()
    const resultSha = String(cleaned.sha256 ?? '').toLowerCase()
    const editedSha256 = String(cleaned.editedSha256 ?? '').toLowerCase()
    if (!/^[0-9a-f]{16,64}$/.test(previewId) || resultSha !== expected) {
      throw new Error('Engine returned invalid preview metadata or mismatched source digest.')
    }
    if (sourcePath(requestedPath) !== source || !sameIdentity(source, info.dev, info.ino) || sha256FileSync(source) !== expected) {
      throw new Error('Source PDF changed during preview. Inspect again.')
    }
    const imgShas = operations
      .map((op) => (typeof op.imageSha256 === 'string' ? op.imageSha256.toLowerCase() : ''))
      .filter(Boolean)
    issuedPreviews.set(previewId, {
      previewId,
      expectedSha256: expected,
      pageNumber,
      editedSha256,
      imageSha256s: imgShas,
      used: false
    })
    return { ...cleaned, previewId, sourceCanonicalDir: source }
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
    acknowledgeEvidenceImpact?: boolean
  }) {
    if (live()) throw new Error(LIVE_REFUSAL)
    if (opts.userApproved !== true) {
      throw new Error('Caller-asserted confirmation (userApproved=true) and exact approvalBinding are required.')
    }
    const source = sourcePath(opts.requestedPath)
    const destination = outputPath(opts.requestedOutput, source)
    const expected = opts.expectedSha256.toLowerCase()
    const previewId = opts.previewId.toLowerCase()
    const expectedBinding = computeApprovalBinding(expected, previewId, destination)
    if (opts.approvalBinding.toLowerCase() !== expectedBinding) {
      throw new Error(
        'approvalBinding mismatch: confirmation must bind expectedSha256, previewId, and exact canonical output path.'
      )
    }
    const prevRec = issuedPreviews.get(previewId)
    if (prevRec) {
      if (prevRec.used) {
        throw new Error('PREVIEW_ALREADY_USED: This previewId has already been committed; generate a fresh preview.')
      }
      if (prevRec.expectedSha256 !== expected || prevRec.pageNumber !== opts.pageNumber) {
        throw new Error('PREVIEW_MISMATCH: Preview record does not match expected source digest or page number.')
      }
      const curImgShas = opts.operations
        .map((op) => (typeof op.imageSha256 === 'string' ? op.imageSha256.toLowerCase() : ''))
        .filter(Boolean)
      if (
        curImgShas.length !== prevRec.imageSha256s.length ||
        curImgShas.some((h, i) => h !== prevRec.imageSha256s[i])
      ) {
        throw new Error('IMAGE_CHANGED: Selected image file changed on disk since preview. Preview again.')
      }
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
        previewId,
        output: stage.file,
        actor: 'agent',
        ...(prevRec?.editedSha256 ? { expectedEditedSha256: prevRec.editedSha256 } : {}),
        ...(opts.acknowledgeEvidenceImpact ? { acknowledgeEvidenceImpact: true } : {})
      })
      if (!res.ok) throw new Error(res.error || 'Native apply failed')
      result = stripImages(res.result)
      const outputSha256 = String(result.outputSha256 ?? '')
      if (!/^[0-9a-f]{64}$/i.test(outputSha256)) {
        throw new Error('Engine returned invalid output digest')
      }
      if (String(result.previewId ?? '').toLowerCase() !== previewId || String(result.sha256 ?? '').toLowerCase() !== expected) {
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
      if (prevRec) prevRec.used = true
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
        'Inspect native paragraphs, lines, text runs, images, vector shapes, annotations, and page geometry on a 1-based page of a PDF in an approved folder. Returns source SHA-256 and persistent object IDs without mutating any file or returning raster page images. If OCR is also needed, make a searchable copy of an eligible original with searchable_copy_preview and searchable_copy_apply before editing, then use that saved copy here.',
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
        operation: paragraphOpSchema,
        acknowledgeEvidenceImpact: z.boolean().optional()
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation, acknowledgeEvidenceImpact }) => {
      try {
        const preview = await runValidatedPreview(p, pageNumber, expectedSha256, [operation], Boolean(acknowledgeEvidenceImpact))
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
        'Write a confirmed paragraph edit to a new absent PDF path in an approved folder. Binds apply to expectedSha256, previewId, exact operations, and canonicalOutputPath via approvalBinding=sha256(expectedSha256+":"+previewId+":"+canonicalOutputPath); userApproved is caller-asserted (host tool-approval UI governs human confirmation). Never overwrites existing files or mutates the source.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        previewId: previewIdSchema,
        operation: paragraphOpSchema,
        output: pdfPathSchema,
        userApproved: z.boolean(),
        approvalBinding: shaSchema,
        acknowledgeEvidenceImpact: z.boolean().optional()
      }
    },
    async ({ path: p, pageNumber, expectedSha256, previewId, operation, output, userApproved, approvalBinding, acknowledgeEvidenceImpact }) => {
      try {
        const applied = await runConfirmedApply({
          requestedPath: p,
          pageNumber,
          expectedSha256,
          previewId,
          requestedOutput: output,
          userApproved,
          approvalBinding,
          operations: [operation],
          acknowledgeEvidenceImpact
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
        'Write a confirmed editable text box insertion/update/duplicate/deletion to a new absent PDF path in an approved folder. Binds apply via approvalBinding=sha256(expectedSha256+":"+previewId+":"+canonicalOutputPath); userApproved is caller-asserted.',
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
      const st = statSync(resolvedImage)
      if (!st.isFile() || st.size <= 0 || st.size > MAX_MCP_IMAGE_BYTES) {
        throw new Error('INVALID_IMAGE_SIZE: Image file is empty or exceeds 16 MiB limit.')
      }
      const buf = readFileSync(resolvedImage)
      if (buf.length <= 0 || buf.length > MAX_MCP_IMAGE_BYTES) {
        throw new Error('INVALID_IMAGE_SIZE: Image file is empty or exceeds 16 MiB limit.')
      }
      const imgSha = createHash('sha256').update(buf).digest('hex')
      const rest = { ...op }
      delete (rest as Record<string, unknown>).imagePath
      return { ...rest, imageBase64: buf.toString('base64'), imageSha256: imgSha }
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
        'Write a confirmed image/vector insertion or object edit to a new absent PDF path in an approved folder. Binds apply via approvalBinding=sha256(expectedSha256+":"+previewId+":"+canonicalOutputPath); userApproved is caller-asserted.',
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
