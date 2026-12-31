/**
 * Plain-language messages for every Document Intelligence refusal or error code.
 * The screen must never show raw codes such as PATH_OUTSIDE_APPROVED_ROOTS.
 */

import { plainError } from '../plain-errors'

const DOC_INTEL_ERROR_MESSAGES: Readonly<Record<string, string>> = {
  NO_APPROVED_ROOTS:
    'Choose a document first, or approve a folder in Agent Access before running this action.',
  PATH_OUTSIDE_APPROVED_ROOTS:
    'That file or save location is not approved yet. Choose the document or save destination first.',
  INVALID_PATH:
    'That file path is not valid. Choose a document and try again.',
  FILE_NOT_FOUND:
    'That file could not be found. It may have been moved or removed.',
  INVALID_REQUEST:
    'The request was incomplete. Try the action again.',
  UNKNOWN_TOOL:
    'This Document Intelligence action is not available.',
  UNHANDLED_TOOL:
    'This Document Intelligence action is not available.',
  INVALID_ARGUMENTS:
    'Check the selected document and options, then try again.',
  STALE_DOCUMENT_SHA256:
    'The document changed since it was last read. Choose or analyze it again before continuing.',
  ORIGINAL_DOCUMENT_PRESERVATION:
    'Choose a new destination file. Original documents are never overwritten in place.',
  NO_TABLES:
    'No tables were found in this document.',
  CORRECTED_TABLE_INVALID:
    'The corrected table could not be exported. Its rows are uneven, or it is larger than one export can hold.',
  OUTPUT_FOLDER_NOT_EMPTY:
    'That folder already has files in it. Choose a new or empty folder for the batch files.',
  OUTPUT_FOLDER_REQUIRED:
    'Choose a folder for the batch files first. Nothing was written.',
  JOB_NOT_FOUND:
    'That batch job could not be found.',
  INVALID_CONFIRM_TOKEN:
    'Preview the export again before saving.',
  CONFIRM_TOKEN_REPLAYED:
    'That export preview was already used. Preview again before saving another copy.',
  CONFIRM_TOKEN_EXPIRED:
    'That export preview expired. Preview again before saving.',
  CONFIRM_OPERATION_MISMATCH:
    'The requested action changed after previewing. Preview again before saving.',
  CONFIRM_INPUT_MISMATCH:
    'The source document changed after previewing. Preview again before saving.',
  CONFIRM_DESTINATION_MISMATCH:
    'The save destination changed after previewing. Preview again before saving.',
  CONFIRM_FORMAT_MISMATCH:
    'The export format changed after previewing. Preview again before saving.',
  CONFIRM_OVERWRITE_MISMATCH:
    'The overwrite setting changed after previewing. Preview again before saving.',
  CONFIRM_CONFIG_MISMATCH:
    'The export options changed after previewing. Preview again before saving.',
  CONFIRM_REVISION_MISMATCH:
    'The document changed since the preview. Preview again before saving.',
  CONFIRM_INPUT_MISSING:
    'The source document is no longer available. Choose it again before saving.',
  CONFIRM_INPUT_MODIFIED_CONCURRENTLY:
    'The source document changed on disk after previewing. Preview again before saving.',
  INVALID_OCR_CORRECTION:
    'Enter one changed word of up to 256 visible characters without spaces.',
  STALE_OCR_WORD:
    'This word no longer matches its page. Run OCR again before correcting it.',
  NO_OCR_BACKEND:
    'The program that reads scanned pages is missing or damaged. On Windows, reinstall LedgerPDF. On other computers, install Tesseract.',
  OCR_BACKEND_UNAVAILABLE:
    'The selected local OCR engine is not available on this computer. Choose another backend in Preferences, or if it is Tesseract on Windows, reinstall LedgerPDF.',
  BACKEND_UNAVAILABLE:
    'The selected local OCR engine is not available on this computer. Choose another backend in Preferences, or if it is Tesseract on Windows, reinstall LedgerPDF.',
  OUTPUT_EXISTS:
    'That destination file already exists. Choose a new filename or enable Overwrite before previewing.',
  FILE_EXISTS:
    'That destination file already exists. Choose a new filename or enable Overwrite before previewing.',
  LAYOUT_DRIFT:
    'The document layout differs too much from the template to extract safely.',
  UNSUPPORTED_FORMAT:
    'That file format is not supported for this action.',
  UNSUPPORTED_DOCUMENT:
    'This document cannot be processed by this tool. Choose an ordinary saved PDF.',
  ENCRYPTED_PDF:
    'This PDF is encrypted. Unlock it before running Document Intelligence.',
  INTERNAL_ERROR:
    'The local Document Intelligence operation could not be completed. Try again.',
}

const RAW_CODE_MATCH_RE = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/g
const RAW_CODE_TEST_RE = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/
const IPC_PREFIX_RE = /^Error invoking remote method '[^']*': (?:Error: )?/i

export function stripIpcErrorPrefix(text: string): string {
  return text.replace(IPC_PREFIX_RE, '').trim()
}

export function formatDocIntelError(
  input: unknown,
  fallback = 'The Document Intelligence action could not be completed. Choose the document and try again.'
): string {
  let code = ''
  let rawMessage = ''

  if (typeof input === 'string') {
    rawMessage = stripIpcErrorPrefix(input)
  } else if (input instanceof Error) {
    rawMessage = stripIpcErrorPrefix(input.message || '')
  } else if (input && typeof input === 'object') {
    const obj = input as { code?: unknown; message?: unknown; error?: unknown }
    if (typeof obj.code === 'string') code = obj.code.trim()
    if (typeof obj.message === 'string') rawMessage = stripIpcErrorPrefix(obj.message)
    else if (obj.error !== undefined) return formatDocIntelError(obj.error, fallback)
  }

  if (code && Object.prototype.hasOwnProperty.call(DOC_INTEL_ERROR_MESSAGES, code)) {
    return DOC_INTEL_ERROR_MESSAGES[code]
  }

  if (rawMessage) {
    const matches = rawMessage.match(RAW_CODE_MATCH_RE)
    if (matches) {
      for (const token of matches) {
        if (Object.prototype.hasOwnProperty.call(DOC_INTEL_ERROR_MESSAGES, token)) {
          return DOC_INTEL_ERROR_MESSAGES[token]
        }
      }
      // Never show an unrecognized raw error code to the person.
      return fallback
    }
    // Strip any leftover bracketed code prefix like "Error [ERR]: "
    const cleaned = rawMessage
      .replace(/^Error\s*\[[^\]]+\]:\s*/i, '')
      .replace(/^Bridge error:\s*/i, '')
      .trim()
    if (cleaned && !RAW_CODE_TEST_RE.test(cleaned)) {
      return plainError(cleaned, fallback)
    }
  }

  return fallback
}
