/** Turns an engine error into a sentence for the person. Never a class name, code, file path or raw data. */

const IPC_PREFIX = /^Error invoking remote method '[^']*': (?:Error: )?/
const CLASS_PREFIX = /^([A-Za-z_][\w.]*(?:Error|Exception|Refusal|Warning)): */
const CODE_PREFIX = /^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?:: *|$)/
const TECHNICAL = /Traceback|\bBadZipFile\b|\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b|\b\w+(?:Error|Exception)\b|(?:^|[\s'"(=:])~?(?:\/[^\s/]+){2,}|file:\/\/|[A-Za-z]:[\\/]|\\\\\w|\bpassword\s*[=:]|[{[]\s*["'{]|\\n|\[(?:Errno|WinError) \d+\]|(?:^|\s)E(?!IN: )[A-Z0-9]{2,}: [a-z]/
const LOCKED = /PasswordError|invalid password|password[- ]protected|(?<!\bnot )\bencrypted\b|_ENCRYPTED\b/i
const MISSING_PART = /ModuleNotFoundError|ImportError|No module named/

export const LOCKED_FILE = 'This PDF is password protected.'
export const MISSING_PART_MESSAGE = 'This copy of LedgerPDF is missing a part this tool needs. Install the latest LedgerPDF, then try again.'

export function isLockedPdfError(raw: string): boolean {
  return LOCKED.test(raw)
}

export function plainError(input: unknown, fallback: string): string {
  const raw = (input instanceof Error ? input.message : typeof input === 'string' ? input : '').replace(IPC_PREFIX, '').trim()
  if (MISSING_PART.test(raw)) return MISSING_PART_MESSAGE
  if (LOCKED.test(raw)) return `${LOCKED_FILE} Save an unlocked copy, then use that.`
  let text = raw
  for (let i = 0; i < 4; i++) text = text.replace(CLASS_PREFIX, '').replace(CODE_PREFIX, '').trim()
  // One word on its own ('/Root', 'name') is a leftover from the code, not an explanation.
  return /\s/.test(text) && !TECHNICAL.test(text) ? text : fallback
}

/** Why a file was not added to the binder. */
export function addFileError(input: unknown): string {
  const raw = input instanceof Error ? input.message : typeof input === 'string' ? input : ''
  return isLockedPdfError(raw)
    ? `${LOCKED_FILE} Save an unlocked copy, then add that.`
    : plainError(input, 'this file could not be read. It may be damaged or a type LedgerPDF does not open.')
}
