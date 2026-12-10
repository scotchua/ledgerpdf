import { useEffect, useMemo, useRef, useState } from 'react'
import { TapeSourcePicker, type TapeSourceCandidate } from './TapeSourcePicker'
import { tapeExport, tapeRowsTsv } from '../tape-export'
import {
  PASTE_REPORT_LIMIT,
  pasteBlockReason,
  pasteOutcomeMessage,
  planTapePaste,
  sameEntrySet,
  signedCentsText,
  type TapePasteOutcome,
  type TapePastePreview
} from '../tape-paste'
import {
  openPlacementDraft,
  placementDraftIsCurrent,
  planPlacement,
  type TapePlacementDraft,
  type TapePlacementOutcome
} from '../tape-placement'
import {
  insertBlockReason,
  insertOutcomeMessage,
  planTapeInsert,
  type TapeInsertOutcome,
  type TapeInsertPreview
} from '../tape-insert'
import { placementFieldKey } from '../tape-ui-routing'
import type { TapeEvidenceOrigin } from '../tape-evidence-origin'
import { formatCalculatorMemoryCents, readCalculatorMemory } from '../calculator-memory'
import {
  TAPE_OPS,
  TAPE_SIZE_DEFAULT,
  TAPE_SIZE_MAX,
  TAPE_SIZE_MIN,
  TAPE_SIZE_STEP,
  formatAmount,
  parseAmount,
  tapeRunning,
  tapeSourceAvailable,
  tapeTotal,
  type Tape,
  type TapeEntry,
  type TapeOp,
  type TapeSource,
  type Session
} from '../session'

/**
 * The 10-key panel: a keypad, the current figure, and the tape's lines as an
 * editable list.
 *
 * The keypad is a second way in, not the primary one — typing is faster than
 * clicking digits, and every button here routes through the same key handler
 * the keyboard does, so the two can't diverge.
 *
 * Chain semantics: every operator applies to the running total, like a physical
 * 10-key. The Result column shows that running value after each line, rounded
 * to cents at every step, so the printed figures always foot to the printed
 * total.
 */
/**
 * One line's amount, editable in place.
 *
 * Keeps a local draft while focused so a half-typed figure ("3", "30.") never
 * reaches the model and momentarily wrecks the total; commits on blur or Enter,
 * reverts on Escape. An unparseable entry is discarded rather than zeroed —
 * silently turning a mis-key into 0.00 would be worse than ignoring it.
 */
function AmountCell({
  value,
  onCommit,
  disabled = false
}: {
  value: number
  onCommit: (v: number) => void
  disabled?: boolean
}): React.JSX.Element {
  const [draft, setDraft] = useState<string | null>(null)
  const shown = draft ?? formatAmount(value)

  const commit = (): void => {
    if (draft === null) return
    const parsed = parseAmount(draft)
    if (parsed !== null && parsed !== value) onCommit(parsed)
    setDraft(null)
  }

  return (
    <input
      className="kp-amt kp-amt-input"
      value={shown}
      disabled={disabled}
      onFocus={(e) => {
        setDraft(String(value))
        requestAnimationFrame(() => e.target.select())
      }}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        e.stopPropagation()
        if (e.key === 'Enter') (e.target as HTMLInputElement).blur()
        if (e.key === 'Escape') {
          setDraft(null)
          ;(e.target as HTMLInputElement).blur()
        }
      }}
    />
  )
}

export function Keypad({
  tape,
  session,
  revision,
  buffer,
  pendingOp,
  onKey,
  onMemory,
  onGrandTotal,
  onEditEntry,
  onRemoveEntry,
  onClose,
  onNewTape,
  onSize,
  onPlace,
  onPasteAmounts,
  onInsertAmount,
  onPickSource,
  onJumpSource,
  onCompareStated,
  onBackToTape,
  sourceShowing
}: {
  tape: Tape
  session: Session
  revision: number
  buffer: string
  pendingOp: TapeOp
  onKey: (key: string) => void
  onMemory: (action: 'add' | 'subtract' | 'recall' | 'clear') => string
  onGrandTotal: () => void
  onEditEntry: (index: number, patch: Partial<TapeEntry>) => void
  onRemoveEntry: (index: number) => void
  onClose: () => void
  onNewTape: () => void
  onSize: (size: number) => void
  /** Moves this tape's center as one undoable step, only if it is still where `expected` says. */
  onPlace: (expected: { tapeId: string; nx: number; ny: number }, target: { nx: number; ny: number }) => TapePlacementOutcome
  /** Appends a reviewed paste as one undoable step, only if the live tape still matches it. */
  onPasteAmounts: (preview: TapePastePreview) => TapePasteOutcome
  /** Inserts one reviewed amount before a row as one undoable step, only if the live tape still matches. */
  onInsertAmount: (preview: TapeInsertPreview) => TapeInsertOutcome
  onPickSource: (index: number | null, candidate: TapeSourceCandidate) => void
  onJumpSource: (source: TapeSource, origin?: TapeEvidenceOrigin) => void
  onCompareStated: (raw: string, choice: TapeSourceCandidate | undefined, chosenRevision: number | undefined,
    signal: AbortSignal) => Promise<void>
  onBackToTape: () => void
  sourceShowing: boolean
}): React.JSX.Element {
  const size = tape.size ?? TAPE_SIZE_DEFAULT
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null)
  const [sourceFor, setSourceFor] = useState<number | 'new' | 'stated' | null>(null)
  // A row index is only meaningful for the revision and tape it was opened on.
  const [rowSourceBinding, setRowSourceBinding] = useState<{ revision: number; tapeId: string } | null>(null)
  const openRowSource = (index: number): void => {
    setRowSourceBinding({ revision, tapeId: tape.id })
    setSourceFor(index)
  }
  const rowSourceStale = typeof sourceFor === 'number' &&
    (rowSourceBinding?.revision !== revision || rowSourceBinding.tapeId !== tape.id)
  useEffect(() => {
    if (rowSourceStale) setSourceFor(null)
  }, [rowSourceStale])
  const [showFootedDetails, setShowFootedDetails] = useState(false)
  const [stated, setStated] = useState('')
  const [statedChoice, setStatedChoice] = useState<{ figure: TapeSourceCandidate; revision: number } | null>(null)
  const chooseStated = useRef<HTMLButtonElement>(null)
  const viewStated = useRef<HTMLButtonElement>(null)
  const statedInput = useRef<HTMLInputElement>(null)
  const comparison = useRef<AbortController | null>(null)
  const [checkingStated, setCheckingStated] = useState(false)
  useEffect(() => () => comparison.current?.abort(), [])
  const [copyResult, setCopyResult] = useState<{ key: string; revision: number; message: string; fallback?: string } | null>(null)
  const [memoryFeedback, setMemoryFeedback] = useState('')
  const panel = useRef<HTMLDivElement>(null)
  const copyRequest = useRef(0)

  // Typed placement. The draft is bound to this tape and the coordinates it was
  // opened on; anything that moves the tape underneath it discards the draft.
  const [placement, setPlacement] = useState<TapePlacementDraft | null>(null)
  const [placementNote, setPlacementNote] = useState('')
  const [placementError, setPlacementError] = useState<{ axis: 'x' | 'y'; message: string } | null>(null)
  const placementTrigger = useRef<HTMLButtonElement>(null)
  const placementX = useRef<HTMLInputElement>(null)
  const placementY = useRef<HTMLInputElement>(null)
  const placementBox = useRef<HTMLDivElement>(null)
  const closePlacement = (note = ''): void => {
    setPlacement(null)
    setPlacementError(null)
    setPlacementNote(note)
    placementTrigger.current?.focus()
  }
  const openPlacement = (): void => {
    setPlacementNote('')
    setPlacementError(null)
    setPlacement(openPlacementDraft(tape))
    requestAnimationFrame(() => placementX.current?.select())
  }
  const applyPlacement = (): void => {
    if (!placement) return
    const plan = planPlacement(placement, tape)
    if (plan.kind === 'stale') return closePlacement('The tape moved. Position entry was discarded. Open Position to try again.')
    if (plan.kind === 'invalid') {
      setPlacementError({ axis: plan.axis, message: plan.message })
      ;(plan.axis === 'x' ? placementX : placementY).current?.focus()
      return
    }
    if (plan.kind === 'unchanged') return closePlacement('Position unchanged.')
    // Close the draft first so the move below cannot read as a stale entry.
    const expected = { tapeId: placement.tapeId, nx: placement.nx, ny: placement.ny }
    setPlacement(null)
    setPlacementError(null)
    const outcome = onPlace(expected, { nx: plan.nx, ny: plan.ny })
    closePlacement(outcome === 'moved' ? 'Tape moved.'
      : outcome === 'unchanged' ? 'Position unchanged.'
      : 'The tape moved or changed. Position was not applied.')
  }
  // Selection or placement changed under an open draft (drag, undo, agent edit):
  // refuse it rather than apply numbers typed against a different spot.
  useEffect(() => {
    if (!placement || placementDraftIsCurrent(placement, tape)) return
    const hadFocus = !!placementBox.current?.contains(document.activeElement)
    setPlacement(null)
    setPlacementError(null)
    setPlacementNote('The tape moved. Position entry was discarded. Open Position to try again.')
    if (hadFocus) placementTrigger.current?.focus()
  }, [placement, tape.id, tape.nx, tape.ny])
  const exported = tapeExport(tape)
  const rowText = tapeRowsTsv(tape)
  const copyKey = JSON.stringify([tape.id, exported.total, rowText, tape.footing])
  const currentCopy = useRef({ key: copyKey, revision: 0 })
  if (currentCopy.current.key !== copyKey) {
    currentCopy.current = { key: copyKey, revision: currentCopy.current.revision + 1 }
  }

  useEffect(() => setStated(tape.footing ? formatAmount(tape.footing.expectedCents / 100) : ''),
    [tape.id, tape.footing?.expectedCents])
  useEffect(() => setCopyResult(null), [copyKey])
  useEffect(() => setMemoryFeedback(''), [tape.id])
  const locked = !!tape.footing
  const savedStated = tape.footing?.statedSource
  const staleChoice = !!statedChoice && statedChoice.revision !== revision
  const submitStated = async (): Promise<void> => {
    if (comparison.current || locked || staleChoice) return
    const request = new AbortController()
    comparison.current = request
    setCheckingStated(true)
    try {
      await onCompareStated(stated, statedChoice?.figure, statedChoice?.revision, request.signal)
      if (!request.signal.aborted) requestAnimationFrame(() => {
        if (statedInput.current?.readOnly) (viewStated.current ?? statedInput.current).focus()
      })
    } finally {
      if (!request.signal.aborted) setCheckingStated(false)
      comparison.current = null
    }
  }
  const memoryCents = readCalculatorMemory(session)
  const memoryValue = memoryCents === null ? 'Memory empty' : `Memory ${formatCalculatorMemoryCents(memoryCents)}`
  const longMemoryValue = memoryValue.length > 24
  const memoryAction = (action: 'add' | 'subtract' | 'recall' | 'clear', event: React.MouseEvent<HTMLButtonElement>): void => {
    setMemoryFeedback(onMemory(action))
    // A pointer click must not leave M+ focused so the next Enter adds twice.
    // Keyboard activation has detail 0 and keeps focus for deliberate repeats.
    if (event.detail > 0) event.currentTarget.blur()
  }
  const varianceCents = tape.footing ? Math.round(tapeTotal(tape.entries) * 100) - tape.footing.expectedCents : null
  const outstandingException = session.footingExceptions?.find((item) =>
    item.tapeId === tape.id && item.page === tape.page && !item.disposition)

  // Reviewed paste. The draft is bound to this tape and the exact lines it was
  // opened on; nothing is added until the separate confirm button is used.
  const [paste, setPaste] = useState<{ tapeId: string; entries: TapeEntry[]; text: string } | null>(null)
  const [pasteNote, setPasteNote] = useState('')
  const pasteTrigger = useRef<HTMLButtonElement>(null)
  const pasteField = useRef<HTMLTextAreaElement>(null)
  const pasteBox = useRef<HTMLDivElement>(null)
  const pasteBusy = useRef(false)
  const pasteKeypad = { buffer, op: pendingOp }
  const pasteBlock = pasteBlockReason(tape, pasteKeypad)
  const pasteText = paste ? paste.text : null
  const pastePlan = useMemo(() => pasteText === null ? null : planTapePaste(tape, pasteText),
    [pasteText, tape.id, tape.entries, tape.footing])
  const closePaste = (note = ''): void => {
    setPaste(null)
    setPasteNote(note)
    pasteTrigger.current?.focus()
  }
  const openPaste = (): void => {
    const reason = pasteBlockReason(tape, pasteKeypad)
    if (reason) return setPasteNote(reason)
    setPasteNote('')
    setPaste({ tapeId: tape.id, entries: tape.entries, text: '' })
    requestAnimationFrame(() => pasteField.current?.focus())
  }
  const confirmPaste = (): void => {
    if (!paste || !pastePlan?.ok || pasteBusy.current || pasteBlockReason(tape, pasteKeypad)) return
    pasteBusy.current = true
    const preview: TapePastePreview = { ...pastePlan.preview, entries: paste.entries }
    try {
      // Close the draft first so the append cannot read as a stale entry.
      setPaste(null)
      const outcome = onPasteAmounts(preview)
      const count = preview.rows.length
      closePaste(outcome === 'appended'
        ? `Added ${count} amount${count === 1 ? '' : 's'}. Total ${preview.totalText}. One undo removes them all.`
        : pasteOutcomeMessage(outcome))
    } finally {
      pasteBusy.current = false
    }
  }
  // Selection, entries or footing changed under an open draft (undo, agent edit,
  // another tape): refuse it rather than append against a different tape.
  useEffect(() => {
    if (!paste || (tape.id === paste.tapeId && !tape.footing && sameEntrySet(tape.entries, paste.entries))) return
    const hadFocus = !!pasteBox.current?.contains(document.activeElement)
    setPaste(null)
    setPasteNote('The tape changed. Pasted amounts were discarded. Open Paste amounts to try again.')
    if (hadFocus) pasteTrigger.current?.focus()
  }, [paste, tape.id, tape.entries, tape.footing])

  // Insert before a row. The draft is bound to this tape, the binder revision and
  // the exact figures it was opened on; nothing changes until Insert is used.
  const [insert, setInsert] = useState<{ tapeId: string; revision: number; entries: TapeEntry[]; index: number; text: string } | null>(null)
  const [insertNote, setInsertNote] = useState('')
  const insertTrigger = useRef<HTMLButtonElement>(null)
  const insertField = useRef<HTMLInputElement>(null)
  const insertBox = useRef<HTMLDivElement>(null)
  const insertBusy = useRef(false)
  const insertPlan = insert ? planTapeInsert(tape, insert.index, insert.text, insert.revision) : null
  const insertText = insert?.text ?? ''
  const closeInsert = (note = ''): void => {
    setInsert(null)
    setInsertNote(note)
    insertTrigger.current?.focus()
  }
  const openInsert = (): void => {
    const reason = insertBlockReason(tape, 0)
    if (reason) return setInsertNote(reason)
    setInsertNote('')
    setInsert({ tapeId: tape.id, revision, entries: tape.entries, index: 0, text: '' })
    requestAnimationFrame(() => insertField.current?.focus())
  }
  const confirmInsert = (): void => {
    if (!insert || !insertPlan?.ok || insertBusy.current) return
    insertBusy.current = true
    const preview: TapeInsertPreview = { ...insertPlan.preview, entries: insert.entries, expectedRevision: insert.revision }
    try {
      setInsert(null)
      const outcome = onInsertAmount(preview)
      closeInsert(outcome === 'inserted'
        ? `Inserted ${insertText.trim()} before line ${section} - ${preview.index + 1}. Total ${preview.totalText}. One undo removes it.`
        : insertOutcomeMessage(outcome))
    } finally {
      insertBusy.current = false
    }
  }
  useEffect(() => {
    if (!insert || (tape.id === insert.tapeId && insert.revision === revision && !tape.footing &&
      sameEntrySet(tape.entries, insert.entries))) return
    const hadFocus = !!insertBox.current?.contains(document.activeElement)
    setInsert(null)
    setInsertNote('The tape changed. Nothing was added. Open Insert before to try again.')
    if (hadFocus) insertTrigger.current?.focus()
  }, [insert, revision, tape.id, tape.entries, tape.footing])

  // Reviewed paste. The draft is bound to this tape and the exact lines it was
  // opened on; nothing is added until the separate confirm button is used.
  const [paste, setPaste] = useState<{ tapeId: string; entries: TapeEntry[]; text: string } | null>(null)
  const [pasteNote, setPasteNote] = useState('')
  const pasteTrigger = useRef<HTMLButtonElement>(null)
  const pasteField = useRef<HTMLTextAreaElement>(null)
  const pasteBox = useRef<HTMLDivElement>(null)
  const pasteBusy = useRef(false)
  const pasteKeypad = { buffer, op: pendingOp }
  const pasteBlock = pasteBlockReason(tape, pasteKeypad)
  const pasteText = paste ? paste.text : null
  const pastePlan = useMemo(() => pasteText === null ? null : planTapePaste(tape, pasteText),
    [pasteText, tape.id, tape.entries, tape.footing])
  const closePaste = (note = ''): void => {
    setPaste(null)
    setPasteNote(note)
    pasteTrigger.current?.focus()
  }
  const openPaste = (): void => {
    const reason = pasteBlockReason(tape, pasteKeypad)
    if (reason) return setPasteNote(reason)
    setPasteNote('')
    setPaste({ tapeId: tape.id, entries: tape.entries, text: '' })
    requestAnimationFrame(() => pasteField.current?.focus())
  }
  const confirmPaste = (): void => {
    if (!paste || !pastePlan?.ok || pasteBusy.current || pasteBlockReason(tape, pasteKeypad)) return
    pasteBusy.current = true
    const preview: TapePastePreview = { ...pastePlan.preview, entries: paste.entries }
    try {
      // Close the draft first so the append cannot read as a stale entry.
      setPaste(null)
      const outcome = onPasteAmounts(preview)
      const count = preview.rows.length
      closePaste(outcome === 'appended'
        ? `Added ${count} amount${count === 1 ? '' : 's'}. Total ${preview.totalText}. One undo removes them all.`
        : pasteOutcomeMessage(outcome))
    } finally {
      pasteBusy.current = false
    }
  }
  // Selection, entries or footing changed under an open draft (undo, agent edit,
  // another tape): refuse it rather than append against a different tape.
  useEffect(() => {
    if (!paste || (tape.id === paste.tapeId && !tape.footing && sameEntrySet(tape.entries, paste.entries))) return
    const hadFocus = !!pasteBox.current?.contains(document.activeElement)
    setPaste(null)
    setPasteNote('The tape changed. Pasted amounts were discarded. Open Paste amounts to try again.')
    if (hadFocus) pasteTrigger.current?.focus()
  }, [paste, tape.id, tape.entries, tape.footing])

  // Insert before a row. The draft is bound to this tape, the binder revision and
  // the exact figures it was opened on; nothing changes until Insert is used.
  const [insert, setInsert] = useState<{ tapeId: string; revision: number; entries: TapeEntry[]; index: number; text: string } | null>(null)
  const [insertNote, setInsertNote] = useState('')
  const insertTrigger = useRef<HTMLButtonElement>(null)
  const insertField = useRef<HTMLInputElement>(null)
  const insertBox = useRef<HTMLDivElement>(null)
  const insertBusy = useRef(false)
  const insertPlan = insert ? planTapeInsert(tape, insert.index, insert.text, insert.revision) : null
  const insertText = insert?.text ?? ''
  const closeInsert = (note = ''): void => {
    setInsert(null)
    setInsertNote(note)
    insertTrigger.current?.focus()
  }
  const openInsert = (): void => {
    const reason = insertBlockReason(tape, 0)
    if (reason) return setInsertNote(reason)
    setInsertNote('')
    setInsert({ tapeId: tape.id, revision, entries: tape.entries, index: 0, text: '' })
    requestAnimationFrame(() => insertField.current?.focus())
  }
  const confirmInsert = (): void => {
    if (!insert || !insertPlan?.ok || insertBusy.current) return
    insertBusy.current = true
    const preview: TapeInsertPreview = { ...insertPlan.preview, entries: insert.entries, expectedRevision: insert.revision }
    try {
      setInsert(null)
      const outcome = onInsertAmount(preview)
      closeInsert(outcome === 'inserted'
        ? `Inserted ${insertText.trim()} before line ${section} - ${preview.index + 1}. Total ${preview.totalText}. One undo removes it.`
        : insertOutcomeMessage(outcome))
    } finally {
      insertBusy.current = false
    }
  }
  useEffect(() => {
    if (!insert || (tape.id === insert.tapeId && insert.revision === revision && !tape.footing &&
      sameEntrySet(tape.entries, insert.entries))) return
    const hadFocus = !!insertBox.current?.contains(document.activeElement)
    setInsert(null)
    setInsertNote('The tape changed. Nothing was added. Open Insert before to try again.')
    if (hadFocus) insertTrigger.current?.focus()
  }, [insert, revision, tape.id, tape.entries, tape.footing])

  const startDrag = (e: React.PointerEvent): void => {
    // Touch uses a docked evidence panel; a finger on its header must never
    // move the panel or steal a tap from the return control.
    // Mouse and pen can move the floating pad on a wide desktop. Compact
    // layouts dock it, and a finger on the header is a tap rather than a drag.
    if (e.pointerType === 'touch' || window.matchMedia('(pointer: coarse), (max-width: 1100px)').matches) return
    if ((e.target as HTMLElement).closest('button, input, select, textarea, label, .kp-source-picker')) return
    e.preventDefault()
    const rect = panel.current!.getBoundingClientRect()
    const offX = e.clientX - rect.left
    const offY = e.clientY - rect.top
    const move = (ev: PointerEvent): void =>
      setPos({
        x: Math.max(0, Math.min(window.innerWidth - rect.width, ev.clientX - offX)),
        y: Math.max(0, Math.min(window.innerHeight - rect.height, ev.clientY - offY))
      })
    const up = (): void => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }

  const section = tape.section ?? 1
  const running = tapeRunning(tape.entries)
  const copyTape = async (kind: 'total' | 'rows'): Promise<void> => {
    const payload = kind === 'total' ? exported.total : rowText
    const key = copyKey
    const revision = currentCopy.current.revision
    const request = ++copyRequest.current
    setCopyResult(null)
    const announce = (message: string, fallback?: string): void => {
      // Leave the live region mounted, but give it a new text update for each
      // attempt. A slow permission result may not overwrite a newer edit/copy.
      window.setTimeout(() => {
        if (currentCopy.current.key === key && currentCopy.current.revision === revision &&
            copyRequest.current === request) {
          setCopyResult({ key, revision, message, ...(fallback === undefined ? {} : { fallback }) })
        }
      }, 0)
    }
    try {
      if (!navigator.clipboard?.writeText) throw new Error('Clipboard unavailable')
      await navigator.clipboard.writeText(payload)
      announce(`${kind === 'total' ? 'Total' : 'Rows'} copied.`)
    } catch {
      announce('Clipboard access was denied. Select and copy the text below, or retry.', payload)
    }
  }
  const currentCopyResult = copyResult?.key === copyKey &&
    copyResult.revision === currentCopy.current.revision ? copyResult : null
  const key = (label: string, send: string, cls = ''): React.JSX.Element => (
    <button className={`kp-key ${cls}`} onClick={() => onKey(send)} title={label} disabled={locked}>
      {label}
    </button>
  )

  return (
    <div
      ref={panel}
      className={`keypad${locked ? ' is-footed' : ''}${showFootedDetails ? ' show-footed-details' : ''}`}
      style={pos ? { left: pos.x, top: pos.y, right: 'auto', bottom: 'auto' } : undefined}
      onPointerDown={startDrag}
    >
      <div className="kp-title">
        <span>10 Key</span>
        {sourceShowing && <button onClick={onBackToTape} title="Return to this tape">Back to tape</button>}
        {locked && <button className="kp-details-toggle" aria-pressed={showFootedDetails}
          onClick={() => setShowFootedDetails((shown) => !shown)}>{showFootedDetails ? 'Show sources' : 'Edit links & notes'}</button>}
        {/* A tape is the largest thing placed on a page and was the only
            annotation that could not be resized — marks have carried a size
            all along. One control, because size is a single number here: the
            font, with the card's width, line height and padding all following
            from it. */}
        <span className="kp-size">
          <span className="kp-size-label">Size</span>
          <button
            onClick={() => onSize(size - TAPE_SIZE_STEP)}
            disabled={size <= TAPE_SIZE_MIN}
            title="Smaller tape"
          >
            −
          </button>
          <span className="kp-size-val">{size}</span>
          <button
            onClick={() => onSize(size + TAPE_SIZE_STEP)}
            disabled={size >= TAPE_SIZE_MAX}
            title="Larger tape"
          >
            +
          </button>
        </span>
        <button className="kp-close" onClick={onClose} title="Close (the tape stays)">
          ×
        </button>
      </div>

      {locked && <div className="kp-review-list" aria-label="Footed tape sources">
        {tape.entries.map((entry, index) => {
          const pageNumber = entry.source ? session.pages.findIndex((page) => page.id === entry.source?.page) + 1 : 0
          const label = entry.source?.context?.trim() || (pageNumber ? `Printed figure on page ${pageNumber}` : 'Manual line')
          return <button key={index} type="button" className="kp-review-source"
            data-origin-tape={tape.id} data-origin-line={index} data-origin-surface="review"
            onClick={() => entry.source ? onJumpSource(entry.source, { tapeId: tape.id, index, entry, surface: 'review' }) : openRowSource(index)}
            aria-label={`Line ${index + 1}, ${label}, ${entry.op} ${formatAmount(entry.value)}, ${entry.source ? 'view printed figure' : 'link source'}`}>
            <span className="kp-review-name">Line {index + 1} · {label}{entry.addedBy === 'agent' &&
              <span className="kp-agent-attribution" aria-label="Added by agent"> · AI added</span>}</span>
            <strong>{entry.op} {formatAmount(entry.value)}</strong>
            <span className="kp-review-view">{entry.source ? 'View source' : 'Link source'}</span>
          </button>
        })}
        <div className="kp-review-total"><span>Total</span><strong>{formatAmount(tapeTotal(tape.entries))}</strong></div>
      </div>}

      {/* The tape's lines, editable: a mis-key in the middle shouldn't mean
          retyping the whole thing. */}
      <div className="kp-tape">
        <div className="kp-row kp-head">
          <span>Line</span>
          <span>Note</span>
          <span>Amount</span>
          <span>Op</span>
          <span className="kp-res">Result</span>
          <span>Source</span>
        </div>
        {tape.entries.map((e, i) => (
          <div className="kp-row" key={i}>
            <span className="kp-label">
              {section} - {i + 1}{e.addedBy === 'agent' &&
                <span className="kp-agent-attribution" aria-label="Added by agent" title="Added by agent"> AI</span>}
            </span>
            <input
              className="kp-note"
              value={e.note ?? ''}
              placeholder="—"
              onChange={(ev) => onEditEntry(i, { note: ev.target.value })}
            />
            <AmountCell value={e.value} disabled={locked} onCommit={(v) => onEditEntry(i, { value: v })} />
            <button
              className="kp-op"
              disabled={locked}
              title="Cycle this line's operator: + − × ÷"
              onClick={() =>
                onEditEntry(i, {
                  op: TAPE_OPS[(TAPE_OPS.indexOf(e.op) + 1) % TAPE_OPS.length]
                })
              }
            >
              {e.op}
            </button>
            <span className="kp-res">{formatAmount(running[i])}</span>
            <span className="kp-source-controls">
              <button className={`kp-source-button${e.source ? ' is-linked' : ''}`} title={e.source ? 'Jump to printed figure' : 'Link this line to a printed figure'}
                data-origin-tape={tape.id} data-origin-line={i} data-origin-surface="row"
                onClick={() => e.source ? onJumpSource(e.source, { tapeId: tape.id, index: i, entry: e, surface: 'row' }) : openRowSource(i)}>{e.source ? 'View' : 'Link'}</button>
              {e.source && <><button title="Relink printed figure" onClick={() => openRowSource(i)}>↻</button>
                <button title="Unlink this line" onClick={() => onEditEntry(i, { source: undefined })}>×</button></>}
            </span>
            <button className="kp-del" title="Delete this line" disabled={locked} onClick={() => onRemoveEntry(i)}>
              ×
            </button>
          </div>
        ))}
        <div className="kp-row kp-total">
          <span className="kp-label">{section} - T</span>
          <span className="kp-note-static">Total</span>
          <span className="kp-amt" />
          <span className="kp-op-static">*</span>
          <span className="kp-res kp-res-total">{formatAmount(tapeTotal(tape.entries))}</span>
          <span />
        </div>
      </div>

      <div className="kp-copy">
        <div className="kp-copy-actions">
          <button type="button" aria-describedby={locked ? 'kp-copy-context' : undefined}
            onClick={(event) => { if (event.nativeEvent.isTrusted) void copyTape('total') }}>Copy total</button>
          <button type="button" data-tape-copy-rows aria-describedby={locked ? 'kp-copy-context' : undefined}
            onClick={(event) => { if (event.nativeEvent.isTrusted) void copyTape('rows') }}>Copy rows</button>
          <button type="button" className="kp-grand-total" onClick={onGrandTotal}
            title="Select saved tapes for a read-only grand total">Grand total…</button>
        </div>
        {locked && <p id="kp-copy-context" className="kp-copy-context">
          Stated {formatAmount(tape.footing!.expectedCents / 100)} · tolerance {formatAmount(tape.footing!.toleranceCents / 100)} ·
          {varianceCents === null ? '' : ` variance ${varianceCents < 0 ? '−' : '+'}${formatAmount(Math.abs(varianceCents) / 100)}`}
          {outstandingException ? ' · Open review item' : ''}
        </p>}
        <p role="status" aria-live="polite">{currentCopyResult?.message ?? ''}</p>
        {currentCopyResult?.fallback !== undefined && <label className="kp-copy-fallback">
          Text to copy
          <textarea readOnly value={currentCopyResult.fallback} rows={4}
            onFocus={(event) => event.currentTarget.select()} />
        </label>}
      </div>

      <div className="kp-source-actions"><button disabled={locked} onClick={() => setSourceFor('new')}>Add from page…</button><span>Keyed lines stay unlinked until you choose a printed figure.</span></div>
      {sourceFor !== null && !rowSourceStale && <TapeSourcePicker key={revision} session={session} defaultPageId={tape.page}
        onPick={(candidate) => {
          if (rowSourceStale) { setSourceFor(null); return }
          if (sourceFor === 'stated') {
            setStatedChoice({ figure: candidate, revision })
            setStated((candidate.negative ? '-' : '') + formatAmount(candidate.value))
            chooseStated.current?.focus()
          } else onPickSource(sourceFor === 'new' ? null : sourceFor, candidate)
          setSourceFor(null)
        }}
        onCancel={() => { if (sourceFor === 'stated') chooseStated.current?.focus(); setSourceFor(null) }} />}

      <form className="kp-footing" onSubmit={(event) => { event.preventDefault(); void submitStated() }}>
        <label htmlFor="kp-stated-total">Stated total</label>
        <input ref={statedInput} id="kp-stated-total" inputMode="decimal" value={stated} readOnly={locked || checkingStated}
          onChange={(event) => { setStated(event.target.value); setStatedChoice(null) }}
          onKeyDown={(event) => event.stopPropagation()} placeholder="e.g. 1,250.00" />
        {!locked && <button ref={chooseStated} type="button" aria-disabled={checkingStated}
          onClick={() => { if (!checkingStated) setSourceFor('stated') }}>Choose stated figure…</button>}
        {!locked && <button disabled={!stated.trim() || staleChoice || sourceFor === 'stated'} aria-busy={checkingStated}
          aria-disabled={checkingStated || !stated.trim() || staleChoice || sourceFor === 'stated'} type="submit">{checkingStated ? 'Checking…' : 'Foot tape'}</button>}
        <span className="kp-stated-origin" role="status">{!locked && statedChoice && (staleChoice ? 'Binder changed. Choose the stated figure again.' :
          `Printed figure on page ${session.pages.findIndex((p) => p.id === statedChoice.figure.source.page) + 1} · ${statedChoice.figure.context}`)}</span>
        {locked && (savedStated ? <>
          <button ref={viewStated} type="button" disabled={!tapeSourceAvailable(session, savedStated)} onClick={() => onJumpSource(savedStated)}>
            {tapeSourceAvailable(session, savedStated) ? 'View stated source' : 'Stated source unavailable'}
          </button>
          <span className="kp-stated-origin">{savedStated.context || savedStated.text}</span>
        </> : <span>Manual entry</span>)}
        {varianceCents !== null && <span className={Math.abs(varianceCents) <= (tape.footing?.toleranceCents ?? 0) ? 'kp-footing-match' : 'kp-footing-diff'}>
          {Math.abs(varianceCents) <= (tape.footing?.toleranceCents ?? 0) ? 'Matches stated total' :
            `Variance ${varianceCents < 0 ? '−' : '+'}${formatAmount(Math.abs(varianceCents) / 100)}`}
        </span>}
      </form>
      {locked && <p className="kp-locked">Footed tape: amount and operator edits are locked. Start a new tape for new figures.</p>}

      <div className="kp-display">
        <span className="kp-pending" title="Operator waiting for the next figure">
          {pendingOp === '+' ? '' : pendingOp}
        </span>
        <span>{buffer || '0'}</span>
      </div>

      <div className={`kp-memory${longMemoryValue ? ' is-long' : ''}`} role="group" aria-label="Calculator memory">
        <output className="kp-memory-value" aria-label="Calculator memory value" aria-live="polite" title={memoryValue}>
          {memoryValue}
        </output>
        <div className="kp-memory-actions">
          <button type="button" aria-label="M+ add input or tape total to memory"
            title="M+: add the exact typed input, or the displayed tape total if input is empty. No tape line is added."
            onClick={(event) => memoryAction('add', event)}>M+</button>
          <button type="button" aria-label="M− subtract input or tape total from memory"
            title="M−: subtract the exact typed input, or the displayed tape total if input is empty. No tape line is added."
            onClick={(event) => memoryAction('subtract', event)}>M−</button>
          <button type="button" aria-label="MR recall memory into input" disabled={locked || memoryCents === null}
            title={locked ? 'Recall is available on an editable tape.' : 'MR: replace the input with memory. Press = to add a line.'}
            onClick={(event) => memoryAction('recall', event)}>MR</button>
          <button type="button" aria-label="MC clear memory only"
            title="MC: clear the memory register without changing this tape."
            onClick={(event) => memoryAction('clear', event)}>MC</button>
        </div>
        <p className="kp-memory-feedback" role="status" aria-live="polite">{memoryFeedback}</p>
      </div>

      <div className="kp-grid">
        {key('C', 'C')}
        {key('CE', 'CE')}
        {key('⌫', 'Backspace')}
        {key('÷', '/', 'kp-op-key')}

        {key('7', '7')}
        {key('8', '8')}
        {key('9', '9')}
        {key('×', '*', 'kp-op-key')}

        {key('4', '4')}
        {key('5', '5')}
        {key('6', '6')}
        {key('−', '-', 'kp-op-key')}

        {key('1', '1')}
        {key('2', '2')}
        {key('3', '3')}
        {key('+', '+', 'kp-op-key')}

        {key('0', '0')}
        {key('00', '00')}
        {key('.', '.')}
        {key('±', '±')}

        <button
          className="kp-key kp-enter"
          disabled={locked}
          onClick={() => onKey('=')}
          title="Finish the calculation and add the line (Enter or =)"
        >
          =
        </button>
      </div>

      {/* Reviewed paste. A native paste or typing fills the field and shows a
          preview; only the separate Add button changes the tape. Escape and
          Cancel discard the text. The clipboard is never read from code. */}
      <div
        className="kp-paste"
        ref={pasteBox}
        onKeyDown={(event) => {
          if (paste && event.key === 'Escape') {
            event.preventDefault()
            event.stopPropagation()
            closePaste()
          }
        }}
      >
        <button
          ref={pasteTrigger}
          type="button"
          className="kp-paste-toggle"
          disabled={locked}
          aria-expanded={!!paste}
          aria-controls="kp-paste-panel"
          title="Review a pasted column of amounts, then add all of them to this tape"
          onClick={() => (paste ? closePaste() : openPaste())}
        >
          Paste amounts
        </button>
        <span className="kp-paste-note" role="status" aria-live="polite">{pasteNote}</span>
        {paste && (
          <div id="kp-paste-panel" className="kp-paste-panel" role="group" aria-label="Paste amounts into the tape">
            <label htmlFor="kp-paste-text">Amounts, one per line</label>
            <textarea
              ref={pasteField}
              id="kp-paste-text"
              className="kp-paste-text"
              rows={6}
              spellCheck={false}
              autoComplete="off"
              autoCapitalize="off"
              value={paste.text}
              aria-invalid={pastePlan?.ok === false && pastePlan.kind === 'invalid'}
              aria-describedby="kp-paste-summary"
              onChange={(event) => setPaste({ ...paste, text: event.target.value })}
              onKeyDown={(event) => { if (event.key !== 'Escape') event.stopPropagation() }}
            />
            <div id="kp-paste-summary" className="kp-paste-summary" role="status" aria-live="polite">
              {pastePlan?.ok ? <>
                <p>
                  {pastePlan.preview.rows.length} amount{pastePlan.preview.rows.length === 1 ? '' : 's'} accepted.{' '}
                  {pastePlan.preview.blankLines.length === 0 ? 'No blank lines.'
                    : `${pastePlan.preview.blankLines.length} blank line${pastePlan.preview.blankLines.length === 1 ? '' : 's'} ignored (line${pastePlan.preview.blankLines.length === 1 ? '' : 's'} ${pastePlan.preview.blankLines.slice(0, 10).join(', ')}${pastePlan.preview.blankLines.length > 10 ? ', and more' : ''}).`}
                </p>
                <p>Current total {pastePlan.preview.beforeText}. Total after adding {pastePlan.preview.totalText}.</p>
              </> : <p>{pastePlan?.message}</p>}
            </div>
            {pastePlan?.ok && (
              <ol className="kp-paste-rows" aria-label="Amounts that will be added, in order">
                {pastePlan.preview.rows.map((row) => (
                  <li key={row.line}>Line {row.line}: <strong>{signedCentsText(row.cents)}</strong></li>
                ))}
              </ol>
            )}
            {pastePlan && !pastePlan.ok && pastePlan.issues.length > 0 && (
              <ul className="kp-paste-issues" aria-label="Lines that cannot be added">
                {pastePlan.issues.slice(0, PASTE_REPORT_LIMIT).map((issue, index) => (
                  <li key={`${issue.line}-${index}`}>
                    {issue.line ? `Line ${issue.line}` : 'Tape'}: {issue.reason}{issue.text ? ` (${issue.text})` : ''}
                  </li>
                ))}
                {pastePlan.issues.length > PASTE_REPORT_LIMIT && (
                  <li>and {pastePlan.issues.length - PASTE_REPORT_LIMIT} more</li>
                )}
              </ul>
            )}
            {pasteBlock && <p className="kp-paste-block">{pasteBlock}</p>}
            <div className="kp-paste-actions">
              <button type="button" className="kp-paste-confirm" disabled={!pastePlan?.ok || !!pasteBlock} onClick={confirmPaste}>
                {pastePlan?.ok
                  ? `Add ${pastePlan.preview.rows.length} amount${pastePlan.preview.rows.length === 1 ? '' : 's'} to tape`
                  : 'Add amounts to tape'}
              </button>
              <button type="button" onClick={() => closePaste()}>Cancel</button>
            </div>
          </div>
        )}
      </div>

      {/* Insert a missing operand before a chosen line. Select names the target
          line with its figure; Insert is the separate confirm; Escape and Cancel
          change nothing. */}
      <div
        className="kp-insert"
        ref={insertBox}
        onKeyDown={(event) => {
          if (insert && event.key === 'Escape') {
            event.preventDefault()
            event.stopPropagation()
            closeInsert()
          }
        }}
      >
        <button
          ref={insertTrigger}
          type="button"
          className="kp-insert-toggle"
          disabled={locked || tape.entries.length === 0}
          aria-expanded={!!insert}
          aria-controls="kp-insert-panel"
          title="Insert a missing amount immediately before a chosen line"
          onClick={() => (insert ? closeInsert() : openInsert())}
        >
          Insert before…
        </button>
        <span className="kp-insert-note" role="status" aria-live="polite">{insertNote}</span>
        {insert && (
          <div id="kp-insert-panel" className="kp-insert-panel" role="group" aria-label="Insert an amount before a line">
            <label htmlFor="kp-insert-line">Insert before</label>
            <select
              id="kp-insert-line"
              value={insert.index}
              onChange={(event) => setInsert({ ...insert, index: Number(event.target.value) })}
              onKeyDown={(event) => { if (event.key !== 'Escape') event.stopPropagation() }}
            >
              {insert.entries.map((entry, i) => (
                <option key={i} value={i}>Line {section} - {i + 1}: {entry.op} {formatAmount(entry.value)}</option>
              ))}
            </select>
            <label htmlFor="kp-insert-amount">Missing amount (negative to subtract)</label>
            <input
              ref={insertField}
              id="kp-insert-amount"
              inputMode="decimal"
              autoComplete="off"
              spellCheck={false}
              value={insert.text}
              aria-invalid={insertPlan?.ok === false && insertPlan.kind === 'invalid'}
              aria-describedby="kp-insert-summary"
              placeholder="e.g. 125.00"
              onChange={(event) => setInsert({ ...insert, text: event.target.value })}
              onKeyDown={(event) => {
                if (event.key === 'Enter') { event.preventDefault(); event.stopPropagation(); confirmInsert() }
                else if (event.key !== 'Escape') event.stopPropagation()
              }}
            />
            <p id="kp-insert-summary" className="kp-insert-summary" role="status" aria-live="polite">
              {insertPlan?.ok
                ? `Adds ${insertPlan.preview.entry.op} ${formatAmount(insertPlan.preview.entry.value)} before line ${section} - ${insert.index + 1}. Total ${insertPlan.preview.beforeText} becomes ${insertPlan.preview.totalText}.`
                : insertPlan?.message}
            </p>
            <div className="kp-insert-actions">
              <button type="button" className="kp-insert-confirm" disabled={!insertPlan?.ok} onClick={confirmInsert}>
                Insert amount
              </button>
              <button type="button" onClick={() => closeInsert()}>Cancel</button>
            </div>
          </div>
        )}
      </div>

      {/* Typed placement lives here, not on the card: the card can sit at a page
          edge where a floating control would be clipped or untappable, and the
          keypad is always on screen, footed or not. */}
      <div
        className="kp-position"
        ref={placementBox}
        onKeyDown={(event) => {
          if (placement && event.key === 'Escape') {
            event.preventDefault()
            event.stopPropagation()
            closePlacement()
          }
        }}
      >
        <button
          ref={placementTrigger}
          type="button"
          className="kp-position-toggle"
          aria-expanded={!!placement}
          aria-controls="kp-position-panel"
          title="Place this tape's center at a horizontal and vertical percentage of the page"
          onClick={() => (placement ? closePlacement() : openPlacement())}
        >
          Position…
        </button>
        <span className="kp-position-note" role="status" aria-live="polite">{placementNote}</span>
        {placement && (
          <div id="kp-position-panel" className="kp-position-panel" role="group" aria-label="Tape position, center of the tape">
            <label className="kp-position-field">
              <span>X · from left (%)</span>
              <input
                ref={placementX}
                inputMode="decimal"
                enterKeyHint="done"
                value={placement.x}
                aria-invalid={placementError?.axis === 'x'}
                aria-describedby={placementError ? 'kp-position-error' : undefined}
                onChange={(event) => { setPlacement({ ...placement, x: event.target.value }); setPlacementError(null) }}
                onKeyDown={(event) => {
                  if (placementFieldKey(event.key) === 'apply') { event.preventDefault(); applyPlacement() }
                }}
              />
            </label>
            <label className="kp-position-field">
              <span>Y · from top (%)</span>
              <input
                ref={placementY}
                inputMode="decimal"
                enterKeyHint="done"
                value={placement.y}
                aria-invalid={placementError?.axis === 'y'}
                aria-describedby={placementError ? 'kp-position-error' : undefined}
                onChange={(event) => { setPlacement({ ...placement, y: event.target.value }); setPlacementError(null) }}
                onKeyDown={(event) => {
                  if (placementFieldKey(event.key) === 'apply') { event.preventDefault(); applyPlacement() }
                }}
              />
            </label>
            <div className="kp-position-actions">
              <button type="button" className="kp-position-apply" onClick={applyPlacement}>Apply</button>
              <button type="button" onClick={() => closePlacement()}>Cancel</button>
            </div>
            {placementError && <p id="kp-position-error" className="kp-position-error" role="alert">{placementError.message}</p>}
          </div>
        )}
      </div>

      <div className="kp-foot">
        <button onClick={onNewTape} title="Place another tape on this page">
          New tape
        </button>
        <span className="kp-hint" title="Each operator applies to the running total, rounded to cents at every step — so the printed lines always foot to the printed total.">
          chain · rounds each step
        </span>
      </div>
    </div>
  )
}
