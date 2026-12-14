# Security & Privacy Hardening Specification

## 1. Threat Model & Enforced Controls
Every security control listed below is implemented in production code and verified by automated adversarial tests in `engine/tests/document_intelligence/test_milestone20_security.py`.

| Threat / Risk | Control Implemented | Verified Test |
| --- | --- | --- |
| Original PDF corruption or overwrite | Read-only snapshot reads; atomic temp-file writes (`os.replace`); explicit `ORIGINAL_PROTECTED` refusal when `output.resolve() == source.resolve()` | `test_original_preservation_collision_refusal_and_temp_cleanup` |
| Existing output overwrite | Collision check refusing overwrite unless `overwrite=True` (`OUTPUT_EXISTS`) | `test_original_preservation_collision_refusal_and_temp_cleanup` |
| Path traversal (`../../`) & symlink escape | Capability-scoped `SecureMcpAdapter(approved_roots)` resolves every path via `os.path.realpath()` and requires `relative_to(root)` (`PATH_OUTSIDE_APPROVED_ROOTS`) | `test_path_traversal_symlink_escape_and_toctou_sha256` |
| TOCTOU silent file replacement | Optional `expected_sha256` verified on every MCP read/write call (`STALE_DOCUMENT_SHA256`) | `test_path_traversal_symlink_escape_and_toctou_sha256` |
| Unapproved agent disk writes | Preview-before-write confirmation tokens required for all 9 mutating MCP tools (`WRITE_TOOLS`) | `test_milestone15_32_mcp_tools_capability_preview_sha_and_injection_isolation` |
| Prompt injection via malicious PDF text | Every document-content MCP response sets `untrustedDocumentData: true` + `securityNotice` boundary warning | `test_milestone15_32_mcp_tools_capability_preview_sha_and_injection_isolation` |
| SSN / EIN / TIN PII leakage in logs | `redact_tax_pii()` scrubs `XXX-XX-XXXX` → `[REDACTED-SSN]` and `XX-XXXXXXX` → `[REDACTED-EIN]` across tax summaries, MCP audit logs, and batch error logs | `test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation` |
| Excel & CSV formula injection | `sanitize_excel_text()` prefixes untrusted text starting with `=`, `+`, `-`, `@`, `\t`, `\r` with `'` | `test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation` |
| Office macro / VBA execution | Rejects `.docm`, `.xlsm`, `.pptm`, `.xlsb` AND inspects OOXML ZIP archives for `vbaProject.bin` / `macrosheets` (`MACRO_BLOCKED`) | `test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation` |
| Remote resource exfiltration & XSS in HTML→PDF | Strips `<script>`, `<iframe>`, `<object>`, `<embed>`, `<link>`, `on*` handlers, and all `http(s)://`/`//`/`ftp:` URLs | `test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation` |
| Malformed / truncated PDF crashes | Typed `DocumentIntelligenceError` with path-safe messages and clean temp-file teardown | `test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation` |
| Batch cross-document contamination | Isolated worker execution with SQLite WAL per-item status tracking | `test_malformed_pdf_formula_injection_macros_remote_html_and_pii_isolation` |
| AGPL / GPL license contamination | Automated Python AST check banning `fitz`, `pymupdf`, `html2text`, `ghostscript` | `test_zero_agpl_gpl_imports_in_production_core` |
