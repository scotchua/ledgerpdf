import type { EditCopyOriginalRequest, EditCopyRecordedOrigin } from '../../shared/edit-copy'
import { isPrivateDocumentFile } from '../../shared/document-edit'
import { BINDER_SOURCE_ID, sourceOf, type Session } from './session'

/**
 * What the Edit a copy workspace may offer for the binder page being viewed.
 * This only reads the saved record. The main process re-verifies every claim
 * against its own input grants and the file's current bytes before anything opens.
 */
export type BinderPageOriginal =
  | { available: true; pageId: string; pageNumber: number; name: string; sourcePage: number; sourcePages: number;
      request: EditCopyOriginalRequest }
  | { available: false; pageId: string; pageNumber: number; reason: string }

/**
 * What a reopened binder page offers when the person picks its original by hand.
 * The record holds only a fingerprint and a physical page, never a path, so main
 * verifies whatever the person picks natively against it.
 */
export type ReboundPageChoice =
  | { available: true; pageId: string; pageNumber: number; sourcePage: number; recorded: EditCopyRecordedOrigin }
  | { available: false; pageId: string; pageNumber: number; reason: string }

const SHA256 = /^[0-9a-f]{64}$/

/**
 * Outcome of "Choose original for this page". Only 'switch' may replace the active
 * source and drop its preview. 'keep' (cancel) and 'reject' (mismatch) leave the
 * active source, replacement, preview and save capability exactly as they were.
 */
export type ChooseOriginalOutcome = 'keep' | 'reject' | 'switch'

export function chooseOriginalOutcome(
  chosen: { sha256: string; pageIndex: number; pageCount: number } | null | undefined,
  recorded: EditCopyRecordedOrigin
): ChooseOriginalOutcome {
  if (!chosen) return 'keep'
  return chosen.sha256 === recorded.sha256 && chosen.pageIndex === recorded.sourceIndex &&
    chosen.pageCount > recorded.sourceIndex ? 'switch' : 'reject'
}

/**
 * Only a page rebound to the binder's working PDF qualifies. Its saved origin is
 * usable when it is a well-formed fingerprint and physical page that does not
 * point back at the binder's own working PDF. Anything else explains why
 * automatic page matching is unavailable. Pages with a live source keep the
 * existing shortcut and return null here.
 */
export function reboundPageChoice(session: Session, pageId: string | null | undefined): ReboundPageChoice | null {
  if (!pageId) return null
  const position = session.pages.findIndex((page) => page.id === pageId)
  if (position < 0) return null
  const page = session.pages[position]
  if (page.source !== BINDER_SOURCE_ID) return null
  const pageNumber = position + 1
  const no = (reason: string): ReboundPageChoice => ({ available: false, pageId, pageNumber, reason })
  const origin = page.evidenceOrigin
  if (!origin) return no('This page has no recorded original PDF, so its page cannot be matched automatically.')
  if (typeof origin.fingerprint !== 'string' || !SHA256.test(origin.fingerprint) ||
      !Number.isSafeInteger(origin.sourceIndex) || origin.sourceIndex < 0)
    return no('This page’s recorded original is incomplete, so its page cannot be matched automatically.')
  if (origin.fingerprint === sourceOf(session, page)?.fingerprint?.sha256)
    return no('This page was changed inside the binder, so no separate original PDF is recorded for it.')
  return { available: true, pageId, pageNumber, sourcePage: origin.sourceIndex + 1,
    recorded: { sha256: origin.fingerprint, sourceIndex: origin.sourceIndex } }
}

/**
 * Resolve a page through its permanent id and its source id. A file name, a page
 * label and a binder position never choose the file or the physical page.
 */
export function binderPageOriginal(session: Session, pageId: string | null | undefined): BinderPageOriginal | null {
  if (!pageId) return null
  const position = session.pages.findIndex((page) => page.id === pageId)
  if (position < 0) return null
  const page = session.pages[position]
  const pageNumber = position + 1
  const no = (reason: string): BinderPageOriginal => ({ available: false, pageId, pageNumber, reason })

  if (page.source === BINDER_SOURCE_ID)
    return no('This page is stored in the reopened binder, which does not record its original PDF.')
  const source = sourceOf(session, page)
  if (!source) return no('This page has no recorded source file.')
  if (source.kind !== 'pdf') return no('This page does not come from a PDF.')
  const sha256 = source.fingerprint?.sha256
  if (typeof source.path !== 'string' || !source.path || typeof sha256 !== 'string' || !SHA256.test(sha256))
    return no('This page’s original PDF has no verified fingerprint.')
  if (!Number.isSafeInteger(source.nPages) || source.nPages < 1 ||
      !Number.isSafeInteger(page.index) || page.index < 0 || page.index >= source.nPages)
    return no('This page’s source page number does not fit its original PDF.')
  if (isPrivateDocumentFile(source.path))
    return no('This page was changed in this document, so it no longer matches its original PDF. Save a copy to send out, then choose that copy here.')
  if (page.evidenceOrigin && (page.evidenceOrigin.fingerprint !== sha256 || page.evidenceOrigin.sourceIndex !== page.index))
    return no('This page’s saved origin disagrees with its original PDF.')
  return {
    available: true, pageId, pageNumber, name: source.name, sourcePage: page.index + 1, sourcePages: source.nPages,
    request: { path: source.path, sha256, pageCount: source.nPages, sourceIndex: page.index }
  }
}

/**
 * The file the page in view is read from right now: the PDF as it was opened, a
 * reopened LedgerPDF file, or the version the last edit made. Edit PDF works on
 * this one, so a change lands in the open document.
 */
export function openDocumentPage(session: Session, pageId: string | null | undefined): BinderPageOriginal | null {
  const position = session.pages.findIndex((page) => page.id === pageId)
  if (position < 0) return null
  const page = session.pages[position]
  const at = { pageId: page.id, pageNumber: position + 1 }
  const source = sourceOf(session, page)
  const sha256 = source?.fingerprint?.sha256
  if (!source || !sha256 || page.index >= source.nPages)
    return { available: false, ...at, reason: 'This page has no file LedgerPDF can check, so it cannot be edited here.' }
  if (source.kind !== 'pdf')
    return { available: false, ...at, reason: 'This page was not added from a PDF, so its text cannot be edited here.' }
  return {
    available: true, ...at, name: source.name, sourcePage: page.index + 1, sourcePages: source.nPages,
    request: { path: source.path, sha256, pageCount: source.nPages, sourceIndex: page.index }
  }
}
