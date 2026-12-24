# Adobe Acrobat Manual Signature Verification Checklist (SG-9)

Status: **PENDING HUMAN CHECK** (automated verification ran with Poppler `pdfsig` and LedgerPDF's validator on macOS; Adobe Acrobat Reader/Pro verification requires a person).

## Sample File

- Path: `docs/delivery-prep/samples/synthetic-signed-sample.pdf`
- Created with two **synthetic** test certificates issued by a synthetic test CA (no personal keys, no client data, no private key retained).
- Signature 1 (`PreparerSig`): RSA-2048 CA-issued end-entity certificate, certifying `/DocMDP /P 2` (form fill and subsequent signatures permitted).
- Signature 2 (`ReviewerSig`): RSA-2048 CA-issued end-entity certificate, incremental countersignature preserving Signature 1 verbatim, with Unicode/punctuation reason containing an en dash (`–`), Chinese (`审阅批准`), parentheses `(draft)`, and backslash (`C:\work\test`).

## Steps in Adobe Acrobat Reader / Pro

1. Open `docs/delivery-prep/samples/synthetic-signed-sample.pdf` in Adobe Acrobat Reader or Pro.
2. Open the **Signatures** panel on the left sidebar (or click the signature bar at the top).
3. Record Acrobat's exact banner text and version:
   - Version: `__________________`
   - OS: `__________________`
   - Expected: trust status shows **untrusted / unknown validity** because the synthetic test CA is not in Acrobat's trust list — do **not** add the synthetic CA to your OS/Acrobat trust store permanently.
4. Expand **Signature 1 (`PreparerSig`) → Signature Details → Show Signer's Certificate…**:
   - [ ] Document bytes covered by Signature 1 report **not altered** (permitted subsequent signature only).
   - [ ] Issuer displays `Synthetic Test CA` (distinct from signer CN `Synthetic Preparer`).
   - [ ] Signer name and reason display cleanly without garbled characters.
   - [ ] Certification level reports form fill and signing permitted (`P=2`).
5. Expand **Signature 2 (`ReviewerSig`) → Signature Details → Show Signer's Certificate…**:
   - [ ] Covers the entire document (no unsigned changes after Signature 2).
   - [ ] Reason displays **exact** text: `Final review – 审阅批准 (draft) C:\work\test` (en dash, Chinese characters, parentheses, and backslash intact).
   - [ ] Issuer displays `Synthetic Test CA` (distinct from signer CN `Synthetic Reviewer`).
6. Open the PDF content and confirm the page still shows:
   - [ ] `Synthetic Workpaper Deliverable — Net Total $45,000.00`
7. Record outcome:
   - Result: `[ ] PASS  [ ] FAIL`
   - Notes / screenshots / discrepancies: `__________________________________________`
