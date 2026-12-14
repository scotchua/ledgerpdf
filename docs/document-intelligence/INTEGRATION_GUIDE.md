# Production Integration Guide (Zero Shared-File Edits on Branch)

To avoid merge conflicts with other active LedgerPDF developers, `gemini/document-intelligence-platform` leaves all existing shared files (`package.json`, Electron IPC handlers, production MCP registry, app menus, CI workflows) completely untouched.

Below are the exact proposed call sites to wire the Document Intelligence Platform into production when ready to integrate.

## 1. Python Engine RPC / CLI Dispatch
Register `SecureMcpAdapter` in your engine command router (e.g., `engine/workpaper_engine/cli.py` or IPC worker):

```python
from workpaper_engine.document_intelligence.mcp_tools import SecureMcpAdapter, MCP_TOOL_NAMES

adapter = SecureMcpAdapter(approved_roots=session_approved_folders)
response = adapter.invoke(request["tool"], request.get("args", {}))
```

## 2. Electron Main-Process IPC Handler (`app/src/main/`)
Expose two capability-scoped IPC channels bound to the user's active approved folder grants:
- `docintel:invoke-tool` → forwards `{ tool, args }` to `SecureMcpAdapter.invoke` after validating `args` against `MCP_TOOL_INPUT_SCHEMAS[tool]` from `app/src/shared/document-intelligence/mcp-contracts.ts`.
- `docintel:render-page` → returns base64 PNG preview for the side-by-side `SourceRef` viewer.

## 3. Public MCP Tool Registry (`app/src/main/mcp/` or agent server)
Import `DOCUMENT_INTELLIGENCE_MCP_TOOLS` and `MCP_TOOL_INPUT_SCHEMAS` from `app/src/shared/document-intelligence/mcp-contracts.ts` to register all 32 tools with identical Zod schemas and preview-before-write confirmation tokens.

## 4. Renderer Desktop Workspace (`app/src/renderer/src/`)
Mount `DocumentIntelligenceWorkspace` as a top-level tab/drawer passing a `DocumentIntelligenceClient` backed by Electron preload IPC:

```tsx
import { DocumentIntelligenceWorkspace } from './components/DocumentIntelligence/DocumentIntelligenceWorkspace';

<DocumentIntelligenceWorkspace
  client={{
    invokeTool: (tool, args) => window.api.docIntelInvoke(tool, args),
    renderPagePngDataUrl: (path, pageIndex) => window.api.docIntelRenderPage(path, pageIndex),
  }}
  initialFilePath={activeDocumentPath}
/>
```

## 5. Verification Commands
```bash
PYTHONPATH=engine python3 -m unittest discover -s engine/tests/document_intelligence -v
node tools/document-intelligence/harness/build-harness.mjs
NODE_PATH=app/node_modules node tools/document-intelligence/harness/verify-ui-harness.mjs
python3 tools/document-intelligence/benchmark.py
```
