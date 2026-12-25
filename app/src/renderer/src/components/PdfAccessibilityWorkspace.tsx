import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { PdfAccessibilityReport, PdfAccessibilitySelection } from '../../../shared/pdf-accessibility'
import type { BinderPageOriginal } from '../edit-copy-original'

type Selection = PdfAccessibilitySelection
const PAGE_LIMIT = 10

function errorText(error: unknown): string {
  const text = error instanceof Error ? error.message : ''
  if (text.includes('ACCESSIBILITY_SOURCE_CHANGED'))
    return 'The selected PDF changed or was closed. Choose it again.'
  if (text.includes('ACCESSIBILITY_OPERATION_REFUSED'))
    return 'This PDF cannot be inspected. Choose an available, unencrypted PDF up to 128 MiB.'
  if (text.includes('ACCESSIBILITY_INVALID_RANGE'))
    return 'That physical page range is unavailable. Choose the PDF again.'
  if (text.includes('ACCESSIBILITY_REPORT_INVALID'))
    return 'The inspection response could not be verified. Choose the PDF again.'
  return 'This PDF could not be inspected. Choose it again.'
}

function openOriginalErrorText(error: unknown): string {
  const text = error instanceof Error ? error.message : ''
  if (/ACCESSIBILITY_[A-Z_]+/.test(text)) return errorText(error)
  const cleaned = text.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim()
  return cleaned || 'This binder page has no verified original PDF. Choose the PDF yourself.'
}

function presenceSignal(state: 'present' | 'absent' | 'unknown'): string {
  return state === 'present' ? 'Nonblank value present'
    : state === 'absent' ? 'Missing or blank' : 'Could not determine'
}

function markedSignal(state: PdfAccessibilityReport['marked_state']): string {
  switch (state) {
    case 'marked': return 'MarkInfo explicitly says marked'
    case 'unmarked': return 'MarkInfo explicitly says unmarked'
    case 'absent': return 'No MarkInfo flag found'
    default: return 'Could not determine'
  }
}

function treeSignal(state: PdfAccessibilityReport['structure_tree_state']): string {
  switch (state) {
    case 'present': return 'Structure tree entry found'
    case 'empty': return 'Structure tree entry is empty'
    case 'absent': return 'No structure tree entry found'
    default: return 'Could not determine'
  }
}

function textSignal(state: PdfAccessibilityReport['pages'][number]['text_state']): string {
  return state === 'present' ? 'Extractable text found'
    : state === 'none' ? 'No extractable text found' : 'Could not determine'
}

function validPageReply(reply: PdfAccessibilityReport, selected: Selection, start: number): boolean {
  return reply.source_sha256 === selected.report.source_sha256 &&
    reply.page_count === selected.report.page_count &&
    reply.start_page_index === start && reply.limit > 0 && reply.limit <= PAGE_LIMIT &&
    reply.pages.length > 0 && reply.pages.length <= reply.limit &&
    reply.pages.every((page, index) => page.page_index === start + index)
}

export function PdfAccessibilityWorkspace({ binderPage = null, onClose }: { binderPage?: BinderPageOriginal | null; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const chooseButton = useRef<HTMLButtonElement>(null)
  const previousButton = useRef<HTMLButtonElement>(null)
  const nextButton = useRef<HTMLButtonElement>(null)
  const pageFocus = useRef<'previous' | 'next' | null>(null)
  const closeRef = useRef<() => void>(() => {})
  const generation = useRef(0)
  const selectionRef = useRef<Selection | null>(null)
  const binderSelection = useRef<Selection | null>(null)
  const initialBinderPageRef = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const choosingRef = useRef(false)
  const readingRef = useRef(false)
  const [selection, setSelection] = useState<Selection | null>(null)
  const [report, setReport] = useState<PdfAccessibilityReport | null>(null)
  const [choosing, setChoosing] = useState(false)
  const [reading, setReading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const release = (selected: Selection | null): void => {
    if (selected) void window.wpt.accessibilityClose(selected.sourceId).catch(() => {})
  }

  const close = (): void => {
    ++generation.current
    onClose()
  }
  closeRef.current = close

  useLayoutEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    chooseButton.current?.focus()
    return () => {
      ++generation.current
      release(selectionRef.current)
      selectionRef.current = null
      if (background) background.inert = false
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  useLayoutEffect(() => {
    if (reading || choosing) {
      if (dialog.current && !dialog.current.contains(document.activeElement)) dialog.current.focus()
      return
    }
    const direction = pageFocus.current
    if (direction) {
      pageFocus.current = null
      const preferred = direction === 'next' ? nextButton.current : previousButton.current
      const fallback = direction === 'next' ? previousButton.current : nextButton.current
      if (preferred && !preferred.disabled) preferred.focus()
      else if (fallback && !fallback.disabled) fallback.focus()
      else chooseButton.current?.focus()
    } else if (!report && dialog.current && !dialog.current.contains(document.activeElement)) {
      chooseButton.current?.focus()
    }
  }, [reading, choosing, report])

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeRef.current()
        return
      }
      if (event.key !== 'Tab' || !dialog.current) return
      const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled)')]
        .filter((item) => item.offsetParent !== null)
      if (!controls.length) return
      const current = document.activeElement
      if (!dialog.current.contains(current) || current === dialog.current ||
          (event.shiftKey && current === controls[0]) ||
          (!event.shiftKey && current === controls.at(-1))) {
        event.preventDefault()
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setNotice(initial.reason)
      return
    }
    const run = ++generation.current
    setChoosing(true)
    setError('')
    setNotice('')
    void (async () => {
      try {
        const opened = await window.wpt.accessibilityOpenOriginal(initial.request)
        if (run !== generation.current) {
          release(opened)
          return
        }
        if (opened.report.page_count < 1 ||
            !validPageReply(opened.report, opened, opened.report.start_page_index)) {
          release(opened)
          throw new Error('ACCESSIBILITY_REPORT_INVALID')
        }
        selectionRef.current = opened
        binderSelection.current = opened
        setSelection(opened)
        setReport(opened.report)
      } catch (cause) {
        if (run === generation.current) setNotice(openOriginalErrorText(cause))
      } finally {
        if (run === generation.current) setChoosing(false)
      }
    })()
  }, [openAgain])

  const choose = async (): Promise<void> => {
    if (choosingRef.current) return
    choosingRef.current = true
    const run = ++generation.current
    const ownFile = selectionRef.current !== null && selectionRef.current !== binderSelection.current
    release(selectionRef.current)
    selectionRef.current = null
    readingRef.current = false
    pageFocus.current = null
    setSelection(null)
    setReport(null)
    setReading(false)
    setChoosing(true)
    setError('')
    setNotice('')
    try {
      const picked = await window.wpt.accessibilityChoose()
      if (run !== generation.current) {
        release(picked)
        return
      }
      if (!picked) {
        if (!ownFile) setOpenAgain(n => n + 1)
        return
      }
      if (picked.report.start_page_index !== 0 || picked.report.page_count < 1 ||
          !validPageReply(picked.report, picked, 0)) {
        release(picked)
        throw new Error('ACCESSIBILITY_REPORT_INVALID')
      }
      selectionRef.current = picked
      setSelection(picked)
      setReport(picked.report)
    } catch (cause) {
      if (run === generation.current) setError(errorText(cause))
    } finally {
      choosingRef.current = false
      if (run === generation.current) setChoosing(false)
    }
  }

  const inspect = async (start: number, direction: 'previous' | 'next'): Promise<void> => {
    const selected = selectionRef.current
    if (!selected || readingRef.current || choosingRef.current) return
    if (start < 0 || start >= selected.report.page_count) return
    readingRef.current = true
    pageFocus.current = direction
    const run = ++generation.current
    setReading(true)
    setError('')
    try {
      const next = await window.wpt.accessibilityRead(selected.sourceId, start, PAGE_LIMIT)
      if (run !== generation.current || selectionRef.current !== selected) return
      if (!validPageReply(next, selected, start))
        throw new Error('ACCESSIBILITY_REPORT_INVALID')
      setReport(next)
    } catch (cause) {
      if (run === generation.current) {
        release(selected)
        selectionRef.current = null
        setSelection(null)
        setReport(null)
        setError(errorText(cause))
      }
    } finally {
      if (run === generation.current) {
        readingRef.current = false
        setReading(false)
      }
    }
  }

  const first = report ? report.start_page_index + 1 : 0
  const last = report ? report.start_page_index + report.pages.length : 0

  return createPortal(
    <div className="pdf-accessibility-backdrop">
      <section className="pdf-accessibility-workspace" role="dialog" aria-modal="true"
        aria-labelledby="pdf-accessibility-title" ref={dialog} tabIndex={-1}>
        <header className="pdf-accessibility-head">
          <div>
            <h2 id="pdf-accessibility-title">Inspect PDF accessibility signals</h2>
            <p>Choose a saved PDF. This inspection does not change it or the open binder.</p>
          </div>
          <button type="button" className="pdf-accessibility-close" onClick={close}>Close</button>
        </header>
        <div className="pdf-accessibility-source">
          <button type="button" ref={chooseButton} onClick={() => void choose()} disabled={choosingRef.current}>
            {selection ? 'Choose another PDF…' : 'Choose PDF…'}
          </button>
          {selection && <strong dir="auto" title={selection.name}>{selection.name}</strong>}
          {choosing && <span role="status">Inspecting PDF…</span>}
        </div>
        <p className="pdf-accessibility-caveat">These signals do not establish reading order or accessibility compliance. Extractable text alone cannot tell whether a page is accessible.</p>
        {notice && <p className="pdf-accessibility-notice" role="status">{notice}</p>}
        {error && <p className="pdf-accessibility-error" role="alert">{error}</p>}
        {selection && report && <>
          <div className="pdf-accessibility-summary">
            <h3>Document signals</h3>
            <dl>
              <div><dt>Information dictionary title</dt><dd>{presenceSignal(report.title_state)}</dd></div>
              <div><dt>Catalog language</dt><dd>{presenceSignal(report.language_state)}</dd></div>
              <div><dt>Marked flag</dt><dd>{markedSignal(report.marked_state)}</dd></div>
              <div><dt>Structure tree</dt><dd>{treeSignal(report.structure_tree_state)}</dd></div>
            </dl>
          </div>
          <section className="pdf-accessibility-pages" aria-label="Physical page text inspection">
            <div className="pdf-accessibility-page-head">
              <div>
                <h3>Physical pages</h3>
                <p className="pdf-accessibility-range" aria-live="polite">
                  Pages {first}–{last} of {report.page_count}
                </p>
              </div>
              <div className="pdf-accessibility-navigation">
                <button type="button" ref={previousButton}
                  onClick={() => void inspect(Math.max(0, report.start_page_index - PAGE_LIMIT), 'previous')}
                  disabled={reading || report.start_page_index === 0}>Previous 10</button>
                <button type="button" ref={nextButton}
                  onClick={() => { if (report.next_page_index !== null) void inspect(report.next_page_index, 'next') }}
                  disabled={reading || report.next_page_index === null}>Next 10</button>
              </div>
            </div>
            {reading && <p role="status">Inspecting pages…</p>}
            <ol className="pdf-accessibility-page-list" start={first}>
              {report.pages.map((page) => <li key={page.page_index}>
                <span>Page {page.page_index + 1}</span>
                <strong>{textSignal(page.text_state)}</strong>
              </li>)}
            </ol>
          </section>
        </>}
      </section>
    </div>, document.body
  )
}
