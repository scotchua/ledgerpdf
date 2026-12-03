import { tapeRunning, toTapeEntry, type Tape, type TapeEntry, type TapeOp } from './session'

export interface TapeExportRow {
  operation: TapeOp
  amount: string
  runningResult: string
  origin: 'manual' | 'linked'
  sourcePageId?: string
}

/** Preserve the operand's sign and precision without grouping or exponent notation. */
function plainDecimal(value: number): string {
  const raw = Object.is(value, -0) ? '-0' : String(value)
  if (!/[eE]/.test(raw)) return raw
  const [mantissa, exponentText] = raw.toLowerCase().split('e')
  const exponent = Number(exponentText)
  const negative = mantissa.startsWith('-')
  const digits = mantissa.replace('-', '').replace('.', '')
  const point = mantissa.replace('-', '').indexOf('.')
  const decimalAt = (point < 0 ? digits.length : point) + exponent
  const result = decimalAt <= 0 ? `0.${'0'.repeat(-decimalAt)}${digits}`
    : decimalAt >= digits.length ? `${digits}${'0'.repeat(decimalAt - digits.length)}`
      : `${digits.slice(0, decimalAt)}.${digits.slice(decimalAt)}`
  return negative ? `-${result}` : result
}

/** Only arithmetic and a stable evidence page id cross this read/export boundary. */
export function tapeExport(tape: Tape): { rows: TapeExportRow[]; total: string } {
  // Saved legacy tapes can contain bare signed numbers. Normalize a local copy,
  // never the binder, before applying the same rounded chain as the tape card.
  const entries = (tape.entries as Array<TapeEntry | number>).map(toTapeEntry)
  const running = tapeRunning(entries)
  return {
    rows: entries.map((entry, index) => ({
      operation: entry.op,
      amount: plainDecimal(entry.value),
      runningResult: running[index].toFixed(2),
      origin: entry.source ? 'linked' : 'manual',
      ...(entry.source ? { sourcePageId: entry.source.page } : {})
    })),
    total: (running.at(-1) ?? 0).toFixed(2)
  }
}

/** Spreadsheet-ready, deliberately free of notes, source text, and audit data. */
export function tapeRowsTsv(tape: Tape): string {
  const exported = tapeExport(tape)
  const operationWords: Record<TapeOp, string> = {
    '+': 'Add', '-': 'Subtract', '×': 'Multiply', '÷': 'Divide'
  }
  return [
    'Operation\tAmount\tRunning result',
    ...exported.rows.map((row) => `${operationWords[row.operation]}\t${row.amount}\t${row.runningResult}`),
    `Total\t\t${exported.total}`
  ].join('\n')
}
