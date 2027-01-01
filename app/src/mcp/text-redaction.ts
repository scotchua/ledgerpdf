import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'

interface Deps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
  assertAllowedWrite: (filePath: string) => string
}

export function registerTextRedactionMcpTools(server: McpServer, deps: Deps): void {
  server.registerTool(
    'pdf_search_sensitive_text',
    {
      description: 'Search literal terms or sensitive patterns (ssn, ein, account, email) across split runs, rotated pages, cross-line matches, metadata, outlines, annotations, tags, and attachments. scannedPages were read by OCR and may hold matches it missed. pagesNotSearched have pictures whose words were not read: run OCR on them first. stampsNotSearched have a stamp that is a picture. numbersToCheck have a long number that the account search did not list: ask the person whether it is an account number.',
      inputSchema: {
        path: z.string().min(1),
        terms: z.array(z.string()).optional(),
        patterns: z.array(z.enum(['ssn', 'ein', 'account', 'email'])).optional(),
        regexes: z.array(z.string()).optional(),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: p, terms, patterns, regexes, expected_sha256 }) => {
      const safeIn = deps.assertAllowedRead(p)
      const res = await deps.runEngine({
        cmd: 'search_sensitive_text',
        path: safeIn,
        terms,
        patterns,
        regexes,
        ...(expected_sha256 ? { expected_sha256 } : {})
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Search failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )

  server.registerTool(
    'pdf_redact_sensitive_text_preview',
    {
      description: 'Preview vector text redactions for selected match IDs and return a preview_id bound to the exact source SHA-256 and approved matches without modifying any files.',
      inputSchema: {
        path: z.string().min(1),
        terms: z.array(z.string()).optional(),
        patterns: z.array(z.enum(['ssn', 'ein', 'account', 'email'])).optional(),
        regexes: z.array(z.string()).optional(),
        approved_match_ids: z.array(z.string()).min(1).optional(),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: p, terms, patterns, regexes, approved_match_ids, expected_sha256 }) => {
      const safeIn = deps.assertAllowedRead(p)
      const res = await deps.runEngine({
        cmd: 'redact_sensitive_text_preview',
        path: safeIn,
        ...(terms ? { terms } : {}),
        ...(patterns ? { patterns } : {}),
        ...(regexes ? { regexes } : {}),
        ...(approved_match_ids ? { approved_match_ids } : {}),
        ...(expected_sha256 ? { expected_sha256 } : {})
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Redaction preview failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )

  server.registerTool(
    'pdf_redact_sensitive_text_apply',
    {
      description: 'Apply approved vector text redactions to a separate copy. If a match is part of a picture, such as a scan, or cannot be shown to be gone, the whole copy is rebuilt as page pictures with the matches blacked out and no text layer (rebuilt: true). Check verification.verified: false means some pages were not proven clean. Attached files are never carried into the copy (attachmentsRemoved). Requires explicit preview_id bound to exact source SHA and match IDs.',
      inputSchema: {
        path: z.string().min(1),
        output_path: z.string().min(1),
        terms: z.array(z.string()).optional(),
        patterns: z.array(z.enum(['ssn', 'ein', 'account', 'email'])).optional(),
        regexes: z.array(z.string()).optional(),
        approved_match_ids: z.array(z.string()).min(1),
        preview_id: z.string().min(16),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/)
      }
    },
    async (args) => {
      const safeIn = deps.assertAllowedRead(args.path)
      const safeOut = deps.assertAllowedWrite(args.output_path)
      const res = await deps.runEngine({
        cmd: 'redact_sensitive_text_apply',
        path: safeIn,
        output_path: safeOut,
        ...(args.terms ? { terms: args.terms } : {}),
        ...(args.patterns ? { patterns: args.patterns } : {}),
        ...(args.regexes ? { regexes: args.regexes } : {}),
        approved_match_ids: args.approved_match_ids,
        preview_id: args.preview_id,
        expected_sha256: args.expected_sha256
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Redaction failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )
}
