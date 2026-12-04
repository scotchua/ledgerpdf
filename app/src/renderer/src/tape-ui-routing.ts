/** Enter on a calculator key commits the buffer; action buttons keep native activation. */
export function keypadButtonKeepsNativeKey(key: string, calculatorKey: boolean): boolean {
  if (key !== 'Enter' && key !== ' ') return false
  return key !== 'Enter' || !calculatorKey
}

/** A printed negative cannot silently contribute as a positive operand. */
export function printedOperandMatchesOp(op: '+' | '-' | '×' | '÷', printedNegative: boolean): boolean {
  return !printedNegative || op === '-'
}

/** A navigation request to another page hides the prior figure before the scroll effect runs. */
export function sourceHighlightForPage<T extends { page: string }>(source: T | null, pageId: string | null): T | null {
  return source?.page === pageId ? source : null
}
