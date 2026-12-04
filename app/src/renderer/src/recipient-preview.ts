import {
  RecipientPreviewError,
  parseRecipientPagePreview,
  recipientPreviewFailureMessage,
  type RecipientPagePreview,
  type RecipientPagePreviewReply,
  type RecipientPagePreviewRequest,
  type RecipientPreviewBinder
} from '../../shared/recipient-page-preview-desktop'

/**
 * What the Send-out dialog needs to preview one page of the recipient copy.
 *
 * A source is one frozen choice: this binder, these page-count and variance
 * options, this index decision. When any of them changes the dialog is handed a
 * new source object, and the old controller (with whatever it was showing) is
 * dropped.
 */
export interface RecipientPreviewSource {
  /** Builds the outgoing spec. Called only when a person asks for a page. */
  buildBinder: () => RecipientPreviewBinder
  binderPages: number
  /** Index pages that follow the binder pages, from the reviewed index. 0 when it is not included. */
  indexPages: number
  /** One-based physical page the person is on now, or 1. */
  currentPage: () => number
}

export type RecipientPreviewState =
  | { status: 'idle' }
  | { status: 'loading'; page: number }
  | { status: 'ready'; page: number; preview: RecipientPagePreview }
  | { status: 'failed'; page: number; message: string }

export interface RecipientPreviewController {
  getState: () => RecipientPreviewState
  subscribe: (listener: () => void) => () => void
  /** Request one physical page. Ignored while another request is running or when out of range. */
  show: (page: number) => void
  showCurrent: () => void
  /** Forget the result and refuse any reply still in flight. */
  invalidate: () => void
}

type Load = (request: RecipientPagePreviewRequest) => Promise<RecipientPagePreviewReply>

export function recipientPreviewPageCount(source: RecipientPreviewSource): number {
  return source.binderPages + source.indexPages
}

/**
 * Whether the First index page control has anything to do.
 *
 * Not while a request runs, and not while that page's picture is already shown,
 * since either would only make the engine rebuild the same copy. A request for
 * that page that failed leaves it available, so the failure can be retried.
 */
export function firstIndexPageAvailable(state: RecipientPreviewState, firstIndexPage: number | null): boolean {
  if (firstIndexPage === null || state.status === 'loading') return false
  return !(state.status === 'ready' && state.page === firstIndexPage)
}

/**
 * One request at a time, nothing automatic.
 *
 * Every page costs the engine a full rebuild of the copy, so a page is fetched
 * only on an explicit action, and never while one is already running. A reply is
 * accepted only if its generation is still current AND it parses as exactly the
 * page requested; anything else is dropped or shown as a fixed message.
 */
export function createRecipientPreviewController(source: RecipientPreviewSource, load: Load): RecipientPreviewController {
  let state: RecipientPreviewState = { status: 'idle' }
  let generation = 0
  const listeners = new Set<() => void>()
  const set = (next: RecipientPreviewState): void => {
    state = next
    for (const listener of [...listeners]) listener()
  }
  const total = recipientPreviewPageCount(source)

  function show(page: number): void {
    if (state.status === 'loading' || !Number.isSafeInteger(page) || page < 1 || page > total) return
    const run = ++generation
    const current = (): boolean => run === generation
    let binder: RecipientPreviewBinder
    try {
      binder = source.buildBinder()
    } catch {
      return set({ status: 'failed', page, message: recipientPreviewFailureMessage('invalid-request') })
    }
    set({ status: 'loading', page })
    const hasIndex = binder.bookmark_index_preview_id !== undefined
    void (async () => {
      try {
        const reply = await load({ binder, page })
        if (!current()) return
        if (!reply || typeof reply !== 'object') throw new RecipientPreviewError('invalid-result')
        if (reply.ok !== true) {
          return set({ status: 'failed', page, message: recipientPreviewFailureMessage((reply as { code?: unknown }).code) })
        }
        const preview = parseRecipientPagePreview(reply.preview, {
          page, binderPages: source.binderPages, hasIndex, indexPages: source.indexPages
        })
        set({ status: 'ready', page, preview })
      } catch (error) {
        if (!current()) return
        const code = error instanceof RecipientPreviewError ? error.code : 'unavailable'
        set({ status: 'failed', page, message: recipientPreviewFailureMessage(code) })
      }
    })()
  }

  return {
    getState: () => state,
    subscribe(listener) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    show,
    showCurrent: () => show(Math.min(Math.max(source.currentPage(), 1), total)),
    invalidate() {
      ++generation
      if (state.status !== 'idle') set({ status: 'idle' })
    }
  }
}
