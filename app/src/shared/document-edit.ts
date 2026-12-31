/**
 * The private files behind an open document.
 *
 * Edit PDF and text recognition change the document that is open, not the file
 * it came from. Each change is written as a new private file next to it, and the
 * document's source is pointed at that file. Nothing the person named changes
 * until they save.
 */

/** One open document's file, exactly as the session records it. */
export interface OpenDocumentFile {
  path: string
  sha256: string
  pageCount: number
}

/** What text recognition did to one file of the open document. */
export interface RecognizedFile {
  /** The file that was read. */
  from: string
  /** The private file with searchable text, or undefined when nothing changed. */
  path?: string
  recognized: number
  /** Pages that already had text, or that could not be read. */
  alreadySearchable: number
  unread: number
  /** Scanned pages it did not get to in the time allowed. Reading again picks them up. */
  outOfTime: number
  /** Plain words for a file that could not be read at all. */
  error?: string
}

/** What a person wants when Save would replace the file they are working in. */
export type ReplaceAnswer = 'copy' | 'replace' | 'cancel'

/** What came of asking to save over the original. */
export type SaveOverOriginalResult =
  | { ok: true; snapshot: string }
  | { ok: false; cancelled: true }
  | { ok: false; cancelled?: false; error: string }

/** The app's own folder for changed pages is full, read-only or gone. The edit itself is still in the editor. */
export const EDITS_FOLDER_UNUSABLE =
  'LedgerPDF could not store the changed page, so nothing was changed. Check the free space on this computer, then try again.'

const PRIVATE = /^\.(.+?)(?:\.[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})?\.wpt-working\.pdf$/is

function baseName(file: string): string {
  return file.split(/[\\/]/).pop() ?? file
}

/** Whether this is a file the app made for itself, not one a person named. */
export function isPrivateDocumentFile(file: string): boolean {
  return PRIVATE.test(baseName(file))
}

/** The name a person knows a file by: `.Cash.<id>.wpt-working.pdf` is Cash.pdf. */
export function documentFileName(file: string): string {
  const name = baseName(file)
  const own = PRIVATE.exec(name)
  return own ? `${own[1]}.pdf` : name
}

/**
 * The name offered by the first Save. Never the name of a file the document came
 * from, edited or not, so a separate copy is what happens unless someone asks
 * for something else.
 */
export function firstSaveName(stem: string, sourcePaths: readonly string[]): string {
  const taken = sourcePaths.some((file) =>
    documentFileName(file).replace(/\.[^.]+$/, '').toLowerCase() === stem.toLowerCase())
  return `${stem}${taken ? ' (edited)' : ''}.pdf`
}

/** The commonest reason a scan cannot be read, said the same way everywhere. */
export const OCR_PROGRAM_MISSING =
  'Tesseract, the program LedgerPDF uses to read scanned pages, is missing or damaged. On Windows, reinstall LedgerPDF. On other computers, install Tesseract. Then try again.'

/** Page counts from the OCR results that were actually put into the document. */
export function appliedRecognitionCounts(
  results: readonly RecognizedFile[],
  appliedPaths: readonly string[]
): { recognized: number; unread: number; outOfTime: number } {
  const kept = new Set(appliedPaths)
  let recognized = 0
  let unread = 0
  let outOfTime = 0
  for (const result of results) {
    if (!result.path || !kept.has(result.path)) continue
    recognized += result.recognized
    unread += result.unread
    outOfTime += result.outOfTime
  }
  return { recognized, unread, outOfTime }
}
