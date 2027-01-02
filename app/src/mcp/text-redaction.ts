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
      description: 'Search literal terms or sensitive patterns (ssn, ein, account, email) across split runs, rotated pages, cross-line matches, metadata, outlines, annotations, tags, and attachments. scannedPages were read by OCR and may hold matches it missed. pagesNotSearched have pictures whose words were not read: run OCR on them first. stampsNotSearched have a stamp that is a picture. numbersToCheck have a long number that the search did not list: ask the person what it is. numberEndings gives its last four digits. The search can miss a number, so no matches does not mean there is none.',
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
      description: 'Preview text redactions for selected match IDs and return a preview_id bound to the exact source SHA-256 and approved matches without modifying any files.',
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
      description: 'Apply approved text redactions to a separate copy. Every page of the copy is a new picture with the matches blacked out, plus OCR words read from that picture so the copy can be searched. Links, bookmarks, form boxes, comments (commentsRemoved) and attached files (attachmentsRemoved) are not carried over. Reading takes about a second or more per page, so a long file can take minutes. Anything the same search finds while reading the copy is blacked out too, and counted by page in verification.foundInCopy. Check verification.verified: false means some pages could not be checked. True does not mean the copy is clean: say what was blacked out and that the search can miss a number, such as an account number with no label. notSearchable lists pages OCR did not read again, noWords pages where it found no words, and wordsLeftOut pages with words a search will not find. numbersToCheck lists pages with a long number that was not listed and may be one: tell the person. OCR can miss or misread a number, so ask the person to look over the copy before it is shared, and never say that somebody did unless they told you so. Requires explicit preview_id bound to exact source SHA and match IDs.',
      inputSchema: {
        path: z.string().min(1),
        output_path: z.string().min(1),
        terms: z.array(z.string()).optional(),
        patterns: z.array(z.enum(['ssn', 'ein', 'account', 'email'])).optional(),
        regexes: z.array(z.string()).optional(),
        approved_match_ids: z.array(z.string()).describe('May be empty only when the search found nothing and pagesNotSearched is not empty: those pages are read while the copy is made.'),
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
