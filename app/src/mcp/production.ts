/**
 * Public MCP tools for LedgerPDF Professional PDF Production Platform (M131-M135, Stage 1 hardened).
 *
 * Security & correctness invariants:
 * - Strict Zod schema validation per operation (unknown keys refused).
 * - Approved-folder boundary checks on EVERY nested read/write path (including items[], files[],
 *   documents[], attachment_path, watermark.imagePath/pdfPath, embedded_files[], output_dir,
 *   checkpoint_path, and cancel_flag_path).
 * - Plain-filename validation on outputName / attachment name (no traversal segments).
 * - Real engine dry-run preview (`production_preview`) binding ALL input SHA-256 hashes,
 *   exact validated options, and destination. Apply re-checks every hash and root!
 * - Shared agent-to-desktop handoff queue (`production-handoff.ts`) visible in the desktop app.
 */

import { createHash, randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import {
  PRODUCTION_DIR_OUTPUT_OPS,
  extractProductionPaths,
  productionWriteOpSchema,
  safeProductionError,
  sha256Schema,
  validateProductionInspectArgs,
  validateProductionWriteArgs,
  type ProductionHandoffItem,
  type ProductionInspectOp,
  type ProductionWriteOp
} from '../shared/production'
import { readProductionHandoffs, writeProductionHandoffs } from '../shared/production-handoff'

interface ProductionMcpDeps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; code?: string; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
  assertAllowedWrite: (filePath: string) => string
}

interface HeldMcpPreview {
  previewId: string
  operation: ProductionWriteOp
  canonicalArgs: Record<string, unknown>
  inputHashes: Record<string, string>
  destination: string
  readPaths: string[]
  writePaths: string[]
  primarySha256: string
  createdAt: number
}

function sha256File(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

function textResult(data: unknown): { content: Array<{ type: 'text'; text: string }> } {
  return { content: [{ type: 'text', text: JSON.stringify(data) }] }
}

function errorResult(message: string): { isError: true; content: Array<{ type: 'text'; text: string }> } {
  return { isError: true, content: [{ type: 'text', text: safeProductionError(message) }] }
}

function injectExpectedHashes(
  operation: ProductionWriteOp,
  args: Record<string, unknown>,
  inputHashes: Record<string, string>
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...args }
  const resolveHash = (raw: string | undefined): string | undefined => {
    if (!raw) return undefined
    return inputHashes[path.resolve(raw)] ?? inputHashes[raw]
  }
  if (typeof next.path === 'string') {
    const h = resolveHash(next.path)
    if (h) next.expected_sha256 = h
  }
  if (typeof next.attachment_path === 'string') {
    const h = resolveHash(next.attachment_path)
    if (h) next.attachment_expected_sha256 = h
  }
  if (Array.isArray(next.documents)) {
    next.documents = next.documents.map((d) => {
      const rec = d as Record<string, unknown>
      const h = typeof rec.sourcePath === 'string' ? resolveHash(rec.sourcePath) : undefined
      return h ? { ...rec, expectedSha256: h } : rec
    })
  }
  if (Array.isArray(next.items) && operation === 'production_portfolio_create') {
    next.items = next.items.map((d) => {
      const rec = d as Record<string, unknown>
      const h = typeof rec.sourcePath === 'string' ? resolveHash(rec.sourcePath) : undefined
      return h ? { ...rec, expectedSha256: h } : rec
    })
  }
  if (Array.isArray(next.files) && operation === 'production_portfolio_create') {
    next.files = next.files.map((d) => {
      const rec = d as Record<string, unknown>
      const h = typeof rec.sourcePath === 'string' ? resolveHash(rec.sourcePath) : undefined
      return h ? { ...rec, expectedSha256: h } : rec
    })
  }
  if (operation === 'production_assemble' && Array.isArray(next.items)) {
    const attach = (nodes: unknown[]): unknown[] =>
      nodes.map((n) => {
        const rec = n as Record<string, unknown>
        const out: Record<string, unknown> = { ...rec }
        if (typeof rec.sourcePath === 'string') {
          const h = resolveHash(rec.sourcePath)
          if (h) out.expectedSha256 = h
        }
        if (Array.isArray(rec.items)) out.items = attach(rec.items)
        return out
      })
    next.items = attach(next.items)
  }
  if (next.watermark && typeof next.watermark === 'object') {
    const wm = { ...(next.watermark as Record<string, unknown>) }
    if (typeof wm.imagePath === 'string') {
      const h = resolveHash(wm.imagePath)
      if (h) wm.imageExpectedSha256 = h
    }
    if (typeof wm.pdfPath === 'string') {
      const h = resolveHash(wm.pdfPath)
      if (h) wm.pdfExpectedSha256 = h
    }
    next.watermark = wm
  }
  if (Array.isArray(next.embedded_files)) {
    next.embedded_files = next.embedded_files.map((ef) => {
      const rec = ef as Record<string, unknown>
      const h = typeof rec.path === 'string' ? resolveHash(rec.path) : undefined
      return h ? { ...rec, expectedSha256: h } : rec
    })
  }
  if (operation === 'production_workflow_run') {
    next.expected_sha256s = { ...inputHashes }
  }
  return next
}

function validateAndCheckAllPaths(
  operation: ProductionWriteOp,
  rawArgs: Record<string, unknown>,
  deps: ProductionMcpDeps
): { canonicalArgs: Record<string, unknown>; readPaths: string[]; writePaths: string[] } {
  const validated = validateProductionWriteArgs(operation, rawArgs)
  const extracted = extractProductionPaths(validated)

  const readPaths: string[] = []
  const writePaths: string[] = []
  const readSet = new Set<string>()

  for (const r of extracted.readFiles) {
    const safe = deps.assertAllowedRead(r)
    readPaths.push(safe)
    readSet.add(path.resolve(safe))
  }
  for (const w of extracted.writeFiles) {
    const safe = deps.assertAllowedWrite(w)
    if (readSet.has(path.resolve(safe))) {
      throw new Error('OVERWRITE_REFUSED: Output path cannot overwrite an input file.')
    }
    writePaths.push(safe)
  }
  for (const d of extracted.writeDirs) {
    const safe = deps.assertAllowedWrite(d)
    writePaths.push(safe)
  }

  // Canonicalize top-level path fields to verified approved paths
  const canonicalArgs: Record<string, unknown> = { ...validated }
  if (typeof canonicalArgs.path === 'string') canonicalArgs.path = deps.assertAllowedRead(canonicalArgs.path)
  if (typeof canonicalArgs.attachment_path === 'string') canonicalArgs.attachment_path = deps.assertAllowedRead(canonicalArgs.attachment_path)
  if (typeof canonicalArgs.output === 'string') canonicalArgs.output = deps.assertAllowedWrite(canonicalArgs.output)
  if (typeof canonicalArgs.output_dir === 'string') canonicalArgs.output_dir = deps.assertAllowedWrite(canonicalArgs.output_dir)
  if (typeof canonicalArgs.checkpoint_path === 'string') canonicalArgs.checkpoint_path = deps.assertAllowedWrite(canonicalArgs.checkpoint_path)
  if (typeof canonicalArgs.cancel_flag_path === 'string') canonicalArgs.cancel_flag_path = deps.assertAllowedWrite(canonicalArgs.cancel_flag_path)
  if (Array.isArray(canonicalArgs.input_paths)) {
    canonicalArgs.input_paths = canonicalArgs.input_paths.map((p) => deps.assertAllowedRead(String(p)))
  }

  return { canonicalArgs, readPaths, writePaths }
}

export function registerProductionMcpTools(server: McpServer, deps: ProductionMcpDeps): void {
  const heldPreviews = new Map<string, HeldMcpPreview>()

  const registerReadTool = (
    name: ProductionInspectOp,
    description: string,
    extraSchema: Record<string, z.ZodTypeAny> = {}
  ): void => {
    server.registerTool(
      name,
      {
        description,
        inputSchema: {
          path: z.string().min(1).max(4096),
          ...extraSchema
        }
      },
      async (args: Record<string, unknown>) => {
        try {
          const validated = validateProductionInspectArgs(name, args)
          const extracted = extractProductionPaths(validated)
          for (const r of extracted.readFiles) deps.assertAllowedRead(r)
          const safeIn = deps.assertAllowedRead(String(validated.path))
          const res = await deps.runEngine({ ...validated, cmd: name, path: safeIn })
          if (!res.ok) return errorResult(res.error ?? `${name} failed.`)
          return textResult(res.result)
        } catch (err) {
          return errorResult(String(err))
        }
      }
    )
  }

  registerReadTool('production_space_analyze', 'Analyze PDF storage consumption by page, images, fonts, streams, duplicates, and unreachable objects.')
  registerReadTool('production_page_boxes_inspect', 'Inspect MediaBox, CropBox, TrimBox, BleedBox, ArtBox, and rotation per page.', {
    page_range: z.union([z.string(), z.array(z.number().int().positive())]).optional()
  })
  registerReadTool('production_a11y_audit', 'Run a comprehensive PDF accessibility audit. Never claims PDF/UA compliance without veraPDF.')
  registerReadTool('production_a11y_tree', 'Inspect the PDF structure tree hierarchy and reading order.')
  registerReadTool('production_standards_inspect', 'Inspect PDF version, fonts, ICC profiles, transparency, prohibited actions, XMP metadata, and embedded files.')
  registerReadTool('production_preflight_profile', 'Run a named preflight rules profile (pdfa-1b, pdfa-2b, pdfa-3b, print-production, archival-accounting).', {
    profile: z.string().min(1).max(64).optional()
  })
  registerReadTool('production_attachments_inspect', 'List embedded file attachments in a PDF.')
  registerReadTool('production_cleanup_classify', 'Classify each page as native_text, mixed, scanned_image, or blank_or_vector.')
  registerReadTool('production_cleanup_blanks', 'Detect blank and configurable near-blank pages without modifying the PDF.', {
    ink_fraction_threshold: z.number().min(0).max(0.5).optional(),
    white_level: z.number().int().min(128).max(255).optional()
  })
  registerReadTool('production_marks_preview', 'Preview headers, footers, watermarks, or Bates stamps and detect collisions without writing a file.', {
    header_footer: z.record(z.string(), z.unknown()).optional(),
    watermark: z.record(z.string(), z.unknown()).optional(),
    bates: z.record(z.string(), z.unknown()).optional(),
    page_range: z.union([z.string(), z.array(z.number().int().positive())]).optional(),
    exclude_pages: z.union([z.string(), z.array(z.number().int().positive())]).optional(),
    section_title: z.string().max(200).optional(),
    date_str: z.string().max(64).optional(),
    preview_page_index: z.number().int().min(0).optional()
  })
  registerReadTool('production_cleanup_preview', 'Generate before/after scan restoration preview PNGs without writing a file.', {
    page_index: z.number().int().min(0).optional(),
    dpi: z.number().int().min(36).max(300).optional(),
    options: z.record(z.string(), z.unknown()).optional()
  })

  server.registerTool(
    'production_workflows_list',
    {
      description: 'List all 20 predefined LedgerPDF batch production workflows.',
      inputSchema: {}
    },
    async () => {
      const res = await deps.runEngine({ cmd: 'production_workflows_list' })
      if (!res.ok) return errorResult(res.error ?? 'Failed to list workflows.')
      return textResult(res.result)
    }
  )

  // ---- Preview-before-write pair (real engine dry-run + all-path checks + all-input hash binding) ----
  server.registerTool(
    'production_operation_preview',
    {
      description: 'Run a dry-run preview of a production write operation. Strictly validates all parameters and nested paths, hashes EVERY input file, reports what will change and potential losses, and issues a single-use previewId.',
      inputSchema: {
        operation: productionWriteOpSchema,
        path: z.string().min(1).max(4096).optional(),
        output: z.string().min(1).max(4096).optional(),
        output_dir: z.string().min(1).max(4096).optional(),
        params: z.record(z.string(), z.unknown()).optional()
      }
    },
    async ({ operation, path: rawIn, output: rawOut, output_dir: rawOutDir, params }) => {
      try {
        const merged: Record<string, unknown> = {
          ...(params ?? {}),
          ...(rawIn !== undefined ? { path: rawIn } : {}),
          ...(rawOut !== undefined ? { output: rawOut } : {}),
          ...(rawOutDir !== undefined ? { output_dir: rawOutDir } : {})
        }
        if (PRODUCTION_DIR_OUTPUT_OPS.has(operation) && typeof merged.output_dir !== 'string') {
          return errorResult(`MISSING_OUTPUT: ${operation} requires output_dir.`)
        }
        const { canonicalArgs, readPaths, writePaths } = validateAndCheckAllPaths(operation, merged, deps)
        const enginePrev = await deps.runEngine({ ...canonicalArgs, cmd: 'production_preview', operation })
        if (!enginePrev.ok || !enginePrev.result) {
          return errorResult(enginePrev.error ?? 'Dry-run preview failed.')
        }
        const pData = enginePrev.result as {
          inputHashes: Record<string, string>
          destination: string
          willChange: string[]
          potentialLosses: string[]
          sourcePageCount?: number
        }
        const inputHashes = pData.inputHashes ?? {}
        const primarySha =
          (typeof canonicalArgs.path === 'string' && inputHashes[path.resolve(canonicalArgs.path)]) ||
          Object.values(inputHashes)[0] ||
          ''
        const previewId = `mcpprev_${randomUUID()}`
        const boundArgs = injectExpectedHashes(operation, canonicalArgs, inputHashes)

        heldPreviews.set(previewId, {
          previewId,
          operation,
          canonicalArgs: boundArgs,
          inputHashes,
          destination: pData.destination,
          readPaths,
          writePaths,
          primarySha256: primarySha,
          createdAt: Date.now()
        })
        return textResult({
          previewId,
          operation,
          sourceSha256: primarySha,
          inputHashes,
          destination: pData.destination,
          willChange: pData.willChange ?? [],
          potentialLosses: pData.potentialLosses ?? [],
          requiresUserConfirmation: true
        })
      } catch (err) {
        return errorResult(String(err))
      }
    }
  )

  server.registerTool(
    'production_operation_apply',
    {
      description: 'Apply a previously previewed production operation. Requires valid single-use previewId, matching expected_sha256, and userConfirmed=true. Re-checks every approved path and every input SHA-256 hash before writing.',
      inputSchema: {
        previewId: z.string().min(1),
        expected_sha256: sha256Schema,
        userConfirmed: z.literal(true)
      }
    },
    async ({ previewId, expected_sha256 }) => {
      try {
        const held = heldPreviews.get(previewId)
        if (!held) return errorResult('INVALID_PREVIEW: Unknown or already-used previewId.')
        if (Date.now() - held.createdAt > 15 * 60 * 1000) {
          heldPreviews.delete(previewId)
          return errorResult('PREVIEW_EXPIRED: Request a fresh preview before applying.')
        }
        if (held.primarySha256.toLowerCase() !== expected_sha256.toLowerCase()) {
          return errorResult('SHA_MISMATCH: expected_sha256 does not match the previewed primary source.')
        }
        // Re-check every approved path & every input SHA-256 hash right before executing
        for (const r of held.readPaths) deps.assertAllowedRead(r)
        for (const w of held.writePaths) deps.assertAllowedWrite(w)
        for (const [filePath, expectedHash] of Object.entries(held.inputHashes)) {
          const liveHash = sha256File(filePath)
          if (liveHash.toLowerCase() !== expectedHash.toLowerCase()) {
            heldPreviews.delete(previewId)
            return errorResult(`SOURCE_CHANGED: Input changed after preview (${path.basename(filePath)}).`)
          }
        }
        heldPreviews.delete(previewId)
        const res = await deps.runEngine({ ...held.canonicalArgs, cmd: held.operation })
        if (!res.ok) return errorResult(res.error ?? `${held.operation} failed.`)
        return textResult(res.result)
      } catch (err) {
        return errorResult(String(err))
      }
    }
  )

  // ---- Shared agent-to-desktop handoff queue (visible & executable in desktop app) ----
  server.registerTool(
    'production_handoff_propose',
    {
      description: 'Queue a validated production operation for human review and execution in the LedgerPDF desktop app. Runs dry-run preview first and never writes the output itself.',
      inputSchema: {
        operation: productionWriteOpSchema,
        path: z.string().min(1).max(4096).optional(),
        output: z.string().min(1).max(4096).optional(),
        output_dir: z.string().min(1).max(4096).optional(),
        reason: z.string().min(1).max(400),
        params: z.record(z.string(), z.unknown()).optional()
      }
    },
    async ({ operation, path: rawIn, output: rawOut, output_dir: rawOutDir, reason, params }) => {
      try {
        const merged: Record<string, unknown> = {
          ...(params ?? {}),
          ...(rawIn !== undefined ? { path: rawIn } : {}),
          ...(rawOut !== undefined ? { output: rawOut } : {}),
          ...(rawOutDir !== undefined ? { output_dir: rawOutDir } : {})
        }
        const { canonicalArgs } = validateAndCheckAllPaths(operation, merged, deps)
        const enginePrev = await deps.runEngine({ ...canonicalArgs, cmd: 'production_preview', operation })
        if (!enginePrev.ok || !enginePrev.result) {
          return errorResult(enginePrev.error ?? 'Dry-run preview failed for handoff proposal.')
        }
        const pData = enginePrev.result as {
          inputHashes: Record<string, string>
          destination: string
          willChange: string[]
          potentialLosses: string[]
        }
        const inputHashes = pData.inputHashes ?? {}
        const primaryPath = typeof canonicalArgs.path === 'string' ? canonicalArgs.path : Object.keys(inputHashes)[0] ?? ''
        const primarySha = (primaryPath && inputHashes[path.resolve(primaryPath)]) || Object.values(inputHashes)[0] || ''

        const item: ProductionHandoffItem = {
          id: `hoff_${randomUUID().slice(0, 12)}`,
          operation,
          sourcePath: primaryPath,
          sourceSha256: primarySha,
          outputPath: typeof canonicalArgs.output === 'string' ? canonicalArgs.output : '',
          destination: pData.destination,
          inputHashes,
          willChange: pData.willChange ?? [],
          potentialLosses: pData.potentialLosses ?? [],
          params: canonicalArgs,
          reason,
          proposedAt: new Date().toISOString(),
          status: 'pending'
        }
        const items = readProductionHandoffs()
        items.push(item)
        writeProductionHandoffs(items)
        return textResult({ queued: true, handoff: item })
      } catch (err) {
        return errorResult(String(err))
      }
    }
  )

  server.registerTool(
    'production_handoff_list',
    {
      description: 'List agent-to-desktop production handoff proposals and their execution statuses.',
      inputSchema: {}
    },
    async () => {
      return textResult({ proposals: readProductionHandoffs() })
    }
  )
}
