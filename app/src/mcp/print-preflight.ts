import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'

interface Deps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
}

export function registerPrintPreflightMcpTools(server: McpServer, deps: Deps): void {
  server.registerTool(
    'pdf_print_preflight',
    {
      description: 'Read-only print preflight inspecting fonts, embedding/substitution risks, color spaces, page boxes, rotation, clipping risks, and mixed page sizes.',
      inputSchema: {
        path: z.string().min(1),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: inputPath, expected_sha256 }) => {
      const safePath = deps.assertAllowedRead(inputPath)
      const res = await deps.runEngine({
        cmd: 'print_preflight',
        path: safePath,
        ...(expected_sha256 ? { expected_sha256 } : {})
      })
      if (!res.ok) {
        return { isError: true, content: [{ type: 'text', text: res.error ?? 'Print preflight failed.' }] }
      }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )
}
