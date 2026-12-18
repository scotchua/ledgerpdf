# Independent Review Brief — LedgerPDF Desktop Delivery Preparation

- **Branch:** `gemini/pdf-delivery-prep`
- **Base commit:** `ddd98cc314b07afccf6f172ee02856f66a7ee359`
- **Targeted open scorecard points (10 total, none claimed):** `CONV-03` (2), `CONV-04` (1), `PRIV-04` (2), `MK-04` (1), `MK-05` (1), `SIG-01` (1), `SIG-02` (1), `A11Y-02` (1).
- **Commit structure:**
  1. `e56b9ee` — `CONV-03` print preflight & vector desktop print path
  2. `0bf5a13` — `CONV-04` PDF/A-2b archival copy export
  3. `ccb09cb` — `PRIV-04` vector search-and-redact (dual-extractor verified)
  4. `524debd` — `MK-04` & `MK-05` native review status replies & offline XFDF exchange
  5. `ca4946a` — `SIG-01` & `SIG-02` signature validation & incremental synthetic signing
  6. `3644a47` — `A11Y-02` opt-in PDF/UA-1 tagged binder export & desktop AX audit script
  7. (Commit 7) — `tools/delivery_validation/run_e2e_delivery.py` & delivery docs
  8. (Commit 8) — minimal shared entry-point integration (`cli.py`, `main/index.ts`, `preload/*`, `mcp/server.ts`, `package.json`)

## Hard Boundaries Maintained
- Shared checkout `/Users/scottedwards/Claude/apps/ledgerpdf`, `main`, all remotes, `docs/DESKTOP-PROGRESS.md`, lockfiles, and all prior `gemini/*` branches untouched.
- No AGPL / paid dependencies; no global installs; no OS trust-store or personal certificate access; no physical print jobs; no visible windows.

## Honest Gaps / Items Requiring External Host Follow-Up
1. `veraPDF` (`2b` and `ua1`) is not installed locally (**NOT RUN**); structural subset checks pass and `run_verapdf()` auto-invokes `veraPDF` whenever installed.
2. Live VoiceOver (macOS) and NVDA (Windows) spoken-announcement checks are **PENDING**.
3. Windows/Linux native virtual print spool verification is **NOT RUN** on this macOS host (`cupsfilter` 300/600 DPI verified on macOS).
4. `SIG-02` uses ephemeral synthetic self-signed identities for verification; production CA/TSA signing UX requires separate human-approved certificate configuration.
