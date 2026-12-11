import { useEffect, useRef, useState } from 'react'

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
export default function StampCopyDialog({ onRun, onClose }: {
  onRun: (options: StampCopyOptions) => void
  onClose: () => void
}): React.JSX.Element {
  const [header, setHeader] = useState('')
  const [footer, setFooter] = useState('Page {page} of {pages}')
  const [watermark, setWatermark] = useState('')
  const [bates, setBates] = useState('')
  const [batesStart, setBatesStart] = useState('1')
  const first = useRef<HTMLInputElement>(null)
  useEffect(() => { first.current?.focus() }, [])

  const batesOk = !bates.trim() || /^[A-Za-z0-9_-]{1,20}$/.test(bates.trim())
  const startOk = /^[1-9][0-9]{0,8}$/.test(batesStart)
  const anything = header.trim() || footer.trim() || watermark.trim() || bates.trim()
  const run = (): void => {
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
    onRun(options)
  }

  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}
      onKeyDown={(e) => { if (e.key === 'Escape') onClose() }}>
      <section className="locate-original stamp-copy-dialog" role="dialog" aria-modal="true"
        aria-labelledby="stamp-copy-title" onMouseDown={(e) => e.stopPropagation()}>
        <h2 id="stamp-copy-title">Header, footer and watermark</h2>
        <p className="lo-why">
          Makes a new stamped copy of a PDF you choose next. The original is not changed.
          Use {'{page}'}, {'{pages}'} and {'{date}'} in the text.
        </p>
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
          <button type="button" disabled={!anything || !batesOk || (!!bates.trim() && !startOk)} onClick={run}>
            Choose PDF…
          </button>
        </div>
      </section>
    </div>
  )
}
