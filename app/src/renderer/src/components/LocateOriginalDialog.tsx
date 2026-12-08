import { useEffect, useRef } from 'react'
import { dialogKeyHandler, focusReturnTarget } from '../dialog-focus'
import type { LocatableSource } from '../locate-original'

/** Marks the visible control a person used to start Locate original. */
export const LOCATE_ORIGINAL_TRIGGER_ATTRIBUTE = 'data-locate-original-trigger'

const KIND_LABEL: Record<LocatableSource['kind'], string> = {
  pdf: 'PDF',
  image: 'Image',
  sheet: 'Spreadsheet',
  document: 'Document'
}

/**
 * Which reviewed source did you move or rename?
 *
 * Shown only when a binder has more than one, so the person names the intended
 * one instead of the app guessing from a filename. It lists files by name and
 * page count and never by folder. Choosing one hands off to the same file
 * chooser the older relink used; the answer is checked against the identity
 * recorded when the source was reviewed before anything changes.
 */
export function LocateOriginalDialog({
  sources,
  onChoose,
  onClose
}: {
  sources: LocatableSource[]
  onChoose: (sourceId: string) => void
  onClose: () => void
}): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  // The dialog owns the keyboard while open: focus enters it, Tab stays on its
  // controls in both directions, Escape closes it without changing anything, and
  // typing cannot reach the binder shortcuts behind it.
  useEffect(() => {
    const root = dialog.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    root.querySelector<HTMLElement>('button:not(:disabled)')?.focus({ preventScroll: true })
    if (!root.contains(document.activeElement)) heading.current?.focus({ preventScroll: true })
    const onKey = dialogKeyHandler({
      root: {
        querySelectorAll: (selector) => root.querySelectorAll<HTMLElement>(selector),
        focus: (focusOptions) => root.focus(focusOptions)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      const active = document.activeElement
      if (active && active !== document.body && active.isConnected && !root.contains(active)) return
      focusReturnTarget(
        opener,
        document.querySelectorAll<HTMLElement>(`[${LOCATE_ORIGINAL_TRIGGER_ATTRIBUTE}]`),
        (element) => element === document.body
      )?.focus()
    }
  }, [])

  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}>
      <section
        ref={dialog}
        className="locate-original"
        role="dialog"
        aria-modal="true"
        aria-labelledby="locate-original-title"
        aria-describedby="locate-original-why"
        tabIndex={-1}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <h2 id="locate-original-title" ref={heading} tabIndex={-1}>Locate original</h2>
        <p id="locate-original-why" className="lo-why">
          Choose the reviewed file that was moved or renamed. LedgerPDF then asks you to pick it, and
          uses it only if it is exactly the same document. Nothing is saved until you Save.
        </p>
        <ul className="lo-list">
          {sources.map((source) => (
            <li key={source.id}>
              <button
                type="button"
                className="lo-source"
                disabled={!source.canLocate}
                aria-describedby={source.canLocate ? undefined : `lo-note-${source.id}`}
                onClick={() => onChoose(source.id)}
              >
                <span className="lo-name">{source.name}</span>
                <span className="lo-meta">
                  {KIND_LABEL[source.kind]} · {source.nPages} page{source.nPages === 1 ? '' : 's'}
                  {source.pageCount !== source.nPages
                    ? ` · ${source.pageCount} in this binder` : ''}
                </span>
              </button>
              {!source.canLocate && (
                <p id={`lo-note-${source.id}`} className="lo-note">
                  No saved identity check, so a replacement cannot be verified.
                </p>
              )}
            </li>
          ))}
        </ul>
        <div className="lo-foot">
          <button type="button" onClick={onClose}>Cancel</button>
        </div>
      </section>
    </div>
  )
}
