/**
 * Renderer/shared verification for open-document startup (OD-1, OD-3, OD-4):
 * - binderPageOriginal resolves by page id + physical sourceIndex (never basename, label or binder position)
 * - reopened binders (working copy) and images/sheets/docs return one plain sentence and no request
 * - formatDocIntelError maps every Document Intelligence error code to a plain sentence with zero raw codes
 */
import assert from 'node:assert/strict'
import { BINDER_SOURCE_ID, SESSION_FORMAT_VERSION, type Session } from '../src/renderer/src/session'
import { binderPageOriginal } from '../src/renderer/src/edit-copy-original'
import { formatDocIntelError, stripIpcErrorPrefix } from '../src/shared/document-intelligence/error-messages'
import { addFileError, MISSING_PART_MESSAGE, plainError } from '../src/shared/plain-errors'

const shaA = 'a'.repeat(64)
const shaB = 'b'.repeat(64)
const shaImg = 'c'.repeat(64)

const session: Session = {
  formatVersion: SESSION_FORMAT_VERSION,
  seq: 0,
  sources: [
    {
      id: 'src-a',
      path: '/synthetic/clientA/Statement.pdf',
      name: 'Statement.pdf',
      kind: 'pdf',
      nPages: 3,
      fingerprint: { sha256: shaA, size: 1024, mtime_ns: 1 },
      outline: []
    },
    {
      id: 'src-b',
      path: '/synthetic/clientB/Statement.pdf',
      name: 'Statement.pdf',
      kind: 'pdf',
      nPages: 5,
      fingerprint: { sha256: shaB, size: 2048, mtime_ns: 1 },
      outline: []
    },
    {
      id: BINDER_SOURCE_ID,
      path: '/synthetic/reopened/.Binder.wpt-working.pdf',
      name: 'Binder.pdf',
      kind: 'pdf',
      nPages: 2,
      fingerprint: { sha256: 'd'.repeat(64), size: 4096, mtime_ns: 1 },
      outline: []
    },
    {
      id: 'src-img',
      path: '/synthetic/clientA/Receipt.png',
      name: 'Receipt.png',
      kind: 'image',
      nPages: 1,
      fingerprint: { sha256: shaImg, size: 512, mtime_ns: 1 },
      outline: []
    },
    {
      id: 'src-sheet',
      path: '/synthetic/clientA/TrialBalance.xlsx',
      name: 'TrialBalance.xlsx',
      kind: 'sheet',
      nPages: 2,
      fingerprint: { sha256: 'e'.repeat(64), size: 512, mtime_ns: 1 },
      outline: []
    }
  ],
  // Deliberately reordered: binder position 1 is physical page 4 (index 3) of clientB/Statement.pdf.
  pages: [
    { id: 'pg-b4', source: 'src-b', index: 3, rotate: 0, sourceLabel: 'Cover' },
    { id: 'pg-a2', source: 'src-a', index: 1, rotate: 0, sourceLabel: '99' },
    { id: 'pg-reopened', source: BINDER_SOURCE_ID, index: 0, rotate: 0 },
    { id: 'pg-img', source: 'src-img', index: 0, rotate: 0 },
    { id: 'pg-sheet', source: 'src-sheet', index: 0, rotate: 0 }
  ]
}

// Empty selection returns null (normal picker, no warning).
assert.equal(binderPageOriginal(session, undefined), null)
assert.equal(binderPageOriginal(session, 'missing-id'), null)

// OD-1: resolves by permanent page id + physical sourceIndex, distinguishing same-named PDFs.
const resolvedB = binderPageOriginal(session, 'pg-b4')
assert.ok(resolvedB && resolvedB.available, 'expected available PDF for pg-b4')
assert.equal(resolvedB.pageId, 'pg-b4')
assert.equal(resolvedB.pageNumber, 1, 'binder position is 1')
assert.equal(resolvedB.sourcePage, 4, 'physical source page must be 4 (not binder position 1 or label Cover)')
assert.deepEqual(resolvedB.request, {
  path: '/synthetic/clientB/Statement.pdf',
  sha256: shaB,
  pageCount: 5,
  sourceIndex: 3
})

const resolvedA = binderPageOriginal(session, 'pg-a2')
assert.ok(resolvedA && resolvedA.available, 'expected available PDF for pg-a2')
assert.equal(resolvedA.request.path, '/synthetic/clientA/Statement.pdf')
assert.equal(resolvedA.request.sourceIndex, 1)

// OD-3: Reopened binder (working copy) returns one plain sentence and no request.
const reopened = binderPageOriginal(session, 'pg-reopened')
assert.ok(reopened && !reopened.available, 'reopened binder must not be available')
assert.match(reopened.reason, /reopened binder/i)
assert.equal('request' in reopened, false)

// OD-3: Image and non-PDF sources return one plain sentence and no request.
for (const id of ['pg-img', 'pg-sheet']) {
  const res = binderPageOriginal(session, id)
  assert.ok(res && !res.available, `${id} must not be available`)
  assert.match(res.reason, /not come from a PDF/i)
  assert.equal('request' in res, false)
}

// OD-4: Document Intelligence error formatter never leaks raw codes or IPC prefixes.
const RAW_CODE_RE = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/
const codes = [
  'PATH_OUTSIDE_APPROVED_ROOTS',
  'NO_APPROVED_ROOTS',
  'STALE_DOCUMENT_SHA256',
  'ORIGINAL_DOCUMENT_PRESERVATION',
  'OUTPUT_EXISTS',
  'OVERWRITE_REQUIRED',
  'CONFIRM_TOKEN_EXPIRED',
  'CONFIRM_TOKEN_INVALID',
  'CONFIRM_TOKEN_MISMATCH',
  'CONFIRM_TOKEN_USED',
  'CONFIRM_REQUIRED',
  'NO_TABLES',
  'OCR_BACKEND_UNAVAILABLE',
  'UNKNOWN_TOOL',
  'INVALID_REQUEST',
  'INVALID_ARGUMENTS',
  'INVALID_PATH',
  'FILE_NOT_FOUND',
  'UNSUPPORTED_FORMAT',
  'INTERNAL_ERROR',
  'SOME_FUTURE_ENGINE_CODE'
]

for (const code of codes) {
  const msg = formatDocIntelError({ code, message: `${code}: technical detail` })
  assert.ok(msg.length > 10, `expected plain sentence for ${code}`)
  assert.equal(RAW_CODE_RE.test(msg), false, `raw code leaked for ${code}: ${msg}`)
  assert.equal(/Error invoking remote method/.test(msg), false)
}

assert.match(formatDocIntelError({ code: 'NO_OCR_BACKEND', message: 'x' }), /^Tesseract, .* is missing or damaged\. On Windows, reinstall LedgerPDF/)
assert.match(formatDocIntelError({ code: 'OCR_BACKEND_UNAVAILABLE', message: 'x' }), /If it is Tesseract, reinstall LedgerPDF on Windows/)

// Raw string code (as returned by documentIntelligence:revealFile)
const revealMsg = formatDocIntelError('PATH_OUTSIDE_APPROVED_ROOTS')
assert.equal(RAW_CODE_RE.test(revealMsg), false, `raw code leaked: ${revealMsg}`)
assert.match(revealMsg, /Choose the document/i)

// Electron IPC-wrapped Error from main process
const ipcWrapped = new Error(
  "Error invoking remote method 'documentIntelligence:openOriginal': Error: This page is stored in the binder’s own working PDF, not an original. Choose the original PDF yourself."
)
assert.equal(
  stripIpcErrorPrefix(ipcWrapped.message),
  'This page is stored in the binder’s own working PDF, not an original. Choose the original PDF yourself.'
)
const formattedWrapped = formatDocIntelError(ipcWrapped)
assert.equal(
  formattedWrapped,
  'This page is stored in the binder’s own working PDF, not an original. Choose the original PDF yourself.'
)
assert.equal(RAW_CODE_RE.test(formattedWrapped), false)

// Engine errors reach the screen as sentences: no class name, code, path or raw data.
const FALLBACK = 'This PDF could not be processed.'
const ipc = (text: string): Error => new Error(`Error invoking remote method 'pdfTools:run': Error: ${text}`)
assert.equal(plainError(ipc('CompressRefusal: COMPRESS_NOTHING_TO_DO: This PDF has no large images.'), FALLBACK),
  'This PDF has no large images.')
assert.equal(plainError(ipc('Choose a saved PDF up to 128 MiB.'), FALLBACK), 'Choose a saved PDF up to 128 MiB.')
for (const raw of ['ValueError: /Users/someone/Clients/file.pdf: bad xref', "KeyError: '/Root'", 'KeyError: "/Root"', '{"ok": false}', '',
  'Traceback (most recent call last):', 'RuntimeError: C:\\Users\\someone\\file.pdf failed', 'SOME_CODE'])
  assert.ok(!/Error|Traceback|Users|SOME_CODE|[{}]/.test(plainError(ipc(raw), FALLBACK)), raw)
for (const raw of ['Could not open file:///Users/x/a.pdf', 'path=/Users/x/a.pdf', 'Missing ~/Clients/x/a.pdf',
  'Missing C:/Users/x/a.pdf', String.raw`Missing \\server\share\a.pdf`, 'password=synthetic', 'BadZipFile: File is not a zip file'])
  assert.equal(plainError(raw, FALLBACK), FALLBACK, raw)
assert.equal(plainError('The output is not encrypted. The disk is full.', FALLBACK), 'The output is not encrypted. The disk is full.')
assert.equal(plainError('ModuleNotFoundError: No module named cv2', FALLBACK), MISSING_PART_MESSAGE)
assert.equal(formatDocIntelError('ModuleNotFoundError: No module named cv2'), MISSING_PART_MESSAGE)
assert.match(plainError('SanitizeRefusal: SANITIZE_ENCRYPTED: The PDF is encrypted.', FALLBACK), /password protected/)
assert.equal(addFileError('PasswordError: /Users/someone/locked.pdf: invalid password'),
  'This PDF is password protected. Save an unlocked copy, then add that.')
assert.ok(!/Error|Users/.test(addFileError('PdfError: /Users/someone/bad.pdf: unable to find trailer')))
assert.ok(addFileError(undefined).length > 0)

console.log('verify-open-document-ui: all OD-1, OD-3, OD-4 model & message checks passed')
