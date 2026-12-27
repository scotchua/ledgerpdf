import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'
import { IMAGE_MOVE_AFTER, IMAGE_MOVE_BEFORE, IMAGE_MOVE_MAX_PT, imageMoveProblem, isFinalDigitReplacement,
  boundedWordOccurrence, isOriginalWordReplacement, isPageRect, lengthChangeMatches, movedRectMatches, parseImageMoveDistance,
  parseImageResizePercent, resizedRectMatches } from '../../../shared/edit-copy'
import type { EditCopyEdit, EditCopyPreview, EditCopyTargets, ImageCopyEdit, ImageCopyMoveEdit,
  ImageCopyPreview, ImageCopyReplaceEdit, ImageCopyReplacement, ImageCopyResizeEdit, ImageCopyTargets } from '../../../shared/edit-copy'
import { chooseOriginalOutcome, type BinderPageOriginal, type ReboundPageChoice } from '../edit-copy-original'
import { targetAtPoint } from '../edit-copy-hit'
import { findTextMatches, matchIndex, stepMatch, textSearchSummary } from '../edit-copy-search'
import { centeringMove, continuedPageSize, displayedPageMatches, placedRect, placementMove, placementPageSize,
  type CenterAxis, type PageSizePt } from '../edit-copy-place'

type Source = { sourceId: string; name: string }
/** The verified original behind the current source, when it came from a binder page. */
type Origin = { pageNumber: number; folder: string; sourcePage: number; sourcePages: number }
type Target = EditCopyTargets['targets'][number]
type ImageTarget = ImageCopyTargets['targets'][number]
/** Where one commit-synchronous focus (or, for the page, scroll) request lands. */
type FocusRequest =
  | { to: 'replacement-png' }
  | { to: 'move-x' }
  | { to: 'scale' }
  | { to: 'place'; visible: boolean }
  | { to: 'page' }
  | { to: 'nearby'; id: string; list: string }

function errorText(error: unknown): string {
  return error instanceof Error
    ? error.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '')
    : 'The PDF could not be read. Choose it again.'
}

/** Drop Electron's IPC wrapper so the person reads only the explanation. */
function originalErrorText(error: unknown): string {
  const message = error instanceof Error ? error.message : ''
  const text = message.replace(/^Error invoking remote method '[^']*': (?:Error: )?/, '').trim()
  return text || 'This binder page’s original PDF could not be verified. Choose the PDF yourself.'
}

function imageUrl(base64: string): string {
  return `data:image/png;base64,${base64}`
}

function position(rect: [number, number, number, number]): string {
  return `${Math.round(rect[0] * 100)}% from left, ${Math.round(rect[1] * 100)}% from top`
}

type BoundedWord = NonNullable<ReturnType<typeof boundedWordOccurrence>>

/** The exact word a bounded word target means, or null for a run-level or final-word target. */
function boundedWord(target: Target | null | undefined): BoundedWord | null {
  if (!target?.originalFontWord || target.wordStart === undefined || target.wordEnd === undefined) return null
  return boundedWordOccurrence(target.text, target.wordStart, target.wordEnd)
}

function isBounded(target: Target | null | undefined): boolean {
  return target?.wordStart !== undefined || target?.wordEnd !== undefined
}

/** Word position plus which copy it is, so the same word twice in one run reads differently. */
function wordPlace(word: BoundedWord): string {
  return `word ${word.wordNumber}, “${word.word}”` +
    (word.occurrences > 1 ? `, occurrence ${word.occurrence} of ${word.occurrences} in this run` : '')
}

function wordScope(target: Target): string {
  if (!isBounded(target)) return 'final word only'
  const word = boundedWord(target)
  return word ? `${wordPlace(word)} only` : 'word bounds unavailable'
}

/** The full run with the one editable word marked. */
function MarkedRun({ target }: { target: Target }): React.JSX.Element {
  const word = boundedWord(target)
  if (!word || target.wordStart === undefined || target.wordEnd === undefined) return <>{target.text}</>
  return <>{target.text.slice(0, target.wordStart)}<mark>{word.word}</mark>{target.text.slice(target.wordEnd)}</>
}

function points(value: number): string {
  return `${Math.abs(value).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${Math.abs(value) === 1 ? 'point' : 'points'}`
}

/** Plain words for a move, for example "36 points right and 12 points up". */
function moveSummary(dxPt: number, dyPt: number): string {
  const parts = [
    dxPt ? `${points(dxPt)} ${dxPt > 0 ? 'right' : 'left'}` : '',
    dyPt ? `${points(dyPt)} ${dyPt > 0 ? 'down' : 'up'}` : ''
  ].filter(Boolean)
  return parts.join(' and ') || 'no distance'
}

/** The typed distances as a move request, or the reason they cannot be previewed yet. */
function moveDistances(dxText: string, dyText: string): { dxPt: number; dyPt: number } | { problem: string } {
  const dxPt = parseImageMoveDistance(dxText)
  const dyPt = parseImageMoveDistance(dyText)
  if (dxPt === null) return { problem: 'Enter the horizontal move as a number of points, for example 36 or -12.5.' }
  if (dyPt === null) return { problem: 'Enter the vertical move as a number of points, for example 36 or -12.5.' }
  const problem = imageMoveProblem(dxPt, dyPt)
  return problem ? { problem } : { dxPt, dyPt }
}

type PageRect = [number, number, number, number]

/** Page magnifier levels. 1 is the original fit-to-width page; the others only enlarge that same image. */
const ZOOM_LEVELS = [1, 1.5, 2, 2.5, 3] as const
/** Arrow-key pan step in CSS pixels for the focused magnified viewport (Shift for a larger step). */
const PAN_STEP = 40
const PAN_STEP_LARGE = 160
/** A point on the page image (fractions of its width and height) and, optionally, where it should stay on screen. */
type ZoomAnchor = { fx: number; fy: number; screen: { x: number; y: number } | null }
type ScreenBox = { left: number; top: number; right: number; bottom: number }

function clamp(value: number, low: number, high: number): number {
  return high < low ? (low + high) / 2 : Math.min(high, Math.max(low, value))
}

/**
 * The on-screen part of an element's client area (inside any border and scrollbars), also clipped to
 * the workspace's scroll area and the window, or null when none of it is showing.
 */
function visibleBox(element: HTMLElement, frame: HTMLElement | null, within?: DOMRect): ScreenBox | null {
  const rect = element.getBoundingClientRect()
  const left0 = rect.left + element.clientLeft, top0 = rect.top + element.clientTop
  const box: ScreenBox = { left: Math.max(left0, 0), top: Math.max(top0, 0),
    right: Math.min(left0 + (element.clientWidth || rect.width), window.innerWidth),
    bottom: Math.min(top0 + (element.clientHeight || rect.height), window.innerHeight) }
  for (const clip of [frame?.getBoundingClientRect(), within]) {
    if (!clip) continue
    box.left = Math.max(box.left, clip.left)
    box.top = Math.max(box.top, clip.top)
    box.right = Math.min(box.right, clip.right)
    box.bottom = Math.min(box.bottom, clip.bottom)
  }
  return box.right > box.left && box.bottom > box.top ? box : null
}

/** The engine's fixed words for a resize preview, matching the move convention. */
const IMAGE_RESIZE_BEFORE = 'page image'
const IMAGE_RESIZE_AFTER = 'resized image'

/** The typed percentage as a resize request, or the reason it cannot be previewed yet. */
function resizePercent(text: string): { scalePct: number } | { problem: string } {
  const scalePct = parseImageResizePercent(text)
  if (scalePct !== null) return { scalePct }
  const value = text.trim()
  if (/^\d+$/.test(value) && Number(value) === 100)
    return { problem: '100 percent keeps the current size. Enter a different percentage.' }
  return { problem: 'Enter a whole number of percent from 10 to 400, other than 100, for example 50 or 150.' }
}

/**
 * Where `rect` lands when scaled uniformly about its fixed center, or null when any part would
 * leave the visible page. Display only; the engine decides. Scaling both normalized sides by the
 * same factor is uniform in page points, so the proportions stay locked.
 */
function resizedOutline(rect: PageRect, scalePct: number): PageRect | null {
  if (!isPageRect(rect) || !Number.isFinite(scalePct)) return null
  const factor = scalePct / 100
  const centerX = (rect[0] + rect[2]) / 2, centerY = (rect[1] + rect[3]) / 2
  const halfWidth = (rect[2] - rect[0]) * factor / 2, halfHeight = (rect[3] - rect[1]) * factor / 2
  const next: PageRect = [centerX - halfWidth, centerY - halfHeight, centerX + halfWidth, centerY + halfHeight]
  const slack = 1e-6
  if (next[0] < -slack || next[1] < -slack || next[2] > 1 + slack || next[3] > 1 + slack) return null
  return next
}

/** A rectangle's width and height in page points, or null when the page size is not confirmed. */
function sizeInPoints(rect: PageRect, size: PageSizePt | null): string | null {
  if (!size) return null
  const format = (value: number): string => value.toLocaleString(undefined, { maximumFractionDigits: 2 })
  return `${format((rect[2] - rect[0]) * size.widthPt)} × ${format((rect[3] - rect[1]) * size.heightPt)} points`
}

function targetLabel(target: Target): string {
  return `${target.text}, ${position(target.rect)}${target.row && target.row !== target.text ? `, ${target.row}` : ''}` +
    (target.fontStrategy === 'substitute-vera' ? `, optional ${target.replacementFont} substitution` : '') +
    (target.originalFontDigit ? ', original font, final digit only' : '') +
    (target.originalFontWord ? `, original font, ${wordScope(target)}` : '') +
    (target.fitQualified ? ', width change checked against the neighbor' : '')
}

/** Why the typed replacement cannot be previewed yet, and whether the typed text itself is the problem. */
type ReplacementHint = { text: string; invalid: boolean }

function oneOf(options: readonly string[]): string {
  return options.length === 1 ? options[0] : `one of ${options.join(' ')}`
}

function letterCount(count: number): string {
  return `${count} ${count === 1 ? 'letter' : 'letters'}`
}

/** Start of every whole space-separated copy of `word` in `text` other than the one at `skip`. */
function otherCopies(text: string, word: string, skip: number): number[] {
  const starts: number[] = []
  let index = 0
  while (index < text.length) {
    if (text[index] === ' ') { index++; continue }
    let end = index
    while (end < text.length && text[end] !== ' ') end++
    if (index !== skip && text.slice(index, end) === word) starts.push(index)
    index = end
  }
  return starts
}

/** A bounded interior word: only that word may change, letter for letter, in lowercase, to offered letters. */
function boundedWordHint(target: Target, word: BoundedWord, replacement: string): string {
  const text = target.text
  const start = target.wordStart as number
  const end = target.wordEnd as number
  const length = end - start
  const outside = word.occurrences > 1
    ? `Only the highlighted word (occurrence ${word.occurrence} of ${word.occurrences}) can change. Keep the other copies of it and all other text as they were.`
    : 'Only the highlighted word can change. Keep the text before and after it as it was.'
  if (replacement.length !== text.length) {
    const inside = replacement.length >= start + text.length - end &&
      replacement.startsWith(text.slice(0, start)) && replacement.endsWith(text.slice(end))
    return inside ? `Keep the highlighted word at ${letterCount(length)}.` : outside
  }
  const changed = [...text].map((_, index) => index).filter((index) => text[index] !== replacement[index])
  const beyond = changed.filter((index) => index < start || index >= end)
  if (beyond.length) {
    const copies = otherCopies(text, word.word, start)
    const sameWord = beyond.some((index) => copies.some((copy) => index >= copy && index < copy + length))
    return sameWord ? `Only the highlighted copy of this word (occurrence ${word.occurrence} of ${word.occurrences}) can change. Keep the other copies as they were.` : outside
  }
  const letters = target.replacementLetters ?? {}
  for (const index of changed) {
    const next = replacement[index]
    if (/^[A-Z]$/.test(next)) return 'Capitals are unavailable for this word. Use lowercase letters.'
    if (!/^[a-z]$/.test(next)) return 'Use only the lowercase letters offered for this word.'
    const offered = Object.prototype.hasOwnProperty.call(letters, text[index]) ? letters[text[index]] : []
    if (!offered.length) return `Letter ${index - start + 1} of the highlighted word cannot change.`
    if (!offered.includes(next)) return `Letter ${index - start + 1} of the highlighted word can become only ${oneOf(offered)}.`
  }
  return 'This change is unavailable for the highlighted word.'
}

/** A final-word target: same-advance or fit letters, an offered initial capital, or an offered length change. */
function finalWordHint(target: Target, replacement: string): string {
  const before = Array.from(target.text)
  const after = Array.from(replacement)
  let start = before.length
  while (start > 0 && /^[a-z]$/.test(before[start - 1])) start--
  if (start === before.length || (start > 0 && before[start - 1] !== ' '))
    return 'This run’s final word could not be confirmed, so it cannot be edited.'
  if (after.length < start || before.slice(0, start).some((character, index) => character !== after[index]))
    return 'Only the final word can change. Keep the text before it as it was.'
  const oldWord = before.slice(start)
  const newWord = after.slice(start)
  const capital = target.initialCapital !== undefined && /^[A-Z]$/.test(target.initialCapital) ? target.initialCapital : null
  const capitalHere = capital !== null && oldWord[0].toUpperCase() === capital
  if (newWord.length !== oldWord.length) {
    const change = target.lengthChange && lengthChangeMatches(target.lengthChange) ? target.lengthChange : null
    if (!change) return `Keep the final word at ${letterCount(oldWord.length)}.`
    if (newWord.some((letter) => /^[A-Z]$/.test(letter)))
      return capitalHere ? 'The capital is available only when the word keeps its length.' : 'Capitals are unavailable for this word. Use lowercase letters.'
    if (!newWord.every((letter) => /^[a-z]$/.test(letter))) return 'Use only lowercase letters in the final word.'
    if (newWord.length < change.minLength || newWord.length > change.maxLength)
      return change.minLength === change.maxLength ? `Use ${letterCount(change.minLength)} for the final word, or keep its length.`
        : `Use ${change.minLength} to ${change.maxLength} letters for the final word.`
    return `New letters in the final word must be from: ${change.letters.join(' ')}.`
  }
  if (newWord.some((letter) => /^[A-Z]$/.test(letter))) {
    if (capitalHere && newWord[0] === capital && newWord.slice(1).every((letter) => /^[a-z]$/.test(letter)))
      return 'With the capital, keep the rest of the word as it was.'
    return capitalHere ? `Only the first letter can become a capital, ${capital}.` : 'Capitals are unavailable for this word. Use lowercase letters.'
  }
  if (!newWord.every((letter) => /^[a-z]$/.test(letter))) return 'Use only lowercase letters in the final word.'
  for (let index = 0; index < oldWord.length; index++) {
    if (oldWord[index] === newWord[index]) continue
    const offered = [...new Set([...(target.replacementLetters?.[oldWord[index]] ?? []),
      ...(target.fitLetters?.[oldWord[index]] ?? [])])]
    if (!offered.length) return `Letter ${index + 1} of the final word cannot change.`
    if (!offered.includes(newWord[index])) return `Letter ${index + 1} of the final word can become only ${oneOf(offered)}.`
  }
  return 'This change is unavailable for the final word.'
}

/**
 * Why Preview edit is unavailable for a typed replacement. Called only when the edit is refused, so it never
 * contradicts the real validation, and it never promises the preview will succeed. It names no typed or
 * source text beyond what the target already offers.
 */
function replacementHint(target: Target, replacement: string, consented: boolean): ReplacementHint {
  const changed = replacement !== target.text
  const fail = (text: string): ReplacementHint => ({ text, invalid: changed })
  if (isBounded(target)) {
    const word = boundedWord(target)
    if (!target.originalFontWord || !word || target.replacementLetters === undefined ||
        target.fitQualified !== undefined || target.fitLetters !== undefined || target.lengthChange !== undefined ||
        target.lengthChanged !== undefined || target.initialCapital !== undefined)
      return { text: 'This word’s position could not be confirmed, so it cannot be edited. Reload the page and choose it again.', invalid: false }
  }
  if (!replacement.trim()) {
    const removable = !target.originalFontDigit && !target.originalFontWord && target.fontStrategy !== 'substitute-vera'
    return fail(removable ? 'Replacement text cannot be blank. To delete the run, choose Remove text run.' : 'Replacement text cannot be blank.')
  }
  if (!changed) {
    return { invalid: false, text: target.originalFontDigit ? 'No change yet. Change the final digit to preview.'
      : target.originalFontWord ? isBounded(target) ? 'No change yet. Type over the highlighted word to preview.'
        : 'No change yet. Change the final word to preview.'
      : 'No change yet. Type the new text to preview.' }
  }
  if (target.originalFontDigit) {
    const digits = target.replacementDigits ?? []
    const before = Array.from(target.text)
    const after = Array.from(replacement)
    if (!digits.length) return fail('No other final digit is available for this run.')
    if (before.length !== after.length || before.slice(0, -1).some((character, index) => character !== after[index]))
      return fail('Only the final digit can change. Keep the other characters as they were.')
    if (!isFinalDigitReplacement(target.text, digits, replacement)) return fail(`The final digit can become only ${oneOf(digits)}.`)
  }
  if (target.originalFontWord && !isOriginalWordReplacement(target, replacement)) {
    const word = boundedWord(target)
    return fail(word ? boundedWordHint(target, word, replacement) : finalWordHint(target, replacement))
  }
  if (target.fontStrategy === 'substitute-vera' && !consented)
    return { text: 'Confirm the font substitution above to preview.', invalid: false }
  return fail('This change is unavailable for this run.')
}

export function EditCopyWorkspace({ onClose, onUnsavedChange, binderPage = null, reboundPage = null }: {
  onClose: () => void
  /** Keeps the native close prompt informed. Must be stable across renders. */
  onUnsavedChange?: (unsaved: boolean) => void
  /** The binder page being viewed, resolved from the saved record. Absent with no binder open. */
  binderPage?: BinderPageOriginal | null
  /** The same page when the binder was reopened: only a fingerprint and physical page survive. */
  reboundPage?: ReboundPageChoice | null
}): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const chooseButton = useRef<HTMLButtonElement>(null)
  const chooseOriginalButton = useRef<HTMLButtonElement>(null)
  const replacementInput = useRef<HTMLInputElement>(null)
  const replacementButton = useRef<HTMLButtonElement>(null)
  const moveXInput = useRef<HTMLInputElement>(null)
  const scaleInput = useRef<HTMLInputElement>(null)
  const placeButton = useRef<HTMLButtonElement>(null)
  const pageArea = useRef<HTMLDivElement>(null)
  /** The page magnifier's viewport: a plain wrapper at fit, a pannable scroll area when magnified. */
  const zoomViewport = useRef<HTMLDivElement>(null)
  const zoomInButton = useRef<HTMLButtonElement>(null)
  const zoomOutButton = useRef<HTMLButtonElement>(null)
  /** The point to hold steady across the next zoom commit, applied before paint. */
  const zoomAnchor = useRef<ZoomAnchor | null>(null)
  /** The zoom button to keep focus on when the one that was used becomes disabled at a bound. */
  const zoomFocus = useRef<HTMLButtonElement | null>(null)
  const placingRef = useRef(false)
  const cancelPlacingRef = useRef<() => void>(() => {})
  const pageImage = useRef<HTMLImageElement>(null)
  const restoreButton = useRef<HTMLButtonElement>(null)
  const doneButton = useRef<HTMLButtonElement>(null)
  const continueButton = useRef<HTMLButtonElement>(null)
  const previewSection = useRef<HTMLElement>(null)
  const generation = useRef(0)
  const saveInFlight = useRef(false)
  const expectedSha = useRef<string | null>(null)
  const liveOriginalButton = useRef<HTMLButtonElement>(null)
  const searchInput = useRef<HTMLInputElement>(null)
  const searchRegion = useRef<HTMLDivElement>(null)
  /** The page column (magnifier bar and viewport), where focus stays while a match is shown. */
  const pageColumn = useRef<HTMLDivElement>(null)
  /** The bar above the page holding the magnifier and, while a match is shown, Back to search. */
  const pageBar = useRef<HTMLDivElement>(null)
  /** Escape clears a text search before it closes anything. Returns true when it cleared one. */
  const escapeSearchRef = useRef<() => boolean>(() => false)
  const [source, setSource] = useState<Source | null>(null)
  const [origin, setOrigin] = useState<Origin | null>(null)
  const [mode, setMode] = useState<'text' | 'image'>('text')
  const [pageIndex, setPageIndex] = useState(0)
  const [pageDraft, setPageDraft] = useState('1')
  const [targets, setTargets] = useState<EditCopyTargets | null>(null)
  const [showSubstitution, setShowSubstitution] = useState(false)
  const [acceptSubstitution, setAcceptSubstitution] = useState(false)
  const [imageTargets, setImageTargets] = useState<ImageCopyTargets | null>(null)
  const [documentInfo, setDocumentInfo] = useState<Pick<EditCopyTargets, 'sha256' | 'pageCount' | 'parentSha256'> | null>(null)
  const [targetId, setTargetId] = useState<string | null>(null)
  const [imageTargetId, setImageTargetId] = useState<string | null>(null)
  const [nearbyIds, setNearbyIds] = useState<string[]>([])
  const [replacement, setReplacement] = useState('')
  const [textAction, setTextAction] = useState<'replace' | 'remove'>('replace')
  const [replacementImage, setReplacementImage] = useState<ImageCopyReplacement | null>(null)
  const [imageAction, setImageAction] = useState<'replace' | 'move' | 'resize'>('replace')
  const [moveX, setMoveX] = useState('')
  const [moveY, setMoveY] = useState('')
  /** Typed resize percentage of the selected use's current size. Blank means none yet. */
  const [scale, setScale] = useState('')
  /** One-shot "Place on page": the next click or tap on the page sets the move distances. */
  const [placing, setPlacing] = useState(false)
  const [placeNote, setPlaceNote] = useState('')
  const [preview, setPreview] = useState<EditCopyPreview | null>(null)
  const [imagePreview, setImagePreview] = useState<ImageCopyPreview | null>(null)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [choosing, setChoosing] = useState(false)
  const [choosingPng, setChoosingPng] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [restoring, setRestoring] = useState(false)
  const [restoreConfirm, setRestoreConfirm] = useState(false)
  const [continuing, setContinuing] = useState(false)
  const [returnPicker, setReturnPicker] = useState<HTMLButtonElement | null>(null)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState<({ output: string; outputSha256: string } & (
    { kind: 'edit' | 'image' | 'move' | 'resize'; pageIndex: number; continueId?: string } |
    { kind: 'restore'; continueId?: never }
  )) | null>(null)
  const resumeFocus = useRef<string | null>(null)
  /** A fresh object per run choice, so choosing the same run again still refocuses. */
  const [replacementFocus, setReplacementFocus] = useState<{ start?: number; end?: number } | null>(null)
  /**
   * One-shot focus or scroll for the image controls, applied in the commit that renders its target. A fresh
   * object per request, so asking twice still acts twice, and nothing is left pending to fire after the
   * person has moved on (for example a frame-delayed focus landing in the horizontal field mid-typing).
   */
  const [controlFocus, setControlFocus] = useState<FocusRequest | null>(null)
  /** Page-local text search. Never saved anywhere; any new page, source, mode or target set clears it. */
  const [textQuery, setTextQuery] = useState('')
  /** The active match by its exact run number and id. Moving it only highlights; it never edits. */
  const [activeMatch, setActiveMatch] = useState<{ run: number; id: string } | null>(null)
  /** One-shot reveal of a run on the page and in the list, a fresh object per request. */
  const [searchReveal, setSearchReveal] = useState<{ run: number } | null>(null)
  /** One-shot focus back to the search field, or to the replacement field when returning to the edit. */
  const [searchFocus, setSearchFocus] = useState<{ to: 'input' | 'edit' } | null>(null)
  /** A run choice (list row or page tap) that was refused during a search to keep the unsaved edit. */
  const [searchHold, setSearchHold] = useState<{ run: number } | { nearby: true } | null>(null)
  /**
   * Show match: the exact active match brought on screen with focus left on the page. A fresh object per
   * request. View only; it never selects, edits, taps, zooms or changes the match.
   */
  const [matchShown, setMatchShown] = useState<{ run: number; id: string } | null>(null)
  /** Page magnifier level, view only. Never touches the draft, selection, preview, match or placement. */
  const [zoom, setZoom] = useState<number>(1)
  /** The displayed page image's width over height, so the magnified viewport keeps the fit page's shape. */
  const [pageRatio, setPageRatio] = useState<number | null>(null)

  const selected =mode === 'text' ? targets?.targets.find((item) => item.id === targetId) ?? null : null
  const selectedImage = mode === 'image' ? imageTargets?.targets.find((item) => item.id === imageTargetId) ?? null : null
  const validTargets = mode === 'text' && targets?.pageIndex === pageIndex ? targets : null
  const validImageTargets = mode === 'image' && imageTargets?.pageIndex === pageIndex ? imageTargets : null
  // Search only narrows what the list shows. Ids, page hits and every edit still use validTargets.targets.
  const textMatches = validTargets ? findTextMatches(validTargets.targets, textQuery) : null
  const activeIndex = matchIndex(textMatches, activeMatch)
  const active = textMatches && activeIndex >= 0 ? textMatches[activeIndex] : null
  const matchedRuns = new Set(textMatches?.map((match) => match.run))
  const selectedRun = selected && validTargets ? validTargets.targets.indexOf(selected) + 1 : 0
  // Shown only while it is still exactly the active match on this page's image, so nothing stale survives.
  const showingMatch = Boolean(matchShown && active && validTargets?.pageImage &&
    active.run === matchShown.run && active.target.id === matchShown.id)
  // A different active match pauses preview and save of the selected run, which is kept, not discarded.
  const searchPaused = Boolean(active && selected && active.target.id !== selected.id)
  // Typed text, a removal choice, an accepted substitution or a preview is work that switching would lose.
  const editInProgress = Boolean(selected && (replacement !== selected.text || textAction !== 'replace' ||
    acceptSubstitution || preview || previewing))
  const editMatchBlocked = searchPaused && editInProgress
  // While a search is active, no list row or page tap may replace or clear that unsaved work.
  const searchProtected = Boolean(textMatches && selected && editInProgress)
  // What closing the window would lose: a changed or removed run, a chosen PNG, or a typed move or size
  // (even an invalid one). A preview or a cancelled or failed save keeps these; a saved copy clears them.
  const unsaved = !saved && Boolean(
    (selected && (textAction !== 'replace' || replacement !== selected.text)) ||
    (selectedImage && (replacementImage ||
      [moveX, moveY].some((value) => parseImageMoveDistance(value) !== 0) ||
      (scale.trim() && scale.trim() !== '100'))))
  useLayoutEffect(() => { onUnsavedChange?.(unsaved) }, [onUnsavedChange, unsaved])
  useLayoutEffect(() => () => { onUnsavedChange?.(false) }, [onUnsavedChange])
  // Preview is cancellable: changing the page, run, or replacement invalidates
  // its token and the late response is discarded. File dialogs/save stay locked.
  const working = choosing || choosingPng || loading || loadingMore || saving || restoring || continuing
  const moving = imageAction === 'move'
  const resizing = imageAction === 'resize'
  // The engine's visible page size in points, when confirmed; raster pixels are never points.
  const pageSize = selectedImage && validImageTargets ? placementPageSize(selectedImage, validImageTargets) : null
  // Direct placement needs that page size.
  const placementSize = moving ? pageSize : null
  const canPlace = placementSize !== null && Boolean(validImageTargets?.pageImage)
  // Centering uses only that confirmed size, never the displayed raster.
  const canCenter = placementSize !== null
  placingRef.current = placing

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    chooseButton.current?.focus()
    return () => {
      ++generation.current
      if (background) background.inert = false
      if (prior?.isConnected) prior.focus()
    }
  }, [])
  useEffect(() => {
    const onDocumentKey = (event: KeyboardEvent): void => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        // While placing on the page, Escape only cancels placing. A text search query is cleared next.
        if (placingRef.current) cancelPlacingRef.current()
        else if (!escapeSearchRef.current()) closeRef.current()
      } else if (event.key === 'Tab' && dialog.current && !dialog.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...dialog.current.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), [tabindex="0"]'
        )].filter((item) => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onDocumentKey, true)
    return () => document.removeEventListener('keydown', onDocumentKey, true)
  }, [])
  // Runs in the same commit that renders the chosen run's full text, before paint, so typing starts in
  // the field (and, for one bounded word, replaces exactly that word) with no frame-delayed race. The
  // field is then scrolled into view synchronously (nearest, instant) inside the workspace's own scroll
  // area, so a short window never leaves the focused field below the visible workspace.
  useLayoutEffect(() => {
    if (!replacementFocus) return
    const input = replacementInput.current
    if (!input || input.disabled) return
    input.focus({ preventScroll: true })
    const { start, end } = replacementFocus
    if (start !== undefined && end !== undefined && end <= input.value.length) input.setSelectionRange(start, end)
    input.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
  }, [replacementFocus])
  // Image control focus runs in the same commit that renders its target, before paint, like the run
  // selection above. Nothing waits for a later frame, so no stale callback can pull focus out of a field
  // the person has since moved to, or scroll the page out from under their next placement. Scrolling is
  // instant and nearest, inside the workspace's own scroll area.
  useLayoutEffect(() => {
    if (!controlFocus) return
    const usable = (element: HTMLElement | null): element is HTMLElement =>
      element !== null && element.isConnected && !(element as HTMLButtonElement | HTMLInputElement).disabled
    const reveal = (element: HTMLElement): void =>
      element.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
    switch (controlFocus.to) {
      case 'replacement-png':
      case 'move-x':
      case 'scale': {
        const control = controlFocus.to === 'move-x' ? moveXInput.current
          : controlFocus.to === 'scale' ? scaleInput.current : replacementButton.current
        if (!usable(control)) return
        control.focus({ preventScroll: true })
        reveal(control)
        return
      }
      case 'place': {
        const button = placeButton.current
        if (!usable(button)) return
        if (controlFocus.visible) {
          // After Escape cancels placing: focus Place on page visibly and bring it into view, so a short
          // window never leaves the focused button hidden.
          button.focus({ preventScroll: true, focusVisible: true } as FocusOptions)
          reveal(button)
        } else {
          // After a placement click: keep the page exactly where it is for the next placement.
          button.focus({ preventScroll: true })
        }
        return
      }
      case 'page': {
        // Arming Place on page shows the page; focus stays on the toggle the person used. The magnifier
        // viewport is revealed rather than the page itself, so a magnified page keeps its current pan.
        const shown = zoomViewport.current ?? pageArea.current
        if (shown?.isConnected) reveal(shown)
        return
      }
      case 'nearby': {
        const { id, list } = controlFocus
        const first = [...(dialog.current?.querySelectorAll<HTMLButtonElement>(`${list} button`) ?? [])]
          .find((item) => item.dataset.targetId === id) ?? null
        if (!usable(first)) return
        first.focus({ preventScroll: true })
        reveal(first)
        return
      }
    }
  }, [controlFocus])
  // Search reveals run in the commit that renders the active match: the page box, then the list row,
  // then (if focus is in the search controls) the focused control again, so it is never left off screen.
  useLayoutEffect(() => {
    const root = dialog.current
    if (!searchReveal || !root) return
    const run = String(searchReveal.run)
    const options: ScrollIntoViewOptions = { block: 'nearest', inline: 'nearest', behavior: 'instant' }
    const find = (selector: string): HTMLElement | undefined =>
      [...root.querySelectorAll<HTMLElement>(selector)].find((item) => item.dataset.run === run)
    find('.edit-copy-target-box')?.scrollIntoView(options)
    find('.edit-copy-target-list button')?.scrollIntoView(options)
    const focused = document.activeElement
    if (focused instanceof HTMLElement && searchRegion.current?.contains(focused)) focused.scrollIntoView(options)
  }, [searchReveal])
  useLayoutEffect(() => {
    if (!searchFocus) return
    const edit = replacementInput.current
    const control = searchFocus.to === 'edit' && edit?.isConnected && !edit.disabled ? edit : searchInput.current
    if (!control?.isConnected || control.disabled) return
    control.focus({ preventScroll: true })
    control.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
  }, [searchFocus])
  // Show match runs in the commit that marks the exact active box. Magnified, the viewport first centers
  // the box in its own scroll area; then the workspace scrolls so the box (and, magnified, the whole
  // viewport when it fits) sits below the sticky page bar and inside the window, even when search and
  // page are stacked. Focus is then left on the page viewport, visibly, with the zoom level untouched.
  useLayoutEffect(() => {
    if (!matchShown) return
    const root = dialog.current, viewport = zoomViewport.current
    const box = root ? [...root.querySelectorAll<HTMLElement>('.edit-copy-target-box')]
      .find((item) => item.dataset.run === String(matchShown.run) && item.dataset.targetId === matchShown.id) : undefined
    if (!root || !viewport?.isConnected || !box) {
      setMatchShown(null)
      return
    }
    const magnified = viewport.classList.contains('is-zoomed')
    if (magnified) {
      const frame = viewport.getBoundingClientRect(), target = box.getBoundingClientRect()
      viewport.scrollLeft += target.left + target.width / 2 - (frame.left + viewport.clientLeft + viewport.clientWidth / 2)
      viewport.scrollTop += target.top + target.height / 2 - (frame.top + viewport.clientTop + viewport.clientHeight / 2)
    }
    // The margin clears the shown box's ring (outline plus offset) and the viewport's focus outline,
    // with room to spare, so neither is ever drawn under the sticky bar or past the window edge.
    const inset = 12
    const px = (value: string): number => {
      const parsed = parseFloat(value)
      return Number.isFinite(parsed) ? parsed : 0
    }
    // The visible band of the workspace's scroll area. The sticky bar sticks inside the workspace's
    // top padding at its own `top` offset, and may wrap to several rows, so its stuck bottom edge is
    // estimated from the measured padding, offset and current height. Once scrolled, the bar's real
    // position is measured as well, so the band never starts above what the bar actually covers.
    const band = (measured: boolean): { top: number, bottom: number } => {
      const frame = root.getBoundingClientRect()
      const edge = frame.top + root.clientTop
      let top = Math.max(edge, 0)
      const bar = pageBar.current
      if (bar?.isConnected) {
        const rect = bar.getBoundingClientRect()
        const style = getComputedStyle(bar)
        if (style.position === 'sticky') {
          const stuck = edge + px(getComputedStyle(root).paddingTop) + px(style.top) + rect.height
          top = Math.max(top, stuck)
          if (measured && rect.height > 0 && rect.bottom > edge) top = Math.max(top, rect.bottom)
        } else {
          top += rect.height
        }
      }
      const bottom = Math.min(edge + root.clientHeight, window.innerHeight)
      return { top: top + inset, bottom: bottom - inset }
    }
    const place = (measured: boolean): void => {
      const { top, bottom } = band(measured)
      const target = box.getBoundingClientRect()
      const whole = magnified ? viewport.getBoundingClientRect() : target
      const fit = (rect: DOMRect): number => rect.height > bottom - top ? rect.top - top
        : rect.top < top ? rect.top - top : rect.bottom > bottom ? rect.bottom - bottom : 0
      const delta = whole.height <= bottom - top ? fit(whole) : fit(target)
      if (Math.abs(delta) >= 0.5) root.scrollTop += delta
    }
    place(false)
    place(true)
    viewport.focus({ preventScroll: true, focusVisible: true } as FocusOptions)
  }, [matchShown])
  // A zoom commit holds its anchor steady before paint: the selected or active target where it was on
  // screen, otherwise the point that was at the center of the visible page. Magnified, only the viewport
  // pans; back at fit, only the workspace's own vertical scroll moves, as it always has.
  useLayoutEffect(() => {
    const anchor = zoomAnchor.current
    zoomAnchor.current = null
    const focus = zoomFocus.current
    zoomFocus.current = null
    if (focus?.isConnected && !focus.disabled) focus.focus({ preventScroll: true })
    const viewport = zoomViewport.current, image = pageImage.current
    if (!anchor || !viewport?.isConnected || !image?.isConnected) return
    const seen = visibleBox(viewport, dialog.current)
    if (!seen) return
    const inset = 12
    const desired = anchor.screen
      ? { x: clamp(anchor.screen.x, seen.left + inset, seen.right - inset), y: clamp(anchor.screen.y, seen.top + inset, seen.bottom - inset) }
      : { x: (seen.left + seen.right) / 2, y: (seen.top + seen.bottom) / 2 }
    const box = image.getBoundingClientRect()
    const dx = box.left + anchor.fx * box.width - desired.x
    const dy = box.top + anchor.fy * box.height - desired.y
    if (zoom > 1) {
      viewport.scrollLeft += dx
      viewport.scrollTop += dy
    } else if (dialog.current) {
      dialog.current.scrollTop += dy
    }
  }, [zoom])
  useEffect(() => { if (saved) doneButton.current?.focus() }, [saved])
  useEffect(() => { if (restoreConfirm) restoreButton.current?.focus() }, [restoreConfirm])
  useEffect(() => {
    if (!preview && !imagePreview) return
    previewSection.current?.scrollIntoView({ block: 'start', behavior: 'auto' })
    previewSection.current?.focus({ preventScroll: true })
  }, [preview, imagePreview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement))
      dialog.current.focus({ preventScroll: true })
  }, [choosing, choosingPng, loading, loadingMore, previewing, saving, restoring, continuing, targets, imageTargets, saved])
  // Declared after the focus-recovery effect above so it wins when both run in one commit.
  useEffect(() => {
    if (!returnPicker || working) return
    if (returnPicker.isConnected && !returnPicker.disabled) returnPicker.focus({ preventScroll: true })
    setReturnPicker(null)
  }, [returnPicker, working])

  useEffect(() => {
    if (!source || resumeFocus.current !== source.sourceId || working) return
    if (!validTargets && !validImageTargets && !error) return
    resumeFocus.current = null
    // Respect any keyboard navigation that happened while the page loaded.
    if (document.activeElement !== dialog.current && document.activeElement !== document.body) return
    const first = dialog.current?.querySelector<HTMLButtonElement>(mode === 'text'
      ? '.edit-copy-target-list button' : '.edit-copy-image-target-list button')
    const control = first ?? chooseButton.current
    control?.focus()
  }, [source, working, validTargets, validImageTargets, mode, error])

  useEffect(() => {
    if (!source) return
    const run = ++generation.current
    setLoading(true)
    setError('')
    setTargets(null)
    setTextQuery('')
    setActiveMatch(null)
    setImageTargets(null)
    setPreview(null)
    setImagePreview(null)
    void (mode === 'text'
      ? window.wpt.editCopyTargets(source.sourceId, pageIndex, expectedSha.current ?? undefined,
        undefined, showSubstitution ? 'substitute-vera' : undefined)
      : window.wpt.imageCopyTargets(source.sourceId, pageIndex, expectedSha.current ?? undefined))
      .then((result) => {
        if (run !== generation.current) return
        if (expectedSha.current && result.sha256 !== expectedSha.current) throw new Error('The PDF changed. Choose it again.')
        expectedSha.current = result.sha256
        setDocumentInfo({ sha256: result.sha256, pageCount: result.pageCount, parentSha256: result.parentSha256 })
        if (mode === 'text') setTargets(result as EditCopyTargets)
        else setImageTargets(result as ImageCopyTargets)
        setPageDraft(String(pageIndex + 1))
      })
      .catch((reason: unknown) => {
        if (run !== generation.current) return
        setError(errorText(reason))
      })
      .finally(() => { if (run === generation.current) setLoading(false) })
    return () => { ++generation.current }
  }, [source, pageIndex, mode, showSubstitution])

  const invalidate = (): void => {
    ++generation.current
    setPreviewing(false)
    setPreview(null)
    setImagePreview(null)
    setError('')
    setNearbyIds([])
    setSearchHold(null)
    // Any change returns to ordinary page targeting.
    placingRef.current = false
    setPlacing(false)
    setPlaceNote('')
  }

  /** Back to the ordinary list with no active match. Nothing about the targets or the edit changes. */
  const resetSearch = (): void => {
    setTextQuery('')
    setActiveMatch(null)
    setSearchReveal(null)
    setSearchHold(null)
    setMatchShown(null)
  }

  /** A new image use, page, mode or PDF starts again from replacement with no distances or scale. */
  const resetImageAction = (): void => {
    setImageAction('replace')
    setMoveX('')
    setMoveY('')
    setScale('')
  }

  /** A new page, source or mode shows a different page image, so the magnifier returns to fit. */
  const resetZoom = (): void => {
    zoomAnchor.current = null
    zoomFocus.current = null
    setZoom(1)
  }

  /**
   * Change only the magnifier level. Reads where the selected or active target sits on screen (or, with
   * none showing, the center of the visible page) so the commit can hold that point in place. Nothing
   * else changes: no invalidation, no selection, draft, preview, match or placement change.
   */
  const applyZoom = (next: number, from: HTMLButtonElement | null): void => {
    const level = clamp(next, ZOOM_LEVELS[0], ZOOM_LEVELS[ZOOM_LEVELS.length - 1])
    if (level === zoom) return
    const viewport = zoomViewport.current, image = pageImage.current
    zoomAnchor.current = null
    if (viewport && image) {
      const box = image.getBoundingClientRect()
      const seen = visibleBox(viewport, dialog.current, box)
      if (seen && box.width > 0 && box.height > 0) {
        const rect = mode === 'text' ? (active?.target ?? selected)?.rect : selectedImage?.rect
        if (rect && isPageRect(rect)) {
          const fx = (rect[0] + rect[2]) / 2, fy = (rect[1] + rect[3]) / 2
          const x = box.left + fx * box.width, y = box.top + fy * box.height
          if (x >= seen.left && x <= seen.right && y >= seen.top && y <= seen.bottom)
            zoomAnchor.current = { fx, fy, screen: { x, y } }
        }
        if (!zoomAnchor.current) {
          zoomAnchor.current = { fx: ((seen.left + seen.right) / 2 - box.left) / box.width,
            fy: ((seen.top + seen.bottom) / 2 - box.top) / box.height, screen: null }
        }
      }
    }
    // Keep keyboard focus in the toolbar when the button that was used is disabled at a bound.
    const atMax = level >= ZOOM_LEVELS[ZOOM_LEVELS.length - 1]
    zoomFocus.current = from && from === document.activeElement && (level === 1 || atMax)
      ? (atMax ? zoomOutButton.current : zoomInButton.current) : null
    setZoom(level)
  }

  const stepZoom = (direction: 1 | -1, from: HTMLButtonElement | null): void => {
    const next = direction > 0 ? ZOOM_LEVELS.find((level) => level > zoom)
      : [...ZOOM_LEVELS].reverse().find((level) => level < zoom)
    if (next !== undefined) applyZoom(next, from)
  }

  /**
   * Arrow keys pan the focused magnified viewport only. Keys from anywhere else, including text fields,
   * and any modified key are left alone; nothing global changes.
   */
  const panKeys = (event: React.KeyboardEvent<HTMLDivElement>): void => {
    if (zoom <= 1 || event.target !== event.currentTarget || event.nativeEvent.isComposing ||
        event.ctrlKey || event.altKey || event.metaKey) return
    const step = event.shiftKey ? PAN_STEP_LARGE : PAN_STEP
    const delta = event.key === 'ArrowLeft' ? [-step, 0] : event.key === 'ArrowRight' ? [step, 0]
      : event.key === 'ArrowUp' ? [0, -step] : event.key === 'ArrowDown' ? [0, step] : null
    if (!delta) return
    event.preventDefault()
    event.currentTarget.scrollBy({ left: delta[0], top: delta[1], behavior: 'instant' })
  }

  const close = (): void => {
    if (saving || restoring || continuing || saveInFlight.current) return
    ++generation.current
    onClose()
  }
  closeRef.current = close

  /**
   * Read fresh targets on the chosen page. Only a verified original carries binder identity.
   * A continued copy starts on the edited page with its own pinned revision.
   */
  const startSource = (next: Source, startIndex: number, sha256: string | null, from: Origin | null): void => {
    expectedSha.current = sha256
    setSource(next)
    setOrigin(from)
    setPageIndex(startIndex)
    setPageDraft(String(startIndex + 1))
    resetZoom()
    setTargets(null)
    resetSearch()
    setShowSubstitution(false)
    setAcceptSubstitution(false)
    setImageTargets(null)
    setDocumentInfo(null)
    setTargetId(null)
    setImageTargetId(null)
    setReplacement('')
    setReplacementImage(null)
    resetImageAction()
    setPlacing(false)
    setPlaceNote('')
    setPreview(null)
    setImagePreview(null)
    setPreviewing(false)
    setNearbyIds([])
    setRestoreConfirm(false)
    setSaved(null)
  }

  // Keep the reviewed source, edit and Save button until main accepts a replacement.
  const pick = async (button: HTMLButtonElement | null, select: () => Promise<null | (() => void)>,
    describe = errorText, png = false): Promise<void> => {
    if (working || saveInFlight.current) return
    const run = generation.current
    const busy = png ? setChoosingPng : setChoosing
    busy(true)
    setError('')
    try {
      const apply = await select()
      if (run !== generation.current || !apply) return
      invalidate()
      apply()
    } catch (reason) {
      if (run === generation.current) setError(describe(reason))
    } finally {
      busy(false)
      if (run === generation.current) setReturnPicker(button)
    }
  }

  const choose = (): Promise<void> => pick(chooseButton.current, async () => {
    const chosen = await window.wpt.editCopyOpen(mode)
    return chosen ? () => startSource(chosen, 0, null, null) : null
  })

  // Main re-verifies the exact saved file; this window only holds two opaque ids.
  const continueEditing = async (): Promise<void> => {
    const current = saved
    if (!source || !current?.continueId || working || saveInFlight.current) return
    saveInFlight.current = true
    const run = ++generation.current
    setContinuing(true)
    setError('')
    try {
      const next = await window.wpt.editCopyContinue(source.sourceId, current.continueId)
      if (run !== generation.current) return
      if (next.sha256 !== current.outputSha256) throw new Error('The saved copy changed. Choose the PDF again to edit it.')
      resumeFocus.current = next.sourceId
      startSource({ sourceId: next.sourceId, name: next.name }, current.pageIndex, next.sha256, null)
    } catch (reason) {
      if (run === generation.current) {
        setError(errorText(reason))
        requestAnimationFrame(() => continueButton.current?.focus())
      }
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setContinuing(false)
    }
  }

  /**
   * Main verifies the claim (its own grant, the file's bytes, the page count)
   * and returns the physical page it opened. Any mismatch leaves the current
   * choice alone, so the file chooser stays usable.
   */
  const useBinderOriginal = (): Promise<void> => pick(liveOriginalButton.current, async () => {
    if (!binderPage?.available) return null
    const chosen = await window.wpt.editCopyOpenOriginal(binderPage.request)
    if (chosen.sha256 !== binderPage.request.sha256 || chosen.pageIndex !== binderPage.request.sourceIndex ||
        chosen.pageCount !== binderPage.request.pageCount) {
      // A returned selection means main has switched. Do not keep a stale Save
      // action even if a malformed IPC reply contradicts the verified claim.
      return () => {
        setError('The original PDF no longer matches this binder page. Choose the PDF yourself.')
        setReturnPicker(liveOriginalButton.current)
      }
    }
    return () => startSource({ sourceId: chosen.sourceId, name: chosen.name }, chosen.pageIndex, chosen.sha256,
      { pageNumber: binderPage.pageNumber, folder: chosen.folder, sourcePage: chosen.pageIndex + 1, sourcePages: chosen.pageCount })
  }, originalErrorText)

  const chooseBinderOriginal = (): Promise<void> => pick(chooseOriginalButton.current, async () => {
    if (!reboundPage?.available) return null
    const chosen = await window.wpt.editCopyChooseOriginal(reboundPage.recorded)
    const outcome = chooseOriginalOutcome(chosen, reboundPage.recorded)
    if (outcome === 'keep' || !chosen) return null
    if (outcome === 'reject') {
      return () => {
        setError('The chosen PDF does not match this binder page. Choose the PDF yourself.')
        setReturnPicker(chooseOriginalButton.current)
      }
    }
    return () => startSource({ sourceId: chosen.sourceId, name: chosen.name }, chosen.pageIndex, chosen.sha256,
      { pageNumber: reboundPage.pageNumber, folder: chosen.folder, sourcePage: chosen.pageIndex + 1, sourcePages: chosen.pageCount })
  }, originalErrorText)

  const changePage = (next: number): void => {
    if (!documentInfo || working || next < 0 || next >= documentInfo.pageCount || next === pageIndex) return
    invalidate()
    setTargetId(null)
    setAcceptSubstitution(false)
    setImageTargetId(null)
    setReplacement('')
    setReplacementImage(null)
    resetImageAction()
    resetSearch()
    setRestoreConfirm(false)
    resetZoom()
    setPageIndex(next)
    setPageDraft(String(next + 1))
  }

  const submitPage = (): void => {
    const number = Number(pageDraft)
    if (!documentInfo || !Number.isInteger(number) || number < 1 || number > documentInfo.pageCount) {
      setPageDraft(String(pageIndex + 1))
      return
    }
    changePage(number - 1)
  }

  const select = (target: Target): void => {
    if (working) return
    invalidate()
    setTargetId(target.id)
    setAcceptSubstitution(false)
    setTextAction('replace')
    setReplacement(target.text)
    setRestoreConfirm(false)
    // A deliberate choice is the edit; the active match follows it (Edit match sets it right after).
    setActiveMatch(null)
    setMatchShown(null)
    const word = boundedWord(target)
    setReplacementFocus(word ? { start: target.wordStart, end: target.wordEnd } : {})
  }

  const selectImage = (target: ImageTarget): void => {
    if (working) return
    invalidate()
    setImageTargetId(target.id)
    setReplacementImage(null)
    resetImageAction()
    setRestoreConfirm(false)
    setControlFocus({ to: 'replacement-png' })
  }

  /**
   * Replace, Move and Resize never share a request. Switching drops every other action's choice,
   * any placement and any preview.
   */
  const chooseImageAction = (next: 'replace' | 'move' | 'resize'): void => {
    if (working || next === imageAction) return
    invalidate()
    setReplacementImage(null)
    setMoveX('')
    setMoveY('')
    setScale('')
    setImageAction(next)
    setControlFocus({ to: next === 'move' ? 'move-x' : next === 'resize' ? 'scale' : 'replacement-png' })
  }

  /** Arrow keys step the percentage by 1 (Shift by 10), within 10 to 400 and never landing on 100. */
  const stepScale = (event: React.KeyboardEvent<HTMLInputElement>): void => {
    if (event.nativeEvent.isComposing || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return
    event.preventDefault()
    if (working) return
    const value = scale.trim()
    const current = /^\d{1,4}$/.test(value) ? Number(value) : 100
    const step = (event.key === 'ArrowUp' ? 1 : -1) * (event.shiftKey ? 10 : 1)
    let next = Math.min(400, Math.max(10, current + step))
    if (next === 100) next = step > 0 ? 101 : 99
    invalidate()
    setScale(String(next))
  }

  /**
   * Nudge one typed distance by 1 point (Shift 10) in exact hundredths. Blank counts as zero. Malformed,
   * overprecise or out-of-limit results leave both fields untouched; the other axis is never rewritten.
   */
  const nudgeMove = (axis: 'x' | 'y', sign: 1 | -1, large: boolean): void => {
    if (!moving || !selectedImage || !validImageTargets || working || saveInFlight.current ||
        placing || placingRef.current) return
    const current = parseImageMoveDistance(axis === 'x' ? moveX : moveY)
    if (current === null || Number(current.toFixed(2)) !== current) return
    const hundredths = Math.round(current * 100) + sign * (large ? 1000 : 100)
    if (Math.abs(hundredths) > IMAGE_MOVE_MAX_PT * 100) return
    const next = String(hundredths / 100 + 0)
    invalidate()
    if (axis === 'x') setMoveX(next)
    else setMoveY(next)
  }

  /** Arrow keys on a nudge button nudge in that direction; focus stays and the page does not scroll. */
  const nudgeKeys = (event: React.KeyboardEvent<HTMLButtonElement>): void => {
    if (event.nativeEvent.isComposing || event.ctrlKey || event.altKey || event.metaKey) return
    const step = event.key === 'ArrowLeft' ? ['x', -1] as const : event.key === 'ArrowRight' ? ['x', 1] as const
      : event.key === 'ArrowUp' ? ['y', -1] as const : event.key === 'ArrowDown' ? ['y', 1] as const : null
    if (!step) return
    event.preventDefault()
    nudgeMove(step[0], step[1], event.shiftKey)
  }

  /**
   * Align to visible page: set the distance(s) that put the selected use's center at the page's
   * center, measured from its original position. An axis action writes only its own field and keeps
   * the other field's text exactly as typed, even when invalid. Only an actual change invalidates
   * (dropping any preview, including one in flight, and any stale placement summary). A problem
   * leaves both fields alone. Focus stays on the button.
   */
  const centerOnPage = (axis: CenterAxis): void => {
    if (!moving || !selectedImage || !validImageTargets || working || saveInFlight.current ||
        placing || placingRef.current) return
    const size = placementSize
    if (!size) {
      setPlaceNote('Centering is unavailable because this page’s size in points could not be confirmed. The distances below are unchanged.')
      return
    }
    const result = centeringMove(selectedImage.rect, size, axis)
    if ('problem' in result) {
      setPlaceNote(`${result.problem} The distances below are unchanged.`)
      return
    }
    const how = axis === 'x' ? 'horizontally' : axis === 'y' ? 'vertically' : 'on the visible page'
    const changeX = result.dxPt !== undefined && parseImageMoveDistance(moveX) !== result.dxPt
    const changeY = result.dyPt !== undefined && parseImageMoveDistance(moveY) !== result.dyPt
    if (!changeX && !changeY) {
      setPlaceNote(`The distances below already center the image ${how}. Nothing changed.`)
      return
    }
    invalidate()
    if (changeX) setMoveX(String(result.dxPt))
    if (changeY) setMoveY(String(result.dyPt))
    const axisText = (value: number, ahead: string, back: string): string =>
      value === 0 ? '0 points' : `${points(value)} ${value > 0 ? ahead : back}`
    const set = [
      result.dxPt !== undefined ? `horizontal ${axisText(result.dxPt, 'right', 'left')}` : '',
      result.dyPt !== undefined ? `vertical ${axisText(result.dyPt, 'down', 'up')}` : ''
    ].filter(Boolean).join(', ')
    const kept = axis === 'x' ? ' Vertical distance unchanged.' : axis === 'y' ? ' Horizontal distance unchanged.' : ''
    const nextX = result.dxPt ?? parseImageMoveDistance(moveX)
    const nextY = result.dyPt ?? parseImageMoveDistance(moveY)
    setPlaceNote(`Centered ${how}: ${set}.${kept} ` + (nextX === 0 && nextY === 0
      ? 'The image is already there, so there is no move to preview.'
      : 'Nothing is saved. Preview the move before saving.'))
  }

  /** Escape while placing: stop placing only. Distances, selection and the workspace stay. */
  const cancelPlacing = (): void => {
    placingRef.current = false
    setPlacing(false)
    setPlaceNote('Placing on the page was cancelled. The distances below are unchanged and can be previewed.')
    setControlFocus({ to: 'place', visible: true })
  }
  cancelPlacingRef.current = cancelPlacing

  /**
   * Arm or disarm one-shot placement. Arming discards any preview and keeps typed distances,
   * which cannot be previewed until placing ends.
   */
  const togglePlacing = (): void => {
    if (placing) {
      placingRef.current = false
      setPlacing(false)
      setPlaceNote('')
      return
    }
    if (working || previewing || !canPlace) return
    invalidate()
    placingRef.current = true
    setPlacing(true)
    setControlFocus({ to: 'page' })
  }

  // A page whose size stops being trustworthy (for example after loading more uses) cannot be placed on.
  useEffect(() => {
    if (placing && !canPlace) {
      placingRef.current = false
      setPlacing(false)
      setPlaceNote('Placing on the page is unavailable because this page’s size could not be confirmed. Enter distances instead.')
    }
  }, [placing, canPlace])

  /**
   * The one click or tap of a placement. It never changes the selected use, even over another
   * image. A valid spot fills both distances; anything else leaves them as they were.
   */
  const placeFromPage = (event: React.MouseEvent<HTMLDivElement>): void => {
    const image = pageImage.current
    if (!placing || working || !image || !selectedImage || !validImageTargets?.pageImage) return
    const bounds = image.getBoundingClientRect()
    const x = event.clientX - bounds.left, y = event.clientY - bounds.top
    if (x < 0 || y < 0 || x > bounds.width || y > bounds.height) return
    const size = placementSize
    invalidate()
    setControlFocus({ to: 'place', visible: false })
    if (!size || !displayedPageMatches(image.naturalWidth, image.naturalHeight, size)) {
      setPlaceNote('The displayed page does not match this page’s size, so the click was not used. The distances below are unchanged.')
      return
    }
    const result = placementMove(selectedImage.rect, size, x, y, bounds.width, bounds.height)
    if ('problem' in result) {
      setPlaceNote(`${result.problem} The distances below are unchanged.`)
      return
    }
    setMoveX(String(result.dxPt))
    setMoveY(String(result.dyPt))
    setPlaceNote(`Centered the selected image use where you clicked: ${moveSummary(result.dxPt, result.dyPt)}. ` +
      'Nothing is saved. Preview the move before saving.')
  }

  const switchMode = (next: 'text' | 'image'): void => {
    if (working || next === mode) return
    invalidate()
    setTargetId(null)
    setAcceptSubstitution(false)
    setImageTargetId(null)
    setReplacement('')
    setReplacementImage(null)
    resetImageAction()
    resetSearch()
    resetZoom()
    setMode(next)
    setShowSubstitution(false)
  }

  const toggleSubstitution = (enabled: boolean): void => {
    if (working || previewing) return
    invalidate()
    setTargets(null)
    resetSearch()
    setTargetId(null)
    setReplacement('')
    setTextAction('replace')
    setAcceptSubstitution(false)
    setShowSubstitution(enabled)
  }

  const selectFromPage = (event: React.MouseEvent<HTMLDivElement>): void => {
    if (placing) {
      placeFromPage(event)
      return
    }
    const image = pageImage.current
    const current = mode === 'text' ? validTargets : validImageTargets
    if (!current?.pageImage || !image || working || current.capped) return
    const bounds = image.getBoundingClientRect()
    const x = event.clientX - bounds.left, y = event.clientY - bounds.top
    if (x < 0 || y < 0 || x > bounds.width || y > bounds.height) return
    // Always the full loaded list: search never narrows what a tap can hit or must disambiguate.
    const choice = targetAtPoint<{ id: string; rect: [number, number, number, number] }>(
      current.targets, x, y, bounds.width, bounds.height)
    // During a search, a tap on a run or an ambiguous spot never replaces or clears an unsaved text edit.
    if (mode === 'text' && (choice.target || choice.nearby?.length)) {
      const tapped = choice.target ? validTargets?.targets.find((item) => item.id === choice.target?.id) ?? null : null
      if (holdEdit(tapped, tapped && validTargets ? validTargets.targets.indexOf(tapped) + 1 : 0)) return
    }
    if (choice.target) {
      resetSearch()
      if (mode === 'text') select(choice.target as Target)
      else selectImage(choice.target as ImageTarget)
      return
    }
    if (choice.nearby?.length) {
      // Clear the search so every highlighted candidate is in the list.
      resetSearch()
      invalidate()
      setTargetId(null)
      setImageTargetId(null)
      setReplacement('')
      setReplacementImage(null)
      resetImageAction()
      setNearbyIds(choice.nearby.map((item) => item.id))
      setControlFocus({ to: 'nearby', id: choice.nearby[0].id,
        list: mode === 'text' ? '.edit-copy-target-list' : '.edit-copy-image-target-list' })
    }
  }

  const loadMore = async (): Promise<void> => {
    const prior = mode === 'text' ? validTargets : validImageTargets
    if (!source || !prior || prior.nextOffset == null || working || previewing) return
    const run = ++generation.current
    setLoadingMore(true)
    setError('')
    try {
      const next = mode === 'text'
        ? await window.wpt.editCopyTargets(source.sourceId, pageIndex, prior.sha256,
          prior.nextOffset ?? undefined, showSubstitution ? 'substitute-vera' : undefined)
        : await window.wpt.imageCopyTargets(source.sourceId, pageIndex, prior.sha256, prior.nextOffset ?? undefined)
      if (run !== generation.current) return
      if (next.sha256 !== prior.sha256 || next.pageIndex !== pageIndex)
        throw new Error('The PDF changed while loading more targets. Choose it again.')
      const seen = new Set(prior.targets.map((item) => item.id))
      const added = next.targets.filter((item) => !seen.has(item.id))
      if (!added.length && next.nextOffset === prior.nextOffset)
        throw new Error('No more targets could be loaded on this page.')
      if (mode === 'text') setTargets({ ...(next as EditCopyTargets), targets: [...(prior as EditCopyTargets).targets, ...(added as Target[])],
        pageImage: prior.pageImage ?? next.pageImage })
      // The page size survives only when every window agrees; a changed or vanished pair disables placement.
      else setImageTargets({ ...(next as ImageCopyTargets),
        ...continuedPageSize(prior as ImageCopyTargets, next as ImageCopyTargets),
        targets: [...(prior as ImageCopyTargets).targets, ...(added as ImageTarget[])],
        pageImage: prior.pageImage ?? next.pageImage })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setLoadingMore(false)
    }
  }

  /** Next (1) or previous (-1) match, wrapping. Only highlights and reveals; nothing is selected or edited. */
  const stepSearch = (direction: 1 | -1): void => {
    if (!textMatches?.length || working) return
    const from = activeIndex >= 0 ? activeIndex : textMatches.findIndex((match) => match.run === selectedRun)
    const next = textMatches[stepMatch(textMatches.length, from, direction)]
    if (!next) return
    setSearchHold(null)
    setMatchShown(null)
    setActiveMatch({ run: next.run, id: next.target.id })
    setSearchReveal({ run: next.run })
  }

  /**
   * Show match: bring the exact active match's printed box on screen and leave focus on the page, even
   * when search and page are stacked. View only: no selection, draft, preview, zoom or match change.
   */
  const showMatch = (): void => {
    if (!active || working || !validTargets?.pageImage) return
    setMatchShown({ run: active.run, id: active.target.id })
  }

  /** Back to Find editable text with the query and active match as they were. */
  const backToSearch = (): void => {
    setMatchShown(null)
    setSearchFocus({ to: 'input' })
  }

  const searchKeys = (event: React.KeyboardEvent<HTMLInputElement>): void => {
    if (event.nativeEvent.isComposing || event.key !== 'Enter') return
    event.preventDefault()
    stepSearch(event.shiftKey ? -1 : 1)
  }

  /** The active match's exact target, through the ordinary run choice. Unsaved work elsewhere blocks it. */
  const editMatch = (): void => {
    if (!active || working || editMatchBlocked) return
    if (selected?.id === active.target.id) {
      // Already the edit: keep its typed text and just return to the field.
      setSearchFocus({ to: 'edit' })
      return
    }
    select(active.target)
    setActiveMatch({ run: active.run, id: active.target.id })
  }

  /** Make the run being edited the active match again (or none), which resumes its preview and save. */
  const returnToEdit = (): void => {
    const own = textMatches?.find((match) => match.run === selectedRun) ?? null
    setSearchHold(null)
    setMatchShown(null)
    setActiveMatch(own ? { run: own.run, id: own.target.id } : null)
    if (selectedRun) setSearchReveal({ run: selectedRun })
    setSearchFocus({ to: 'edit' })
  }

  /**
   * A list row or page tap while a search is active and the selected run has unsaved work (typed text,
   * removal, substitution, a preview or one in flight). Choosing that same run again keeps its draft and
   * returns to it; any other run or an ambiguous spot is refused with the Back to targets guidance.
   * Returns true when the choice was handled here, false for an ordinary choice.
   */
  const holdEdit = (target: Target | null, run: number): boolean => {
    if (working || !searchProtected || !selected) return false
    if (target?.id === selected.id) {
      returnToEdit()
      return true
    }
    setSearchHold(target && run > 0 ? { run } : { nearby: true })
    return true
  }

  /**
   * Put back this run's original text only. Always the selected run, never the active search match. Any
   * preview, in flight or shown, is invalidated; the search, target, action and substitution consent stay.
   * Focus returns to the field in the same commit with the initial selection (the exact bounded word, when
   * there is one), so nothing delayed can overwrite the next keystroke.
   */
  const resetText = (): void => {
    const target = selected
    if (!target || working || textAction !== 'replace' || replacement === target.text) return
    invalidate()
    setReplacement(target.text)
    setReplacementFocus(boundedWord(target) ? { start: target.wordStart, end: target.wordEnd } : {})
  }

  const chooseRun = (target: Target, run: number): void => {
    if (holdEdit(target, run)) return
    select(target)
  }

  escapeSearchRef.current = (): boolean => {
    if (saved || mode !== 'text' || textQuery === '') return false
    if (matchShown) {
      // From a shown match, Escape only returns to the search field; query and active match stay.
      const fromPage = showingMatch && Boolean(pageColumn.current?.contains(document.activeElement))
      setMatchShown(null)
      if (fromPage) {
        setSearchFocus({ to: 'input' })
        return true
      }
    }
    const inSearch = Boolean(searchRegion.current?.contains(document.activeElement))
    resetSearch()
    if (inSearch) setSearchFocus({ to: 'input' })
    return true
  }

  const substitute = selected?.fontStrategy === 'substitute-vera'
  const digitOnly = selected?.originalFontDigit === true
  const wordOnly = selected?.originalFontWord === true
  // Bounds on anything but a word target, or on a word target whose bounds do not fit its text, allow nothing.
  const bounded = isBounded(selected)
  const selectedWord = boundedWord(selected)
  const edit: EditCopyEdit | null = source && validTargets && selected &&
    (!bounded || (wordOnly && selectedWord !== null)) &&
    (!substitute || (showSubstitution && acceptSubstitution && textAction === 'replace')) &&
    (!digitOnly || (textAction === 'replace' &&
      isFinalDigitReplacement(selected.text, selected.replacementDigits, replacement))) &&
    (!wordOnly || (textAction === 'replace' && isOriginalWordReplacement(selected, replacement))) &&
    (textAction === 'remove' || (replacement.trim() && replacement !== selected.text))
    ? { pageIndex, targetId: selected.id, expectedSha256: validTargets.sha256,
      ...(textAction === 'remove' ? { operation: 'remove' as const } : { replacement }),
      ...(substitute ? { fontStrategy: 'substitute-vera' as const } : {}) }
    : null
  // Derived on every render, so valid input or a new target or mode clears it in the same commit.
  const textHint = selected && textAction === 'replace' && !edit
    ? replacementHint(selected, replacement, showSubstitution && acceptSubstitution) : null
  const textChanged = Boolean(selected && replacement !== selected.text)
  const typedMove = moving && (moveX.trim() || moveY.trim()) ? moveDistances(moveX, moveY) : null
  const moveProblem = typedMove && 'problem' in typedMove ? typedMove.problem : ''
  const replaceEdit: ImageCopyReplaceEdit | null = imageAction === 'replace' && source && validImageTargets && selectedImage && replacementImage
    ? { pageIndex, targetId: selectedImage.id, expectedSha256: validImageTargets.sha256,
      replacementId: replacementImage.replacementId, expectedReplacementSha256: replacementImage.sha256 }
    : null
  // A move never carries a replacement PNG; main refuses any request that mixes the two.
  const moveEdit: ImageCopyMoveEdit | null = moving && source && validImageTargets && selectedImage &&
    typedMove && !('problem' in typedMove)
    ? { pageIndex, targetId: selectedImage.id, expectedSha256: validImageTargets.sha256,
      operation: 'move', dxPt: typedMove.dxPt, dyPt: typedMove.dyPt }
    : null
  const typedScale = resizing && scale.trim() ? resizePercent(scale) : null
  // The centered, proportion-locked outline at the typed percentage, for the exact selected use.
  const scaledRect = typedScale && 'scalePct' in typedScale && selectedImage
    ? resizedOutline(selectedImage.rect, typedScale.scalePct) : null
  const scaleProblem = !typedScale ? '' : 'problem' in typedScale ? typedScale.problem
    : !scaledRect ? `At ${typedScale.scalePct} percent the centered image would extend past the visible page. Enter a smaller percentage.`
    : ''
  // A resize never carries a replacement PNG or move distances; main refuses any request that mixes them.
  const resizeEdit: ImageCopyResizeEdit | null = resizing && source && validImageTargets && selectedImage &&
    typedScale && 'scalePct' in typedScale && scaledRect
    ? { pageIndex, targetId: selectedImage.id, expectedSha256: validImageTargets.sha256,
      operation: 'resize', scalePct: typedScale.scalePct }
    : null
  const imageEdit: ImageCopyEdit | null = moveEdit ?? resizeEdit ?? replaceEdit
  // Where valid distances would put the selected use, before any preview. Display only; the engine decides.
  const destination = moveEdit && selectedImage && placementSize && !imagePreview
    ? placedRect(selectedImage.rect, placementSize, moveEdit.dxPt, moveEdit.dyPt) : null
  const resizeDestination = resizeEdit && !imagePreview ? scaledRect : null
  // Printed size on the page (rect × confirmed page size), never the image's pixel resolution.
  const selectedSizePt = selectedImage ? sizeInPoints(selectedImage.rect, pageSize) : null
  const proposedSizePt = resizeEdit && scaledRect ? sizeInPoints(scaledRect, pageSize) : null

  const choosePng = (): Promise<void> => pick(replacementButton.current, async () => {
    if (!source || !selectedImage || imageAction !== 'replace') return null
    const chosen = await window.wpt.imageCopyChoose(source.sourceId, imagePreview?.previewId)
    return chosen ? () => setReplacementImage(chosen) : null
  }, errorText, true)

  const makePreview = async (): Promise<void> => {
    if (!source || !edit || working || previewing || searchPaused) return
    const request = edit
    const run = ++generation.current
    setPreviewing(true)
    setError('')
    setPreview(null)
    try {
      const result = await window.wpt.editCopyPreview(source.sourceId, request)
      if (run !== generation.current) return
      if (result.sha256 !== request.expectedSha256 || result.pageIndex !== request.pageIndex ||
          result.targetId !== request.targetId || result.after !== (request.replacement ?? '') ||
          (request.fontStrategy === 'substitute-vera' &&
            (result.fontStrategy !== 'substitute-vera' || result.sourceFont !== selected?.sourceFont ||
             result.replacementFont !== selected?.replacementFont || !result.beforeImage || !result.afterImage)) ||
          // A bounded word preview must be that run and that exact word: both offsets present and equal to the
          // selected target's, at the same width and length. Offsets on a preview of an unbounded target fail too.
          ((result.wordStart !== undefined || result.wordEnd !== undefined || isBounded(selected)) &&
            (!isBounded(selected) || selected?.wordStart === undefined || selected?.wordEnd === undefined ||
             result.before !== selected?.text ||
             result.wordStart !== selected?.wordStart || result.wordEnd !== selected?.wordEnd ||
             result.fitQualified !== undefined || result.lengthChanged !== undefined))) {
        throw new Error('The preview no longer matches this edit. Preview it again.')
      }
      setPreview(result)
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setPreviewing(false)
    }
  }

  const makeImagePreview = async (): Promise<void> => {
    // While Place on page is armed, a previously typed move is not previewed.
    if (!source || !imageEdit || working || previewing || placing || placingRef.current) return
    const request = imageEdit
    const run = ++generation.current
    setPreviewing(true)
    setError('')
    setImagePreview(null)
    try {
      const result = await window.wpt.imageCopyPreview(source.sourceId, request)
      if (run !== generation.current) return
      if (result.sha256 !== request.expectedSha256 || result.pageIndex !== request.pageIndex ||
          result.targetId !== request.targetId) {
        throw new Error('The image preview no longer matches this selection. Preview it again.')
      }
      if (request.operation === 'move'
        ? result.operation !== 'move' || result.dxPt !== request.dxPt || result.dyPt !== request.dyPt ||
          result.before !== IMAGE_MOVE_BEFORE || result.after !== IMAGE_MOVE_AFTER || 'replacementSha256' in result ||
          !movedRectMatches(result.rect, result.movedRect, request.dxPt, request.dyPt) ||
          !result.beforeImage || !result.afterImage
        : request.operation === 'resize'
          ? result.operation !== 'resize' || result.scalePct !== request.scalePct ||
            result.before !== IMAGE_RESIZE_BEFORE || result.after !== IMAGE_RESIZE_AFTER ||
            'replacementSha256' in result || 'dxPt' in result || 'dyPt' in result || 'movedRect' in result ||
            !resizedRectMatches(result.rect, result.resizedRect, request.scalePct) ||
            !result.beforeImage || !result.afterImage
          : result.operation !== undefined || result.replacementSha256 !== request.expectedReplacementSha256) {
        throw new Error('The image preview no longer matches this selection. Preview it again.')
      }
      setImagePreview(result)
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      if (run === generation.current) setPreviewing(false)
    }
  }

  const save = async (): Promise<void> => {
    if (!source || !edit || !preview || working || saveInFlight.current || searchPaused) return
    saveInFlight.current = true
    const request = edit
    const previewId = preview.previewId
    const run = ++generation.current
    setSaving(true)
    setError('')
    try {
      const result = await window.wpt.editCopySave(source.sourceId, request, previewId)
      if (run !== generation.current) return
      if (result) setSaved({ ...result, kind: 'edit', pageIndex: request.pageIndex })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const saveImage = async (): Promise<void> => {
    if (!source || !imageEdit || !imagePreview || working || saveInFlight.current ||
        placing || placingRef.current) return
    const request = imageEdit
    // Save only the exact edit that was previewed; anything else is stale.
    if (imagePreview.targetId !== request.targetId || imagePreview.pageIndex !== request.pageIndex ||
        imagePreview.sha256 !== request.expectedSha256 ||
        (request.operation === 'move'
          ? imagePreview.operation !== 'move' || imagePreview.dxPt !== request.dxPt || imagePreview.dyPt !== request.dyPt
          : request.operation === 'resize'
            ? imagePreview.operation !== 'resize' || imagePreview.scalePct !== request.scalePct ||
              !resizedRectMatches(imagePreview.rect, imagePreview.resizedRect, request.scalePct)
            : imagePreview.operation !== undefined || imagePreview.replacementSha256 !== request.expectedReplacementSha256)) {
      invalidate()
      setError('The image preview no longer matches this edit. Preview it again.')
      return
    }
    saveInFlight.current = true
    const run = ++generation.current
    setSaving(true)
    setError('')
    try {
      const result = await window.wpt.imageCopySave(source.sourceId, request, imagePreview.previewId)
      if (run === generation.current && result)
        setSaved({ ...result, kind: request.operation === 'move' ? 'move' : request.operation === 'resize' ? 'resize' : 'image',
          pageIndex: request.pageIndex })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setSaving(false)
    }
  }

  const restore = async (): Promise<void> => {
    if (!source || !documentInfo?.parentSha256 || working || saveInFlight.current) return
    saveInFlight.current = true
    const run = ++generation.current
    setRestoring(true)
    setError('')
    try {
      const result = await window.wpt.editCopyRestore(source.sourceId, documentInfo.sha256)
      if (run !== generation.current) return
      if (result) setSaved({ output: result.output, outputSha256: result.outputSha256, kind: 'restore' })
    } catch (reason) {
      if (run === generation.current) setError(errorText(reason))
    } finally {
      saveInFlight.current = false
      if (run === generation.current) setRestoring(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.nativeEvent.isComposing || event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), [tabindex="0"]'
    ) ?? [])].filter((item) => item.offsetParent !== null)
    if (!controls.length) return
    const first = controls[0]
    const last = controls[controls.length - 1]
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
  }

  const displayedTargets = mode === 'text' ? validTargets : validImageTargets
  const displayedTargetId = mode === 'text' ? targetId : imageTargetId
  // Magnified only while there is a page image to enlarge; otherwise everything renders exactly as at fit.
  const zoomed = zoom > 1 && Boolean(displayedTargets?.pageImage)
  const zoomPercent = Math.round(zoom * 100)

  return createPortal(<div className="edit-copy-backdrop">
    <section ref={dialog} className="edit-copy-workspace" role="dialog" tabIndex={-1} aria-modal="true" aria-label="Edit a copy of a PDF"
      onKeyDown={trapKeys}>
      <header className="edit-copy-head">
        <div><h2>Edit a copy of a PDF</h2><p>Choose a saved PDF on disk. Unsaved binder changes are not included. The open binder stays as is.</p></div>
        <button type="button" aria-label="Close Edit a copy" onClick={close} disabled={saving || restoring || continuing}>Close</button>
      </header>
      {saved ? <>
        <div className="edit-copy-saved" role="status">
          <h3>{saved.kind === 'restore' ? 'Original restored as a new copy' :
            saved.kind === 'image' ? 'Image edited copy saved' :
            saved.kind === 'move' ? 'Moved image copy saved' :
            saved.kind === 'resize' ? 'Resized image copy saved' : 'Edited copy saved'}</h3>
          <p>{saved.output}</p>
          {saved.continueId && <p>Continue on page {saved.pageIndex + 1} of this saved copy. Your next edit saves to a new file.</p>}
          {continuing && <p>Opening the saved copy…</p>}
          <div className="edit-copy-saved-actions">
            {saved.continueId && <button ref={continueButton} type="button" className="edit-copy-primary"
              onClick={() => void continueEditing()} disabled={working}>Continue editing this copy</button>}
            <button ref={doneButton} type="button" onClick={close} disabled={continuing}>Done</button>
          </div>
        </div>
        {error && <p className="edit-copy-error" role="alert">{error}</p>}
      </> : <>
        <div className="edit-copy-source">
          <button ref={chooseButton} type="button" onClick={() => void choose()} disabled={working}>
            {source ? 'Choose a different PDF…' : 'Choose a PDF…'}
          </button>
          {binderPage?.available && <button ref={liveOriginalButton} type="button" className="edit-copy-use-original" onClick={() => void useBinderOriginal()}
            disabled={working} aria-describedby="edit-copy-original-note">
            Use binder page {binderPage.pageNumber}’s original PDF
          </button>}
          {reboundPage?.available && <button ref={chooseOriginalButton} type="button" className="edit-copy-use-original"
            onClick={() => void chooseBinderOriginal()} disabled={working} aria-describedby="edit-copy-original-note">
            Choose original for this page…
          </button>}
          <span>{source?.name ?? 'Select an on-disk PDF to begin.'}</span>
        </div>
        {origin ? <p id="edit-copy-original-note" className="edit-copy-original-note" role="status">
          Original PDF: <bdi>{source?.name}</bdi> in <bdi>{origin.folder}</bdi>. Opened at its source page {origin.sourcePage} of {origin.sourcePages},
          the page behind binder page {origin.pageNumber}. Page numbers below count the original PDF, not the binder.
        </p> : binderPage?.available ? <p id="edit-copy-original-note" className="edit-copy-original-note">
          Binder page {binderPage.pageNumber} comes from <bdi>{binderPage.name}</bdi>, source page {binderPage.sourcePage} of {binderPage.sourcePages}.
          The action above opens that exact verified original at that page. Choosing a PDF yourself still starts at page 1.
        </p> : source ? null : reboundPage?.available ? <p id="edit-copy-original-note" className="edit-copy-original-note">
          Binder page {reboundPage.pageNumber} was saved from source page {reboundPage.sourcePage} of an original PDF, but the file’s location was not kept.
          Choose original for this page, then pick that PDF yourself. It opens only if its contents match the saved fingerprint and it has that page.
          A different file is rejected and not used. Choosing a PDF with the button above still starts at page 1.
        </p> : reboundPage && !reboundPage.available ? <p id="edit-copy-original-note" className="edit-copy-original-note">
          Automatic page matching is unavailable for binder page {reboundPage.pageNumber}. {reboundPage.reason} Choose the PDF yourself, and it starts at page 1.
        </p> : binderPage && !binderPage.available ?<p id="edit-copy-original-note" className="edit-copy-original-note">
          Binder page {binderPage.pageNumber} cannot open its original automatically. {binderPage.reason} Choose the PDF yourself.
        </p> : null}
        {source && <>
          <div className="edit-copy-mode" role="group" aria-label="Edit copy target type">
            <button type="button" aria-pressed={mode === 'text'} onClick={() => switchMode('text')} disabled={working}>Text</button>
            <button type="button" aria-pressed={mode === 'image'} onClick={() => switchMode('image')} disabled={working}>Image</button>
          </div>
          <nav className="edit-copy-page-nav" aria-label="Edit copy page navigation">
            <button type="button" onClick={() => changePage(pageIndex - 1)} disabled={working || !documentInfo || pageIndex === 0}>Previous page</button>
            <label>Page <input aria-label="Edit copy page number" inputMode="numeric" type="number" min={1}
              max={documentInfo?.pageCount} value={pageDraft} disabled={working || !documentInfo}
              onChange={(event) => setPageDraft(event.target.value)} onBlur={submitPage}
              onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); submitPage() } }} />
              {documentInfo ? `of ${documentInfo.pageCount}` : ''}</label>
            <button type="button" onClick={() => changePage(pageIndex + 1)} disabled={working || !documentInfo || pageIndex >= documentInfo.pageCount - 1}>Next page</button>
          </nav>
          {loading && <p className="edit-copy-progress" role="status">Reading page {pageIndex + 1}…</p>}
          {mode === 'text' && <div className="edit-copy-font-discovery-wrap">
            <label className="edit-copy-font-discovery">
              <input type="checkbox" checked={showSubstitution} disabled={working || previewing}
                onChange={(event) => toggleSubstitution(event.target.checked)} />
              Show text runs that can be replaced using Bitstream Vera Sans
            </label>
            {showSubstitution && <p className="edit-copy-font-note">Additional runs use a different font and may change weight, style, width and spacing. Choose one exact run, then confirm the substitution before previewing.</p>}
          </div>}
          {displayedTargets && <div className="edit-copy-content">
            <div ref={pageColumn} className={`edit-copy-page-column${showingMatch ? ' is-showing-match' : ''}`}
              onBlur={(event) => {
                // Leaving the page for another control ends Show match; Escape is then ordinary again.
                const next = event.relatedTarget
                if (matchShown && next instanceof Node && !event.currentTarget.contains(next)) setMatchShown(null)
              }}>
            {displayedTargets.pageImage && <div ref={pageBar} className="edit-copy-page-bar">
            <div className="edit-copy-zoom" role="group" aria-label="Page magnifier">
              <button ref={zoomOutButton} type="button" className="edit-copy-zoom-step" aria-label="Zoom out"
                disabled={zoom <= ZOOM_LEVELS[0]} onClick={(event) => stepZoom(-1, event.currentTarget)}>
                <span aria-hidden="true">−</span></button>
              <span className="edit-copy-zoom-level" role="status">
                <span className="sr-only">Page zoom </span>{zoomPercent}%</span>
              <button ref={zoomInButton} type="button" className="edit-copy-zoom-step" aria-label="Zoom in"
                disabled={zoom >= ZOOM_LEVELS[ZOOM_LEVELS.length - 1]} onClick={(event) => stepZoom(1, event.currentTarget)}>
                <span aria-hidden="true">+</span></button>
              <button type="button" className="edit-copy-zoom-fit" aria-label="Fit page width"
                disabled={zoom === 1} onClick={(event) => applyZoom(1, event.currentTarget)}>Fit</button>
            </div>
            {showingMatch && <button type="button" className="edit-copy-back-to-search" onClick={backToSearch}>
              Back to search</button>}
            </div>}
            {/* At fit this wrapper adds nothing, so the page renders and scrolls exactly as before. Magnified,
                it is the only scroll area for the enlarged page, so nothing spills sideways into the workspace.
                While a match is shown it holds focus (programmatically only at fit) and names the match. */}
            <div ref={zoomViewport} className={`edit-copy-zoom-viewport${zoomed ? ' is-zoomed' : ''}${showingMatch ? ' is-showing-match' : ''}`}
              role={zoomed || showingMatch ? 'region' : undefined} tabIndex={zoomed ? 0 : showingMatch ? -1 : undefined}
              aria-label={showingMatch && active
                ? `Run ${active.run}, active search match “${active.target.text}”, shown on page ${pageIndex + 1}` +
                  (zoomed ? ` magnified to ${zoomPercent}%. Arrow keys scroll when focused.` : '.') +
                  ' Escape or Back to search returns to Find editable text.'
                : zoomed ? `Page ${pageIndex + 1} magnified to ${zoomPercent}%. Arrow keys scroll when focused.` : undefined}
              style={zoomed && pageRatio ? { aspectRatio: String(pageRatio) } : undefined}
              onKeyDown={zoomed ? panKeys : undefined}>
            <div ref={pageArea} className={`edit-copy-page${placing ? ' is-placing'
              : displayedTargets.pageImage && !displayedTargets.capped ? ' is-pickable' : ''}`}
              style={zoomed ? { '--edit-copy-zoom': String(zoom) } as CSSProperties : undefined}
              aria-label={placing ? `Page ${pageIndex + 1}; click or tap where the selected image use should be centered`
                : `Page ${pageIndex + 1} ${mode === 'text' ? 'native text' : 'image use'} positions`} onClick={selectFromPage}>
              {displayedTargets.pageImage ? <img ref={pageImage} src={imageUrl(displayedTargets.pageImage)}
                onLoad={(event) => {
                  const { naturalWidth, naturalHeight } = event.currentTarget
                  if (naturalWidth > 0 && naturalHeight > 0) setPageRatio(naturalWidth / naturalHeight)
                }}
                alt={placing ? `PDF page ${pageIndex + 1}; click or tap where the selected image use should be centered`
                  : `PDF page ${pageIndex + 1}; tap a ${mode === 'text' ? 'printed text run' : 'printed image'} to choose it`} />
                : <div className="edit-copy-no-image">Page image unavailable. Select a target by its position.</div>}
              {displayedTargets.pageImage && displayedTargets.targets.map((target, index) => <span key={`box:${target.id}`}
                className={`edit-copy-target-box${target.id === displayedTargetId ? ' is-selected' : ''}` +
                  (mode === 'text' && matchedRuns.has(index + 1) ? ' is-match' : '') +
                  (mode === 'text' && active?.run === index + 1 ? ' is-match-active' : '') +
                  (mode === 'text' && showingMatch && active?.run === index + 1 ? ' is-match-shown' : '')}
                data-target-id={target.id} data-target-top={target.rect[1]} data-run={index + 1}
                style={{ left: `${target.rect[0] * 100}%`, top: `${target.rect[1] * 100}%`,
                  width: `${(target.rect[2] - target.rect[0]) * 100}%`,
                  height: `${(target.rect[3] - target.rect[1]) * 100}%` }} />)}
              {displayedTargets.pageImage && mode === 'image' && destination && <span className="edit-copy-place-outline"
                aria-hidden="true" data-destination-for={selectedImage?.id}
                style={{ left: `${destination[0] * 100}%`, top: `${destination[1] * 100}%`,
                  width: `${(destination[2] - destination[0]) * 100}%`,
                  height: `${(destination[3] - destination[1]) * 100}%` }} />}
              {displayedTargets.pageImage && mode === 'image' && resizeDestination && <span className="edit-copy-resize-outline"
                aria-hidden="true" data-resize-for={selectedImage?.id} data-scale-pct={resizeEdit?.scalePct}
                style={{ left: `${resizeDestination[0] * 100}%`, top: `${resizeDestination[1] * 100}%`,
                  width: `${(resizeDestination[2] - resizeDestination[0]) * 100}%`,
                  height: `${(resizeDestination[3] - resizeDestination[1]) * 100}%` }} />}
            </div>
            </div>
            </div>
            <div className="edit-copy-detail">
              {mode === 'text' && validTargets && <>
              <h3>Native text on page {pageIndex + 1}</h3>
              <p>{validTargets.capped
                ? 'Choose a numbered run, or load all runs to enable tapping this page.'
                : 'Tap printed text or choose its numbered run. Identical words are separate targets.'}</p>
              {nearbyIds.length > 0 && <p className="edit-copy-ambiguity" role="status">
                Several runs are close here. Choose the exact one from the highlighted list rows.
              </p>}
              {validTargets.targets.length > 0 && <div ref={searchRegion} className="edit-copy-search" role="search"
                aria-label="Search loaded text runs">
                <div className="edit-copy-search-row">
                  <input ref={searchInput} type="search" aria-label="Find editable text" value={textQuery}
                    autoComplete="off" spellCheck={false} enterKeyHint="search" aria-controls="edit-copy-target-list"
                    aria-describedby="edit-copy-search-status" onKeyDown={searchKeys}
                    onChange={(event) => { setTextQuery(event.target.value); setActiveMatch(null); setSearchReveal(null); setSearchHold(null); setMatchShown(null) }} />
                  {textQuery !== '' && <button type="button" aria-label="Clear text search"
                    onClick={() => { resetSearch(); setSearchFocus({ to: 'input' }) }}>Clear</button>}
                </div>
                {textMatches && <div className="edit-copy-search-row">
                  <button type="button" onClick={() => stepSearch(-1)} disabled={working || !textMatches.length}>Previous match</button>
                  <button type="button" onClick={() => stepSearch(1)} disabled={working || !textMatches.length}>Next match</button>
                  <button type="button" onClick={editMatch} disabled={working || !active || editMatchBlocked}>Edit match</button>
                  <button type="button" onClick={showMatch} disabled={working || !active || !validTargets.pageImage}
                    aria-describedby="edit-copy-search-status">Show match</button>
                </div>}
                <p id="edit-copy-search-status" className="edit-copy-search-status" role="status">{textMatches
                  ? textSearchSummary(textMatches.length, validTargets.targets.length, validTargets.targetCount,
                    validTargets.capped, validTargets.nextOffset != null) +
                    (active ? ` Match ${activeIndex + 1} of ${textMatches.length}: run ${active.run}.`
                      : textMatches.length ? ' Press Enter or Next match to go to a match.' : '')
                  : ''}</p>
                {searchPaused && active && <p className="edit-copy-search-pause">
                  Run {active.run} is the active match, but you are editing run {selectedRun}. Preview and save for
                  run {selectedRun} are paused so they cannot apply to the wrong run. Your typed text
                  {preview ? ' and preview are' : ' is'} kept.
                  {editMatchBlocked ? ` To edit run ${active.run} instead, choose Back to targets to discard the unsaved edit first.` : ''}
                  {' '}<button type="button" onClick={returnToEdit}>Return to run {selectedRun}</button>
                </p>}
                {searchHold && searchProtected && <p className="edit-copy-search-pause" role="status">
                  {'nearby' in searchHold
                    ? `Several runs are close where you tapped. Run ${selectedRun} has an unsaved edit, so it was kept and no other run was chosen.` +
                      ' To choose one of those runs instead, choose Back to targets to discard the unsaved edit first.'
                    : `Run ${selectedRun} has an unsaved edit, so it was kept and run ${searchHold.run} was not opened.` +
                      ` To edit run ${searchHold.run} instead, choose Back to targets to discard the unsaved edit first.`}
                </p>}
              </div>}
              <div id="edit-copy-target-list" className="edit-copy-target-list"
                aria-label={textMatches ? 'Loaded native text runs matching the search' : 'Exact native text runs'}>
                {!validTargets.targets.length ? <p>No editable native text runs on this page.</p>
                  : textMatches && !textMatches.length ? <p>No loaded runs match “{textQuery.trim()}”.</p>
                  : (textMatches ?? validTargets.targets.map((target, index) => ({ target, run: index + 1 }))).map(({ target, run }) => {
                    const isActive = active?.run === run
                    return <button key={target.id} type="button"
                      className={(target.id === targetId ? 'is-selected' : nearbyIds.includes(target.id) ? 'is-nearby' : '') +
                        (isActive ? ' is-match-active' : '')}
                      data-target-id={target.id} data-target-top={target.rect[1]} data-target-left={target.rect[0]} data-run={run}
                      aria-pressed={target.id === targetId} aria-current={isActive ? 'true' : undefined}
                      aria-label={`Run ${run}: ${targetLabel(target)}${isActive ? ', active search match' : ''}`}
                      disabled={working} onClick={() => chooseRun(target, run)}>
                      <strong><MarkedRun target={target} /></strong><small>Run {run} · {target.row && target.row !== target.text ? `${target.row} · ` : ''}{position(target.rect)}
                        {target.fontStrategy === 'substitute-vera' && ' · Font substitution available'}
                        {target.originalFontDigit && ' · Original font, final digit only'}
                        {target.originalFontWord && ` · Original font, ${wordScope(target)}`}
                        {target.fitQualified && ' · Width change available'}
                        {isActive && ' · Active match'}</small>
                    </button>
                  })}
              </div>
              <p className="edit-copy-target-count" role="status">
                Showing {validTargets.targets.length} of {validTargets.targetCount} native runs.
                {validTargets.capped && validTargets.nextOffset == null ? ' The remaining runs are unavailable.' : ''}
              </p>
              {validTargets.nextOffset != null && <button type="button" onClick={() => void loadMore()} disabled={working || previewing}>
                {loadingMore ? 'Loading more…' : 'Load more text runs'}
              </button>}
              {selected && <div className="edit-copy-editor">
                {substitute && <section className="edit-copy-font-choice" aria-label="Font substitution choice">
                  <p>Original font: <bdi>{selected.sourceFont}</bdi></p>
                  <p>Replacement font: <strong>{selected.replacementFont}</strong></p>
                  <p>Weight, style, character width and spacing can change. Check both page images before saving.</p>
                  <label><input type="checkbox" checked={acceptSubstitution} disabled={working}
                    onChange={(event) => { invalidate(); setAcceptSubstitution(event.target.checked) }} />
                    Use {selected.replacementFont} for this run</label>
                </section>}
                {digitOnly && <section className="edit-copy-font-choice" aria-label="Original font final digit">
                  <p>Original font: <bdi>{selected.originalFont}</bdi>. The font, spacing and layout do not change.</p>
                  <p>Replace-only. You can change just the final digit of this run, to one of:
                    {' '}<strong>{(selected.replacementDigits ?? []).join(', ')}</strong>.
                    Other characters, removal and font substitution are unavailable for this run.</p>
                </section>}
                {wordOnly && bounded && <section className="edit-copy-font-choice" aria-label="Original font, one word in this run">
                  <p>Original font: <bdi>{selected.originalFont}</bdi>. The font, spacing and layout do not change.</p>
                  {selectedWord ? <>
                    <p>Run text: <bdi><MarkedRun target={selected} /></bdi></p>
                    <p>Replace-only. You can respell just the highlighted word, {wordPlace(selectedWord)}, with the same
                      number of letters. The replacement text below is the whole run with that word already selected, so
                      typing replaces only it. Every other character must stay exactly as it is
                      {selectedWord.occurrences > 1 ? `, including the other “${selectedWord.word}” in this run` : ''}.
                      Each letter can become one of:
                      {' '}<strong>{Object.entries(selected.replacementLetters ?? {})
                        .map(([letter, options]) => `${letter}: ${options.join(' ')}`).join('; ')}</strong>.
                      Capitals, a different length or width, other characters, removal and font substitution are
                      unavailable for this word.</p>
                  </> : <p>This word’s position in the run could not be confirmed, so it cannot be edited. Choose the
                    run again after reloading the page.</p>}
                </section>}
                {wordOnly && !bounded && <section className="edit-copy-font-choice" aria-label="Original font final word">
                  <p>Original font: <bdi>{selected.originalFont}</bdi>.
                    {selected.fitQualified ? ' The font does not change. Equal-width letters keep the spacing exactly.'
                      : ' The font, spacing and layout do not change.'}</p>
                  <p>Replace-only. You can respell just the final lowercase word of this run, with the same number
                    of letters{selected.lengthChange ? ' (a length change is described below)' : ''}. Each letter can become one of:
                    {' '}<strong>{Object.entries(selected.replacementLetters ?? {})
                      .map(([letter, options]) => `${letter}: ${options.join(' ')}`).join('; ')}</strong>.
                    Other characters, removal and font substitution are unavailable for this run.</p>
                  {selected.fitQualified && selected.fitLetters !== undefined && <p>Width change available. This line has measured clear space to the
                    neighbor on its right, so letters of a different width are also offered:
                    {' '}<strong>{Object.entries(selected.fitLetters)
                      .map(([letter, options]) => `${letter}: ${options.join(' ')}`).join('; ')}</strong>.
                    Using one changes the word’s width and moves the letters after it by the font’s own
                    advances. The preview re-measures the space to the neighbor and the page edge, and
                    refuses the change if it is too small or anything else is in the way.</p>}
                  {selected.fitQualified && selected.initialCapital !== undefined && <p>Capital available. The first
                    letter of the final word may become the capital <strong>{selected.initialCapital}</strong>, which
                    this font already embeds. The rest of the word stays the same. Preview checks the edited word
                    for clearance from neighboring content and the page edge.</p>}
                  {selected.lengthChange && <p>Length change available. The word may also be respelled with a
                    different number of letters, from {selected.lengthChange.minLength} to {selected.lengthChange.maxLength},
                    using only these embedded letters: {selected.lengthChange.letters.join(' ')}. Letters it shares with
                    the old word from its start stay as they are, and none has to be kept. The text before the word
                    does not change. The maximum is a ceiling:
                    the preview re-measures the space to the neighbor and the page edge, and refuses the change
                    if it is too small or anything else is in the way.</p>}
                </section>}
                <div className="edit-copy-actions" role="group" aria-label="Text edit">
                  <button type="button" aria-pressed={textAction === 'replace'} disabled={working}
                    onClick={() => { invalidate(); setTextAction('replace') }}>Replace text</button>
                  <button type="button" aria-pressed={textAction === 'remove'} disabled={working || substitute || digitOnly || wordOnly}
                    onClick={() => { invalidate(); setTextAction('remove') }}>Remove text run</button>
                </div>
                {textAction === 'remove'
                  ? <p>The original words stay in this copy’s edit history. Use a redaction tool for confidential text.</p>
                  : <div className="edit-copy-replacement">
                    <label htmlFor="edit-copy-replacement">Replacement text</label>
                    <div className="edit-copy-replacement-row">
                      <input ref={replacementInput} id="edit-copy-replacement" value={replacement} disabled={working}
                        aria-describedby="edit-copy-replacement-hint"
                        aria-invalid={textHint?.invalid ? true : undefined}
                        onChange={(event) => { invalidate(); setReplacement(event.target.value) }} />
                      <button type="button" onClick={resetText} disabled={working || !textChanged}>Reset text</button>
                    </div>
                    <p id="edit-copy-replacement-hint" className={`edit-copy-replacement-hint${textHint?.invalid ? ' is-invalid' : ''}`}
                      role="status">{textHint?.text ?? ''}</p>
                  </div>}
                <div className="edit-copy-actions">
                  <button type="button" onClick={() => { invalidate(); setTargetId(null); setReplacement('') }} disabled={working}>Back to targets</button>
                  <button type="button" onClick={() => void makePreview()} disabled={!edit || working || previewing || searchPaused}
                    aria-describedby={textAction === 'replace' && textHint ? 'edit-copy-replacement-hint' : undefined}>
                    {previewing ? 'Previewing…' : textAction === 'remove' ? 'Preview removal' : 'Preview edit'}</button>
                </div>
              </div>}
              </>}
              {mode === 'image' && validImageTargets && <>
                <h3>Images on page {pageIndex + 1}</h3>
                <p>{validImageTargets.capped
                  ? 'Choose a numbered image use, or load all images to enable tapping this page.'
                  : 'Tap the exact image on the page or choose its numbered use. Shared artwork can have several uses.'}</p>
                {nearbyIds.length > 0 && <p className="edit-copy-ambiguity" role="status">
                  Several image uses are close here. Choose the exact one from the highlighted list rows.
                </p>}
                <div className="edit-copy-target-list edit-copy-image-target-list" aria-label="Exact image uses">
                  {validImageTargets.targets.length ? validImageTargets.targets.map((target, index) =>
                    <button key={target.id} type="button" className={target.id === imageTargetId ? 'is-selected' : nearbyIds.includes(target.id) ? 'is-nearby' : ''}
                      data-target-id={target.id} data-target-top={target.rect[1]} data-target-left={target.rect[0]}
                      aria-pressed={target.id === imageTargetId}
                      aria-label={`Image use ${index + 1}: ${target.width} by ${target.height} pixels, ${position(target.rect)}`}
                      disabled={working} onClick={() => selectImage(target)}>
                      <strong>Image use {index + 1}</strong>
                      <small>{target.width} × {target.height} pixels · {position(target.rect)}</small>
                    </button>) : <p>No replaceable image uses on this page.</p>}
                </div>
                <p className="edit-copy-target-count" role="status">
                  Showing {validImageTargets.targets.length} of {validImageTargets.targetCount} image uses.
                  {validImageTargets.capped && validImageTargets.nextOffset == null ? ' The remaining images are unavailable.' : ''}
                </p>
                {validImageTargets.nextOffset != null && <button type="button" onClick={() => void loadMore()} disabled={working || previewing}>
                  {loadingMore ? 'Loading more…' : 'Load more image uses'}
                </button>}
                {selectedImage && <div className="edit-copy-editor">
                  <p>Selected image use {(validImageTargets.targets.findIndex((item) => item.id === selectedImage.id)) + 1} · {position(selectedImage.rect)}</p>
                  <p className="edit-copy-image-size">Size on page: {selectedSizePt
                    ? <strong>{selectedSizePt}</strong> : 'unavailable (page size not confirmed)'}
                    {' '}· Pixels: {selectedImage.width} × {selectedImage.height}</p>
                  {/* Switching action cancels any preview in flight, so both stay reachable while one loads. */}
                  <div className="edit-copy-actions" role="group" aria-label="Image edit">
                    <button type="button" aria-pressed={imageAction === 'replace'} disabled={working}
                      onClick={() => chooseImageAction('replace')}>Replace image</button>
                    <button type="button" aria-pressed={moving} disabled={working}
                      onClick={() => chooseImageAction('move')}>Move image</button>
                    <button type="button" aria-pressed={resizing} disabled={working}
                      onClick={() => chooseImageAction('resize')}>Resize image</button>
                  </div>
                  {resizing ? <fieldset className="edit-copy-image-resize" aria-describedby="edit-copy-resize-note">
                    <legend>Resize as a percent of the current size</legend>
                    <p id="edit-copy-resize-note">Only this image use changes. It stays centered where it is and its
                      proportions are locked. The image’s pixels ({selectedImage.width} × {selectedImage.height}) are not
                      changed. Enter a whole number from 10 to 400, other than 100. The resized image must stay on the
                      visible page and must not hide or reveal anything else. Unsupported pages or images are refused
                      with the reason.</p>
                    <label htmlFor="edit-copy-scale">Scale (percent of current size)</label>
                    <div className="edit-copy-scale-field">
                      <input ref={scaleInput} id="edit-copy-scale" type="text" inputMode="numeric" enterKeyHint="done"
                        autoComplete="off" value={scale} placeholder="for example 50 or 150" disabled={working}
                        aria-describedby="edit-copy-scale-hint edit-copy-scale-status"
                        aria-invalid={scaleProblem ? true : undefined}
                        onKeyDown={stepScale}
                        onChange={(event) => { invalidate(); setScale(event.target.value) }} />
                      <span aria-hidden="true">%</span>
                    </div>
                    <small id="edit-copy-scale-hint">Under 100 shrinks, over 100 enlarges. Up and Down arrows change it by 1, with Shift by 10.</small>
                    {proposedSizePt && <p className="edit-copy-scale-sizes">
                      Proposed size on page: <strong>{proposedSizePt}</strong>{selectedSizePt ? ` (now ${selectedSizePt})` : ''}.
                    </p>}
                    <p id="edit-copy-scale-status" className="edit-copy-scale-status" role="status" aria-live="polite">
                      {scaleProblem || (resizeEdit ? `Resizes the image to ${resizeEdit.scalePct} percent of its current size, centered, with proportions locked.` +
                        (resizeDestination && validImageTargets.pageImage ? ' The dashed outline on the page shows the proposed size.' : '')
                        : 'Enter a percentage.')}</p>
                  </fieldset> : moving ? <fieldset className="edit-copy-image-move" aria-describedby="edit-copy-move-note">
                    <legend>Move distance in points</legend>
                    <p id="edit-copy-move-note">72 points is 1 inch. The image’s pixels are not changed. Up to {IMAGE_MOVE_MAX_PT} points
                      each way, with at most two decimals. The new position must be blank page area, and the move must not
                      hide or reveal anything else. Unsupported pages or images are refused with the reason.</p>
                    {canPlace ? <>
                      <button ref={placeButton} type="button" className="edit-copy-place-toggle" aria-pressed={placing}
                        aria-describedby="edit-copy-place-note" disabled={!placing && (working || previewing)}
                        onClick={togglePlacing}>Place on page</button>
                      <p id="edit-copy-place-note" className="edit-copy-place-note">
                        {placing
                          ? 'Click or tap the displayed PDF page where the center of the selected image use should go. Other images are not selected while placing, and the move cannot be previewed until placing ends. Escape cancels placing.'
                          : 'Turn on Place on page, then click or tap the displayed PDF page once. That centers the selected image use there and fills in both distances below. You still preview the move before anything is saved.'}
                      </p>
                    </> : <p className="edit-copy-place-note">Place on page is unavailable because this page’s size in points
                      could not be confirmed. Enter distances instead.</p>}
                    <div className="edit-copy-align" role="group" aria-labelledby="edit-copy-align-label"
                      aria-describedby="edit-copy-align-hint">
                      <span id="edit-copy-align-label" className="edit-copy-align-label">Align to visible page</span>
                      <div className="edit-copy-align-buttons">
                        {([['x', 'Center horizontally'], ['y', 'Center vertically'], ['both', 'Center on page']] as const)
                          .map(([axis, label]) => <button key={axis} type="button" disabled={!canCenter || working || placing}
                            onClick={() => centerOnPage(axis)}>{label}</button>)}
                      </div>
                      <small id="edit-copy-align-hint">{canCenter
                        ? 'Puts the image’s center at the page’s center by filling the distances below.'
                        : 'Unavailable because this page’s size in points could not be confirmed.'}</small>
                    </div>
                    {placeNote && <p className="edit-copy-place-status" role="status">{placeNote}</p>}
                    <label htmlFor="edit-copy-move-x">Horizontal (points)</label>
                    <input ref={moveXInput} id="edit-copy-move-x" type="text" inputMode="decimal" value={moveX}
                      placeholder="0" disabled={working} aria-describedby="edit-copy-move-x-hint"
                      aria-invalid={moveProblem.includes('horizontal') || undefined}
                      onChange={(event) => { invalidate(); setMoveX(event.target.value) }} />
                    <small id="edit-copy-move-x-hint">Positive moves right. Negative moves left.</small>
                    <label htmlFor="edit-copy-move-y">Vertical (points)</label>
                    <input id="edit-copy-move-y" type="text" inputMode="decimal" value={moveY}
                      placeholder="0" disabled={working} aria-describedby="edit-copy-move-y-hint"
                      aria-invalid={moveProblem.includes('vertical') || undefined}
                      onChange={(event) => { invalidate(); setMoveY(event.target.value) }} />
                    <small id="edit-copy-move-y-hint">Positive moves down. Negative moves up.</small>
                    <div className="edit-copy-nudge" role="group" aria-label="Fine position"
                      aria-describedby="edit-copy-nudge-hint">
                      {([['Nudge left', '←', 'x', -1], ['Nudge right', '→', 'x', 1],
                        ['Nudge up', '↑', 'y', -1], ['Nudge down', '↓', 'y', 1]] as const).map(([label, glyph, axis, sign]) =>
                        <button key={label} type="button" aria-label={label} disabled={working || placing}
                          onKeyDown={nudgeKeys} onClick={(event) => nudgeMove(axis, sign, event.shiftKey)}>
                          <span aria-hidden="true">{glyph}</span></button>)}
                    </div>
                    <small id="edit-copy-nudge-hint">Nudge 1 point, Shift for 10. Arrow keys work on these buttons.</small>
                    <p className="edit-copy-move-status" role="status" aria-live="polite">
                      {moveProblem || (moveEdit ? `Moves the image ${moveSummary(moveEdit.dxPt, moveEdit.dyPt)}.` +
                        (destination ? ' The dashed outline on the page shows the destination.' : '')
                        : 'Enter a horizontal or vertical distance.')}</p>
                  </fieldset> : <div className="edit-copy-image-replacement">
                    <button ref={replacementButton} type="button" onClick={() => void choosePng()} disabled={working || previewing}>
                      {replacementImage ? 'Choose another PNG…' : 'Choose replacement PNG…'}</button>
                    <span>{replacementImage?.name ?? 'No replacement PNG selected.'}</span>
                  </div>}
                  <div className="edit-copy-actions">
                    <button type="button" onClick={() => { invalidate(); setImageTargetId(null); setReplacementImage(null); resetImageAction() }}
                      disabled={working}>Back to image uses</button>
                    <button type="button" onClick={() => void makeImagePreview()} disabled={!imageEdit || working || previewing || placing}>
                      {previewing ? 'Previewing…' : moving ? 'Preview image move'
                        : resizing ? 'Preview image resize' : 'Preview image replacement'}</button>
                  </div>
                </div>}
              </>}
            </div>
          </div>}
          {preview && edit && <section ref={previewSection} className="edit-copy-preview" aria-label="Edit preview" tabIndex={-1}>
            <h3>Preview before saving</h3>
            <p>Page {pageIndex + 1} · Run {(validTargets?.targets.findIndex((item) => item.id === targetId) ?? -1) + 1} · {selected?.row || selected?.text} · {selected ? position(selected.rect) : ''}
              {selectedWord && ` · Only ${wordPlace(selectedWord)}`}</p>
            {selectedWord && selected?.wordStart !== undefined && selected.wordEnd !== undefined &&
              <p>Word change: <strong>{selectedWord.word}</strong> to <strong>{preview.after.slice(selected.wordStart, selected.wordEnd)}</strong></p>}
            {preview.fontStrategy === 'substitute-vera' && <p className="edit-copy-font-preview">This run changes from
              {' '}<bdi>{preview.sourceFont}</bdi> to <strong>{preview.replacementFont}</strong>. Compare the page images for changed appearance and spacing.</p>}
            <div className="edit-copy-values"><p><strong>Before</strong> <span>{preview.before}</span></p>
              <p><strong>After</strong> <span>{textAction === 'remove' ? 'Text run removed' : preview.after}</span></p></div>
            {preview.affectedLinks > 0 && <p className="edit-copy-links">{preview.affectedLinks} saved tape source link{preview.affectedLinks === 1 ? '' : 's'} on this page will need review in the edited copy.</p>}
            <div className="edit-copy-preview-images">
              {preview.beforeImage && <figure><img src={imageUrl(preview.beforeImage)} alt="Page before edit" /><figcaption>Before</figcaption></figure>}
              {preview.afterImage && <figure><img src={imageUrl(preview.afterImage)} alt="Page after edit" /><figcaption>After</figcaption></figure>}
            </div>
            {searchPaused && active && <p className="edit-copy-search-pause" role="status">
              Saving is paused because search match run {active.run} is active, not run {selectedRun}. Choose Return to
              run {selectedRun} in the text search to save this preview.</p>}
            <div className="edit-copy-actions">
              <button type="button" onClick={() => { invalidate(); setPreview(null) }} disabled={working}>{textAction === 'remove' ? 'Back to edit' : 'Edit replacement'}</button>
              <button type="button" className="edit-copy-primary" onClick={() => void save()} disabled={working || searchPaused}>Save edited copy…</button>
            </div>
          </section>}
          {imagePreview?.operation === 'move' && moveEdit && <section ref={previewSection} className="edit-copy-preview"
            aria-label="Image move preview" tabIndex={-1}>
            <h3>Preview image move before saving</h3>
            <p>Page {pageIndex + 1} · Image use {(validImageTargets?.targets.findIndex((item) => item.id === imageTargetId) ?? -1) + 1} ·
              {' '}Moves {moveSummary(imagePreview.dxPt, imagePreview.dyPt)}</p>
            <div className="edit-copy-values"><p><strong>Before</strong> <span>{imagePreview.before}, {position(imagePreview.rect)}</span></p>
              <p><strong>After</strong> <span>{imagePreview.after}, {position(imagePreview.movedRect)}</span></p></div>
            <p>The image’s pixels are unchanged. Compare both full pages before saving.</p>
            {imagePreview.affectedLinks > 0 && <p className="edit-copy-links">{imagePreview.affectedLinks} saved tape source link{imagePreview.affectedLinks === 1 ? '' : 's'} on this page will need review in the edited copy.</p>}
            <div className="edit-copy-preview-images">
              {imagePreview.beforeImage && <figure><img src={imageUrl(imagePreview.beforeImage)} alt={`Full page ${pageIndex + 1} before the image move`} /><figcaption>Before</figcaption></figure>}
              {imagePreview.afterImage && <figure><img src={imageUrl(imagePreview.afterImage)}
                alt={`Full page ${pageIndex + 1} after moving the image ${moveSummary(imagePreview.dxPt, imagePreview.dyPt)}`} /><figcaption>After</figcaption></figure>}
            </div>
            <div className="edit-copy-actions">
              <button type="button" onClick={() => { invalidate(); setControlFocus({ to: 'move-x' }) }}
                disabled={working}>Back to move distances</button>
              <button type="button" className="edit-copy-primary" onClick={() => void saveImage()} disabled={working}>Save moved image as a new PDF…</button>
            </div>
          </section>}
          {imagePreview?.operation === 'resize' && resizeEdit && imagePreview.scalePct === resizeEdit.scalePct &&
            imagePreview.targetId === resizeEdit.targetId && <section ref={previewSection} className="edit-copy-preview"
            aria-label="Image resize preview" tabIndex={-1}>
            <h3>Preview image resize before saving</h3>
            <p>Page {pageIndex + 1} · Image use {(validImageTargets?.targets.findIndex((item) => item.id === imageTargetId) ?? -1) + 1} ·
              {' '}Resizes to {imagePreview.scalePct} percent of the current size, centered, proportions locked</p>
            <div className="edit-copy-values">
              <p><strong>Before</strong> <span>{imagePreview.before}, {position(imagePreview.rect)}
                {sizeInPoints(imagePreview.rect, pageSize) ? `, ${sizeInPoints(imagePreview.rect, pageSize)}` : ''}</span></p>
              <p><strong>After</strong> <span>{imagePreview.after}, {position(imagePreview.resizedRect)}
                {sizeInPoints(imagePreview.resizedRect, pageSize) ? `, ${sizeInPoints(imagePreview.resizedRect, pageSize)}` : ''}</span></p></div>
            <p>The image’s pixels are unchanged. Compare both full pages before saving.</p>
            {imagePreview.affectedLinks > 0 && <p className="edit-copy-links">{imagePreview.affectedLinks} saved tape source link{imagePreview.affectedLinks === 1 ? '' : 's'} on this page will need review in the edited copy.</p>}
            <div className="edit-copy-preview-images">
              {imagePreview.beforeImage && <figure><img src={imageUrl(imagePreview.beforeImage)} alt={`Full page ${pageIndex + 1} before the image resize`} /><figcaption>Before</figcaption></figure>}
              {imagePreview.afterImage && <figure><img src={imageUrl(imagePreview.afterImage)}
                alt={`Full page ${pageIndex + 1} after resizing the image to ${imagePreview.scalePct} percent`} /><figcaption>After</figcaption></figure>}
            </div>
            <div className="edit-copy-actions">
              <button type="button" onClick={() => { invalidate(); setControlFocus({ to: 'scale' }) }}
                disabled={working}>Back to resize</button>
              <button type="button" className="edit-copy-primary" onClick={() => void saveImage()} disabled={working}>Save resized image as a new PDF…</button>
            </div>
          </section>}
          {imagePreview && imagePreview.operation === undefined && replaceEdit && <section ref={previewSection} className="edit-copy-preview" aria-label="Image edit preview" tabIndex={-1}>
            <h3>Preview image replacement before saving</h3>
            <p>Page {pageIndex + 1} · Image use {(validImageTargets?.targets.findIndex((item) => item.id === imageTargetId) ?? -1) + 1} · {selectedImage ? position(selectedImage.rect) : ''}</p>
            <div className="edit-copy-values"><p><strong>Before</strong> <span>{imagePreview.before}</span></p>
              <p><strong>After</strong> <span>{imagePreview.after}</span></p></div>
            {imagePreview.affectedLinks > 0 && <p className="edit-copy-links">{imagePreview.affectedLinks} saved tape source link{imagePreview.affectedLinks === 1 ? '' : 's'} on this page will need review in the edited copy.</p>}
            <div className="edit-copy-preview-images">
              {imagePreview.beforeImage && <figure><img src={imageUrl(imagePreview.beforeImage)} alt="Page before image replacement" /><figcaption>Before</figcaption></figure>}
              {imagePreview.afterImage && <figure><img src={imageUrl(imagePreview.afterImage)} alt="Page after image replacement" /><figcaption>After</figcaption></figure>}
            </div>
            <div className="edit-copy-actions">
              <button type="button" onClick={invalidate} disabled={working}>Back to image selection</button>
              <button type="button" className="edit-copy-primary" onClick={() => void saveImage()} disabled={working}>Save image edited copy…</button>
            </div>
          </section>}
          {documentInfo?.parentSha256 && <div className="edit-copy-restore">
            {restoreConfirm ? <>
              <p>Choose the PDF this copy was edited from, then choose a new destination and name. Nothing is written until both choices are confirmed. This copy and the open binder stay unchanged.</p>
              <button type="button" onClick={() => setRestoreConfirm(false)} disabled={working}>Back</button>
              <button ref={restoreButton} type="button" onClick={() => void restore()} disabled={working}>Choose prior PDF and save new copy…</button>
            </> : <button type="button" onClick={() => { invalidate(); setRestoreConfirm(true) }} disabled={working}>
              Restore original as a new copy…</button>}
          </div>}
        </>}
        {error && <p className="edit-copy-error" role="alert">{error}</p>}
        <footer className="edit-copy-foot">{placing
          ? 'Tab moves between controls. Escape cancels placing on the page. Every save creates a separate PDF.'
          : showingMatch
            ? 'Tab moves between controls. Escape returns to Find editable text. Every save creates a separate PDF.'
          : mode === 'text' && textQuery !== ''
            ? 'Tab moves between controls. Escape clears the text search. Every save creates a separate PDF.'
            : 'Tab moves between controls. Escape closes this workspace. Every save creates a separate PDF.'}</footer>
      </>}
    </section>
  </div>, document.body)
}
