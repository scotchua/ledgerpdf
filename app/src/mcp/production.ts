/**
 * Public MCP tools for LedgerPDF Professional PDF Production Platform (M131-M135, Stage 1 Round 2).
 *
 * Root-cause security invariants (S1/S2/S3/S4/S6/S7/S8/S10/S11):
 * - Single resolved file list decides everything: at preview, host resolves EVERY input (nested
 *   included) to its real path, hashes its bytes, rewrites EVERY path in the arguments, and sends
 *   that exact list (`authorized_inputs` + `approved_output_roots`) to the engine.
 * - Relative paths, symlinks escaping approved roots, dangling symlinks, and empty hashes are refused.
 * - Output dirs are resolved in full (refusing escaping and dangling links) and rechecked at apply.
 * - Apply rechecks every raw read/write path still resolves to its previewed canonical path inside
 *   live approved roots, re-hashes every input, consumes `previewId` BEFORE executing (one-time use),
 *   and forwards `authorized_inputs` + `approved_output_roots` to the engine.
 * - Handoff queue mutations use `mutateProductionHandoffs` (locked reread-on-mutate).
 */

import { randomUUID } from 'node:crypto'
import path from 'node:path'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import { readAgentRootsSync } from '../shared/agent-roots'
import {
  PRODUCTION_DIR_OUTPUT_OPS,
  productionWriteOpSchema,
  rewriteProductionPaths,
  safeProductionError,
  sha256Schema,
  validateProductionInspectArgs,
  validateProductionWriteArgs,
  type PathPair,
  type ProductionHandoffItem,
  type ProductionInspectOp,
  type ProductionWriteOp
} from '../shared/production'
import {
  mutateProductionHandoffs,
  readProductionHandoffsStrict,
  reconcileInterruptedHandoffs
} from '../shared/production-handoff'
import {
  canonicalizeAndHashOperation,
  resolveApprovedOutputPath,
  resolveApprovedReadFile,
  sha256File
} from '../shared/production-paths'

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
  rawReadPairs: PathPair[]
  rawWriteFilePairs: PathPair[]
  rawWriteDirPairs: PathPair[]
  resumeEnabled: boolean
  startOverEnabled: boolean
  primarySha256: string
  createdAt: number
}

function textResult(data: unknown): { content: Array<{ type: 'text'; text: string }> } {
  return { content: [{ type: 'text', text: JSON.stringify(data) }] }
}

function errorResult(message: string): { isError: true; content: Array<{ type: 'text'; text: string }> } {
  return { isError: true, content: [{ type: 'text', text: safeProductionError(message) }] }
}

function prepareOperation(operation: ProductionWriteOp, merged: Record<string, unknown>, roots: string[]) {
  const resumeEnabled = operation === 'production_workflow_run' && merged.resume === true
  const startOverEnabled = operation === 'production_workflow_run' && merged.start_over === true
  const prepared = canonicalizeAndHashOperation(operation, merged, {
    resolveRead: (raw) => resolveApprovedReadFile(raw, roots),
    resolveWriteFile: (raw, key) =>
      resolveApprovedOutputPath(raw, roots, 'file', {
        allowExistingRegularFile: key === 'checkpoint_path' && (resumeEnabled || startOverEnabled)
      }),
    resolveWriteDir: (raw) => resolveApprovedOutputPath(raw, roots, 'dir', { allowExistingDirSymlink: true })
  })
  return { ...prepared, resumeEnabled, startOverEnabled }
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
          const roots = readAgentRootsSync()
          const validated = validateProductionInspectArgs(name, args)
          const { rewrittenArgs, readPairs } = rewriteProductionPaths(validated, {
            mapRead: (raw) => resolveApprovedReadFile(raw, roots),
            mapWriteFile: (raw) => resolveApprovedOutputPath(raw, roots, 'file'),
            mapWriteDir: (raw) => resolveApprovedOutputPath(raw, roots, 'dir')
          })
          const authorizedInputs: Record<string, string> = {}
          for (const pair of readPairs) {
            if (!(pair.resolved in authorizedInputs)) {
              authorizedInputs[pair.resolved] = sha256File(pair.resolved)
            }
          }
          const res = await deps.runEngine({
            ...rewrittenArgs,
            cmd: name,
            authorized_inputs: authorizedInputs,
            approved_output_roots: roots
          })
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

  // ---- Preview-before-write pair (real temp-file dry-run + single resolved file list + hash binding) ----
  server.registerTool(
    'production_operation_preview',
    {
      description: 'Run a real temp-file dry-run preview of a production write operation. Resolves EVERY input path (nested included) to its real path, hashes every input, reports exact before/after losses, and issues a single-use previewId.',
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
        const roots = readAgentRootsSync()
        const merged: Record<string, unknown> = {
          ...(params ?? {}),
          ...(rawIn !== undefined ? { path: rawIn } : {}),
          ...(rawOut !== undefined ? { output: rawOut } : {}),
          ...(rawOutDir !== undefined ? { output_dir: rawOutDir } : {})
        }
        if (PRODUCTION_DIR_OUTPUT_OPS.has(operation) && typeof merged.output_dir !== 'string') {
          return errorResult(`MISSING_OUTPUT: ${operation} requires output_dir.`)
        }
        const {
          canonicalArgs,
          inputHashes,
          rawReadPairs,
          rawWriteFilePairs,
          rawWriteDirPairs,
          resumeEnabled,
          startOverEnabled
        } = prepareOperation(operation, merged, roots)

        const enginePrev = await deps.runEngine({
          ...canonicalArgs,
          cmd: 'production_preview',
          operation,
          authorized_inputs: inputHashes,
          approved_output_roots: roots
        })
        if (!enginePrev.ok || !enginePrev.result) {
          return errorResult(enginePrev.error ?? 'Dry-run preview failed.')
        }
        const pData = enginePrev.result as {
          inputHashes: Record<string, string>
          destination: string
          willChange: string[]
          potentialLosses: string[]
          warnings?: string[]
          stepErrors?: string[]
          requiredConfirmations?: string[]
          checkpointPath?: string
          existingJobCheckpoint?: Record<string, unknown>
          lossInventory?: Record<string, unknown>
          emptyGroups?: unknown[]
          zeroPageDocuments?: unknown[]
        }
        const primarySha =
          (typeof canonicalArgs.path === 'string' && inputHashes[canonicalArgs.path]) ||
          Object.values(inputHashes)[0] ||
          ''
        const previewId = `mcpprev_${randomUUID()}`

        heldPreviews.set(previewId, {
          previewId,
          operation,
          canonicalArgs,
          inputHashes,
          destination: pData.destination,
          rawReadPairs,
          rawWriteFilePairs,
          rawWriteDirPairs,
          resumeEnabled,
          startOverEnabled,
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
          warnings: pData.warnings ?? [],
          stepErrors: pData.stepErrors ?? [],
          requiredConfirmations: pData.requiredConfirmations ?? [],
          ...(pData.checkpointPath ? { checkpointPath: pData.checkpointPath } : {}),
          ...(pData.existingJobCheckpoint ? { existingJobCheckpoint: pData.existingJobCheckpoint } : {}),
          ...(pData.lossInventory ? { lossInventory: pData.lossInventory } : {}),
          ...(pData.emptyGroups ? { emptyGroups: pData.emptyGroups } : {}),
          ...(pData.zeroPageDocuments ? { zeroPageDocuments: pData.zeroPageDocuments } : {}),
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
      description: 'Apply a previously previewed production operation. Requires valid single-use previewId, matching expected_sha256, and userConfirmed=true. Re-resolves every path inside live approved roots and re-hashes every input before writing.',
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

        // One-time use: consume previewId BEFORE executing (S7/C3)
        heldPreviews.delete(previewId)

        // Recheck EVERY raw read/write path still resolves to the exact same canonical path inside live roots (S1/S2)
        const roots = readAgentRootsSync()
        for (const pair of held.rawReadPairs) {
          const live = resolveApprovedReadFile(pair.raw, roots)
          if (live !== pair.resolved) {
            return errorResult(`PATH_CHANGED: Input path redirected after preview (${path.basename(pair.raw)}).`)
          }
        }
        for (const pair of held.rawWriteFilePairs) {
          // R3: Compare resolved path with resolved canonical checkpoint_path (handles /tmp -> /private/tmp!)
          const live = resolveApprovedOutputPath(pair.raw, roots, 'file', {
            allowExistingRegularFile: (held.resumeEnabled || held.startOverEnabled) && pair.resolved === held.canonicalArgs.checkpoint_path
          })
          if (live !== pair.resolved) {
            return errorResult(`PATH_CHANGED: Output path redirected after preview (${path.basename(pair.raw)}).`)
          }
        }
        for (const pair of held.rawWriteDirPairs) {
          const live = resolveApprovedOutputPath(pair.raw, roots, 'dir', { allowExistingDirSymlink: true })
          if (live !== pair.resolved) {
            return errorResult(`PATH_CHANGED: Output folder redirected after preview (${path.basename(pair.raw)}).`)
          }
        }

        // Re-verify SHA-256 of EVERY bound input file right before executing (S8)
        for (const [filePath, expectedHash] of Object.entries(held.inputHashes)) {
          const liveHash = sha256File(filePath)
          if (liveHash.toLowerCase() !== expectedHash.toLowerCase()) {
            return errorResult(`SOURCE_CHANGED: Input changed after preview (${path.basename(filePath)}).`)
          }
        }

        const res = await deps.runEngine({
          ...held.canonicalArgs,
          cmd: held.operation,
          authorized_inputs: held.inputHashes,
          approved_output_roots: roots
        })
        if (!res.ok) return errorResult(res.error ?? `${held.operation} failed.`)
        const outObj = res.result as Record<string, unknown> | undefined
        if (outObj && outObj.runStatus === 'failed') {
          const failedList = Array.isArray(outObj.failedFiles) ? outObj.failedFiles.join(', ') : ''
          return errorResult(`failed: ${held.operation} failed for all files${failedList ? ` (${failedList})` : ''}.`)
        }
        return textResult(res.result)
      } catch (err) {
        return errorResult(String(err))
      }
    }
  )

  // ---- Shared agent-to-desktop handoff queue (locked reread-on-mutate, S7) ----
  server.registerTool(
    'production_handoff_propose',
    {
      description: 'Queue a validated production operation for human review and execution in the LedgerPDF desktop app. Runs real dry-run preview first and never writes the output itself.',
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
        const roots = readAgentRootsSync()
        const merged: Record<string, unknown> = {
          ...(params ?? {}),
          ...(rawIn !== undefined ? { path: rawIn } : {}),
          ...(rawOut !== undefined ? { output: rawOut } : {}),
          ...(rawOutDir !== undefined ? { output_dir: rawOutDir } : {})
        }
        const { canonicalArgs, inputHashes } = prepareOperation(operation, merged, roots)
        const enginePrev = await deps.runEngine({
          ...canonicalArgs,
          cmd: 'production_preview',
          operation,
          authorized_inputs: inputHashes,
          approved_output_roots: roots
        })
        if (!enginePrev.ok || !enginePrev.result) {
          return errorResult(enginePrev.error ?? 'Dry-run preview failed for handoff proposal.')
        }
        const pData = enginePrev.result as {
          inputHashes: Record<string, string>
          destination: string
          willChange: string[]
          potentialLosses: string[]
          warnings?: string[]
          stepErrors?: string[]
          requiredConfirmations?: string[]
        }
        const primaryPath = typeof canonicalArgs.path === 'string' ? canonicalArgs.path : Object.keys(inputHashes)[0] ?? ''
        const primarySha = (primaryPath && inputHashes[primaryPath]) || Object.values(inputHashes)[0] || ''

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
          warnings: pData.warnings ?? [],
          stepErrors: pData.stepErrors ?? [],
          requiredConfirmations: pData.requiredConfirmations ?? [],
          params: canonicalArgs,
          reason,
          proposedAt: new Date().toISOString(),
          status: 'pending'
        }
        mutateProductionHandoffs((items) => ({
          items: [...items, item],
          result: undefined
        }))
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
      const res = reconcileInterruptedHandoffs()
      if (!res.ok) return errorResult(res.error)
      return textResult({ proposals: res.items })
    }
  )
}
