import { z } from 'zod'

export const PRODUCTION_THEMES = ['light', 'dark', 'high-contrast'] as const
export type ProductionTheme = (typeof PRODUCTION_THEMES)[number]

export const PRODUCTION_TABS = [
  'optimize',
  'pages',
  'marks',
  'accessibility',
  'standards',
  'assembly',
  'cleanup',
  'workflows'
] as const
export type ProductionTab = (typeof PRODUCTION_TABS)[number]

export const PRODUCTION_INSPECT_OPS = [
  'production_space_analyze',
  'production_page_boxes_inspect',
  'production_a11y_audit',
  'production_a11y_tree',
  'production_standards_inspect',
  'production_preflight_profile',
  'production_attachments_inspect',
  'production_cleanup_classify',
  'production_cleanup_blanks',
  'production_cleanup_preview',
  'production_marks_preview',
  'production_workflows_list'
] as const
export type ProductionInspectOp = (typeof PRODUCTION_INSPECT_OPS)[number]

export const PRODUCTION_WRITE_OPS = [
  'production_optimize',
  'production_page_boxes_edit',
  'production_crop_batch',
  'production_normalize',
  'production_deskew',
  'production_impose_nup',
  'production_impose_booklet',
  'production_tile_poster',
  'production_marks_apply',
  'production_marks_remove',
  'production_bates_batch',
  'production_a11y_repair',
  'production_pdfa_convert',
  'production_assemble',
  'production_regenerate_toc',
  'production_attachments_add',
  'production_attachments_remove',
  'production_attachments_extract',
  'production_portfolio_create',
  'production_cleanup_apply',
  'production_cleanup_ocr',
  'production_workflow_run'
] as const
export type ProductionWriteOp = (typeof PRODUCTION_WRITE_OPS)[number]

export const PRODUCTION_DIR_OUTPUT_OPS = new Set<ProductionWriteOp>([
  'production_bates_batch',
  'production_attachments_extract',
  'production_workflow_run'
])

export const PRODUCTION_MULTI_SOURCE_OPS = new Set<ProductionWriteOp>([
  'production_assemble',
  'production_portfolio_create',
  'production_bates_batch',
  'production_workflow_run'
])

export const productionInspectOpSchema = z.enum(PRODUCTION_INSPECT_OPS)
export const productionWriteOpSchema = z.enum(PRODUCTION_WRITE_OPS)
export const productionThemeSchema = z.enum(PRODUCTION_THEMES)

export function isAbsolutePath(value: string): boolean {
  return /^(\/|[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+)/.test(value)
}

export const sha256Schema = z.string().regex(/^[0-9a-fA-F]{64}$/)
export const pathSchema = z
  .string()
  .min(1)
  .max(4096)
  .refine((v) => !v.includes('\0'), 'Path cannot contain NUL bytes')
  .refine((v) => isAbsolutePath(v), 'Path must be an absolute path')

export const safeFilenameSchema = z
  .string()
  .min(1)
  .max(255)
  .refine(
    (v) =>
      !v.includes('\0') &&
      !v.includes('/') &&
      !v.includes('\\') &&
      !v.includes(':') &&
      v !== '.' &&
      v !== '..',
    'Must be a plain filename without path separators, drive prefixes, or traversal segments'
  )

const safeAffixSchema = z
  .string()
  .max(80)
  .refine(
    (v) => !v.includes('\0') && !v.includes('/') && !v.includes('\\') && !v.includes(':') && !v.includes('..'),
    'Filename prefix/suffix cannot contain path separators or traversal segments'
  )

const pageRangeSchema = z.union([z.string().max(500), z.array(z.number().int().positive())])
const marginsSchema = z.strictObject({
  left: z.number().finite().min(0).optional(),
  right: z.number().finite().min(0).optional(),
  top: z.number().finite().min(0).optional(),
  bottom: z.number().finite().min(0).optional()
})
const rectSchema = z.tuple([z.number().finite(), z.number().finite(), z.number().finite(), z.number().finite()])

const headerFooterSideSchema = z.strictObject({
  left: z.string().max(500).optional(),
  center: z.string().max(500).optional(),
  right: z.string().max(500).optional()
})

const headerFooterSchema = z.strictObject({
  firstPageDifferent: z.boolean().optional(),
  oddEvenDifferent: z.boolean().optional(),
  fontName: z.string().max(64).optional(),
  fontSize: z.number().finite().min(4).max(72).optional(),
  color: z.string().max(16).optional(),
  header: headerFooterSideSchema.optional(),
  footer: headerFooterSideSchema.optional(),
  firstPageHeader: headerFooterSideSchema.optional(),
  firstPageFooter: headerFooterSideSchema.optional(),
  oddHeader: headerFooterSideSchema.optional(),
  oddFooter: headerFooterSideSchema.optional(),
  evenHeader: headerFooterSideSchema.optional(),
  evenFooter: headerFooterSideSchema.optional()
})

const watermarkSchema = z.strictObject({
  kind: z.enum(['text', 'image', 'pdf']).optional(),
  text: z.string().max(500).optional(),
  fontName: z.string().max(64).optional(),
  imagePath: pathSchema.optional(),
  imageExpectedSha256: sha256Schema.optional(),
  pdfPath: pathSchema.optional(),
  pdfExpectedSha256: sha256Schema.optional(),
  pdfPageIndex: z.number().int().min(0).optional(),
  opacity: z.number().finite().min(0.05).max(1).optional(),
  rotation: z.number().finite().min(-360).max(360).optional(),
  fontSize: z.number().finite().min(6).max(200).optional(),
  scale: z.number().finite().min(0.05).max(10).optional(),
  color: z.string().max(16).optional(),
  behindContent: z.boolean().optional()
})

const batesSchema = z.strictObject({
  prefix: z.string().max(64).optional(),
  suffix: z.string().max(64).optional(),
  start: z.number().int().min(0).max(999_999_999).optional(),
  digits: z.number().int().min(1).max(12).optional(),
  position: z.string().max(32).optional(),
  fontName: z.string().max(64).optional()
})

const optimizeOptionsSchema = z.strictObject({
  dedupImages: z.boolean().optional(),
  deduplicateImages: z.boolean().optional(),
  dedupFonts: z.boolean().optional(),
  colorDpi: z.number().int().min(36).max(600).optional(),
  grayDpi: z.number().int().min(36).max(600).optional(),
  monoDpi: z.number().int().min(36).max(1200).optional(),
  jpegQuality: z.number().int().min(20).max(100).optional(),
  losslessRecompress: z.boolean().optional(),
  monochromeMode: z.boolean().optional(),
  cleanMetadata: z.boolean().optional(),
  cleanThumbnails: z.boolean().optional(),
  objectStreams: z.boolean().optional(),
  removeOrphans: z.boolean().optional()
})

const cleanupOptionsSchema = z.strictObject({
  removeBorder: z.boolean().optional(),
  reduceSpeckle: z.boolean().optional(),
  normalizeBackground: z.boolean().optional(),
  reduceBleedThrough: z.boolean().optional(),
  brightness: z.number().finite().min(0.2).max(3).optional(),
  contrast: z.number().finite().min(0.2).max(3).optional(),
  adaptiveBw: z.boolean().optional(),
  perspectiveQuad: z.array(z.tuple([z.number().finite(), z.number().finite()])).length(4).optional()
})

const assemblyItemSchema: z.ZodType<Record<string, unknown>> = z.lazy(() =>
  z.strictObject({
    kind: z.enum(['document', 'group', 'blank', 'divider']).optional(),
    sourcePath: pathSchema.optional(),
    expectedSha256: sha256Schema.optional(),
    title: z.string().max(300).optional(),
    subtitle: z.string().max(500).optional(),
    pageRange: pageRangeSchema.optional(),
    pageOrder: z.array(z.number().int().positive()).optional(),
    separatorAfter: z.boolean().optional(),
    divider: z.boolean().optional(),
    items: z.array(assemblyItemSchema).optional()
  })
)

const portfolioItemSchema = z.strictObject({
  sourcePath: pathSchema,
  expectedSha256: sha256Schema.optional(),
  name: safeFilenameSchema.optional(),
  description: z.string().max(500).optional(),
  category: z.string().max(120).optional()
})

const batesDocSchema = z.strictObject({
  sourcePath: pathSchema,
  expectedSha256: sha256Schema.optional(),
  outputName: safeFilenameSchema.optional()
})

const embeddedFileSchema = z.strictObject({
  path: pathSchema,
  expectedSha256: sha256Schema.optional(),
  relationship: z.enum(['Source', 'Data', 'Alternative', 'Supplement', 'Unspecified']).optional(),
  mimeType: z.string().max(120).optional(),
  description: z.string().max(500).optional()
})

export const PRODUCTION_WRITE_SCHEMAS: Record<ProductionWriteOp, z.ZodTypeAny> = {
  production_optimize: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    profile: z.enum(['smallest', 'email', 'screen', 'office', 'print', 'archive']).optional(),
    options: optimizeOptionsSchema.optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_page_boxes_edit: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    boxes: z.strictObject({
      MediaBox: rectSchema.optional(),
      CropBox: rectSchema.optional(),
      TrimBox: rectSchema.optional(),
      BleedBox: rectSchema.optional(),
      ArtBox: rectSchema.optional()
    }),
    page_range: pageRangeSchema.optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_crop_batch: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    mode: z.enum(['auto_whitespace', 'numeric']).optional(),
    auto_whitespace: z.boolean().optional(),
    margins: marginsSchema.optional(),
    odd_margins: marginsSchema.optional(),
    even_margins: marginsSchema.optional(),
    padding_pt: z.number().finite().min(0).max(200).optional(),
    page_range: pageRangeSchema.optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_normalize: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    target_size: z.union([z.string().max(32), z.tuple([z.number().finite().positive(), z.number().finite().positive()])]).optional(),
    scale_mode: z.enum(['fit', 'fill', 'none']).optional(),
    offset_x: z.number().finite().optional(),
    offset_y: z.number().finite().optional(),
    offset_x_pt: z.number().finite().optional(),
    offset_y_pt: z.number().finite().optional(),
    printer_margin_pt: z.number().finite().min(0).max(144).optional(),
    printer_safe_margin_pt: z.number().finite().min(0).max(144).optional(),
    auto_orient: z.boolean().optional(),
    auto_orientation: z.boolean().optional(),
    page_range: pageRangeSchema.optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_deskew: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    dpi: z.number().int().min(72).max(600).optional(),
    min_angle_deg: z.number().finite().min(0.1).max(15).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_impose_nup: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    per_sheet: z.number().int().min(2).max(16).optional(),
    cols: z.number().int().min(1).max(8).optional(),
    rows: z.number().int().min(1).max(8).optional(),
    sheet_size: z.union([z.string().max(32), z.tuple([z.number().finite().positive(), z.number().finite().positive()])]).optional(),
    landscape: z.boolean().optional(),
    margin_pt: z.number().finite().min(0).max(144).optional(),
    gutter_pt: z.number().finite().min(0).max(144).optional(),
    allow_drop_widgets: z.boolean().optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_impose_booklet: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    binding_edge: z.enum(['left', 'right']).optional(),
    sheet_size: z.union([z.string().max(32), z.tuple([z.number().finite().positive(), z.number().finite().positive()])]).optional(),
    margin_pt: z.number().finite().min(0).max(144).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_tile_poster: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    cols: z.number().int().min(1).max(10).optional(),
    rows: z.number().int().min(1).max(10).optional(),
    overlap_pt: z.number().finite().min(0).max(144).optional(),
    page_range: pageRangeSchema.optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_marks_apply: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    mark_id: z.string().max(64).optional(),
    markId: z.string().max(64).optional(),
    header_footer: headerFooterSchema.optional(),
    headerFooter: headerFooterSchema.optional(),
    watermark: watermarkSchema.optional(),
    bates: batesSchema.optional(),
    page_range: pageRangeSchema.optional(),
    pageRange: pageRangeSchema.optional(),
    exclude_pages: pageRangeSchema.optional(),
    excludePages: pageRangeSchema.optional(),
    section_title: z.string().max(200).optional(),
    sectionTitle: z.string().max(200).optional(),
    date_str: z.string().max(64).optional(),
    replace_existing_mark_id: z.string().max(64).optional(),
    expected_sha256: sha256Schema.optional(),
    expectedSha256: sha256Schema.optional()
  }),
  production_marks_remove: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    mark_id: z.string().max(64).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_bates_batch: z.strictObject({
    documents: z.array(batesDocSchema).min(1).max(500),
    output_dir: pathSchema,
    prefix: z.string().max(64).optional(),
    suffix: z.string().max(64).optional(),
    start: z.number().int().min(0).max(999_999_999).optional(),
    digits: z.number().int().min(1).max(12).optional(),
    position: z.string().max(32).optional()
  }),
  production_a11y_repair: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    title: z.string().max(300).optional(),
    language: z.string().max(32).optional(),
    figure_alts: z.record(z.string(), z.string().max(1000)).optional(),
    link_descriptions: z.record(z.string(), z.string().max(1000)).optional(),
    widget_tooltips: z.record(z.string(), z.string().max(1000)).optional(),
    reading_order_blocks: z.array(z.record(z.string(), z.unknown())).optional(),
    mark_artifacts: z.array(z.number().int().min(0)).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_pdfa_convert: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    profile: z.enum(['pdfa-2b']).optional(),
    title: z.string().max(300).optional(),
    author: z.string().max(200).optional(),
    embedded_files: z.array(embeddedFileSchema).max(100).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_assemble: z.strictObject({
    items: z.array(assemblyItemSchema).min(1).max(500),
    output: pathSchema,
    title: z.string().max(300).optional(),
    include_toc: z.boolean().optional(),
    include_index: z.boolean().optional(),
    toc_heading: z.string().max(200).optional()
  }),
  production_regenerate_toc: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    toc_heading: z.string().max(200).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_attachments_add: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    attachment_path: pathSchema,
    attachment_expected_sha256: sha256Schema.optional(),
    name: safeFilenameSchema.optional(),
    description: z.string().max(500).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_attachments_remove: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    name: safeFilenameSchema,
    expected_sha256: sha256Schema.optional()
  }),
  production_attachments_extract: z.strictObject({
    path: pathSchema,
    output_dir: pathSchema,
    collision_policy: z.enum(['refuse', 'skip', 'suffix']).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_portfolio_create: z.strictObject({
    items: z.array(portfolioItemSchema).min(1).max(500).optional(),
    files: z.array(portfolioItemSchema).min(1).max(500).optional(),
    output: pathSchema,
    title: z.string().max(300).optional(),
    cover_note: z.string().max(1000).optional()
  }),
  production_cleanup_apply: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    options: cleanupOptionsSchema.optional(),
    dpi: z.number().int().min(72).max(600).optional(),
    exclude_blank_pages: z.array(z.number().int().positive()).optional(),
    confirm_destructive: z.boolean().optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_cleanup_ocr: z.strictObject({
    path: pathSchema,
    output: pathSchema,
    options: cleanupOptionsSchema.optional(),
    dpi: z.number().int().min(72).max(600).optional(),
    exclude_blank_pages: z.array(z.number().int().positive()).optional(),
    confirm_destructive: z.boolean().optional(),
    run_ocr: z.boolean().optional(),
    backend: z.enum(['auto', 'vision', 'tesseract']).optional(),
    expected_sha256: sha256Schema.optional()
  }),
  production_workflow_run: z.strictObject({
    workflow_id: z.string().min(1).max(120),
    input_paths: z.array(pathSchema).min(1).max(500),
    output_dir: pathSchema,
    filename_prefix: safeAffixSchema.optional(),
    filename_suffix: safeAffixSchema.optional(),
    collision_policy: z.enum(['refuse', 'skip', 'suffix']).optional(),
    dry_run: z.boolean().optional(),
    section_title: z.string().max(200).optional(),
    checkpoint_path: pathSchema.optional(),
    resume: z.boolean().optional(),
    start_over: z.boolean().optional(),
    max_files: z.number().int().min(1).max(500).optional(),
    cancel_flag_path: pathSchema.optional(),
    expected_sha256s: z.record(z.string(), sha256Schema).optional()
  })
}

export const PRODUCTION_INSPECT_SCHEMAS: Record<ProductionInspectOp, z.ZodTypeAny> = {
  production_space_analyze: z.strictObject({ path: pathSchema }),
  production_page_boxes_inspect: z.strictObject({ path: pathSchema, page_range: pageRangeSchema.optional() }),
  production_a11y_audit: z.strictObject({ path: pathSchema, run_external_validator: z.boolean().optional() }),
  production_a11y_tree: z.strictObject({ path: pathSchema }),
  production_standards_inspect: z.strictObject({ path: pathSchema }),
  production_preflight_profile: z.strictObject({ path: pathSchema, profile: z.string().min(1).max(64).optional() }),
  production_attachments_inspect: z.strictObject({ path: pathSchema }),
  production_cleanup_classify: z.strictObject({ path: pathSchema }),
  production_cleanup_blanks: z.strictObject({
    path: pathSchema,
    ink_fraction_threshold: z.number().finite().min(0).max(0.5).optional(),
    white_level: z.number().int().min(128).max(255).optional(),
    dpi: z.number().finite().min(36).max(300).optional()
  }),
  production_cleanup_preview: z.strictObject({
    path: pathSchema,
    page_index: z.number().int().min(0).optional(),
    dpi: z.number().int().min(36).max(300).optional(),
    options: cleanupOptionsSchema.optional()
  }),
  production_marks_preview: z.strictObject({
    path: pathSchema,
    header_footer: headerFooterSchema.optional(),
    watermark: watermarkSchema.optional(),
    bates: batesSchema.optional(),
    page_range: pageRangeSchema.optional(),
    exclude_pages: pageRangeSchema.optional(),
    section_title: z.string().max(200).optional(),
    date_str: z.string().max(64).optional(),
    preview_page_index: z.number().int().min(0).optional()
  }),
  production_workflows_list: z.strictObject({})
}

export function validateProductionWriteArgs(operation: ProductionWriteOp, rawArgs: Record<string, unknown>): Record<string, unknown> {
  const schema = PRODUCTION_WRITE_SCHEMAS[operation]
  const parsed = schema.safeParse(rawArgs)
  if (!parsed.success) {
    const first = parsed.error.issues[0]
    throw new Error(`INVALID_PARAMETERS: ${first ? `${first.path.join('.') || 'args'}: ${first.message}` : 'Schema validation failed.'}`)
  }
  return parsed.data as Record<string, unknown>
}

export function validateProductionInspectArgs(operation: ProductionInspectOp, rawArgs: Record<string, unknown>): Record<string, unknown> {
  const schema = PRODUCTION_INSPECT_SCHEMAS[operation]
  const parsed = schema.safeParse(rawArgs)
  if (!parsed.success) {
    const first = parsed.error.issues[0]
    throw new Error(`INVALID_PARAMETERS: ${first ? `${first.path.join('.') || 'args'}: ${first.message}` : 'Schema validation failed.'}`)
  }
  return parsed.data as Record<string, unknown>
}

export interface ExtractedProductionPaths {
  readFiles: string[]
  writeFiles: string[]
  writeDirs: string[]
  plainFilenames: string[]
}

export function extractProductionPaths(args: Record<string, unknown>): ExtractedProductionPaths {
  const readFiles: string[] = []
  const writeFiles: string[] = []
  const writeDirs: string[] = []
  const plainFilenames: string[] = []

  if (typeof args.path === 'string' && args.path) readFiles.push(args.path)
  if (Array.isArray(args.input_paths)) {
    for (const p of args.input_paths) if (typeof p === 'string' && p) readFiles.push(p)
  }
  if (typeof args.attachment_path === 'string' && args.attachment_path) readFiles.push(args.attachment_path)
  if (typeof args.output === 'string' && args.output) writeFiles.push(args.output)
  if (typeof args.output_dir === 'string' && args.output_dir) writeDirs.push(args.output_dir)
  if (typeof args.checkpoint_path === 'string' && args.checkpoint_path) writeFiles.push(args.checkpoint_path)
  if (typeof args.cancel_flag_path === 'string' && args.cancel_flag_path) writeFiles.push(args.cancel_flag_path)

  const walkItems = (nodes: unknown): void => {
    if (!Array.isArray(nodes)) return
    for (const node of nodes) {
      if (!node || typeof node !== 'object') continue
      const rec = node as Record<string, unknown>
      if (typeof rec.sourcePath === 'string' && rec.sourcePath) readFiles.push(rec.sourcePath)
      if (typeof rec.name === 'string' && rec.name) plainFilenames.push(rec.name)
      if (Array.isArray(rec.items)) walkItems(rec.items)
    }
  }
  walkItems(args.items)
  walkItems(args.files)

  if (Array.isArray(args.documents)) {
    for (const d of args.documents) {
      if (!d || typeof d !== 'object') continue
      const rec = d as Record<string, unknown>
      if (typeof rec.sourcePath === 'string' && rec.sourcePath) readFiles.push(rec.sourcePath)
      if (typeof rec.outputName === 'string' && rec.outputName) plainFilenames.push(rec.outputName)
    }
  }

  if (args.watermark && typeof args.watermark === 'object') {
    const wm = args.watermark as Record<string, unknown>
    if (typeof wm.imagePath === 'string' && wm.imagePath) readFiles.push(wm.imagePath)
    if (typeof wm.pdfPath === 'string' && wm.pdfPath) readFiles.push(wm.pdfPath)
  }

  if (Array.isArray(args.embedded_files)) {
    for (const ef of args.embedded_files) {
      if (ef && typeof ef === 'object' && typeof (ef as Record<string, unknown>).path === 'string') {
        readFiles.push((ef as Record<string, unknown>).path as string)
      }
    }
  }

  return { readFiles, writeFiles, writeDirs, plainFilenames }
}

export interface PathPair {
  raw: string
  resolved: string
}

export interface RewrittenProductionArgs {
  rewrittenArgs: Record<string, unknown>
  readPairs: PathPair[]
  writeFilePairs: PathPair[]
  writeDirPairs: PathPair[]
}

/**
 * Rewrite EVERY input path (nested included), write file, and write dir in-place
 * so the exact resolved path list decides everything downstream (S1/S2/S8).
 */
export function rewriteProductionPaths(
  args: Record<string, unknown>,
  resolvers: {
    mapRead: (raw: string) => string
    mapWriteFile: (raw: string, key: string) => string
    mapWriteDir: (raw: string, key: string) => string
  }
): RewrittenProductionArgs {
  const readPairs: PathPair[] = []
  const writeFilePairs: PathPair[] = []
  const writeDirPairs: PathPair[] = []

  const r = (raw: string): string => {
    const resolved = resolvers.mapRead(raw)
    readPairs.push({ raw, resolved })
    return resolved
  }
  const wf = (raw: string, key: string): string => {
    const resolved = resolvers.mapWriteFile(raw, key)
    writeFilePairs.push({ raw, resolved })
    return resolved
  }
  const wd = (raw: string, key: string): string => {
    const resolved = resolvers.mapWriteDir(raw, key)
    writeDirPairs.push({ raw, resolved })
    return resolved
  }

  const next: Record<string, unknown> = { ...args }
  if (typeof next.path === 'string' && next.path) next.path = r(next.path)
  if (Array.isArray(next.input_paths)) {
    next.input_paths = next.input_paths.map((p) => (typeof p === 'string' && p ? r(p) : p))
  }
  if (typeof next.attachment_path === 'string' && next.attachment_path) next.attachment_path = r(next.attachment_path)
  if (typeof next.output === 'string' && next.output) next.output = wf(next.output, 'output')
  if (typeof next.output_dir === 'string' && next.output_dir) next.output_dir = wd(next.output_dir, 'output_dir')
  if (typeof next.checkpoint_path === 'string' && next.checkpoint_path) next.checkpoint_path = wf(next.checkpoint_path, 'checkpoint_path')
  if (typeof next.cancel_flag_path === 'string' && next.cancel_flag_path) next.cancel_flag_path = wf(next.cancel_flag_path, 'cancel_flag_path')

  const walkItems = (nodes: unknown): unknown => {
    if (!Array.isArray(nodes)) return nodes
    return nodes.map((node) => {
      if (!node || typeof node !== 'object') return node
      const rec = { ...(node as Record<string, unknown>) }
      if (typeof rec.sourcePath === 'string' && rec.sourcePath) rec.sourcePath = r(rec.sourcePath)
      if (Array.isArray(rec.items)) rec.items = walkItems(rec.items)
      return rec
    })
  }
  if (Array.isArray(next.items)) next.items = walkItems(next.items)
  if (Array.isArray(next.files)) next.files = walkItems(next.files)

  if (Array.isArray(next.documents)) {
    next.documents = next.documents.map((d) => {
      if (!d || typeof d !== 'object') return d
      const rec = { ...(d as Record<string, unknown>) }
      if (typeof rec.sourcePath === 'string' && rec.sourcePath) rec.sourcePath = r(rec.sourcePath)
      return rec
    })
  }

  if (next.watermark && typeof next.watermark === 'object') {
    const wm = { ...(next.watermark as Record<string, unknown>) }
    if (typeof wm.imagePath === 'string' && wm.imagePath) wm.imagePath = r(wm.imagePath)
    if (typeof wm.pdfPath === 'string' && wm.pdfPath) wm.pdfPath = r(wm.pdfPath)
    next.watermark = wm
  }

  if (Array.isArray(next.embedded_files)) {
    next.embedded_files = next.embedded_files.map((ef) => {
      if (!ef || typeof ef !== 'object') return ef
      const rec = { ...(ef as Record<string, unknown>) }
      if (typeof rec.path === 'string' && rec.path) rec.path = r(rec.path)
      return rec
    })
  }

  return { rewrittenArgs: next, readPairs, writeFilePairs, writeDirPairs }
}

export interface ProductionPreferences {
  theme: ProductionTheme
  recentProfile: string
  recentWorkflow: string
  recentPreflight: string
}

export const DEFAULT_PRODUCTION_PREFS: ProductionPreferences = {
  theme: 'light',
  recentProfile: 'office',
  recentWorkflow: 'optimize-financial-statements-email',
  recentPreflight: 'pdfa-2b'
}

export interface ExistingJobCheckpoint {
  path: string
  completedCount: number
  totalInputs: number
  corrupt?: boolean
  error?: string
}

export interface ProductionPreviewToken {
  previewId: string
  operation: ProductionWriteOp
  sourcePath: string
  sourceSha256: string
  outputPath: string
  destination: string
  inputHashes: Record<string, string>
  willChange: string[]
  potentialLosses: string[]
  warnings?: string[]
  stepErrors?: string[]
  requiredConfirmations?: string[]
  checkpointPath?: string
  existingJobCheckpoint?: ExistingJobCheckpoint
  lossInventory?: Record<string, unknown>
  paramsSummary: string
  createdAt: string
}

export interface ProductionHandoffItem {
  id: string
  operation: ProductionWriteOp
  sourcePath: string
  sourceSha256: string
  outputPath: string
  destination: string
  inputHashes: Record<string, string>
  willChange: string[]
  potentialLosses: string[]
  warnings?: string[]
  stepErrors?: string[]
  requiredConfirmations?: string[]
  params: Record<string, unknown>
  reason: string
  proposedAt: string
  status: 'pending' | 'running' | 'executed' | 'partly_done' | 'rejected' | 'failed' | 'expired' | 'interrupted' | 'dismissed'
  claimedAt?: string
  claimedByPid?: number
  claimedByPidStartTime?: string
  resolvedAt?: string
  resolutionNote?: string
  executionResult?: Record<string, unknown>
}

export interface ProductionHandoffView extends ProductionHandoffItem {
  approvalDigest?: string
  checkpointPath?: string
  warnings?: string[]
  stepErrors?: string[]
  requiredConfirmations?: string[]
  expired?: boolean
  previewError?: string
}

export interface ProductionResult<T = Record<string, unknown>> {
  ok: boolean
  code?: string
  error?: string
  result?: T
}

export function safeProductionError(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err ?? 'Production operation failed.')
  const firstLine = raw.split(/\r?\n/, 1)[0] ?? 'Production operation failed.'
  return firstLine
    .replace(/\/Users\/[^\s'"]+/g, '[path]')
    .replace(/\/tmp\/[^\s'"]+/g, '[tmp]')
    .replace(/[A-Za-z]:\\[^\s'"]+/g, '[path]')
    .slice(0, 320)
}
