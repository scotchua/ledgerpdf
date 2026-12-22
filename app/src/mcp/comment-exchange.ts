import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'

interface Deps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
  assertAllowedWrite: (filePath: string) => string
}

export function registerCommentExchangeMcpTools(server: McpServer, deps: Deps): void {
  server.registerTool(
    'pdf_read_comment_statuses',
    {
      description: 'Read native PDF comment review status and history per parent object. Unique names retain their keys. For repeated names, use the parentId, parentPageIndex and parentSlot in each history to identify the comment.',
      inputSchema: {
        path: z.string().min(1),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: p, expected_sha256 }) => {
      const safeIn = deps.assertAllowedRead(p)
      const res = await deps.runEngine({ cmd: 'read_comment_statuses', path: safeIn, ...(expected_sha256 ? { expected_sha256 } : {}) })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )

  server.registerTool(
    'pdf_set_comment_status',
    {
      description: 'Add a native review status reply (Accepted, Rejected, Cancelled, Completed) to a comment in a separate copy. Agents are explicitly attributed and may not impersonate human reviewers.',
      inputSchema: {
        path: z.string().min(1),
        output_path: z.string().min(1),
        page_index: z.number().int().min(0),
        parent_id: z.string().optional(),
        parent_name: z.string().optional(),
        status: z.enum(['Accepted', 'Rejected', 'Cancelled', 'Completed']),
        author: z.string().min(1).max(120),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/)
      }
    },
    async (args) => {
      const safeIn = deps.assertAllowedRead(args.path)
      const safeOut = deps.assertAllowedWrite(args.output_path)
      const res = await deps.runEngine({
        cmd: 'set_comment_status_copy',
        ...args,
        path: safeIn,
        output_path: safeOut,
        actor_kind: 'agent'
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )

  server.registerTool(
    'pdf_export_xfdf',
    {
      description: 'Export native PDF comments, replies, and review statuses to offline ISO 19444-1 XFDF preserving stable /NM identifiers.',
      inputSchema: {
        path: z.string().min(1),
        output_path: z.string().min(1).optional(),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: p, output_path, expected_sha256 }) => {
      const safeIn = deps.assertAllowedRead(p)
      const safeOut = output_path ? deps.assertAllowedWrite(output_path) : undefined
      const res = await deps.runEngine({
        cmd: 'export_xfdf',
        path: safeIn,
        ...(safeOut ? { output_path: safeOut } : {}),
        ...(expected_sha256 ? { expected_sha256 } : {})
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )

  server.registerTool(
    'pdf_import_xfdf',
    {
      description: 'Import offline XFDF comments idempotently into a separate PDF copy. Rejects DTD/XXE and unsupported annotation types.',
      inputSchema: {
        path: z.string().min(1),
        xfdf_path: z.string().min(1),
        output_path: z.string().min(1),
        strict: z.boolean().optional(),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async (args) => {
      const safeIn = deps.assertAllowedRead(args.path)
      const safeXfdf = deps.assertAllowedRead(args.xfdf_path)
      const safeOut = deps.assertAllowedWrite(args.output_path)
      const res = await deps.runEngine({
        cmd: 'import_xfdf',
        path: safeIn,
        xfdf_path: safeXfdf,
        output_path: safeOut,
        actor_kind: 'agent',
        strict: args.strict ?? true,
        ...(args.expected_sha256 ? { expected_sha256: args.expected_sha256 } : {})
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )
}
