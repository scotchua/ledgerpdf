/** Enter on a calculator key commits the buffer; action buttons keep native activation. */
export function keypadButtonKeepsNativeKey(key: string, calculatorKey: boolean): boolean {
  if (key !== 'Enter' && key !== ' ') return false
  return key !== 'Enter' || !calculatorKey
}

/**
 * What the window-level key handler does with a key while a tape is active.
 * Tab and Shift-Tab are focus movement: the handler must not consume them, or
 * the selected card keeps focus and nothing past it can be reached by keyboard.
 * Shortcuts with a modifier are not the tape's.
 */
export function activeTapeKeyRoute(
  event: { key: string; metaKey?: boolean; ctrlKey?: boolean }
): 'native' | 'tape' | 'shortcut' {
  if (event.metaKey || event.ctrlKey) return 'shortcut'
  return event.key === 'Tab' ? 'native' : 'tape'
}

/** Keys inside the Position fields: Enter applies, Escape cancels, the rest stay native. */
export function placementFieldKey(key: string): 'apply' | 'cancel' | 'native' {
  return key === 'Enter' ? 'apply' : key === 'Escape' ? 'cancel' : 'native'
}

/** A printed negative cannot silently contribute as a positive operand. */
export function printedOperandMatchesOp(op: '+' | '-' | '×' | '÷', printedNegative: boolean): boolean {
  return !printedNegative || op === '-'
}

/** A navigation request to another page hides the prior figure before the scroll effect runs. */
export function sourceHighlightForPage<T extends { page: string }>(source: T | null, pageId: string | null): T | null {
  return source?.page === pageId ? source : null
}
