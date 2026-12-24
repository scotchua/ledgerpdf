import { useEffect, useRef, useState } from 'react'
import type { EditCopyOriginalRequest } from '../../../shared/edit-copy'
import { dialogKeyHandler, focusReturnTarget } from '../dialog-focus'
import type { BinderPageOriginal } from '../edit-copy-original'

export interface StampCopyOptions {
  header?: { center?: string }
  footer?: { left?: string; center?: string; right?: string }
  watermark?: string
  bates_prefix?: string
  bates_start?: number
}

/**
 * Header, footer, Bates numbering and a diagonal watermark for a new copy of a
 * PDF (usually the send-out copy). The original is never changed. Fields
 * {page}, {pages} and {date} fill in per page.
 */
export default function StampCopyDialog({ binderPage = null, onRun, onClose }: {
  binderPage?: BinderPageOriginal | null
  onRun: (options: StampCopyOptions, original?: EditCopyOriginalRequest) => void
  onClose: () => void
}): React.JSX.Element {
  const [header, setHeader] = useState('')
  const [footer, setFooter] = useState('Page {page} of {pages}')
  const [watermark, setWatermark] = useState('')
  const [bates, setBates] = useState('')
  const [batesStart, setBatesStart] = useState('1')
  const dialog = useRef<HTMLElement>(null)
  const first = useRef<HTMLInputElement>(null)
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

  const batesOk = !bates.trim() || /^[A-Za-z0-9_-]{1,20}$/.test(bates.trim())
  const startOk = /^[1-9][0-9]{0,8}$/.test(batesStart)
  const anything = header.trim() || footer.trim() || watermark.trim() || bates.trim()
  const disabled = !anything || !batesOk || (!!bates.trim() && !startOk)
  const run = (useOpenOriginal: boolean): void => {
    const options: StampCopyOptions = {}
    if (header.trim()) options.header = { center: header.trim() }
    const foot: NonNullable<StampCopyOptions['footer']> = {}
    if (footer.trim()) foot.center = footer.trim()
    if (bates.trim()) {
      // The Bates number sits bottom right unless a field already places it.
      if (!`${header}${footer}`.includes('{bates}')) foot.right = '{bates}'
      options.bates_prefix = bates.trim()
      options.bates_start = Number(batesStart)
    }
    if (Object.keys(foot).length) options.footer = foot
    if (watermark.trim()) options.watermark = watermark.trim()
    onRun(options, useOpenOriginal && binderPage?.available ? binderPage.request : undefined)
  }

  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}>
      <section ref={dialog} className="locate-original stamp-copy-dialog" role="dialog" aria-modal="true"
        aria-labelledby="stamp-copy-title" tabIndex={-1} onMouseDown={(e) => e.stopPropagation()}>
        <h2 id="stamp-copy-title">Header, footer and watermark</h2>
        <p className="lo-why">
          {binderPage?.available
            ? `Makes a new stamped copy of ${binderPage.name}. The original is not changed. Use {page}, {pages} and {date} in the text.`
            : 'Makes a new stamped copy of a PDF you choose next. The original is not changed. Use {page}, {pages} and {date} in the text.'}
        </p>
        {binderPage && !binderPage.available && <p className="lo-note" role="status">{binderPage.reason}</p>}
        <label>Header <input ref={first} value={header} maxLength={200}
          onChange={(e) => setHeader(e.target.value)} placeholder="e.g. 2026 return, draft" /></label>
        <label>Footer <input value={footer} maxLength={200} onChange={(e) => setFooter(e.target.value)} /></label>
        <label>Bates prefix <input value={bates} maxLength={20} onChange={(e) => setBates(e.target.value)}
          placeholder="optional, e.g. MHPE" aria-invalid={!batesOk} /></label>
        {bates.trim() && (
          <label>Bates start <input value={batesStart} inputMode="numeric"
            onChange={(e) => setBatesStart(e.target.value)} aria-invalid={!startOk} /></label>
        )}
        <label>Watermark <input value={watermark} maxLength={60} onChange={(e) => setWatermark(e.target.value)}
          placeholder="optional, e.g. DRAFT" /></label>
        {!batesOk && <p className="lo-note">Bates prefix: letters, digits, dash or underscore only.</p>}
        <div className="lo-foot">
          <button type="button" onClick={onClose}>Cancel</button>
          {binderPage?.available ? (
            <>
              <button type="button" disabled={disabled} onClick={() => run(false)}>
                Choose a different PDF…
              </button>
              <button type="button" disabled={disabled} onClick={() => run(true)}>
                Save stamped copy…
              </button>
            </>
          ) : (
            <button type="button" disabled={disabled} onClick={() => run(false)}>
              Choose PDF…
            </button>
          )}
        </div>
      </section>
    </div>
  )
}
