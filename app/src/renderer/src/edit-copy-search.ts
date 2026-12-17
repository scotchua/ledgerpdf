/**
 * Page-local search over the loaded Edit a copy text targets. Pure and DOM-free. Matching is a
 * trimmed, case-insensitive literal substring test (never a pattern), and it only ever selects from
 * the list it is given: ids, order and run numbers come straight from that list, unchanged.
 */
import { boundedWordOccurrence } from '../../shared/edit-copy'

/** The fields search reads. Anything else on a target is carried through untouched. */
export interface SearchableTextTarget {
  id: string
  text?: unknown
  originalFontWord?: unknown
  wordStart?: unknown
  wordEnd?: unknown
}

/** One matching target and its 1-based run number in the full loaded list. */
export interface TextSearchMatch<T> { target: T; run: number }

/** The comparable form of a query: trimmed and lowercased. Empty means "no search". */
export function textSearchTerm(query: string): string {
  return typeof query === 'string' ? query.trim().toLowerCase() : ''
}

/**
 * The text a target can actually edit. A bounded word target edits only its word, so only that word
 * is searched; one with unusable bounds edits nothing and matches nothing. Every other target is its run.
 */
export function editableText(target: SearchableTextTarget): string {
  const text = typeof target.text === 'string' ? target.text : ''
  if (target.wordStart === undefined && target.wordEnd === undefined) return text
  if (target.originalFontWord !== true || typeof target.wordStart !== 'number' || typeof target.wordEnd !== 'number') return ''
  return boundedWordOccurrence(text, target.wordStart, target.wordEnd)?.word ?? ''
}

/**
 * Every loaded target whose editable text contains the query, in list order, with its original run
 * number. Returns null for a blank query, which means "show the ordinary list". The input is never changed.
 */
export function findTextMatches<T extends SearchableTextTarget>(
  targets: readonly T[], query: string
): TextSearchMatch<T>[] | null {
  const term = textSearchTerm(query)
  if (!term) return null
  const matches: TextSearchMatch<T>[] = []
  targets.forEach((target, index) => {
    if (editableText(target).toLowerCase().includes(term)) matches.push({ target, run: index + 1 })
  })
  return matches
}

/** Position of the match with this exact run number and id, or -1. */
export function matchIndex<T extends SearchableTextTarget>(
  matches: readonly TextSearchMatch<T>[] | null, active: { run: number; id: string } | null
): number {
  if (!matches || !active) return -1
  return matches.findIndex((match) => match.run === active.run && match.target.id === active.id)
}

/** The next (1) or previous (-1) position, wrapping. From -1, forward is the first and back is the last. */
export function stepMatch(count: number, from: number, direction: 1 | -1): number {
  if (!Number.isInteger(count) || count < 1) return -1
  if (!Number.isInteger(from) || from < 0 || from >= count) return direction === 1 ? 0 : count - 1
  return (from + direction + count) % count
}

/**
 * The count line, stating plainly when only part of the page is loaded and so searched.
 * `more` is whether Load more can fetch the rest.
 */
export function textSearchSummary(matchCount: number, loaded: number, total: number, capped: boolean, more: boolean): string {
  const found = `${matchCount} ${matchCount === 1 ? 'match' : 'matches'}`
  const remaining = Math.max(0, total - loaded)
  if (!capped && remaining === 0) return `${found} in ${loaded} ${loaded === 1 ? 'run' : 'runs'} on this page.`
  const rest = remaining > 0
    ? `${remaining} of ${total} runs on this page ${remaining === 1 ? 'is' : 'are'} not loaded and not searched.`
    : 'Some runs on this page are not loaded and not searched.'
  return `${found} in the ${loaded} loaded ${loaded === 1 ? 'run' : 'runs'} only. ${rest}` +
    (more ? ' Load more text runs to search them.' : ' The remaining runs are unavailable.')
}
