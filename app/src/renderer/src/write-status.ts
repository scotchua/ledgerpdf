import { plainError } from '../../shared/plain-errors'

/**
 * Status-bar text for a refused or failed write. The engine starts a changed
 * source refusal with `ValueError: ` and one of two reasons; a source that can
 * no longer be found arrives as a Python FileNotFoundError that names the old
 * absolute path. Anything else is said plainly, never as a Python class name,
 * an error number or a path.
 */
const CHANGED_SOURCE = /^ValueError: source changed (?:since import|during export):/

/**
 * Python's `str(FileNotFoundError)`: `[Errno 2] ...: '<path>'` on POSIX and
 * `[WinError 2] ...: '<path>'` on Windows (backslashes doubled by repr). A
 * rename or replace failure appends ` -> '<other>'`, which never equals a
 * single source path, so it is never taken for a missing input.
 */
const MISSING_FILE = /^FileNotFoundError: \[(?:Errno 2|WinError 2)\] [^'"]*?: (['"])([\s\S]*)\1$/

/** A tape or note that cannot fit its page. The engine's sentence says what to do. */
const CUT_OFF_MARK = /^ValueError: (The (?:calculator tape|text note) on page \d+ .+)$/

export const CHANGED_SOURCE_INSTRUCTION = 'Restore the original source file, then try again.'

const MISSING_SOURCE_LOCATE =
  'A reviewed source file is missing. Choose Locate original to point it at the moved or renamed file, or restore it, then try again.'
const MISSING_SOURCE_RESTORE =
  'A source file is missing. Restore the original source file, then try again.'

/** What a write was reading from and writing to, so a missing file can be placed. */
export interface WriteContext {
  /** Every source file this write reads. `canLocate` is false when it has no saved identity. */
  sources?: ReadonlyArray<{ path: string; canLocate: boolean }>
  /** The file being written. A problem with it is never reported as a missing source. */
  destination?: string
}

/** True for the known changed-source refusal message (needs a full-width row). */
export function isChangedSourceStatus(status: string): boolean {
  return status.endsWith(` ${CHANGED_SOURCE_INSTRUCTION}`) && /^(Save|Copy) failed — a source file changed\./.test(status)
}

/** True for the missing-source message below (also needs a full-width row). */
export function isMissingSourceStatus(status: string): boolean {
  return /^(Save|Copy) failed\. A (?:reviewed )?source file is missing\. /.test(status) &&
    (status.endsWith(MISSING_SOURCE_LOCATE) || status.endsWith(MISSING_SOURCE_RESTORE))
}

/** The path a FileNotFoundError names, or null when the error is anything else. */
function missingPath(text: string): string | null {
  const found = MISSING_FILE.exec(text.trim())
  if (!found) return null
  return found[2].replace(/\\([\\'"])/g, '$1')
}

export function writeFailureStatus(flatten: boolean, error: unknown, context: WriteContext = {}): string {
  const label = flatten ? 'Copy' : 'Save'
  const text = String(error ?? '')
  if (CHANGED_SOURCE.test(text)) {
    return `${label} failed — a source file changed. ${CHANGED_SOURCE_INSTRUCTION}`
  }
  const cutOff = CUT_OFF_MARK.exec(text)
  if (cutOff) return `${label} failed. ${cutOff[1]}`
  // A missing file is an input only when it is exactly one of this write's
  // sources and is not the destination. Any other missing file (a destination
  // folder that is gone, a temporary file) keeps its own meaning.
  const missing = missingPath(text)
  if (missing !== null && missing !== context.destination) {
    const source = context.sources?.find((entry) => entry.path === missing)
    if (source) return `${label} failed. ${source.canLocate ? MISSING_SOURCE_LOCATE : MISSING_SOURCE_RESTORE}`
  }
  return `${label} failed. ${plainWriteReason(text)}`
}

/**
 * The write problems a person can fix, in their own words. Windows reports a
 * file that Acrobat or Excel holds open as WinError 32 or 5 (Python's
 * PermissionError), which is the likeliest reason a save fails there.
 */
function plainWriteReason(text: string): string {
  if (/\[(?:Errno 28|WinError (?:112|39))\]/.test(text)) return 'The disk is full. Free some space, then try again.'
  if (/\[(?:Errno 30|WinError 19)\]/.test(text)) return 'That location is read-only. Choose another folder.'
  if (/PermissionError|\[(?:Errno (?:1|13)|WinError (?:5|32|33))\]/.test(text)) {
    return 'The file may be open in another program, or you may not have permission to save there. Close it, or choose another name or folder.'
  }
  if (/FileNotFoundError|NotADirectoryError|\[(?:Errno (?:2|20)|WinError (?:2|3|53|67))\]/.test(text)) {
    return 'A file or folder it needs is no longer there. Check that the folder still exists, then try again.'
  }
  const said = plainError(text, 'LedgerPDF could not write the file. Try again, or choose another folder.')
  return said[0].toUpperCase() + said.slice(1)
}
