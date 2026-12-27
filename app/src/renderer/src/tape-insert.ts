import { formatAmount, tapeFitError, tapeRunning, tapeRunningCents, TAPE_FIT_ERROR, updateTape, type Session, type Tape, type TapeEntry } from './session'
import { HISTORY_LIMIT, type HistoryStacks } from './tape-history'
import { PASTE_MAX_ROWS, centsText, parsePasteText, sameEntrySet } from './tape-paste'

/**
 * Insert one missing manual operand immediately before a chosen row of an
 * ordinary (not footed) tape. Free of React so it can be verified headlessly.
 *
 * Rules:
 * - The amount goes through the same lexical parser the reviewed paste uses, so
 *   empty or unreadable text is refused, never read as zero. Exactly one amount.
 * - The new row is a plain manual line: no source, note or agent attribution.
 *   Existing rows are carried over as the same objects, in the same order.
 * - The target is the row index PLUS the figures of every row when the draft was
 *   opened. An index alone, or an amount alone, would mis-target after an edit,
 *   a delete or a duplicate amount, so any change to figures or operators makes
 *   the commit stale.
 * - Every running total after the insert must replay in whole cents and print
 *   exactly. Mixed operators keep their order.
 * - One confirmed insert is one undo step. A refusal returns the same session
 *   and stacks it was given. Footing exceptions are never touched.
 */

export const INSERT_LOCKED = 'This tape has a recorded footing comparison. Start a new tape to add amounts.'

export interface TapeInsertFailure {
  ok: false
  kind: 'empty' | 'invalid' | 'blocked'
  message: string
}

export interface TapeInsertPreview {
  tapeId: string
  /** Binder revision the draft was opened on. A commit needs this to still be live. */
  expectedRevision: number
  /** Row the amount goes before (0-based). */
  index: number
  /** The tape's lines when the draft was opened. A commit needs the same figures. */
  entries: TapeEntry[]
  text: string
  cents: number
  entry: TapeEntry
  beforeText: string
  totalText: string
}

export type TapeInsertPlan = { ok: true; preview: TapeInsertPreview } | TapeInsertFailure

const fail = (kind: TapeInsertFailure['kind'], message: string): TapeInsertFailure => ({ ok: false, kind, message })

export function insertBlockReason(tape: Tape | undefined, index: number): string | null {
  if (!tape) return 'Choose a tape first.'
  if (tape.footing) return INSERT_LOCKED
  if (!Number.isInteger(index) || index < 0 || index >= tape.entries.length) return 'Choose an existing line first.'
  return null
}

export function planTapeInsert(
  tape: Tape | undefined, index: number, text: string, expectedRevision: number
): TapeInsertPlan {
  const blocked = insertBlockReason(tape, index)
  if (blocked || !tape) return fail('blocked', blocked ?? 'Choose a tape first.')
  if (typeof text !== 'string' || text.trim() === '') return fail('empty', 'Type the missing amount. Nothing will be added.')
  if (/[\r\n]/.test(text)) return fail('invalid', 'Type one amount only. Nothing will be added.')
  const parsed = parsePasteText(text)
  if (!parsed.ok) return fail('invalid', `${parsed.issues[0]?.reason ?? parsed.message} Nothing will be added.`)
  if (parsed.rows.length !== 1) return fail('invalid', 'Type one amount only. Nothing will be added.')
  if (tape.entries.length + 1 > PASTE_MAX_ROWS) {
    return fail('invalid', `A tape holds at most ${PASTE_MAX_ROWS.toLocaleString('en-US')} lines. Nothing will be added.`)
  }
  const cents = parsed.rows[0].cents
  const entry: TapeEntry = cents < 0 ? { value: -cents / 100, op: '-' } : { value: cents / 100, op: '+' }
  const entries = [...tape.entries.slice(0, index), entry, ...tape.entries.slice(index)]
  const replay = tapeRunningCents(entries)
  const shown = tapeRunning(entries)
  for (let i = index; i < entries.length; i += 1) {
    if (!Number.isSafeInteger(replay[i]) || formatAmount(shown[i]) !== centsText(replay[i])) {
      return fail('invalid', `Running total on line ${i + 1} would not stay in exact whole cents. Nothing will be added.`)
    }
  }
  const prior = tapeRunningCents(tape.entries)
  const before = prior.length ? prior[prior.length - 1] : 0
  return {
    ok: true,
    preview: {
      tapeId: tape.id, expectedRevision, index, entries: tape.entries, text, cents, entry,
      beforeText: centsText(before), totalText: centsText(replay[replay.length - 1])
    }
  }
}

export type TapeInsertOutcome = 'inserted' | 'stale' | 'locked' | 'refused' | 'too-large'

export interface TapeInsertResult {
  outcome: TapeInsertOutcome
  session: Session
  stacks: HistoryStacks
}

export function insertOutcomeMessage(outcome: TapeInsertOutcome): string {
  switch (outcome) {
    case 'too-large': return TAPE_FIT_ERROR
    case 'locked': return INSERT_LOCKED
    case 'refused': return 'The amount could not be added. Nothing was added.'
    case 'stale': return 'The tape changed. Nothing was added. Open Insert before again to review.'
    default: return 'Amount inserted.'
  }
}

/**
 * The live binder at the moment of commit: its current revision and the session
 * object that revision was rendered from. The updater can be handed a newer
 * session before React renders the next revision, so both are compared.
 */
export interface TapeInsertLive {
  revision: number
  session: Session
}

export function commitTapeInsert(
  stacks: HistoryStacks, session: Session, preview: TapeInsertPreview, live: TapeInsertLive
): TapeInsertResult {
  const refuse = (outcome: TapeInsertOutcome): TapeInsertResult => ({ outcome, session, stacks })
  // Figures alone cannot tell two equal rows apart (swapped evidence, same-value
  // replacement), so the draft's binder revision must still be the live one, and
  // the session being updated must be the one that revision was rendered from.
  if (preview.expectedRevision !== live.revision || session !== live.session) return refuse('stale')
  const tape = session.tapes?.find((item) => item.id === preview.tapeId)
  if (!tape) return refuse('stale')
  if (tape.footing) return refuse('locked')
  if (!sameEntrySet(tape.entries, preview.entries)) return refuse('stale')
  const plan = planTapeInsert(tape, preview.index, preview.text, preview.expectedRevision)
  if (!plan.ok) return refuse('refused')
  if (plan.preview.cents !== preview.cents) return refuse('stale')
  const entries = [...tape.entries.slice(0, preview.index), plan.preview.entry, ...tape.entries.slice(preview.index)]
  if (tapeFitError({ ...tape, entries }, session.pages.find(page => page.id === tape.page))) return refuse('too-large')
  const next = updateTape(session, tape.id, { entries })
  if (next === session) return refuse('refused')
  return {
    outcome: 'inserted',
    session: next,
    stacks: { past: [...stacks.past.slice(-(HISTORY_LIMIT - 1)), session], future: [] }
  }
}
