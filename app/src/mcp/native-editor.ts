/**
 * Public MCP tools for LedgerPDF's advanced native PDF editor.
 *
 * Security & authorization contract matching Document Production on main:
 * - Every source PDF, image asset, and output PDF is resolved via `resolveApprovedReadFile`
 *   / `resolveApprovedOutputPath` against live `readAgentRootsSync()` (refusing relative paths,
 *   outside-root paths, escaping symlinks, dangling symlinks, and existing outputs).
 * - `pdf_preview_*` runs a real dry-run preview and issues a server-held single-use random
 *   `previewId` (`mcpprev_<uuid>`, 15-min TTL) binding exact raw/resolved paths and input hashes.
 * - `pdf_apply_*` consumes `previewId` BEFORE executing, re-verifies every raw path inside live
 *   approved roots and every source/image SHA-256 right before publishing, and refuses unknown,
 *   forged, expired, or reused preview IDs.
 * - Agents CANNOT self-approve evidence-impacting edits (where `invalidatedLinkCount > 0`) by
 *   passing a flag; those MUST go through `pdf_handoff_propose` and human approval in the
 *   LedgerPDF desktop app.
 */

import { createHash, randomUUID } from 'node:crypto'
import { readFileSync, statSync } from 'node:fs'
import path from 'node:path'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import { readAgentRootsSync } from '../shared/agent-roots'
import {
  mutateNativeEditorHandoffs,
  reconcileInterruptedNativeEditorHandoffs,
  type NativeEditorHandoffItem
} from '../shared/native-editor-handoff'
import {
  resolveApprovedOutputPath,
  resolveApprovedReadFile,
  sha256File
} from '../shared/production-paths'
import {
  assertLiveEndpointUnchanged,
  assertNoActiveLiveEndpoint,
  cleanupEditCopyStage,
  createEditCopyStage,
  isEditCopyStagePath,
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
const mcpPreviewIdSchema = z.string().regex(/^mcpprev_[0-9a-f-]{36}$/i, 'Expected server-issued previewId')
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

const approvedSubstitutionSchema = z
  .string()
  .max(256)
  .optional()
  .describe(
    "Font for characters the PDF's own font cannot supply (Liberation Sans or Bitstream Vera Sans). " +
      'Leave it out first. If the preview refuses with FONT_GLYPH_UNAVAILABLE or a FONT_LICENSE code, ask the ' +
      'person, naming the characters and the font. Send it only after they say yes to that edit.'
  )

const paragraphOpSchema = z.discriminatedUnion('kind', [
  z.strictObject({
    kind: z.literal('replace_paragraph'),
    paragraphId: z.string().min(1).max(256),
    text: z.string().max(100_000),
    alignment: z.enum(['left', 'right', 'center', 'justify']).optional(),
    leadingPt: z.number().finite().positive().max(200).optional(),
    approvedSubstitution: approvedSubstitutionSchema,
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z.strictObject({
    kind: z.literal('insert_in_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    text: z.string().max(100_000),
    approvedSubstitution: approvedSubstitutionSchema,
    allowExpandIntoClearSpace: z.boolean().optional()
  }),
  z
    .strictObject({
      kind: z.literal('delete_in_paragraph'),
      paragraphId: z.string().min(1).max(256),
      startOffset: z.number().int().min(0).max(100_000),
      endOffset: z.number().int().min(0).max(100_000),
      approvedSubstitution: approvedSubstitutionSchema,
      allowExpandIntoClearSpace: z.boolean().optional()
    })
    .refine((v) => v.startOffset <= v.endOffset, 'startOffset must be <= endOffset'),
  z.strictObject({
    kind: z.literal('split_paragraph'),
    paragraphId: z.string().min(1).max(256),
    charOffset: z.number().int().min(0).max(100_000),
    approvedSubstitution: approvedSubstitutionSchema
  }),
  z.strictObject({
    kind: z.literal('join_paragraphs'),
    firstParagraphId: z.string().min(1).max(256),
    secondParagraphId: z.string().min(1).max(256),
    approvedSubstitution: approvedSubstitutionSchema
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

const anyNativeOpSchema = z.union([paragraphOpSchema, textBoxOpSchema, objectOpSchema])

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

function sameIdentity(file: string, dev: number, ino: number): boolean {
  const info = statSync(file)
  return info.dev === dev && info.ino === ino
}

const MAX_MCP_IMAGE_BYTES = 16 * 1024 * 1024
const PREVIEW_TTL_MS = 15 * 60 * 1000

function resolvePdfInput(raw: string, roots: string[]): string {
  const resolved = resolveApprovedReadFile(raw, roots)
  if (isEditCopyStagePath(raw) || isEditCopyStagePath(resolved)) {
    throw new Error('Private PDF preparation files cannot be selected.')
  }
  if (!/\.pdf$/i.test(resolved)) {
    throw new Error('INVALID_SOURCE: Expected a regular PDF file.')
  }
  return resolved
}

function resolveImageInput(raw: string, roots: string[]): string {
  const resolved = resolveApprovedReadFile(raw, roots)
  if (!/\.(png|jpe?g)$/i.test(resolved)) {
    throw new Error('INVALID_IMAGE: Expected a regular PNG or JPEG file.')
  }
  return resolved
}

function resolvePdfOutput(raw: string, sourceResolved: string, roots: string[]): string {
  const resolved = resolveApprovedOutputPath(raw, roots, 'file')
  if (!/\.pdf$/i.test(resolved)) {
    throw new Error('INVALID_OUTPUT: Destination must end in .pdf.')
  }
  if (resolved === sourceResolved) {
    throw new Error('OVERWRITE_REFUSED: Output path must differ from the source PDF.')
  }
  return resolved
}

interface RawPair {
  raw: string
  resolved: string
  sha256: string
  dev: number
  ino: number
}

interface HeldMcpPreview {
  previewId: string
  enginePreviewId: string
  family: 'paragraph' | 'textbox' | 'object'
  sourcePair: RawPair
  imagePairs: RawPair[]
  pageNumber: number
  editedSha256: string
  operations: Array<Record<string, unknown>>
  invalidatedLinkCount: number
  createdAt: number
}

export function registerNativeEditorTools({
  registerTool,
  live
}: NativeEditorMcpDeps): void {
  const LIVE_REFUSAL = 'Native PDF editing is unavailable while live desktop binder access is active.'
  const heldPreviews = new Map<string, HeldMcpPreview>()

  function prepareImageOps(rawOps: Array<Record<string, unknown>>, roots: string[]): {
    engineOps: Array<Record<string, unknown>>
    imagePairs: RawPair[]
  } {
    const engineOps: Array<Record<string, unknown>> = []
    const imagePairs: RawPair[] = []
    for (const op of rawOps) {
      if (op.kind === 'insert_image') {
        const rawImg = String(op.imagePath ?? '')
        const resolvedImg = resolveImageInput(rawImg, roots)
        const st = statSync(resolvedImg)
        if (!st.isFile() || st.size <= 0 || st.size > MAX_MCP_IMAGE_BYTES) {
          throw new Error('INVALID_IMAGE_SIZE: Image file is empty or exceeds 16 MiB limit.')
        }
        const buf = readFileSync(resolvedImg)
        if (buf.length <= 0 || buf.length > MAX_MCP_IMAGE_BYTES) {
          throw new Error('INVALID_IMAGE_SIZE: Image file is empty or exceeds 16 MiB limit.')
        }
        const imgSha = createHash('sha256').update(buf).digest('hex')
        imagePairs.push({ raw: rawImg, resolved: resolvedImg, sha256: imgSha, dev: st.dev, ino: st.ino })
        const rest = { ...op }
        delete rest.imagePath
        engineOps.push({ ...rest, imageBase64: buf.toString('base64'), imageSha256: imgSha })
      } else {
        engineOps.push({ ...op })
      }
    }
    return { engineOps, imagePairs }
  }

  async function runValidatedPreview(
    family: 'paragraph' | 'textbox' | 'object',
    requestedPath: string,
    pageNumber: number,
    expectedSha256: string,
    rawOps: Array<Record<string, unknown>>
  ) {
    const roots = readAgentRootsSync()
    const source = resolvePdfInput(requestedPath, roots)
    const expected = expectedSha256.toLowerCase()
    const info = statSync(source)
    if (sha256FileSync(source) !== expected) {
      throw new Error('SOURCE_CHANGED: Source PDF changed since inspection. Inspect again before previewing.')
    }
    const { engineOps, imagePairs } = prepareImageOps(rawOps, roots)
    const res = await runEngine({
      cmd: 'native_edit_preview',
      path: source,
      expectedSha256: expected,
      pageIndex: pageNumber - 1,
      operations: engineOps
    })
    if (!res.ok || !res.result || typeof res.result !== 'object') {
      throw new Error(res.error || 'Native preview failed')
    }
    const cleaned = stripImages(res.result)
    const enginePreviewId = String(cleaned.previewId ?? '').toLowerCase()
    const resultSha = String(cleaned.sha256 ?? '').toLowerCase()
    const editedSha256 = String(cleaned.editedSha256 ?? '').toLowerCase()
    if (!/^[0-9a-f]{16,64}$/.test(enginePreviewId) || resultSha !== expected) {
      throw new Error('Engine returned invalid preview metadata or mismatched source digest.')
    }
    if (resolvePdfInput(requestedPath, readAgentRootsSync()) !== source || !sameIdentity(source, info.dev, info.ino) || sha256FileSync(source) !== expected) {
      throw new Error('SOURCE_CHANGED: Source PDF changed during preview. Inspect again.')
    }
    const evidenceImpact = (cleaned.evidenceImpact ?? {}) as { invalidatedLinkCount?: number }
    const invalidatedLinkCount = Number(evidenceImpact.invalidatedLinkCount ?? 0)
    const previewId = `mcpprev_${randomUUID()}`

    heldPreviews.set(previewId, {
      previewId,
      enginePreviewId,
      family,
      sourcePair: { raw: requestedPath, resolved: source, sha256: expected, dev: info.dev, ino: info.ino },
      imagePairs,
      pageNumber,
      editedSha256,
      operations: engineOps,
      invalidatedLinkCount,
      createdAt: Date.now()
    })
    return {
      ...cleaned,
      previewId,
      requiresUserConfirmation: true,
      requiresDesktopApproval: invalidatedLinkCount > 0
    }
  }

  async function runConfirmedApply(
    family: 'paragraph' | 'textbox' | 'object',
    opts: {
      previewId: string
      expectedSha256: string
      requestedOutput: string
    }
  ) {
    if (live()) throw new Error(LIVE_REFUSAL)
    const held = heldPreviews.get(opts.previewId)
    if (!held) {
      throw new Error('INVALID_PREVIEW: Unknown or already-used previewId. Run preview first.')
    }
    if (held.family !== family) {
      throw new Error('PREVIEW_MISMATCH: previewId does not belong to this editing tool.')
    }
    if (Date.now() - held.createdAt > PREVIEW_TTL_MS) {
      heldPreviews.delete(opts.previewId)
      throw new Error('PREVIEW_EXPIRED: Request a fresh preview before applying.')
    }
    if (held.sourcePair.sha256 !== opts.expectedSha256.toLowerCase()) {
      throw new Error('SHA_MISMATCH: expectedSha256 does not match the previewed source PDF.')
    }
    if (held.invalidatedLinkCount > 0) {
      throw new Error(
        'EVIDENCE_APPROVAL_REQUIRED: This edit affects linked accounting evidence and cannot be self-approved by an agent. Use pdf_handoff_propose for human review in LedgerPDF.'
      )
    }

    // Consume single-use previewId BEFORE executing (matches Document Production S7/C3).
    heldPreviews.delete(opts.previewId)

    // Re-resolve every input & output path against live approved roots and re-hash every file.
    const roots = readAgentRootsSync()
    const liveSource = resolvePdfInput(held.sourcePair.raw, roots)
    if (liveSource !== held.sourcePair.resolved || !sameIdentity(liveSource, held.sourcePair.dev, held.sourcePair.ino)) {
      throw new Error(`PATH_CHANGED: Source PDF path redirected after preview (${path.basename(held.sourcePair.raw)}).`)
    }
    if (sha256File(liveSource).toLowerCase() !== held.sourcePair.sha256) {
      throw new Error('SOURCE_CHANGED: Source PDF changed after preview. Run preview again.')
    }
    for (const imgPair of held.imagePairs) {
      const liveImg = resolveImageInput(imgPair.raw, roots)
      if (liveImg !== imgPair.resolved || !sameIdentity(liveImg, imgPair.dev, imgPair.ino)) {
        throw new Error(`PATH_CHANGED: Image path redirected after preview (${path.basename(imgPair.raw)}).`)
      }
      if (sha256File(liveImg).toLowerCase() !== imgPair.sha256) {
        throw new Error(`IMAGE_CHANGED: Image changed after preview (${path.basename(imgPair.raw)}).`)
      }
    }
    const destination = resolvePdfOutput(opts.requestedOutput, liveSource, roots)

    await assertNoActiveLiveEndpoint()
    const stage = createEditCopyStage(destination)
    let result: Record<string, unknown>
    let cleaned = false
    try {
      const res = await runEngine({
        cmd: 'native_edit_apply',
        path: liveSource,
        expectedSha256: held.sourcePair.sha256,
        pageIndex: held.pageNumber - 1,
        operations: held.operations,
        previewId: held.enginePreviewId,
        output: stage.file,
        approved_output_roots: roots,
        actor: 'agent',
        ...(held.editedSha256 ? { expectedEditedSha256: held.editedSha256 } : {})
      })
      if (!res.ok) throw new Error(res.error || 'Native apply failed')
      result = stripImages(res.result)
      const outputSha256 = String(result.outputSha256 ?? '')
      if (!/^[0-9a-f]{64}$/i.test(outputSha256)) {
        throw new Error('Engine returned invalid output digest')
      }
      if (
        String(result.previewId ?? '').toLowerCase() !== held.enginePreviewId ||
        String(result.sha256 ?? '').toLowerCase() !== held.sourcePair.sha256
      ) {
        throw new Error('Engine preview or source digest mismatch')
      }
      const liveSnapshot = await assertNoActiveLiveEndpoint()
      publishEditCopyStage(stage, destination, outputSha256, () => {
        if (live()) throw new Error(LIVE_REFUSAL)
        const liveRoots = readAgentRootsSync()
        const recheckSrc = resolvePdfInput(held.sourcePair.raw, liveRoots)
        if (recheckSrc !== liveSource || !sameIdentity(liveSource, held.sourcePair.dev, held.sourcePair.ino) || sha256FileSync(liveSource) !== held.sourcePair.sha256) {
          throw new Error('Source PDF changed while publishing edited copy. Preview again.')
        }
        for (const imgPair of held.imagePairs) {
          const recheckImg = resolveImageInput(imgPair.raw, liveRoots)
          if (recheckImg !== imgPair.resolved || sha256FileSync(recheckImg) !== imgPair.sha256) {
            throw new Error('Image asset changed while publishing edited copy. Preview again.')
          }
        }
        if (resolvePdfOutput(opts.requestedOutput, liveSource, liveRoots) !== destination) {
          throw new Error('Destination path changed while publishing edited copy.')
        }
        assertLiveEndpointUnchanged(liveSnapshot)
      })
    } finally {
      cleaned = cleanupEditCopyStage(stage)
    }
    return {
      ...result,
      previewId: held.previewId,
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
        const source = resolvePdfInput(p, readAgentRootsSync())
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
        const source = resolvePdfInput(p, readAgentRootsSync())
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
        const source = resolvePdfInput(p, readAgentRootsSync())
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
        'Preview replacing, inserting into, deleting inside, splitting, or joining native PDF paragraphs on a 1-based page. Checks font support, overlap, overflow, and accounting evidence impact without writing any file. Returns a single-use server-held previewId.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        operation: paragraphOpSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation }) => {
      try {
        const preview = await runValidatedPreview('paragraph', p, pageNumber, expectedSha256, [operation])
        return okText(preview)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_apply_paragraph_edit',
    {
      title: 'Apply previewed paragraph edit to a new PDF copy',
      description:
        'Apply a previously previewed paragraph edit to a new absent PDF path in an approved folder. Requires server-issued single-use previewId, matching expectedSha256, and userConfirmed=true. Refuses edits affecting linked accounting evidence (use pdf_handoff_propose for human approval in the desktop app).',
      inputSchema: {
        previewId: mcpPreviewIdSchema,
        expectedSha256: shaSchema,
        output: pdfPathSchema,
        userConfirmed: z.literal(true)
      }
    },
    async ({ previewId, expectedSha256, output }) => {
      try {
        const applied = await runConfirmedApply('paragraph', {
          previewId,
          expectedSha256,
          requestedOutput: output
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
        'Preview inserting a formatted editable text box (or updating/duplicating/deleting one) on a 1-based PDF page without mutating any file. Returns a single-use server-held previewId and overlap/evidence diagnostics.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        operation: textBoxOpSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation }) => {
      try {
        const preview = await runValidatedPreview('textbox', p, pageNumber, expectedSha256, [operation])
        return okText(preview)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_apply_insert_text_box',
    {
      title: 'Apply previewed text box operation to a new PDF copy',
      description:
        'Write a previously previewed text box edit to a new absent PDF path in an approved folder. Requires server-issued single-use previewId, matching expectedSha256, and userConfirmed=true. Refuses edits affecting linked accounting evidence (use pdf_handoff_propose instead).',
      inputSchema: {
        previewId: mcpPreviewIdSchema,
        expectedSha256: shaSchema,
        output: pdfPathSchema,
        userConfirmed: z.literal(true)
      }
    },
    async ({ previewId, expectedSha256, output }) => {
      try {
        const applied = await runConfirmedApply('textbox', {
          previewId,
          expectedSha256,
          requestedOutput: output
        })
        return okText(applied)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_preview_insert_object',
    {
      title: 'Preview inserting or manipulating an image or vector object',
      description:
        'Preview inserting a PNG/JPEG image (from an approved folder) or vector shape, or transforming, aligning, distributing, reordering, duplicating, or deleting an existing object without modifying any file. Returns a single-use server-held previewId.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        expectedSha256: shaSchema,
        operation: objectOpSchema
      }
    },
    async ({ path: p, pageNumber, expectedSha256, operation }) => {
      try {
        const preview = await runValidatedPreview('object', p, pageNumber, expectedSha256, [operation])
        return okText(preview)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_apply_insert_object',
    {
      title: 'Apply previewed image or vector object edit to a new PDF copy',
      description:
        'Write a previously previewed image/vector insertion or object edit to a new absent PDF path in an approved folder. Requires server-issued single-use previewId, matching expectedSha256, and userConfirmed=true. Refuses edits affecting linked accounting evidence (use pdf_handoff_propose instead).',
      inputSchema: {
        previewId: mcpPreviewIdSchema,
        expectedSha256: shaSchema,
        output: pdfPathSchema,
        userConfirmed: z.literal(true)
      }
    },
    async ({ previewId, expectedSha256, output }) => {
      try {
        const applied = await runConfirmedApply('object', {
          previewId,
          expectedSha256,
          requestedOutput: output
        })
        return okText(applied)
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  // ---- Agent-to-desktop handoff queue (human approval required for execution) ----
  registerTool(
    'pdf_handoff_propose',
    {
      title: 'Queue a native PDF edit for human review and execution in LedgerPDF',
      description:
        'Validate and preview a native PDF edit inside approved folders, then queue it for human approval and execution in the LedgerPDF desktop app. Never writes the output PDF itself.',
      inputSchema: {
        path: pdfPathSchema,
        pageNumber: pageNumberSchema,
        output: pdfPathSchema,
        reason: z.string().min(1).max(400),
        operation: anyNativeOpSchema
      }
    },
    async ({ path: rawIn, pageNumber, output: rawOut, reason, operation }) => {
      try {
        const roots = readAgentRootsSync()
        const source = resolvePdfInput(rawIn, roots)
        const sourceSha = sha256File(source).toLowerCase()
        const destination = resolvePdfOutput(rawOut, source, roots)
        const inputHashes: Record<string, string> = { [source]: sourceSha }
        const imagePaths: Record<string, string> = {}

        const rawOp = operation as Record<string, unknown>
        const { engineOps, imagePairs } = prepareImageOps([rawOp], roots)
        for (const pair of imagePairs) {
          inputHashes[pair.resolved] = pair.sha256
          imagePaths[pair.resolved] = pair.sha256
        }
        const storedOp =
          rawOp.kind === 'insert_image' && imagePairs.length === 1
            ? { ...rawOp, imagePath: imagePairs[0].resolved, imageSha256: imagePairs[0].sha256 }
            : { ...rawOp }

        const res = await runEngine({
          cmd: 'native_edit_preview',
          path: source,
          expectedSha256: sourceSha,
          pageIndex: pageNumber - 1,
          operations: engineOps
        })
        if (!res.ok || !res.result || typeof res.result !== 'object') {
          return failText(res.error ?? 'Dry-run preview failed for handoff proposal.')
        }
        const pData = stripImages(res.result)
        const impact = (pData.evidenceImpact ?? {}) as { invalidatedLinkCount?: number }
        const invalidatedCount = Number(impact.invalidatedLinkCount ?? 0)
        const warnings: string[] = []
        const requiredConfirmations: string[] = []
        if (invalidatedCount > 0) {
          warnings.push(`Edit overlaps ${invalidatedCount} linked accounting evidence item(s).`)
          requiredConfirmations.push('acknowledge_evidence_impact')
        }

        const item: NativeEditorHandoffItem = {
          id: `nehoff_${randomUUID().slice(0, 12)}`,
          sourcePath: source,
          sourceSha256: sourceSha,
          pageIndex: pageNumber - 1,
          outputPath: destination,
          imagePaths,
          operations: [storedOp],
          inputHashes,
          willChange: [`Page ${pageNumber}: ${String(rawOp.kind)}`],
          potentialLosses: invalidatedCount > 0 ? [`${invalidatedCount} linked evidence reference(s) overlap edit`] : [],
          warnings,
          requiredConfirmations,
          reason,
          proposedAt: new Date().toISOString(),
          status: 'pending'
        }
        mutateNativeEditorHandoffs((items) => ({
          items: [...items, item],
          result: undefined
        }))
        return okText({ queued: true, handoff: item })
      } catch (err) {
        return failText(safeErrorMessage(err))
      }
    }
  )

  registerTool(
    'pdf_handoff_list',
    {
      title: 'List queued native PDF editor handoff proposals',
      description: 'List agent-to-desktop native PDF editor handoff proposals and their execution statuses.',
      inputSchema: {}
    },
    async () => {
      const res = reconcileInterruptedNativeEditorHandoffs()
      if (!res.ok) return failText(res.error)
      return okText({ proposals: res.items })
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
        const roots = readAgentRootsSync()
        const source = resolvePdfInput(srcReq, roots)
        const edited = resolvePdfInput(dstReq, roots)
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
