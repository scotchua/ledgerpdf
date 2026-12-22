/**
 * Public MCP tools for LedgerPDF Professional PDF Production Platform (M131-M135).
 *
 * All tools enforce:
 * - Approved-folder boundaries on every read and write path.
 * - Preview-before-write (`previewId`) bound to exact canonical input SHA-256, operation, params, and destination.
 * - Explicit `userConfirmed: true` on consequential writes.
 * - Never overwriting an input PDF in place.
 * - Agent-to-desktop handoff queue (`production_handoff_propose`) for human review of destructive operations.
 */

import { createHash, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import {
  PRODUCTION_WRITE_OPS,
  productionWriteOpSchema,
  safeProductionError,
  type ProductionHandoffItem,
  type ProductionWriteOp
} from '../shared/production'

interface ProductionMcpDeps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; code?: string; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
  assertAllowedWrite: (filePath: string) => string
  handoffFilePath?: () => string
}

interface HeldMcpPreview {
  previewId: string
  operation: ProductionWriteOp
  inputPath: string
  inputSha256: string
  outputPath: string
  paramsJson: string
  createdAt: number
}

function sha256File(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

function defaultHandoffPath(): string {
  return path.join(os.homedir(), '.ledgerpdf', 'production-handoffs.json')
}

function readHandoffs(file: string): ProductionHandoffItem[] {
  try {
    if (!existsSync(file)) return []
    const parsed = JSON.parse(readFileSync(file, 'utf-8'))
    return Array.isArray(parsed) ? (parsed as ProductionHandoffItem[]) : []
  } catch {
    return []
  }
}

function writeHandoffs(file: string, items: ProductionHandoffItem[]): void {
  mkdirSync(path.dirname(file), { recursive: true })
  writeFileSync(file, JSON.stringify(items, null, 2) + '\n', 'utf-8')
}

function textResult(data: unknown): { content: Array<{ type: 'text'; text: string }> } {
  return { content: [{ type: 'text', text: JSON.stringify(data) }] }
}

function errorResult(message: string): { isError: true; content: Array<{ type: 'text'; text: string }> } {
  return { isError: true, content: [{ type: 'text', text: safeProductionError(message) }] }
}

export function registerProductionMcpTools(server: McpServer, deps: ProductionMcpDeps): void {
  const heldPreviews = new Map<string, HeldMcpPreview>()
  const handoffFile = deps.handoffFilePath ? deps.handoffFilePath() : defaultHandoffPath()

  // ---- Read-only inspection tools ----
  const registerReadTool = (
    name: string,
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
          const safeIn = deps.assertAllowedRead(String(args.path))
          const res = await deps.runEngine({ ...args, cmd: name, path: safeIn })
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
  registerReadTool('production_a11y_audit', 'Run a comprehensive PDF accessibility audit (structure tree, title, lang, reading order, headings, tables, alt text, forms, links). Note: never claims PDF/UA compliance without veraPDF.')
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

  // ---- Preview-before-write pair ----
  server.registerTool(
    'production_operation_preview',
    {
      description: 'Preview a production write operation and issue a server-held previewId bound to the exact input SHA-256, operation, parameters, and destination. Writes nothing.',
      inputSchema: {
        operation: productionWriteOpSchema,
        path: z.string().min(1).max(4096),
        output: z.string().min(1).max(4096),
        params: z.record(z.string(), z.unknown()).optional()
      }
    },
    async ({ operation, path: rawIn, output: rawOut, params }) => {
      try {
        const safeIn = deps.assertAllowedRead(rawIn)
        const safeOut = deps.assertAllowedWrite(rawOut)
        if (path.resolve(safeIn) === path.resolve(safeOut)) {
          return errorResult('Refusing to overwrite the source PDF in place. Choose a separate output path.')
        }
        const sha = sha256File(safeIn)
        const previewId = `mcpprev_${randomUUID()}`
        const cleanParams = params ?? {}
        heldPreviews.set(previewId, {
          previewId,
          operation,
          inputPath: safeIn,
          inputSha256: sha,
          outputPath: safeOut,
          paramsJson: JSON.stringify(cleanParams),
          createdAt: Date.now()
        })
        return textResult({
          previewId,
          operation,
          sourceSha256: sha,
          outputPath: safeOut,
          paramsKeys: Object.keys(cleanParams),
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
      description: 'Apply a previously previewed production operation. Requires valid previewId, matching expected_sha256, and userConfirmed=true. Refuses stale sources and in-place overwrites.',
      inputSchema: {
        previewId: z.string().min(1),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/),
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
        if (held.inputSha256.toLowerCase() !== expected_sha256.toLowerCase()) {
          return errorResult('SHA_MISMATCH: expected_sha256 does not match the previewed source.')
        }
        const safeIn = deps.assertAllowedRead(held.inputPath)
        const safeOut = deps.assertAllowedWrite(held.outputPath)
        if (sha256File(safeIn) !== held.inputSha256) {
          heldPreviews.delete(previewId)
          return errorResult('SOURCE_CHANGED: Source PDF changed after preview.')
        }
        if (path.resolve(safeIn) === path.resolve(safeOut)) {
          return errorResult('Refusing to overwrite input PDF in place.')
        }
        const params = JSON.parse(held.paramsJson) as Record<string, unknown>
        if (!(PRODUCTION_WRITE_OPS as readonly string[]).includes(held.operation)) {
          return errorResult('UNKNOWN_OPERATION')
        }
        const res = await deps.runEngine({
          ...params,
          cmd: held.operation,
          path: safeIn,
          output: safeOut,
          expected_sha256: held.inputSha256
        })
        heldPreviews.delete(previewId)
        if (!res.ok) return errorResult(res.error ?? `${held.operation} failed.`)
        return textResult(res.result)
      } catch (err) {
        return errorResult(String(err))
      }
    }
  )

  // ---- Agent-to-desktop handoff queue ----
  server.registerTool(
    'production_handoff_propose',
    {
      description: 'Queue a consequential or destructive production operation for human approval in the LedgerPDF desktop app. Does not execute the write.',
      inputSchema: {
        operation: productionWriteOpSchema,
        path: z.string().min(1).max(4096),
        output: z.string().min(1).max(4096),
        reason: z.string().min(1).max(400),
        params: z.record(z.string(), z.unknown()).optional()
      }
    },
    async ({ operation, path: rawIn, output: rawOut, reason, params }) => {
      try {
        const safeIn = deps.assertAllowedRead(rawIn)
        const safeOut = deps.assertAllowedWrite(rawOut)
        const sha = sha256File(safeIn)
        const item: ProductionHandoffItem = {
          id: `hoff_${randomUUID().slice(0, 12)}`,
          operation,
          sourcePath: safeIn,
          sourceSha256: sha,
          outputPath: safeOut,
          params: params ?? {},
          reason,
          proposedAt: new Date().toISOString(),
          status: 'pending'
        }
        const items = readHandoffs(handoffFile)
        items.push(item)
        writeHandoffs(handoffFile, items)
        return textResult({ queued: true, handoff: item })
      } catch (err) {
        return errorResult(String(err))
      }
    }
  )

  server.registerTool(
    'production_handoff_list',
    {
      description: 'List agent-to-desktop production handoff proposals and their human approval statuses.',
      inputSchema: {}
    },
    async () => {
      return textResult({ proposals: readHandoffs(handoffFile) })
    }
  )
}
