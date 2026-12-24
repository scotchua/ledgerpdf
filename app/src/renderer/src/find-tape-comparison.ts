import { decimalFromCents } from './calculator-memory'
import { FIND_TAPE_LINE_LIMIT, printedFigures, type TapeSourceCandidate } from './printed-figures'
import {
  compareTapeToStated, formatBinderPageLabel, printedFigureCents,
  samePrintedOccurrence, sourceOf, tapeRunningCents, tapeSourceAvailable,
  tapeSourceIdentity, type BinderPage, type Session, type TapeOp, type TapeSource
} from './session'

type PageWordsReply = { ok: boolean; text?: unknown }
export interface FindTapeComparisonDeps {
  pageWords: (path: string, pageIndex: number, expectedSha256: string) => Promise<PageWordsReply>
  /** Check the live document identity/revision, not just the captured object. */
  isCurrent: () => boolean
  signal?: AbortSignal
}

export interface VerifiedComparisonFigure {
  pageId: string
  pageNumber: number
  pageLabel: string
  text: string
  row: string
  cents: number
  source: TapeSource
}

export interface FindTapeComparisonPreview {
  tapeId: string
  /** The existing tape's full 10-key result, including manual lines and operators. */
  supportCents: number
  statedCents: number
  /** Signed support minus stated. */
  varianceCents: number
  supportDecimal: string
  statedDecimal: string
  varianceDecimal: string
  linkedLines: Array<VerifiedComparisonFigure & { lineNumber: number; op: TapeOp; runningCents: number }>
  manualLines: Array<{ lineNumber: number; op: TapeOp; value: number; runningCents: number }>
  /** Zero-based positions for concise disclosure in the Find panel. */
  manualLineIndices: number[]
  stated: VerifiedComparisonFigure
  distinctPrintedFigures: number
  /** Arithmetic rounds each tape step in cents; linked rows alone are not a sum. */
  arithmetic: 'tape-10-key-round-each-step'
}

type PreviewOutcome = { preview: FindTapeComparisonPreview } | { error: string }
type SaveOutcome = { session: Session; preview: FindTapeComparisonPreview } | { error: string }
type Job = { path: string; pageIndex: number; expectedSha256: string; page: BinderPage;
  subjects: Array<{ source: TapeSource; lineNumber?: number }> }
type CandidateRow = { figure: TapeSourceCandidate; row: string }

function failure(message: string): never { throw new Error(message) }
function current(deps: FindTapeComparisonDeps): void {
  if (deps.signal?.aborted || !deps.isCurrent()) failure('The binder changed. Check the figures again.')
}

function sameRect(first: readonly number[], second: readonly number[]): boolean {
  return first.length === 4 && second.length === 4 &&
    first.every((edge, index) => Math.abs(edge - second[index]) < 0.00001)
}

function location(session: Session, source: TapeSource): { page: BinderPage; pageNumber: number;
  pageLabel: string; path: string; pageIndex: number; expectedSha256: string } {
  if (!tapeSourceAvailable(session, source)) failure('A printed source is unavailable. Relink it before comparing.')
  const pageNumber = session.pages.findIndex((page) => page.id === source.page) + 1
  const page = session.pages[pageNumber - 1]
  const file = page && sourceOf(session, page)
  const origin = page && tapeSourceIdentity(session, page)
  if (!page || !file || file.kind !== 'pdf' || !file.path ||
      !file.fingerprint?.sha256 || !origin?.fingerprint ||
      origin.fingerprint !== source.fingerprint || origin.sourceIndex !== source.sourceIndex ||
      !Number.isSafeInteger(page.index) || page.index < 0 || page.index >= file.nPages) {
    failure('A printed source has no current PDF page and verified origin.')
  }
  return { page, pageNumber, pageLabel: formatBinderPageLabel(session, pageNumber - 1),
    path: file.path, pageIndex: page.index, expectedSha256: file.fingerprint.sha256 }
}

function extractedWords(reply: PageWordsReply): unknown[] {
  const data = reply.text as { pages?: Array<{ words?: unknown; words_truncated?: unknown; source?: unknown }> } | undefined
  const page = reply.ok && Array.isArray(data?.pages) && data.pages.length === 1 ? data.pages[0] : undefined
  if (!page || page.source !== 'pdf' || page.words_truncated ||
      !Array.isArray(page.words) || page.words.length > 4000) {
    failure('A PDF page could not be fully revalidated. Inspect and relink its printed figures.')
  }
  return page.words
}

function candidateRows(words: unknown[], page: BinderPage, source: TapeSource): CandidateRow[] {
  return words.flatMap((word) => {
    if (!word || typeof word !== 'object') return []
    const raw = word as { t?: unknown; row?: unknown }
    // A whole printed amount is short. Bound row processing even if a damaged
    // source returns an enormous line of text within the 4,000-word page cap.
    if (typeof raw.t !== 'string' || raw.t.length > 64 ||
        (typeof raw.row === 'string' && raw.row.length > 1024)) return []
    return printedFigures([word], page, source.fingerprint, source.sourceIndex).map((figure) => ({
      figure,
      row: typeof raw.row === 'string' ? (raw.row.slice(0, 512).trim() || figure.source.text) : figure.source.text
    }))
  })
}

function verified(source: TapeSource, candidates: CandidateRow[], at: ReturnType<typeof location>):
  VerifiedComparisonFigure {
  // A Find hit highlights a bare amount. If that amount carries separate sign
  // tokens, the signed figure (sign and amount only) is the evidence instead.
  const viaAmount = (figure: TapeSourceCandidate): boolean => !!figure.anchor &&
    figure.anchor.text === source.text && sameRect(figure.anchor.rect, source.rect)
  const matches = candidates.filter(({ figure }) => (figure.source.text === source.text &&
    sameRect(figure.source.rect, source.rect)) || viaAmount(figure))
  if (matches.length !== 1) failure('A printed figure is missing or ambiguous. Select it again on the page.')
  const { figure, row } = matches[0]
  // Prior picker rows can be 150 characters; Find rows can be 512. Check every
  // recorded character against the current physical row, with a hard bound.
  const recordedRow = source.context?.trim()
  if (recordedRow && (recordedRow.length > 512 || row.slice(0, recordedRow.length) !== recordedRow)) {
    failure('A printed row changed. Inspect and relink that figure before comparing.')
  }
  const cents = printedFigureCents(figure.source.text)
  if (cents === null || Object.is(cents, -0)) failure('A printed sign or amount is ambiguous.')
  return { pageId: source.page, pageNumber: at.pageNumber, pageLabel: at.pageLabel,
    text: figure.source.text, row, cents,
    source: { ...(viaAmount(figure) ? figure.source : source), context: row } }
}

async function check(session: Session, tapeId: string, statedSource: TapeSource,
  deps: FindTapeComparisonDeps): Promise<FindTapeComparisonPreview> {
  current(deps)
  const tapes = (session.tapes ?? []).filter((tape) => tape.id === tapeId)
  if (tapes.length !== 1) failure('Choose one existing tape to compare.')
  const tape = tapes[0]
  if (tape.footing) failure('This tape already has a recorded comparison. Start a new tape.')
  if (!Array.isArray(tape.entries) || tape.entries.length < 1 || tape.entries.length > FIND_TAPE_LINE_LIMIT) {
    failure('Choose a tape with 1 to 1,000 lines.')
  }
  const sources: Array<{ source: TapeSource; lineNumber?: number }> = []
  for (const [index, entry] of tape.entries.entries()) {
    if (!entry || !['+', '-', '×', '÷'].includes(entry.op) ||
        !Number.isFinite(entry.value) || (entry.op === '÷' && entry.value === 0)) {
      failure('A tape line cannot be replayed safely.')
    }
    if (entry.source) sources.push({ source: entry.source, lineNumber: index + 1 })
  }
  if (!statedSource || typeof statedSource !== 'object') failure('Choose a printed stated-total figure.')
  sources.push({ source: statedSource })
  for (let first = 0; first < sources.length; first++) {
    for (let second = first + 1; second < sources.length; second++) {
      if (samePrintedOccurrence(sources[first].source, sources[second].source, session.pages)) {
        failure('The same printed occurrence cannot be counted twice or used as its own stated total.')
      }
    }
  }
  const running = tapeRunningCents(tape.entries)
  if (running.some((cents) => !Number.isSafeInteger(cents) ||
      (cents / 100).toFixed(2) !== decimalFromCents(cents))) {
    failure('The tape exceeds exact displayed-cent arithmetic.')
  }
  const supportCents = running[running.length - 1]
  const jobs = new Map<string, Job>()
  const positions = new Map<TapeSource, ReturnType<typeof location>>()
  for (const subject of sources) {
    const at = location(session, subject.source)
    positions.set(subject.source, at)
    const key = JSON.stringify([at.path, at.pageIndex, at.expectedSha256])
    const job = jobs.get(key) ?? { path: at.path, pageIndex: at.pageIndex,
      expectedSha256: at.expectedSha256, page: at.page, subjects: [] }
    job.subjects.push(subject)
    jobs.set(key, job)
  }
  const figures = new Map<TapeSource, VerifiedComparisonFigure>()
  for (const job of jobs.values()) {
    current(deps)
    let reply: PageWordsReply
    try { reply = await deps.pageWords(job.path, job.pageIndex, job.expectedSha256) }
    catch { failure('A PDF page could not be revalidated. Check its current source.') }
    current(deps)
    const words = extractedWords(reply)
    const cache = new Map<string, CandidateRow[]>()
    for (const subject of job.subjects) {
      const at = positions.get(subject.source)!
      const transform = JSON.stringify([at.page.rotate, at.page.crop, subject.source.fingerprint, subject.source.sourceIndex])
      let candidates = cache.get(transform)
      if (!candidates) {
        candidates = candidateRows(words, at.page, subject.source)
        cache.set(transform, candidates)
      }
      figures.set(subject.source, verified(subject.source, candidates, at))
    }
  }
  current(deps)
  const linkedLines = sources.filter((item) => item.lineNumber !== undefined).map((item) => {
    const lineNumber = item.lineNumber!
    const entry = tape.entries[lineNumber - 1]
    const figure = figures.get(item.source)!
    const operandCents = Math.round(entry.value * 100)
    if (!Number.isSafeInteger(operandCents) || entry.value < 0 ||
        entry.value !== Math.abs(figure.cents) / 100 || operandCents !== Math.abs(figure.cents) ||
        (figure.cents < 0 && entry.op !== '-')) {
      failure('A linked line no longer matches the printed amount, sign and operator.')
    }
    return { ...figure, lineNumber, op: entry.op, runningCents: running[lineNumber - 1] }
  })
  const manualLines = tape.entries.flatMap((entry, index) => entry.source ? [] : [{
    lineNumber: index + 1, op: entry.op, value: entry.value, runningCents: running[index]
  }])
  const stated = figures.get(statedSource)!
  const statedCents = stated.cents
  const varianceCents = supportCents - statedCents
  if (!Number.isSafeInteger(varianceCents)) failure('The difference exceeds exact whole-cent arithmetic.')
  return { tapeId, supportCents, statedCents, varianceCents,
    supportDecimal: decimalFromCents(supportCents), statedDecimal: decimalFromCents(statedCents),
    varianceDecimal: decimalFromCents(varianceCents), linkedLines, manualLines,
    manualLineIndices: manualLines.map((line) => line.lineNumber - 1),
    stated, distinctPrintedFigures: linkedLines.length + 1, arithmetic: 'tape-10-key-round-each-step' }
}

export async function previewFindTapeComparison(session: Session, tapeId: string,
  statedSource: TapeSource, deps: FindTapeComparisonDeps): Promise<PreviewOutcome> {
  try { return { preview: await check(session, tapeId, statedSource, deps) } }
  catch (error) { return { error: error instanceof Error ? error.message : 'The comparison could not be verified.' } }
}

/** Save always repeats every source read; an earlier preview is not authority. */
export async function saveFindTapeComparison(session: Session, tapeId: string,
  statedSource: TapeSource, deps: FindTapeComparisonDeps): Promise<SaveOutcome> {
  try {
    const preview = await check(session, tapeId, statedSource, deps)
    current(deps)
    const verifiedRows = new Map(preview.linkedLines.map((line) => [line.lineNumber, line.row]))
    // Old keypad links may have exact source identity but no saved row text.
    // Add only that freshly checked context; keep the original occurrence,
    // operator, author and every other line field byte-for-byte.
    const withRows: Session = { ...session, tapes: (session.tapes ?? []).map((tape) => tape.id !== tapeId
      ? tape
      : { ...tape, entries: tape.entries.map((entry, index) =>
          entry.source && !entry.source.context?.trim() && verifiedRows.has(index + 1)
            ? { ...entry, source: { ...entry.source, context: verifiedRows.get(index + 1)! } }
            : entry) }) }
    const recorded = compareTapeToStated(withRows, tapeId, preview.statedDecimal, preview.stated.source)
    if ('error' in recorded) failure(recorded.error)
    current(deps)
    return { session: recorded.session, preview }
  } catch (error) {
    return { error: error instanceof Error ? error.message : 'The comparison could not be recorded.' }
  }
}
