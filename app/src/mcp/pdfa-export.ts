import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'

interface Deps {
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  assertAllowedRead: (filePath: string) => string
  assertAllowedWrite: (filePath: string) => string
}

export function registerPdfAExportMcpTools(server: McpServer, deps: Deps): void {
  server.registerTool(
    'pdf_export_pdfa_copy',
    {
      description: 'Export a separate PDF/A-2b (ISO 19005-2:2011) archival copy with embedded sRGB OutputIntent, synchronized XMP metadata, and validation report. Refuses unsupported content without dropping it.',
      inputSchema: {
        path: z.string().min(1),
        output_path: z.string().min(1),
        expected_sha256: z.string().regex(/^[0-9a-fA-F]{64}$/).optional()
      }
    },
    async ({ path: inputPath, output_path, expected_sha256 }) => {
      const safeIn = deps.assertAllowedRead(inputPath)
      const safeOut = deps.assertAllowedWrite(output_path)
      const res = await deps.runEngine({
        cmd: 'export_pdfa_copy',
        path: safeIn,
        output_path: safeOut,
        ...(expected_sha256 ? { expected_sha256 } : {})
      })
      if (!res.ok) {
        return { isError: true, content: [{ type: 'text', text: res.error ?? 'PDF/A-2b export failed.' }] }
      }
      return { content: [{ type: 'text', text: JSON.stringify(res.result) }] }
    }
  )
}
