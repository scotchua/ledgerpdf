import { realpath } from 'node:fs/promises'
import { ipcMain, type IpcMainInvokeEvent } from 'electron'
import { z } from 'zod'
import { OCR_PROGRAM_MISSING, type RecognizedFile } from '../shared/document-edit'
import type { DocumentFiles } from './native-editor'
import {
  OpenDocumentOriginalError, reverifyOpenDocumentOriginal, verifyOpenDocumentOriginal
} from './open-document-original'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown, options: { timeoutMs: number }) => Promise<{ ok: boolean; error?: string; result?: unknown; cancelled?: boolean }>
  authorizeOriginal: (path: string) => string
  isActiveWorkingCopy: (canonical: string) => boolean
  document: DocumentFiles
}

const request = z.array(z.strictObject({
  path: z.string().min(1).max(4096),
  sha256: z.string().regex(/^[0-9a-f]{64}$/),
  pageCount: z.number().int().positive(),
  pages: z.array(z.number().int().nonnegative()).min(1).max(100_000)
})).min(1).max(1000)

interface BatchResult {
  output_path?: unknown
  pages?: unknown[]
  skipped?: Array<{ page_index?: unknown; code?: unknown }>
}

/** Long enough for a slow computer to read this many pages. What was read by then is kept. */
const readingSeconds = (pages: number): number => Math.min(30 * 60, 4 * 60 + 15 * pages)

/** What the engine's refusal means for this file. Undefined means it only had nothing to do. */
function reason(raw: string | undefined): string | undefined {
  switch (/\bSEARCHABLE_[A-Z_]+\b/.exec(raw ?? '')?.[0]) {
    case 'SEARCHABLE_ALREADY_SEARCHABLE': return undefined
    case 'SEARCHABLE_NO_BACKEND': return OCR_PROGRAM_MISSING
    case 'SEARCHABLE_READ_FAILED': return 'The program that reads scanned pages failed or took too long on this file. Try it again.'
    case 'SEARCHABLE_NO_TEXT': return 'No readable words were found on the scanned pages.'
    case 'SEARCHABLE_SOURCE_CHANGED': return 'The file changed on disk while it was being read. Open it again.'
    case 'SEARCHABLE_SIGNED': return 'This PDF is digitally signed, and adding text would break the signature.'
    case 'SEARCHABLE_UNSUPPORTED_PDF': return 'This PDF is protected, damaged or too large to add text to.'
    case 'SEARCHABLE_TOO_MANY_PAGES': return 'LedgerPDF can read scans in PDFs of up to 500 pages, and this one is longer.'
    case 'SEARCHABLE_WRITE_FAILED': return 'LedgerPDF could not store the pages it read. Check the free space on this computer.'
    default: return 'The scanned pages could not be read.'
  }
}

/**
 * Read the scanned pages of the open document. Each file gets a private new
 * version with invisible text on those pages; the window then swaps it in. The
 * person's own files are only read.
 */
export function registerDocumentOcrIpc(deps: Dependencies): void {
  let running = false
  /** Pages tried and not read, the longest ago first, by the file they came from. A slow page must not use up every run. */
  const unread = new Map<string, Set<number>>()
  ipcMain.handle('document:recognizeText', async (event, raw: unknown): Promise<RecognizedFile[]> => {
    deps.assertTrusted(event)
    const files = request.parse(raw)
    if (running) throw new Error('Scanned pages are already being read.')
    running = true
    try {
      const out: RecognizedFile[] = []
      for (const file of files) {
        const nothing = { from: file.path, recognized: 0, alreadySearchable: 0, unread: 0, outOfTime: 0 }
        const boundary = {
          authorizeOriginal: deps.authorizeOriginal,
          isActiveWorkingCopy: deps.isActiveWorkingCopy,
          isDocumentFile: deps.document.isCurrent
        }
        let target: string | undefined
        try {
          const verified = await verifyOpenDocumentOriginal(
            { path: file.path, sha256: file.sha256, pageCount: file.pageCount, sourceIndex: 0 }, boundary)
          target = await deps.document.create(verified.canonical)
          const origin = deps.document.origin(verified.canonical)
          const before = unread.get(origin) ?? new Set<number>()
          const seconds = readingSeconds(file.pages.length)
          const res = await deps.runEngine({
            cmd: 'searchable_copy_batch', path: verified.canonical, output_path: target,
            expected_sha256: verified.sha256, page_indices: [...new Set(file.pages)], in_place: true,
            last_page_indices: [...before].filter((page) => file.pages.includes(page)),
            time_limit_seconds: seconds
            // The rest is for the last page, for checking every page it read and for writing the file.
          }, { timeoutMs: (2 * seconds + 5 * 60) * 1000 })
          if (!res.ok) {
            await deps.document.discard([target])
            if (res.cancelled) break
            const why = reason(res.error)
            out.push(why ? { ...nothing, error: why } : { ...nothing, alreadySearchable: file.pages.length })
            // Every other file would fail the same way.
            if (why === OCR_PROGRAM_MISSING) break
            continue
          }
          const result = (res.result ?? {}) as BatchResult
          const skipped = result.skipped ?? []
          for (const { page_index: page, code } of skipped) {
            if (typeof page !== 'number' || code === 'OUT_OF_TIME' || code === 'ALREADY_SEARCHABLE') continue
            before.delete(page)
            before.add(page)
          }
          unread.set(origin, before)
          const already = skipped.filter((page) => page.code === 'ALREADY_SEARCHABLE').length
          const outOfTime = skipped.filter((page) => page.code === 'OUT_OF_TIME').length
          if (result.output_path === null) {
            await deps.document.discard([target])
            out.push({ ...nothing, alreadySearchable: already, unread: skipped.length - already - outOfTime, outOfTime,
              error: 'Time ran out before any page could be read. Run it again: it starts with the pages it has not tried yet.' })
            continue
          }
          if (typeof result.output_path !== 'string' || await realpath(result.output_path) !== target) {
            throw new Error('The searchable version was not written where it was asked for.')
          }
          await reverifyOpenDocumentOriginal(verified, boundary)
          deps.assertTrusted(event)
          await deps.document.accept(target)
          out.push({ from: file.path, path: target, recognized: result.pages?.length ?? 0,
            alreadySearchable: already, unread: skipped.length - already - outOfTime, outOfTime })
        } catch (error) {
          if (target) await deps.document.discard([target])
          out.push({ ...nothing, error: error instanceof OpenDocumentOriginalError
            ? error.message : 'The scanned pages could not be read.' })
        }
      }
      return out
    } finally {
      running = false
    }
  })
}
