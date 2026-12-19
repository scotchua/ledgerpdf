import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'

interface Deps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
}

/**
 * NOTE: Only read-only signature validation is exposed to MCP agents.
 * Signing (`sign_pdf_copy`) is intentionally NOT callable by agents so no agent
 * can impersonate a human signer.
 */
export function registerPdfSignaturesMcpTools(server: McpServer, deps: Deps): void {
  server.registerTool(
    'pdf_validate_signatures',
    {
      description: 'Read-only PDF digital signature validation reporting signer, signing time, covered revisions, post-signature changes, integrity, and certificate trust separately. Signing is human-only and not exposed to agents.',
      inputSchema: {
        path: z.string().min(1),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: p, expected_sha256 }) => {
      const safeIn = deps.assertAllowedRead(p)
      const res = await deps.runEngine({
        cmd: 'validate_pdf_signatures',
        path: safeIn,
        ...(expected_sha256 ? { expected_sha256 } : {})
      })
      if (!res.ok) return { isError: true, content: [{ type: 'text', text: res.error ?? 'Signature validation failed.' }] }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )
}
