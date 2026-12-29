/**
 * How shortcut keys are written on this computer: symbols on a Mac, words on Windows.
 * MOD and SHIFT are prefixes, so `${MOD}${SHIFT}Z` reads as Command-Shift-Z or Ctrl+Shift+Z.
 */
const mac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent)

export const MOD = mac ? '⌘' : 'Ctrl+'
export const SHIFT = mac ? '⇧' : 'Shift+'
export const DELETE_KEY = mac ? '⌫' : 'Delete'
