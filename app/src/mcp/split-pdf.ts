/**
 * Public MCP tools for Split PDF (NAV-05).
 *
 * Security invariants (matching Document Production & SP-6):
 * - Every input path is resolved via `resolveApprovedReadFile` against live approved roots.
 * - Every output folder is resolved via `resolveApprovedOutputPath(..., 'dir', { allowExistingDirSymlink: false })`.
 * - Server-held single-use random `mcpprev_<uuid>` (15-min TTL) consumed BEFORE apply.
 * - Apply re-resolves both source and output dir against live roots and re-hashes source bytes.
 * - Direct MCP apply refuses to strip an editable LedgerPDF binder session (`BINDER_APPROVAL_REQUIRED`):
 *   agents must call `split_pdf_handoff_propose` so a human approves it in the desktop app.
 */

import { randomUUID } from 'node:crypto'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import { readAgentRootsSync } from '../shared/agent-roots'
import {
  resolveApprovedOutputPath,
  resolveApprovedReadFile,
  sha256File
} from '../shared/production-paths'
import {
  safeSplitErrorMessage,
  splitApplyResultSchema,
  splitInfoSchema,
  splitModeSchema,
  splitPreviewResultSchema,
  splitSha256Schema,
  type SplitMode
} from '../shared/split-pdf'
import {
  createSplitHandoffItem,
  mutateSplitHandoffs,
  reconcileInterruptedSplitHandoffs,
  splitProposalDigest
} from '../shared/split-pdf-handoff'

const PREVIEW_TTL_MS = 15 * 60 * 1000

interface SplitMcpDeps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
}

interface HeldMcpSplitPreview {
  previewId: string
  rawSourcePath: string
  canonicalSourcePath: string
  sourceSha256: string
  rawOutputDir: string
  canonicalOutputDir: string
  mode: SplitMode
  pagesPerPart: number | null
  prefix: string
  enginePreviewId: string
  willStripBinderSession: boolean
  createdAt: number
}

function okText(data: unknown): { content: Array<{ type: 'text'; text: string }> } {
  return { content: [{ type: 'text', text: JSON.stringify(data) }] }
}

function errText(message: string): { isError: true; content: Array<{ type: 'text'; text: string }> } {
  return { isError: true, content: [{ type: 'text', text: safeSplitErrorMessage(message) }] }
}

export function registerSplitPdfMcpTools(server: McpServer, deps: SplitMcpDeps): void {
  const heldPreviews = new Map<string, HeldMcpSplitPreview>()

  server.registerTool(
    'split_pdf_info',
    {
      title: 'Inspect a PDF before splitting',
      description: 'Inspect page count, page labels, top-level bookmarks, and whether a PDF carries an editable LedgerPDF binder session. Refuses signed or encrypted PDFs and paths outside approved folders.',
      inputSchema: {
        path: z.string().min(1).max(4096)
      }
    },
    async ({ path: rawPath }) => {
      try {
        const roots = readAgentRootsSync()
        const canonical = resolveApprovedReadFile(rawPath, roots)
        const res = await deps.runEngine({ cmd: 'split_pdf_info', path: canonical })
        if (!res.ok) return errText(res.error ?? 'split_pdf_info failed')
        const info = splitInfoSchema.parse(res.result)
        return okText({ ok: true, result: info })
      } catch (err) {
        return errText(String(err))
      }
    }
  )

  server.registerTool(
    'split_pdf_preview',
    {
      title: 'Preview splitting a PDF',
      description: 'Preview splitting a PDF by top-level bookmarks or every N pages into an approved output folder. Verifies every part page-for-page without writing any files. Returns a single-use server-held previewId.',
      inputSchema: {
        path: z.string().min(1).max(4096),
        output_dir: z.string().min(1).max(4096),
        mode: splitModeSchema,
        pages_per_part: z.number().int().positive().max(500).optional(),
        prefix: z.string().max(64).optional(),
        expected_sha256: splitSha256Schema.optional()
      }
    },
    async ({ path: rawPath, output_dir: rawDir, mode, pages_per_part, prefix, expected_sha256 }) => {
      try {
        const roots = readAgentRootsSync()
        const canonicalSrc = resolveApprovedReadFile(rawPath, roots)
        const canonicalDir = resolveApprovedOutputPath(rawDir, roots, 'dir', {
          allowExistingDirSymlink: false
        })
        const sha = sha256File(canonicalSrc)
        if (expected_sha256 && sha.toLowerCase() !== expected_sha256.toLowerCase()) {
          return errText('SPLIT_SOURCE_CHANGED')
        }
        const safePrefix = prefix ?? ''
        const res = await deps.runEngine({
          cmd: 'split_pdf_preview',
          path: canonicalSrc,
          source_sha256: sha,
          mode,
          ...(mode === 'every_n' ? { pages_per_part } : {}),
          prefix: safePrefix,
          output_dir: canonicalDir
        })
        if (!res.ok) return errText(res.error ?? 'split_pdf_preview failed')
        const preview = splitPreviewResultSchema.parse(res.result)
        const previewId = `mcpprev_${randomUUID()}`
        heldPreviews.set(previewId, {
          previewId,
          rawSourcePath: rawPath,
          canonicalSourcePath: canonicalSrc,
          sourceSha256: preview.source_sha256.toLowerCase(),
          rawOutputDir: rawDir,
          canonicalOutputDir: canonicalDir,
          mode,
          pagesPerPart: mode === 'every_n' ? (pages_per_part ?? null) : null,
          prefix: safePrefix,
          enginePreviewId: preview.preview_id,
          willStripBinderSession: preview.will_strip_binder_session,
          createdAt: Date.now()
        })
        return okText({
          ok: true,
          previewId,
          source_sha256: preview.source_sha256,
          result: { ...preview, preview_id: previewId }
        })
      } catch (err) {
        return errText(String(err))
      }
    }
  )

  server.registerTool(
    'split_pdf_apply',
    {
      title: 'Apply a previewed PDF split',
      description: 'Execute a previously previewed PDF split atomically (all files written or none, never overwriting). Consumes the server-held previewId before running. Refuses splitting LedgerPDF binders directly — use split_pdf_handoff_propose for human approval.',
      inputSchema: {
        previewId: z.string().min(1).max(128),
        expected_sha256: splitSha256Schema,
        user_confirmed: z.literal(true)
      }
    },
    async ({ previewId, expected_sha256 }) => {
      try {
        const held = heldPreviews.get(previewId)
        if (!held) return errText('PREVIEW_NOT_FOUND')
        // Consume immediately (single-use)
        heldPreviews.delete(previewId)
        if (Date.now() - held.createdAt > PREVIEW_TTL_MS) {
          return errText('PREVIEW_EXPIRED')
        }
        if (held.willStripBinderSession) {
          return errText('BINDER_APPROVAL_REQUIRED')
        }
        if (expected_sha256.toLowerCase() !== held.sourceSha256) {
          return errText('SPLIT_SOURCE_CHANGED')
        }
        const roots = readAgentRootsSync()
        const canonicalSrc = resolveApprovedReadFile(held.rawSourcePath, roots)
        const canonicalDir = resolveApprovedOutputPath(held.rawOutputDir, roots, 'dir', {
          allowExistingDirSymlink: false
        })
        if (canonicalSrc !== held.canonicalSourcePath || canonicalDir !== held.canonicalOutputDir) {
          return errText('SPLIT_SOURCE_CHANGED')
        }
        if (sha256File(canonicalSrc).toLowerCase() !== held.sourceSha256) {
          return errText('SPLIT_SOURCE_CHANGED')
        }
        const res = await deps.runEngine({
          cmd: 'split_pdf_apply',
          path: canonicalSrc,
          source_sha256: held.sourceSha256,
          mode: held.mode,
          ...(held.mode === 'every_n' ? { pages_per_part: held.pagesPerPart } : {}),
          prefix: held.prefix,
          output_dir: canonicalDir,
          preview_id: held.enginePreviewId,
          confirm_strip_session: false
        })
        if (!res.ok) return errText(res.error ?? 'split_pdf_apply failed')
        return okText({ ok: true, result: splitApplyResultSchema.parse(res.result) })
      } catch (err) {
        return errText(String(err))
      }
    }
  )

  server.registerTool(
    'split_pdf_handoff_propose',
    {
      title: 'Propose a PDF split for desktop approval',
      description: 'Queue a split proposal (required when splitting a LedgerPDF binder that would strip its editable session) for human review and approval inside the desktop Split PDF workspace.',
      inputSchema: {
        path: z.string().min(1).max(4096),
        output_dir: z.string().min(1).max(4096),
        mode: splitModeSchema,
        pages_per_part: z.number().int().positive().max(500).optional(),
        prefix: z.string().max(64).optional(),
        expected_sha256: splitSha256Schema.optional(),
        reason: z.string().min(1).max(400)
      }
    },
    async ({ path: rawPath, output_dir: rawDir, mode, pages_per_part, prefix, expected_sha256, reason }) => {
      try {
        const roots = readAgentRootsSync()
        const canonicalSrc = resolveApprovedReadFile(rawPath, roots)
        const canonicalDir = resolveApprovedOutputPath(rawDir, roots, 'dir', {
          allowExistingDirSymlink: false
        })
        const sha = sha256File(canonicalSrc)
        if (expected_sha256 && sha.toLowerCase() !== expected_sha256.toLowerCase()) {
          return errText('SPLIT_SOURCE_CHANGED')
        }
        const res = await deps.runEngine({
          cmd: 'split_pdf_preview',
          path: canonicalSrc,
          source_sha256: sha,
          mode,
          ...(mode === 'every_n' ? { pages_per_part } : {}),
          prefix: prefix ?? '',
          output_dir: canonicalDir
        })
        if (!res.ok) return errText(res.error ?? 'split_pdf_preview failed')
        const preview = splitPreviewResultSchema.parse(res.result)
        const item = createSplitHandoffItem(
          {
            path: canonicalSrc,
            output_dir: canonicalDir,
            mode,
            pages_per_part: mode === 'every_n' ? (pages_per_part ?? null) : null,
            prefix: prefix ?? '',
            expected_sha256: sha
          },
          reason.trim()
        )
        const digest = splitProposalDigest(item, preview)
        item.approvalDigest = digest
        mutateSplitHandoffs((items) => {
          items.push(item)
          return { items, result: undefined }
        })
        return okText({
          ok: true,
          handoffId: item.id,
          approvalDigest: digest,
          will_strip_binder_session: preview.will_strip_binder_session,
          parts_count: preview.parts.length,
          status: item.status
        })
      } catch (err) {
        return errText(String(err))
      }
    }
  )

  server.registerTool(
    'split_pdf_handoff_list',
    {
      title: 'List Split PDF handoff proposals',
      description: 'List pending and resolved Split PDF proposals submitted for desktop human approval.',
      inputSchema: {}
    },
    async () => {
      try {
        const read = reconcileInterruptedSplitHandoffs()
        if (!read.ok) return errText(read.error)
        return okText({ ok: true, items: read.items })
      } catch (err) {
        return errText(String(err))
      }
    }
  )
}
