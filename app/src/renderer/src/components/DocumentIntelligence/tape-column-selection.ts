/**
 * Workpapers "Selected table columns" CSV draft model.
 *
 * The input keeps the user's raw text; this pure parser runs on every render
 * and is the single source of the columns that Create and Append use.
 *
 * Accepted: one or more comma-separated entries, each a run of ASCII decimal
 * digits that is a safe nonnegative integer, with optional spaces around it.
 * Duplicates are removed, keeping the first appearance and its order.
 *
 * Refused (never repaired or replaced with a default column): an empty draft,
 * a blank entry (leading, doubled or trailing comma), and any entry that is
 * not plain decimal digits (signs, decimals, exponents, hex, words) or that
 * exceeds Number.MAX_SAFE_INTEGER.
 */


export type TapeColumnsDraftResult =
  | { ok: true; cols: number[]; duplicatesRemoved: number }
  | {
      ok: false
      reason: 'empty' | 'blank-entry' | 'invalid-entry' | 'unsafe-entry'
      /** 1-based position of the offending entry, when there is one. */
      position?: number
      message: string
    }

const ENTRY = /^ *([0-9]+) *$/
const BLANK = /^ *$/

export function parseTapeColumnsDraft(raw: string): TapeColumnsDraftResult {
  if (typeof raw !== 'string' || BLANK.test(raw)) {
    return { ok: false, reason: 'empty', message: 'Enter at least one column number (0-based), for example 1 or 1,2.' }
  }
  const parts = raw.split(',')
  const cols: number[] = []
  let duplicatesRemoved = 0
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i]
    const position = i + 1
    if (BLANK.test(part)) {
      return {
        ok: false,
        reason: 'blank-entry',
        position,
        message: `Column entry ${position} is blank. Remove the extra comma or enter a column number.`
      }
    }
    const match = ENTRY.exec(part)
    if (!match) {
      return {
        ok: false,
        reason: 'invalid-entry',
        position,
        message: `Column entry ${position} ("${part.trim()}") is not a whole number. Use digits only, for example 0, 1 or 2.`
      }
    }
    const value = Number(match[1])
    if (!Number.isSafeInteger(value)) {
      return {
        ok: false,
        reason: 'unsafe-entry',
        position,
        message: `Column entry ${position} is too large to be a column number.`
      }
    }
    if (cols.includes(value)) {
      duplicatesRemoved += 1
      continue
    }
    cols.push(value)
  }
  return { ok: true, cols, duplicatesRemoved }
}
