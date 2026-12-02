import { useEffect, useRef, useState } from 'react'
import { MARK_COLOR, STAMP_MAX_LEN, type Legend } from '../session'
import type {
  StampLibrary, StampLibraryDecision, StampLibraryPreview
} from '../../../shared/stamp-library'

export interface StampLibraryImportPlan {
  library: StampLibrary
  preview: StampLibraryPreview
}

export function StampLibraryImportPreview({
  plan, decisions, busy, onDecision, onCancel, onApply
}: {
  plan: StampLibraryImportPlan
  decisions: Record<string, StampLibraryDecision>
  busy: boolean
  onDecision: (stamp: string, choice: StampLibraryDecision) => void
  onCancel: () => void
  onApply: () => void
}): React.JSX.Element {
  const choicesComplete = plan.preview.conflicts.every((item) =>
    decisions[item.stamp] === 'keep-existing' ||
    (!item.inUse && decisions[item.stamp] === 'use-imported')
  )
  const hasChanges = plan.preview.additions.length > 0 ||
    plan.preview.conflicts.some((item) => decisions[item.stamp] === 'use-imported')
  return <section className="stamp-library-preview" aria-label="Stamp library import preview">
    <div className="menu-title">Review library import</div>
    <p className="menu-note">
      {plan.preview.additions.length} addition(s), {plan.preview.unchanged.length} already matching,
      {' '}{plan.preview.conflicts.length} meaning conflict(s).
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
    <div className="stamp-library-actions">
      <button onClick={onCancel}>Cancel import</button>
      <button className="primary" disabled={!choicesComplete || !hasChanges || busy} onClick={onApply}>Import library</button>
    </div>
    {!hasChanges && <p className="menu-note">No changes selected for import.</p>}
    <p className="menu-note">Imported meanings appear in Legend. Add a legend page before sending a binder that uses these stamps.</p>
  </section>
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
  armedText,
  onArm,
  onAdd,
  onRemove,
  onExportLibrary,
  onLoadLibrary,
  onApplyLibrary
}: {
  stamps: string[]
  legend: Legend
  armedText: string | null
  onArm: (text: string) => void
  onAdd: (text: string, meaning: string) => void
  onRemove: (text: string) => void
  onExportLibrary: () => Promise<string | null>
  onLoadLibrary: () => Promise<StampLibraryImportPlan | null>
  onApplyLibrary: (library: StampLibrary, decisions: Record<string, StampLibraryDecision>) => void
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState('')
  const [meaningDraft, setMeaningDraft] = useState('')
  const [libraryPlan, setLibraryPlan] = useState<StampLibraryImportPlan | null>(null)
  const [libraryDecisions, setLibraryDecisions] = useState<Record<string, StampLibraryDecision>>({})
  const [libraryError, setLibraryError] = useState('')
  const [libraryBusy, setLibraryBusy] = useState(false)
  // The stamp the button arms. Remembered across openings so the button is a
  // repeat of what you are actually doing, not always the first in the list.
  const [last, setLast] = useState<string | null>(null)
  const wrap = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent): void => {
      if (!wrap.current?.contains(e.target as Node)) setOpen(false)
    }
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation()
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
    if (armedText && stamps.includes(armedText)) setLast(armedText)
  }, [armedText, stamps])

  const primary = last && stamps.includes(last) ? last : (stamps[0] ?? null)
  const armedHere = !!armedText && armedText === primary

  const commit = (): void => {
    const text = draft.trim()
    setDraft('')
    const meaning = meaningDraft.trim()
    setMeaningDraft('')
    if (text) onAdd(text, meaning)
  }

  const loadLibrary = async (): Promise<void> => {
    setLibraryBusy(true)
    setLibraryError('')
    try {
      const plan = await onLoadLibrary()
      if (plan) {
        setLibraryPlan(plan)
        setLibraryDecisions({})
      }
    } catch (error) {
      setLibraryError((error as Error).message)
    } finally {
      setLibraryBusy(false)
    }
  }

  const exportLibrary = async (): Promise<void> => {
    setLibraryBusy(true)
    setLibraryError('')
    try { await onExportLibrary() }
    catch (error) { setLibraryError((error as Error).message) }
    finally { setLibraryBusy(false) }
  }

  const applyLibrary = (): void => {
    if (!libraryPlan) return
    setLibraryError('')
    try {
      onApplyLibrary(libraryPlan.library, libraryDecisions)
      setLibraryPlan(null)
      setLibraryDecisions({})
      setOpen(false)
    } catch (error) {
      setLibraryError((error as Error).message)
    }
  }

  return (
    <span className="stampmenu" ref={wrap}>
      <button
        className={`stamp-primary${armedHere ? ' on' : ''}`}
        disabled={!primary}
        style={primary ? { color: MARK_COLOR.text } : undefined}
        onClick={() => primary && onArm(primary)}
        title={
          primary
            ? `Place "${primary}"${legend[primary] ? ` — ${legend[primary]}` : ''}`
            : 'Your firm’s own tickmarks. Open the list to add one.'
        }
      >
        {primary ?? 'Stamps'}
      </button>
      <button
        className={`stamp-caret${open ? ' on' : ''}`}
        onClick={() => setOpen((v) => !v)}
        aria-label="Open stamp menu"
        aria-expanded={open}
        title="Choose a stamp, add one, or see what each means"
      >
        ▾
      </button>

      {open && (
        <div className="menu stamp-panel">
          {libraryPlan ? (
            <StampLibraryImportPreview
              plan={libraryPlan} decisions={libraryDecisions} busy={libraryBusy}
              onDecision={(stamp, choice) => setLibraryDecisions((current) => ({ ...current, [stamp]: choice }))}
              onCancel={() => { setLibraryPlan(null); setLibraryDecisions({}); setLibraryError('') }}
              onApply={applyLibrary}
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
            <button disabled={libraryBusy || (!stamps.length && !Object.keys(legend).length)} onClick={() => void exportLibrary()}>Export library…</button>
            <button disabled={libraryBusy} onClick={() => void loadLibrary()}>Import library…</button>
          </div>
          </>}
          {libraryError && <p className="stamp-library-error" role="alert">{libraryError}</p>}
        </div>
      )}
    </span>
  )
}
