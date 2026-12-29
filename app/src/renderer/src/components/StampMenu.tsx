import { useEffect, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
import { MARK_COLOR, STAMP_MAX_LEN, type Legend, type Session } from '../session'
import type { GraphicAsset, GraphicStamp } from '../../../shared/graphic-stamps'
import type {
  StampLibrary, StampLibraryDecision, StampLibraryPreview
} from '../../../shared/stamp-library'

export interface StampLibraryImportPlan {
  library: StampLibrary
  preview: StampLibraryPreview
  baseSession: Session
  baseRevision: number
}

export function StampLibraryImportPreview({
  plan, decisions, busy, existingAssets, onDecision, onCancel, onApply
}: {
  plan: StampLibraryImportPlan
  decisions: Record<string, StampLibraryDecision>
  busy: boolean
  existingAssets: Record<string, GraphicAsset>
  onDecision: (stamp: string, choice: StampLibraryDecision) => void
  onCancel: () => void
  onApply: () => void
}): React.JSX.Element {
  const choicesComplete = plan.preview.conflicts.every((item) =>
    decisions[item.stamp] === 'keep-existing' ||
    (!item.inUse && decisions[item.stamp] === 'use-imported')
  ) && plan.preview.graphicConflicts.every((item) =>
    decisions[item.key] === 'keep-existing' || decisions[item.key] === 'use-imported')
  const hasChanges = plan.preview.additions.length > 0 ||
    plan.preview.conflicts.some((item) => decisions[item.stamp] === 'use-imported') ||
    plan.preview.graphicAdditions.length > 0 ||
    plan.preview.graphicConflicts.some((item) => decisions[item.key] === 'use-imported')
  return <section className="stamp-library-preview" aria-label="Stamp library import preview">
    <div className="menu-title">Review library import</div>
    <p className="menu-note">
      {plan.preview.additions.length} addition(s), {plan.preview.unchanged.length} already matching,
      {' '}{plan.preview.conflicts.length} meaning conflict(s);{' '}
      {plan.preview.graphicAdditions.length} graphic addition(s),{' '}
      {plan.preview.graphicConflicts.length} graphic conflict(s).
    </p>
    {plan.preview.additions.map((item) => (
      <div className="stamp-library-row" key={`add:${item.stamp}`}>
        <b>{item.stamp}</b>
        <span>{item.incomingMeaning ?? 'No meaning in library'}</span>
      </div>
    ))}
    {plan.preview.conflicts.map((item) => (
      <fieldset className="stamp-library-conflict" key={item.stamp}>
        <legend>{item.stamp} meaning conflict</legend>
        <p>Current: {item.existingMeaning ?? 'No meaning recorded'}</p>
        <p>Library: {item.incomingMeaning}</p>
        {item.inUse && <p className="stamp-library-warning">This stamp is already on a page. Keep its current meaning to preserve the review record.</p>}
        <label>
          <input type="radio" name={`library-${item.stamp}`} value="keep-existing"
            checked={decisions[item.stamp] === 'keep-existing'}
            onChange={() => onDecision(item.stamp, 'keep-existing')} />
          Keep current meaning
        </label>
        {!item.inUse && <label>
          <input type="radio" name={`library-${item.stamp}`} value="use-imported"
            checked={decisions[item.stamp] === 'use-imported'}
            onChange={() => onDecision(item.stamp, 'use-imported')} />
          Use library meaning
        </label>}
      </fieldset>
    ))}
    {plan.preview.graphicAdditions.map((item) => {
      const asset = plan.library.version === 2 ? plan.library.graphicAssets[item.incoming.assetId] : undefined
      return <div className="stamp-library-row" key={item.key}>
        {asset && <img className="stamp-graphic-icon" src={`data:image/png;base64,${asset.pngBase64}`} alt="" />}
        <b>{item.label}</b><span>{item.incoming.meaning}</span>
      </div>
    })}
    {plan.preview.graphicConflicts.map((item) => {
      const current = item.existing && existingAssets[item.existing.assetId]
      const incoming = plan.library.version === 2 ? plan.library.graphicAssets[item.incoming.assetId] : undefined
      return <fieldset className="stamp-library-conflict" key={item.key}>
        <legend>{item.label} graphic conflict</legend>
        <div className="stamp-graphic-compare">
          <span>{current && <img src={`data:image/png;base64,${current.pngBase64}`} alt="Current artwork" />}
            Current: {item.existing?.meaning}</span>
          <span>{incoming && <img src={`data:image/png;base64,${incoming.pngBase64}`} alt="Library artwork" />}
            Library: {item.incoming.meaning}</span>
        </div>
        {item.inUse && <p>Marks already placed keep their own artwork and meaning.</p>}
        <label><input type="radio" name={`library-${item.key}`} checked={decisions[item.key] === 'keep-existing'}
          onChange={() => onDecision(item.key, 'keep-existing')} />Keep current graphic</label>
        <label><input type="radio" name={`library-${item.key}`} checked={decisions[item.key] === 'use-imported'}
          onChange={() => onDecision(item.key, 'use-imported')} />Use library graphic for future placements</label>
      </fieldset>
    })}
    <div className="stamp-library-actions">
      <button onClick={onCancel}>Cancel import</button>
      <button className="primary" disabled={!choicesComplete || !hasChanges || busy} onClick={onApply}>Import library</button>
    </div>
    {!hasChanges && <p className="menu-note">No changes selected for import.</p>}
    <p className="menu-note">Text stamp meanings appear in Legend. Graphic meanings are pinned to each placed mark.</p>
  </section>
}

/**
 * Draw a signature or initials with the mouse, pen or a finger. The result is
 * a transparent PNG that goes through the same canonical check as a chosen
 * PNG, then becomes an ordinary graphic stamp. Not a certificate signature.
 */
function SignaturePad({ busy, onUse }: { busy: boolean; onUse: (pngBase64: string) => void }): React.JSX.Element {
  const canvas = useRef<HTMLCanvasElement>(null)
  const drawing = useRef(false)
  const [inked, setInked] = useState(false)
  const point = (e: React.PointerEvent<HTMLCanvasElement>): [number, number] => {
    const box = e.currentTarget.getBoundingClientRect()
    return [(e.clientX - box.left) * (e.currentTarget.width / box.width),
      (e.clientY - box.top) * (e.currentTarget.height / box.height)]
  }
  const [typed, setTyped] = useState('')
  const clear = (): void => {
    const c = canvas.current
    c?.getContext('2d')?.clearRect(0, 0, c.width, c.height)
    setInked(false)
  }
  /** Typing a name draws it in a script face instead; drawing over it still works. */
  const type = (name: string): void => {
    setTyped(name)
    const c = canvas.current
    const ctx = c?.getContext('2d')
    if (!c || !ctx) return
    ctx.clearRect(0, 0, c.width, c.height)
    const text = name.trim()
    if (!text) { setInked(false); return }
    let size = 96
    ctx.font = `italic ${size}px "Snell Roundhand", "Segoe Script", "Brush Script MT", cursive`
    while (size > 24 && ctx.measureText(text).width > c.width - 40) {
      size -= 4
      ctx.font = `italic ${size}px "Snell Roundhand", "Segoe Script", "Brush Script MT", cursive`
    }
    ctx.fillStyle = '#1a1a1a'
    ctx.textBaseline = 'middle'
    ctx.fillText(text, 20, c.height / 2)
    setInked(true)
  }
  return <div className="stamp-signature-pad">
    <label>Type a name <input value={typed} maxLength={60} disabled={busy}
      onChange={(e) => type(e.target.value)} placeholder="or draw below" /></label>
    <canvas ref={canvas} width={600} height={200} aria-label="Signature drawing area"
      style={{ width: 300, height: 100, border: '1px solid currentColor', touchAction: 'none', background: 'white' }}
      onPointerDown={(e) => {
        const ctx = e.currentTarget.getContext('2d')
        if (!ctx) return
        e.currentTarget.setPointerCapture(e.pointerId)
        drawing.current = true
        ctx.lineWidth = 4
        ctx.lineCap = 'round'
        ctx.lineJoin = 'round'
        ctx.strokeStyle = '#1a1a1a'
        ctx.beginPath()
        ctx.moveTo(...point(e))
      }}
      onPointerMove={(e) => {
        if (!drawing.current) return
        const ctx = e.currentTarget.getContext('2d')
        if (!ctx) return
        ctx.lineTo(...point(e))
        ctx.stroke()
        setInked(true)
      }}
      onPointerUp={() => { drawing.current = false }}
      onPointerCancel={() => { drawing.current = false }} />
    <div>
      <button onClick={() => { setTyped(''); clear() }} disabled={busy}>Clear</button>
      <button disabled={busy || !inked} onClick={() => {
        const data = canvas.current?.toDataURL('image/png') ?? ''
        onUse(data.replace(/^data:image\/png;base64,/, ''))
      }}>Use this signature</button>
    </div>
  </div>
}

/**
 * The firm's own tickmarks, grouped behind one control.
 *
 * They used to sit loose in the toolbar, one arm button and one × per stamp.
 * That was fine for the two or three a reviewer types by hand, and fell apart
 * the moment the legend's presets made eleven of them a single click away: the
 * ribbon filled edge to edge with "GL × TB × CF × F × C × CE ×" and the tools
 * that matter were pushed off the end.
 *
 * Two behaviours in one control, which is the point:
 *
 * - The BUTTON arms the stamp you used last. Marking a workpaper means the same
 *   stamp forty times, and putting a menu in front of the second one would be a
 *   tax on the common case.
 * - The CARET opens the list, where each stamp shows what it MEANS. The legend
 *   is what makes a tickmark evidence, so the meaning belongs where the stamp is
 *   chosen, not only in a panel someone has to know to open.
 *
 * Removal lives in the menu rather than the ribbon: dropping a stamp is a rare,
 * deliberate act, and an × sitting permanently beside a tool you click all day
 * is a misfire waiting to happen.
 */
export function StampMenu({
  stamps,
  legend,
  graphicStamps,
  graphicAssets,
  armedText,
  armedGraphic,
  onArm,
  onArmGraphic,
  onAdd,
  onRemove,
  onChooseGraphic,
  onDrawnGraphic,
  onAddGraphic,
  onRemoveGraphic,
  onExportLibrary,
  onLoadLibrary,
  onApplyLibrary
}: {
  stamps: string[]
  legend: Legend
  graphicStamps: GraphicStamp[]
  graphicAssets: Record<string, GraphicAsset>
  armedText: string | null
  armedGraphic: { stamp: GraphicStamp; asset: GraphicAsset } | null
  onArm: (text: string) => void
  onArmGraphic: (label: string) => void
  onAdd: (text: string, meaning: string) => void
  onRemove: (text: string) => void
  onChooseGraphic: () => Promise<GraphicAsset | null>
  /** Turn a drawn signature (PNG, base64) into canonical stamp artwork. */
  onDrawnGraphic?: (pngBase64: string) => Promise<GraphicAsset>
  onAddGraphic: (stamp: GraphicStamp, asset: GraphicAsset,
    decision?: 'keep-existing' | 'use-imported') => void
  onRemoveGraphic: (label: string) => void
  onExportLibrary: () => Promise<string | null>
  onLoadLibrary: () => Promise<StampLibraryImportPlan | null>
  onApplyLibrary: (plan: StampLibraryImportPlan, decisions: Record<string, StampLibraryDecision>,
    isActive: () => boolean) => Promise<void> | void
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [signaturePad, setSignaturePad] = useState(false)
  const [draft, setDraft] = useState('')
  const [meaningDraft, setMeaningDraft] = useState('')
  const [libraryPlan, setLibraryPlan] = useState<StampLibraryImportPlan | null>(null)
  const [libraryDecisions, setLibraryDecisions] = useState<Record<string, StampLibraryDecision>>({})
  const [libraryError, setLibraryError] = useState('')
  const [libraryBusy, setLibraryBusy] = useState(false)
  const [graphicAsset, setGraphicAsset] = useState<GraphicAsset | null>(null)
  const [graphicLabel, setGraphicLabel] = useState('')
  const [graphicMeaning, setGraphicMeaning] = useState('')
  const [graphicDecision, setGraphicDecision] = useState<{
    conflict: string; choice: StampLibraryDecision
  } | null>(null)
  const [graphicBusy, setGraphicBusy] = useState(false)
  const [graphicError, setGraphicError] = useState('')
  // The stamp the button arms. Remembered across openings so the button is a
  // repeat of what you are actually doing, not always the first in the list.
  const [last, setLast] = useState<string | null>(null)
  const [lastGraphic, setLastGraphic] = useState<string | null>(null)
  const wrap = useRef<HTMLDivElement>(null)
  const importOperation = useRef(0)

  const cancelLibraryPreview = (): void => {
    importOperation.current++
    setLibraryPlan(null)
    setLibraryDecisions({})
    setLibraryError('')
    setLibraryBusy(false)
  }

  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent): void => {
      if (!wrap.current?.contains(e.target as Node)) {
        cancelLibraryPreview()
        setOpen(false)
      }
    }
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        cancelLibraryPreview()
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', away)
    document.addEventListener('keydown', esc, true)
    return () => {
      document.removeEventListener('pointerdown', away)
      document.removeEventListener('keydown', esc, true)
    }
  }, [open])

  // A stamp armed from anywhere — a keyboard shortcut, the legend panel —
  // becomes the one the button repeats.
  useEffect(() => {
    if (armedText && stamps.includes(armedText)) { setLast(armedText); setLastGraphic(null) }
  }, [armedText, stamps])

  useEffect(() => {
    if (armedGraphic && graphicStamps.some((stamp) => stamp.label === armedGraphic.stamp.label)) {
      setLastGraphic(armedGraphic.stamp.label)
    }
  }, [armedGraphic, graphicStamps])

  const primary = last && stamps.includes(last) ? last : (stamps[0] ?? null)
  const primaryGraphic = graphicStamps.find((stamp) => stamp.label === lastGraphic) ??
    (!primary ? graphicStamps[0] : undefined)
  const armedPrevious = !!primaryGraphic && !!armedGraphic &&
    armedGraphic.stamp.label === primaryGraphic.label &&
    (armedGraphic.stamp.assetId !== primaryGraphic.assetId || armedGraphic.stamp.meaning !== primaryGraphic.meaning)
  const armedOutsidePalette = !!armedGraphic && !graphicStamps.some(stamp => stamp.label === armedGraphic.stamp.label)
  const shownGraphic = armedPrevious ? armedGraphic.stamp : primaryGraphic
  const primaryArtwork = armedPrevious ? armedGraphic.asset : primaryGraphic && graphicAssets[primaryGraphic.assetId]
  const armedHere = primaryGraphic ? armedGraphic?.stamp.label === primaryGraphic.label : !!armedText && armedText === primary
  const existingGraphic = graphicStamps.find((stamp) => stamp.label === graphicLabel.trim())
  const graphicConflict = !!existingGraphic && !!graphicAsset &&
    (existingGraphic.assetId !== graphicAsset.id || existingGraphic.meaning !== graphicMeaning.trim())
  const conflictIdentity = graphicConflict
    ? JSON.stringify([graphicLabel.trim(), graphicMeaning.trim(), graphicAsset?.id,
      existingGraphic?.assetId, existingGraphic?.meaning]) : ''
  const selectedGraphicDecision = graphicDecision?.conflict === conflictIdentity
    ? graphicDecision.choice : undefined

  useEffect(() => {
    setGraphicDecision(null)
  }, [existingGraphic?.assetId, existingGraphic?.meaning])

  const commit = (): void => {
    const text = draft.trim()
    setDraft('')
    const meaning = meaningDraft.trim()
    setMeaningDraft('')
    if (text) onAdd(text, meaning)
  }

  const chooseGraphic = async (): Promise<void> => {
    setGraphicBusy(true)
    setGraphicError('')
    try {
      const asset = await onChooseGraphic()
      if (asset) { setGraphicAsset(asset); setGraphicDecision(null) }
    } catch (error) {
      setGraphicError(plainError(error, 'That picture could not be used. Try another PNG or JPEG.'))
    } finally {
      setGraphicBusy(false)
    }
  }

  const commitGraphic = (): void => {
    if (!graphicAsset) return
    const label = graphicLabel.trim()
    const meaning = graphicMeaning.trim()
    if (!label || !meaning || (graphicConflict && !selectedGraphicDecision)) return
    try {
      onAddGraphic({ label, meaning, assetId: graphicAsset.id }, graphicAsset,
        graphicConflict ? selectedGraphicDecision : undefined)
      setLastGraphic(label)
      setGraphicAsset(null)
      setGraphicLabel('')
      setGraphicMeaning('')
      setGraphicDecision(null)
      setGraphicError('')
      setOpen(false)
    } catch (error) {
      setGraphicError(plainError(error, 'That picture could not be used. Try another PNG or JPEG.'))
    }
  }

  const loadLibrary = async (): Promise<void> => {
    const operation = ++importOperation.current
    setLibraryBusy(true)
    setLibraryError('')
    try {
      const plan = await onLoadLibrary()
      if (importOperation.current !== operation) return
      if (plan) {
        setLibraryPlan(plan)
        setLibraryDecisions({})
      }
    } catch (error) {
      if (importOperation.current === operation) setLibraryError(plainError(error, 'The stamp library could not be read or saved. Try again.'))
    } finally {
      if (importOperation.current === operation) setLibraryBusy(false)
    }
  }

  const exportLibrary = async (): Promise<void> => {
    setLibraryBusy(true)
    setLibraryError('')
    try { await onExportLibrary() }
    catch (error) { setLibraryError(plainError(error, 'The stamp library could not be read or saved. Try again.')) }
    finally { setLibraryBusy(false) }
  }

  const applyLibrary = async (): Promise<void> => {
    if (!libraryPlan) return
    const operation = ++importOperation.current
    const plan = libraryPlan
    const decisions = libraryDecisions
    setLibraryError('')
    setLibraryBusy(true)
    try {
      await onApplyLibrary(plan, decisions, () => importOperation.current === operation)
      if (importOperation.current !== operation) return
      setLibraryPlan(null)
      setLibraryDecisions({})
      setOpen(false)
    } catch (error) {
      if (importOperation.current === operation) setLibraryError(plainError(error, 'The stamp library could not be read or saved. Try again.'))
    } finally {
      if (importOperation.current === operation) setLibraryBusy(false)
    }
  }

  return (
    <span className="stampmenu" ref={wrap}>
      <button
        className={`stamp-primary${armedHere ? ' on' : ''}`}
        disabled={!primary && !primaryGraphic}
        style={primaryGraphic ? undefined : primary ? { color: MARK_COLOR.text } : undefined}
        onClick={() => armedPrevious ? setOpen(true) : primaryGraphic ? onArmGraphic(primaryGraphic.label) : primary && onArm(primary)}
        title={
          armedPrevious
            ? `Armed previous graphic definition “${armedGraphic!.stamp.label}” — ${armedGraphic!.stamp.meaning}. Open the menu to use the current palette definition.`
            : primaryGraphic
            ? `Place graphic stamp “${primaryGraphic.label}” — ${primaryGraphic.meaning}`
            : primary
            ? `Place "${primary}"${legend[primary] ? ` — ${legend[primary]}` : ''}`
            : 'Your firm’s own tickmarks. Open the list to add one.'
        }
      >
        {shownGraphic ? <>{primaryArtwork
          ? <img src={`data:image/png;base64,${primaryArtwork.pngBase64}`} alt="" aria-hidden="true" />
          : <span className="stamp-graphic-missing">?</span>}{shownGraphic.label}</> : primary ?? 'Stamps'}
      </button>
      <button
        className={`stamp-caret${open ? ' on' : ''}`}
        onClick={() => { if (open) cancelLibraryPreview(); setOpen((v) => !v) }}
        aria-label="Open stamp menu"
        aria-expanded={open}
        title="Choose a stamp, add one, or see what each means"
      >
        ▾
      </button>
      {(armedPrevious || armedOutsidePalette) && <span className="stamp-armed-previous"
        title={`Next page click places ${armedGraphic!.stamp.label}: ${armedGraphic!.stamp.meaning}`}>
        Armed: {armedOutsidePalette && `${armedGraphic!.stamp.label} · `}{armedGraphic!.stamp.meaning} (previous)
      </span>}

      {open && (
        <div className="menu stamp-panel">
          {libraryPlan ? (
            <StampLibraryImportPreview
              plan={libraryPlan} decisions={libraryDecisions} busy={libraryBusy} existingAssets={graphicAssets}
              onDecision={(stamp, choice) => setLibraryDecisions((current) => ({ ...current, [stamp]: choice }))}
              onCancel={cancelLibraryPreview}
              onApply={() => void applyLibrary()}
            />
          ) : <>
          <div className="menu-title">Your stamps</div>
          {stamps.length === 0 ? (
            <p className="menu-note">
              None yet. Type letters below, or open Legend to add a standard set in one click.
            </p>
          ) : (
            <div className="stamp-rows">
              {stamps.map((s) => (
                <div key={s} className={`stamp-row${armedText === s ? ' on' : ''}`}>
                  <button
                    className="stamp-row-arm"
                    onClick={() => {
                      onArm(s)
                      setLast(s)
                      setOpen(false)
                    }}
                  >
                    <span className="stamp-row-letters" style={{ color: MARK_COLOR.text }}>
                      {s}
                    </span>
                    <span className="stamp-row-meaning">
                      {legend[s] || <em>no meaning recorded</em>}
                    </span>
                  </button>
                  <button
                    className="stamp-row-drop"
                    onClick={() => onRemove(s)}
                    title={`Remove "${s}" from the palette. Marks already placed stay exactly as they are.`}
                  >
                    Remove
                  </button>
                </div>
              ))}
            </div>
          )}
          <div className="menu-title">Graphic stamps</div>
          {graphicStamps.length === 0 ? <p className="menu-note">No graphic stamps yet.</p> :
            <div className="stamp-rows">
              {graphicStamps.map((stamp) => {
                const artwork = graphicAssets[stamp.assetId]
                const matchesArmed = armedGraphic?.stamp.label === stamp.label &&
                  armedGraphic.stamp.assetId === stamp.assetId && armedGraphic.stamp.meaning === stamp.meaning
                return <div key={stamp.label} className={`stamp-row${matchesArmed ? ' on' : ''}`}>
                  <button className="stamp-row-arm" aria-label={`Place graphic stamp ${stamp.label}`}
                    onClick={() => { onArmGraphic(stamp.label); setLastGraphic(stamp.label); setOpen(false) }}>
                    {artwork ? <img className="stamp-graphic-icon" src={`data:image/png;base64,${artwork.pngBase64}`}
                      alt="" aria-hidden="true" /> : <span className="stamp-graphic-missing">?</span>}
                    <span className="stamp-row-meaning"><b>{stamp.label}</b><small>{stamp.meaning}</small></span>
                  </button>
                  <button className="stamp-row-drop" onClick={() => {
                    onRemoveGraphic(stamp.label)
                    if (lastGraphic === stamp.label) setLastGraphic(null)
                  }} title={`Remove graphic stamp ${stamp.label} from the palette. Placed marks keep their artwork.`}>Remove</button>
                </div>
              })}
            </div>}
          <div className="stamp-graphic-add">
            <button disabled={graphicBusy} onClick={() => void chooseGraphic()}>Choose PNG…</button>
            {onDrawnGraphic && <button disabled={graphicBusy} className="stamp-signature-draw"
              onClick={() => setSignaturePad((v) => !v)}>Draw or type a signature…</button>}
            {signaturePad && onDrawnGraphic && <SignaturePad busy={graphicBusy} onUse={async (png) => {
              setGraphicBusy(true)
              setGraphicError('')
              try {
                const asset = await onDrawnGraphic(png)
                setGraphicAsset(asset)
                setGraphicDecision(null)
                setSignaturePad(false)
              } catch (error) {
                setGraphicError(plainError(error, 'That picture could not be used. Try another PNG or JPEG.'))
              } finally {
                setGraphicBusy(false)
              }
            }} />}
            {graphicAsset && <>
              <div className="stamp-graphic-preview">
                <img src={`data:image/png;base64,${graphicAsset.pngBase64}`} alt="Selected graphic stamp artwork" />
                <span>{graphicAsset.width} × {graphicAsset.height} pixels</span>
              </div>
              <label>Graphic label <input value={graphicLabel} maxLength={60}
                onChange={(event) => { setGraphicLabel(event.target.value); setGraphicDecision(null) }} /></label>
              <label>Graphic meaning <input value={graphicMeaning} maxLength={120}
                onChange={(event) => { setGraphicMeaning(event.target.value); setGraphicDecision(null) }} /></label>
              {graphicConflict && <fieldset className="stamp-library-conflict">
                <legend>Graphic label already exists</legend>
                <p>Current: {existingGraphic?.meaning}</p>
                <p>Selected: {graphicMeaning.trim()}</p>
                <label><input type="radio" name="graphic-conflict" checked={selectedGraphicDecision === 'keep-existing'}
                  onChange={() => setGraphicDecision({ conflict: conflictIdentity, choice: 'keep-existing' })} />Keep current graphic</label>
                <label><input type="radio" name="graphic-conflict" checked={selectedGraphicDecision === 'use-imported'}
                  onChange={() => setGraphicDecision({ conflict: conflictIdentity, choice: 'use-imported' })} />Use selected graphic for future placements</label>
                <p>Marks already placed keep their artwork and meaning.</p>
              </fieldset>}
              <button className="primary" disabled={!graphicLabel.trim() || !graphicMeaning.trim() ||
                (graphicConflict && !selectedGraphicDecision)} onClick={commitGraphic}>Save graphic stamp</button>
            </>}
            {graphicError && <p role="alert" className="stamp-library-error">{graphicError}</p>}
          </div>
          <div className="menu-title">Add one</div>
          <div className="stamp-add">
            <input
              aria-label="Stamp letters"
              value={draft}
              maxLength={STAMP_MAX_LEN}
              placeholder="TB"
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commit()
              }}
            />
            <button className="stamp-add-btn" disabled={!draft.trim()} onClick={commit}>
              Add
            </button>
          </div>
          <input
            className="stamp-meaning-input"
            aria-label="Stamp meaning"
            value={meaningDraft}
            maxLength={120}
            placeholder="Meaning, e.g. Agrees to trial balance"
            onChange={(event) => setMeaningDraft(event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') commit() }}
          />
          <p className="menu-note">
            Give each stamp a meaning here or in Legend so a reviewer can read it.
          </p>
          <div className="menu-title">Reusable library</div>
          <div className="stamp-library-actions">
            <button disabled={libraryBusy || (!stamps.length && !Object.keys(legend).length && !graphicStamps.length)} onClick={() => void exportLibrary()}>Export library…</button>
            <button disabled={libraryBusy} onClick={() => void loadLibrary()}>Import library…</button>
          </div>
          </>}
          {libraryError && <p className="stamp-library-error" role="alert">{libraryError}</p>}
        </div>
      )}
    </span>
  )
}
