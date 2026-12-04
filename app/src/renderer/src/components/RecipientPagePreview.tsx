import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import type { RecipientPagePreviewReply, RecipientPagePreviewRequest } from '../../../shared/recipient-page-preview-desktop'
import {
  createRecipientPreviewController,
  firstIndexPageAvailable,
  recipientPreviewPageCount,
  type RecipientPreviewSource,
  type RecipientPreviewState
} from '../recipient-preview'

type Zoom = 'fit' | 100 | 150 | 200
const ZOOMS: Array<{ value: Zoom; label: string }> = [
  { value: 'fit', label: 'Fit' },
  { value: 100, label: '100%' },
  { value: 150, label: '150%' },
  { value: 200, label: '200%' }
]

const defaultLoad = (request: RecipientPagePreviewRequest): Promise<RecipientPagePreviewReply> =>
  window.wpt.recipientPagePreview(request)

function statusText(state: RecipientPreviewState, total: number): string {
  if (state.status === 'loading') return `Preparing page ${state.page} of ${total}…`
  if (state.status !== 'ready') return ''
  const { preview } = state
  return preview.page_kind === 'index'
    ? `Showing page ${preview.page} of ${preview.page_count}, printable index page ${preview.page - preview.binder_page_count} of ${preview.index_page_count}.`
    : `Showing page ${preview.page} of ${preview.page_count}, binder page.`
}

/**
 * One page of the recipient copy as it will print, on request.
 *
 * Nothing is fetched until a person presses a button, and the picture shown is
 * always the one for the page named beside it. The component lives only while
 * the Send-out dialog is open and is rebuilt whenever its source changes, so a
 * result for an earlier binder, page, index choice or option cannot appear.
 */
export function RecipientPagePreview({ source, load = defaultLoad }: {
  source: RecipientPreviewSource
  load?: (request: RecipientPagePreviewRequest) => Promise<RecipientPagePreviewReply>
}): React.JSX.Element {
  const controller = useMemo(() => createRecipientPreviewController(source, load), [source, load])
  useEffect(() => () => controller.invalidate(), [controller])
  const state = useSyncExternalStore(controller.subscribe, controller.getState, controller.getState)
  const total = recipientPreviewPageCount(source)
  const [zoom, setZoom] = useState<Zoom>('fit')
  const [draft, setDraft] = useState('')
  useEffect(() => {
    if (state.status !== 'idle') setDraft(String(state.page))
  }, [state])

  // A changed choice (page count, options, index) discards the picture and its
  // page controls. If focus was inside them, return it to the button that starts
  // a preview rather than letting it fall to the page. Focus elsewhere is left alone.
  const startButton = useRef<HTMLButtonElement>(null)
  const hadPreview = useRef(false)
  useEffect(() => {
    if (state.status !== 'idle') { hadPreview.current = true; return }
    if (!hadPreview.current) return
    hadPreview.current = false
    const active = document.activeElement
    if (!active || active === document.body) startButton.current?.focus()
  }, [state.status])

  const busy = state.status === 'loading'
  const shown = state.status === 'idle' ? null : state.page
  const target = Number(draft)
  const draftValid = draft.trim() !== '' && Number.isInteger(target) && target >= 1 && target <= total
  const firstIndexPage = source.indexPages > 0 ? source.binderPages + 1 : null
  const firstIndexAvailable = firstIndexPageAvailable(state, firstIndexPage)
  const pngUrl = state.status === 'ready' ? `data:image/png;base64,${state.preview.png_base64}` : null

  return (
    <section className="preflight-preview" aria-label="Recipient page preview">
      <h3>Recipient page preview (optional)</h3>
      <p>
        See one page as the recipient copy will print it, with marks printed on permanently.
        Nothing is saved, and you can send the copy without viewing a page.
      </p>
      <button type="button" ref={startButton} aria-disabled={busy} onClick={() => controller.showCurrent()}>
        {busy ? 'Preparing page…' : shown === null ? 'Preview current page' : 'Preview current page again'}
      </button>

      {shown !== null && (
        <div className="preflight-preview-nav" role="group" aria-label="Choose a page to preview">
          <button type="button" aria-disabled={busy || shown <= 1} onClick={() => controller.show(shown - 1)}>
            Previous page
          </button>
          <button type="button" aria-disabled={busy || shown >= total} onClick={() => controller.show(shown + 1)}>
            Next page
          </button>
          {firstIndexPage !== null && (
            <button type="button" aria-disabled={!firstIndexAvailable}
              onClick={() => { if (firstIndexAvailable) controller.show(firstIndexPage) }}>
              First index page
            </button>
          )}
          <form onSubmit={(event) => { event.preventDefault(); if (draftValid) controller.show(target) }}>
            <label>
              Go to page
              <input type="number" inputMode="numeric" min={1} max={total} step={1} value={draft}
                aria-invalid={draft !== '' && !draftValid}
                onChange={(event) => setDraft(event.target.value)} />
            </label>
            <span aria-hidden="true">of {total}</span>
            <button type="submit" aria-disabled={busy || !draftValid}>Go</button>
          </form>
        </div>
      )}

      {state.status === 'ready' && (
        <div className="preflight-preview-zoom" role="group" aria-label="Zoom">
          {ZOOMS.map((option) => (
            <button key={option.label} type="button" aria-pressed={zoom === option.value}
              onClick={() => setZoom(option.value)}>
              {option.label}
            </button>
          ))}
        </div>
      )}

      <p className="preflight-preview-caption" role="status" aria-live="polite">
        {state.status === 'failed' ? '' : statusText(state, total)}
      </p>
      {state.status === 'failed' && (
        <p className="preflight-preview-error" role="alert">{state.message}</p>
      )}

      {state.status === 'ready' && pngUrl && (
        <div className="preflight-preview-viewer" role="region" tabIndex={0}
          aria-label={`Page ${state.preview.page} image, scrollable`}>
          <img src={pngUrl} alt={`Recipient copy page ${state.preview.page} of ${state.preview.page_count}`}
            width={state.preview.width_px} height={state.preview.height_px}
            style={zoom === 'fit'
              ? { width: '100%', height: 'auto' }
              : { width: `${Math.round(state.preview.width_px * zoom / 100)}px`, height: 'auto', maxWidth: 'none' }} />
        </div>
      )}
    </section>
  )
}
