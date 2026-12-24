import { useEffect, useRef } from 'react'
import type { EditCopyOriginalRequest } from '../../../shared/edit-copy'
import { dialogKeyHandler, focusReturnTarget } from '../dialog-focus'
import type { BinderPageOriginal } from '../edit-copy-original'

export type PdfCopyTool = 'sanitize' | 'compress' | 'pages' | 'ocr'

const TOOLS: Record<PdfCopyTool, { title: string; does: string; run: string }> = {
  sanitize: {
    title: 'Save a safe copy',
    does: 'Saves a new copy without metadata, scripts, attachments or hidden content.',
    run: 'Save safe copy…'
  },
  compress: {
    title: 'Save a smaller copy',
    does: 'Saves a new copy with large images made smaller.',
    run: 'Save smaller copy…'
  },
  pages: {
    title: 'Export pages as images',
    does: 'Saves every page as a PNG image in a folder you choose.',
    run: 'Choose folder…'
  },
  ocr: {
    title: 'Make every scanned page searchable',
    does: 'Reads every scanned page on this computer and saves a new searchable copy. The recognized text is an estimate.',
    run: 'Save searchable copy…'
  }
}

/** Starts a whole-document tool on the PDF behind the page in view, or on another one. */
export default function PdfCopyDialog({ tool, binderPage = null, onRun, onClose }: {
  tool: PdfCopyTool
  binderPage?: BinderPageOriginal | null
  onRun: (original?: EditCopyOriginalRequest) => void
  onClose: () => void
}): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const first = useRef<HTMLButtonElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  useEffect(() => {
    const root = dialog.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    first.current?.focus()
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
        document.querySelectorAll<HTMLElement>('.pdf-tools-trigger'),
        (element) => element === document.body
      )?.focus()
    }
  }, [])

  const { title, does, run } = TOOLS[tool]
  const open = binderPage?.available ? binderPage : null
  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}>
      <section ref={dialog} className="locate-original pdf-copy-dialog" role="dialog" aria-modal="true"
        aria-labelledby="pdf-copy-title" tabIndex={-1} onMouseDown={(e) => e.stopPropagation()}>
        <h2 id="pdf-copy-title">{title}</h2>
        <p className="lo-why">{does}</p>
        {open && <p className="lo-why">Uses <strong>{open.name}</strong>, all {open.sourcePages} {open.sourcePages === 1 ? 'page' : 'pages'}, as
          the file was added. Marks and changes made in this binder are not included.</p>}
        {binderPage && !binderPage.available && <p className="lo-note" role="status">{binderPage.reason}</p>}
        <div className="lo-foot">
          <button type="button" onClick={onClose}>Cancel</button>
          {open && <button type="button" onClick={() => onRun()}>Choose a different PDF…</button>}
          <button type="button" ref={first} className="pdf-copy-run" onClick={() => onRun(open?.request)}>
            {open ? run : 'Choose PDF…'}
          </button>
        </div>
      </section>
    </div>
  )
}
