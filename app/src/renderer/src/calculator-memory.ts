/** One binder-wide calculator register, separate from every evidence tape. */
import { formatAmount, parseAmount, tapeKeyPress, tapeRunning, tapeTotal, toTapeEntry,
  type Session, type Tape, type TapeEntry } from './session'
import { usedGraphicAssets } from '../../shared/graphic-stamps'

export type CalculatorMemorySource =
  | { buffer: string; tape?: Tape }
  | { tape: Tape; buffer?: string }

export type CalculatorMemoryChange = { session: Session; cents: number } | { error: string }

const MAX_CENTS = BigInt(Number.MAX_SAFE_INTEGER)

function decimalCents(raw: string): bigint | null {
  if (typeof raw !== 'string' || raw.length > 128) return null
  const value = raw.trim()
  const match = /^([+-]?)(?:(\d+(?:,\d{3})*)(?:\.(\d{0,2}))?|\.(\d{1,2}))$/.exec(value)
  if (!match) return null
  const whole = (match[2] ?? '0').replaceAll(',', '')
  const fraction = (match[3] ?? match[4] ?? '').padEnd(2, '0')
  // The regex permits grouped thousands only after an initial 1–3 digits.
  if (match[2]?.includes(',') && !/^\d{1,3}(?:,\d{3})+$/.test(match[2])) return null
  const cents = BigInt(whole) * 100n + BigInt(fraction || '0')
  return match[1] === '-' ? -cents : cents
}

function tapeDisplayedCents(tape: Tape): bigint | null {
  // Use precisely the historical per-step JS tape arithmetic. Its displayed
  // final value is the source for M+/M−; no new rounding policy reaches tapes.
  const entries = (tape.entries as Array<TapeEntry | number>).map(toTapeEntry)
  const running = tapeRunning(entries)
  const total = running.at(-1) ?? 0
  if (!Number.isFinite(total) || Math.abs(total) >= 1e21) return null
  const cents = decimalCents(total.toFixed(2))
  if (cents === null || cents > MAX_CENTS || cents < -MAX_CENTS) return null
  // A large binary float can print a plausible decimal while its cents are
  // no longer represented. Refuse that value instead of inventing register
  // precision that the tape itself does not contain.
  if (Number(cents) / 100 !== total) return null
  return cents
}

function sourceCents(source: CalculatorMemorySource): bigint | null {
  if (source.buffer !== undefined) return decimalCents(source.buffer)
  return source.tape ? tapeDisplayedCents(source.tape) : null
}

function storedCents(session: Session): bigint | null {
  const value = session.calculatorMemoryCents
  if (value === undefined) return 0n
  if (!Number.isSafeInteger(value)) return null
  return BigInt(value)
}

function change(session: Session, source: CalculatorMemorySource, sign: 1n | -1n): CalculatorMemoryChange {
  if (source.buffer === undefined && !source.tape) return { error: 'Choose a tape or enter an exact amount.' }
  const value = sourceCents(source)
  if (value === null) {
    return { error: source.buffer === undefined
      ? 'The tape total cannot be represented as exact safe cents in calculator memory.'
      : 'Enter an exact amount with no more than two decimal places.' }
  }
  const previous = storedCents(session)
  if (previous === null) return { error: 'The saved calculator memory is invalid.' }
  const next = previous + sign * value
  if (next > MAX_CENTS || next < -MAX_CENTS) {
    return { error: 'Calculator memory would exceed the safe cent limit.' }
  }
  return setCalculatorMemoryCents(session, Number(next))
}

/** Apply a separately validated cent value without exposing unsafe numbers. */
export function setCalculatorMemoryCents(session: Session, cents: number): CalculatorMemoryChange {
  if (!Number.isSafeInteger(cents)) return { error: 'Calculator memory requires exact safe cents.' }
  const normalized = cents || 0
  return { session: { ...session, formatVersion: 10, calculatorMemoryCents: normalized }, cents: normalized }
}

/** Null means the register has never been set or was cleared. Zero is a value. */
export function readCalculatorMemory(session: Session): number | null {
  const value = session.calculatorMemoryCents
  return value === undefined || !Number.isSafeInteger(value) ? null : value || 0
}

/** Exact plain signed decimal, independent of JS floating-point display. */
export function calculatorMemoryDecimal(session: Session): string | null {
  const cents = readCalculatorMemory(session)
  if (cents === null) return null
  return decimalFromCents(cents)
}

export function decimalFromCents(cents: number): string {
  const abs = cents < 0 ? -BigInt(cents) : BigInt(cents)
  return `${cents < 0 ? '-' : ''}${abs / 100n}.${String(abs % 100n).padStart(2, '0')}`
}

/** Grouped exact readout; unlike formatAmount(cents / 100), it cannot lose a cent. */
export function formatCalculatorMemoryCents(cents: number): string {
  if (!Number.isSafeInteger(cents)) throw new RangeError('Calculator memory requires exact safe cents.')
  const decimal = decimalFromCents(cents)
  const [whole, fraction] = decimal.split('.')
  return `${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${fraction}`
}

/** MR refuses values that today's real keypad would display at different cents. */
export function recallCalculatorMemory(session: Session): { decimal: string } | { error: string } | null {
  const decimal = calculatorMemoryDecimal(session)
  if (decimal === null) return null
  const parsed = parseAmount(decimal)
  if (parsed === null || !Number.isFinite(parsed)) {
    return { error: 'Calculator memory cannot be represented in the tape input.' }
  }
  const entry = toTapeEntry(parsed)
  const replayCents = Math.round((entry.op === '-' ? -entry.value : entry.value) * 100)
  if (replayCents !== session.calculatorMemoryCents) {
    return { error: 'This memory amount would change cents in the tape input; use a smaller amount.' }
  }
  const expectedSubtract = decimal === '0.00' ? '-0.00' : decimal.startsWith('-')
    ? decimal.slice(1) : `-${decimal}`
  for (const [key, expected] of [['+', decimal], ['-', expectedSubtract], ['Enter', decimal]] as const) {
    const transition = tapeKeyPress({ entries: [], buffer: decimal, op: '+' }, key)
    if (transition.entries.length !== 1 ||
        formatAmount(tapeTotal(transition.entries)).replaceAll(',', '') !== expected) {
      return { error: 'This memory amount would display different cents on the tape; use a smaller amount.' }
    }
  }
  return { decimal }
}

export function addCalculatorMemory(session: Session, source: CalculatorMemorySource): CalculatorMemoryChange {
  return change(session, source, 1n)
}

export function subtractCalculatorMemory(session: Session, source: CalculatorMemorySource): CalculatorMemoryChange {
  return change(session, source, -1n)
}

/** MC removes only the register; evidence tapes and their sources are untouched. */
export function clearCalculatorMemory(session: Session): Session {
  if (session.calculatorMemoryCents === undefined) return session
  const { calculatorMemoryCents: _cleared, ...rest } = session
  const hasGraphics = Object.keys(usedGraphicAssets(rest, true)).length > 0 ||
    !!rest.graphicStamps?.length || !!rest.marks?.some((mark) => mark.kind === 'graphic')
  return { ...rest, formatVersion: hasGraphics ? 9 : 8 }
}
