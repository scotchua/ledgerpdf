import { FIND_TAPE_LINE_LIMIT } from './printed-figures'
import {
  formatAmount, printedFigureCents, tapeFitError, tapeRunning, tapeRunningCents, TAPE_FIT_ERROR, updateTape,
  type Session, type Tape, type TapeEntry
} from './session'
import { HISTORY_LIMIT, type HistoryStacks } from './tape-history'

/**
 * Reviewed single-column paste for an existing editable tape, kept free of React
 * so the rules can be verified headlessly.
 *
 * Rules the model keeps:
 * - Nothing is read from the clipboard here. The text is whatever the user typed
 *   or natively pasted into a field; this module only judges it.
 * - All or nothing. One unreadable line refuses the whole paste and the line
 *   numbers are reported. No value is skipped and no cells are merged. Blank
 *   lines are the only thing ignored, and they are counted.
 * - Each row is checked lexically BEFORE any numeric helper sees it, because the
 *   permissive helpers strip whitespace and round extra decimals.
 * - Every appended row, and every running total it produces, must survive the
 *   tape's own arithmetic AND its printed display with the exact cents typed.
 * - The commit re-derives everything from the live session, so a tape that
 *   changed after the preview is refused rather than appended to.
 * - One confirmed paste is one undo step, built like the other tape history steps.
 */

export const PASTE_MAX_ROWS = FIND_TAPE_LINE_LIMIT
export const PASTE_MAX_CHARS = 100_000
export const PASTE_MAX_LINES = 5_000
export const PASTE_MAX_LINE_CHARS = 40
export const PASTE_REPORT_LIMIT = 20

/** U+2212, written as a character code so this file stays plain ASCII. */
const MATH_MINUS = String.fromCharCode(0x2212)

export interface PasteRow {
  /** 1-based source line, counting blank lines. */
  line: number
  /** The line as pasted, trimmed of spaces. */
  text: string
  /** Signed whole cents. Never -0. */
  cents: number
}

export interface PasteIssue {
  /** 1-based source line, or 0 when the whole paste is at fault. */
  line: number
  text: string
  reason: string
}

export interface PasteKeypad {
  buffer: string
  op: string
}

export interface PasteFailure {
  ok: false
  kind: 'empty' | 'invalid' | 'blocked'
  message: string
  issues: PasteIssue[]
}

export type PasteParse = { ok: true; rows: PasteRow[]; blankLines: number[] } | PasteFailure

const fail = (kind: PasteFailure['kind'], message: string, issues: PasteIssue[] = []): PasteFailure =>
  ({ ok: false, kind, message, issues })

/** Exact text for whole cents, in formatAmount's style, with no floating point. */
export function centsText(cents: number): string {
  const abs = Math.abs(cents)
  const fraction = abs % 100
  const whole = (abs - fraction) / 100
  const grouped = String(whole).replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${cents < 0 ? '-' : ''}${grouped}.${String(fraction).padStart(2, '0')}`
}

/** A row as the preview lists it: explicit sign, except zero. */
export function signedCentsText(cents: number): string {
  return cents === 0 ? '0.00' : `${cents < 0 ? '-' : '+'}${centsText(Math.abs(cents))}`
}

const GROUPED = '(?:\\d{1,3}(?:,\\d{3})+|\\d+)'
const AMOUNT = `(${GROUPED}(?:\\.\\d{1,2})?|\\.\\d{1,2})`
/** Every accepted layout. A sign appears once, and never together with parentheses. */
const FORMS: Array<{ re: RegExp; negative: boolean }> = [
  { re: new RegExp(`^\\(\\$?${AMOUNT}\\)$`), negative: true },
  { re: new RegExp(`^\\$\\(${AMOUNT}\\)$`), negative: true },
  { re: new RegExp(`^-\\$?${AMOUNT}$`), negative: true },
  { re: new RegExp(`^\\$-${AMOUNT}$`), negative: true },
  { re: new RegExp(`^\\$?${AMOUNT}-$`), negative: true },
  { re: new RegExp(`^\\+?\\$?${AMOUNT}$`), negative: false },
  { re: new RegExp(`^\\$\\+${AMOUNT}$`), negative: false }
]

function badCharacter(raw: string): string | null {
  for (let i = 0; i < raw.length; i += 1) {
    const code = raw.charCodeAt(i)
    if (code === 9) return 'Tab found. Spreadsheet columns and empty cells are not supported. Paste one column.'
    // CR, vertical tab, form feed, NEL, line separator and paragraph separator.
    if (code === 13 || code === 11 || code === 12 || code === 0x85 || code === 0x2028 || code === 0x2029) {
      return 'Unsupported line break. Use LF or CRLF.'
    }
    if (code === 0xa3 || code === 0xa5 || code === 0x20ac) return 'Only US dollar amounts are supported.'
    if (code === 0x2212 || (code >= 32 && code <= 126)) continue
    return 'Unsupported character.'
  }
  return null
}

function whyNot(text: string): string {
  if (text.includes(' ')) return 'More than one value, or a space inside the amount. Paste a single column.'
  if (/[A-Za-z]/.test(text)) return 'Letters, formulas and credit or debit suffixes are not supported.'
  if (/[^0-9,.$()+-]/.test(text)) return 'Unsupported character.'
  if ((text.match(/\$/g) ?? []).length > 1) return 'More than one currency symbol.'
  const signs = (text.match(/[+-]/g) ?? []).length
  if (signs > 1 || (signs > 0 && /[()]/.test(text))) return 'Conflicting or repeated signs.'
  if (/\.\d{3,}/.test(text)) return 'More than two decimal places.'
  if (text.includes(',') && FORMS.some((form) => form.re.test(text.replace(/,/g, '')))) {
    return 'Malformed thousands grouping.'
  }
  return 'Not a supported amount.'
}

/** One amount must replay as exact cents and print as exactly those cents. */
function addendIssue(cents: number): string | null {
  if (!Number.isSafeInteger(cents)) return 'Amount is outside the supported whole-cent range.'
  const abs = Math.abs(cents)
  const value = abs / 100
  if (Math.round(value * 100) !== abs) return 'Amount does not replay as exact whole cents on the tape.'
  if (formatAmount(value) !== centsText(abs)) return `Amount would print on the tape as ${formatAmount(value)}.`
  return null
}

function readRow(text: string): { cents: number } | { reason: string } {
  const bad = badCharacter(text)
  if (bad) return { reason: bad }
  const row = text.split(MATH_MINUS).join('-').replace(/^ +| +$/g, '')
  for (const form of FORMS) {
    const match = form.re.exec(row)
    if (!match) continue
    const magnitude = printedFigureCents(match[1].startsWith('.') ? `0${match[1]}` : match[1])
    if (magnitude === null) return { reason: 'Amount is outside the supported whole-cent range.' }
    const cents = form.negative && magnitude !== 0 ? -magnitude : magnitude
    const issue = addendIssue(cents)
    return issue ? { reason: issue } : { cents }
  }
  return { reason: whyNot(row) }
}

/** A final line break ends the last line; it does not start a blank one. */
function splitLines(text: string): string[] {
  const lines = text.split('\n').map((line) => (line.endsWith('\r') ? line.slice(0, -1) : line))
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop()
  return lines
}

export function parsePasteText(text: string): PasteParse {
  if (typeof text !== 'string') return fail('invalid', 'Paste or type one amount per line.')
  if (text.length > PASTE_MAX_CHARS) {
    return fail('invalid', `Too much text. Paste at most ${PASTE_MAX_CHARS.toLocaleString('en-US')} characters. Nothing will be added.`)
  }
  const lines = splitLines(text)
  if (lines.length > PASTE_MAX_LINES) {
    return fail('invalid', `Too many lines. Paste at most ${PASTE_MAX_LINES.toLocaleString('en-US')} lines. Nothing will be added.`)
  }
  const rows: PasteRow[] = []
  const blankLines: number[] = []
  const issues: PasteIssue[] = []
  lines.forEach((raw, index) => {
    const line = index + 1
    if (/^ *$/.test(raw)) {
      blankLines.push(line)
      return
    }
    const excerpt = raw.slice(0, 24).replace(/[^ -~]/g, '?')
    if (raw.length > PASTE_MAX_LINE_CHARS) {
      issues.push({ line, text: excerpt, reason: 'Too long to be one amount.' })
      return
    }
    const read = readRow(raw)
    if ('reason' in read) issues.push({ line, text: excerpt, reason: read.reason })
    else rows.push({ line, text: raw.replace(/^ +| +$/g, ''), cents: read.cents })
  })
  if (issues.length) {
    return fail('invalid', `${issues.length} line${issues.length === 1 ? '' : 's'} cannot be read. Nothing will be added.`, issues)
  }
  if (!rows.length) {
    return fail('empty', text !== '' ? 'Only blank lines found. Paste or type one amount per line.'
      : 'Paste or type one amount per line.')
  }
  return { ok: true, rows, blankLines }
}

const toEntry = (row: PasteRow): TapeEntry =>
  row.cents < 0 ? { value: -row.cents / 100, op: '-' } : { value: row.cents / 100, op: '+' }

function chainRows(tape: Tape, rows: PasteRow[]):
  { ok: true; appended: TapeEntry[]; beforeCents: number; totalCents: number } | { ok: false; issues: PasteIssue[] } {
  const prior = tapeRunningCents(tape.entries)
  const beforeCents = prior.length ? prior[prior.length - 1] : 0
  if (!Number.isSafeInteger(beforeCents) || formatAmount(beforeCents / 100) !== centsText(beforeCents)) {
    return { ok: false, issues: [{ line: 0, text: '', reason: 'The current tape total is not an exact whole-cent figure.' }] }
  }
  const appended = rows.map(toEntry)
  const entries = [...tape.entries, ...appended]
  const replay = tapeRunningCents(entries)
  const shown = tapeRunning(entries)
  const issues: PasteIssue[] = []
  let expected = beforeCents
  rows.forEach((row, index) => {
    const at = tape.entries.length + index
    expected += row.cents
    const reason = addendIssue(row.cents) ??
      (!Number.isSafeInteger(expected) ? 'Running total exceeds the supported whole-cent range.'
        : replay[at] !== expected ? 'Running total does not replay in exact whole cents.'
        : formatAmount(shown[at]) !== centsText(expected)
          ? `Running total ${centsText(expected)} would print as ${formatAmount(shown[at])}.` : null)
    if (reason) issues.push({ line: row.line, text: row.text.slice(0, 24), reason })
  })
  return issues.length ? { ok: false, issues } : { ok: true, appended, beforeCents, totalCents: expected }
}

const LOCKED = 'This tape has a recorded footing comparison. Start a new tape to add amounts.'

/** Why Paste amounts cannot start or commit right now, or null when it can. */
export function pasteBlockReason(tape: Tape | undefined, keypad: PasteKeypad): string | null {
  if (!tape) return 'Choose a tape first.'
  if (tape.footing) return LOCKED
  if (keypad.buffer !== '' || keypad.op !== '+') return 'Finish or clear the keypad entry first (C), then paste amounts.'
  return null
}

export interface TapePastePreview {
  tapeId: string
  /** The tape's lines when the preview was made. A commit needs the same lines. */
  entries: TapeEntry[]
  rows: PasteRow[]
  blankLines: number[]
  /** Ordinary unlinked manual rows, in order. */
  appended: TapeEntry[]
  beforeCents: number
  totalCents: number
  beforeText: string
  totalText: string
}

export type TapePastePlan = { ok: true; preview: TapePastePreview } | PasteFailure

export function planTapePaste(tape: Tape | undefined, text: string): TapePastePlan {
  if (!tape) return fail('blocked', 'Choose a tape first.')
  if (tape.footing) return fail('blocked', LOCKED)
  const parsed = parsePasteText(text)
  if (!parsed.ok) return parsed
  if (tape.entries.length + parsed.rows.length > PASTE_MAX_ROWS) {
    return fail('invalid', `A tape holds at most ${PASTE_MAX_ROWS.toLocaleString('en-US')} lines. This tape has ` +
      `${tape.entries.length} and the paste has ${parsed.rows.length}. Nothing will be added.`)
  }
  const chained = chainRows(tape, parsed.rows)
  if (!chained.ok) {
    return fail('invalid', `${chained.issues.length} line${chained.issues.length === 1 ? '' : 's'} cannot be added. Nothing will be added.`,
      chained.issues)
  }
  return {
    ok: true,
    preview: {
      tapeId: tape.id, entries: tape.entries, rows: parsed.rows, blankLines: parsed.blankLines,
      appended: chained.appended, beforeCents: chained.beforeCents, totalCents: chained.totalCents,
      beforeText: centsText(chained.beforeCents), totalText: centsText(chained.totalCents)
    }
  }
}

/** Same lines in the same order. Notes and links may differ; figures and operators may not. */
export function sameEntrySet(a: TapeEntry[], b: TapeEntry[]): boolean {
  return a === b || (a.length === b.length &&
    a.every((entry, i) => entry === b[i] || (entry.value === b[i].value && entry.op === b[i].op)))
}

export type TapePasteOutcome = 'appended' | 'stale' | 'locked' | 'keypad' | 'refused' | 'too-large'

export interface TapePasteResult {
  outcome: TapePasteOutcome
  session: Session
  stacks: HistoryStacks
}

export function pasteOutcomeMessage(outcome: TapePasteOutcome): string {
  switch (outcome) {
    case 'too-large': return TAPE_FIT_ERROR
    case 'locked': return LOCKED
    case 'keypad': return 'Finish or clear the keypad entry first. Nothing was added.'
    case 'refused': return 'The amounts could not be added. Nothing was added.'
    case 'stale': return 'The tape changed. Nothing was added. Open Paste amounts to review again.'
    default: return 'Amounts added.'
  }
}

/**
 * Append the whole preview as ONE undo step, but only if the live tape is still
 * the one the preview was made against. Everything is re-derived from the
 * session handed in; the preview supplies only the rows and the total it
 * promised. A refusal returns the very same session and stacks it was given.
 * Existing lines, their sources and notes, the footing exceptions and every
 * other tape are carried over as the same objects.
 */
export function commitTapePaste(
  stacks: HistoryStacks,
  session: Session,
  preview: TapePastePreview,
  keypad: PasteKeypad
): TapePasteResult {
  const refuse = (outcome: TapePasteOutcome): TapePasteResult => ({ outcome, session, stacks })
  const tape = session.tapes?.find((item) => item.id === preview.tapeId)
  if (!tape) return refuse('stale')
  if (tape.footing) return refuse('locked')
  if (keypad.buffer !== '' || keypad.op !== '+') return refuse('keypad')
  if (!sameEntrySet(tape.entries, preview.entries)) return refuse('stale')
  if (!preview.rows.length || tape.entries.length + preview.rows.length > PASTE_MAX_ROWS) return refuse('refused')
  const chained = chainRows(tape, preview.rows)
  if (!chained.ok || chained.totalCents !== preview.totalCents || chained.beforeCents !== preview.beforeCents) {
    return refuse('stale')
  }
  const entries = [...tape.entries, ...chained.appended]
  if (tapeFitError({ ...tape, entries }, session.pages.find(page => page.id === tape.page))) return refuse('too-large')
  const next = updateTape(session, tape.id, { entries })
  if (next === session) return refuse('refused')
  return {
    outcome: 'appended',
    session: next,
    stacks: { past: [...stacks.past.slice(-(HISTORY_LIMIT - 1)), session], future: [] }
  }
}
