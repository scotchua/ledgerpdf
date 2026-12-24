/** Read-only arithmetic across explicitly chosen calculator tapes. */
import { evidenceRect, formatBinderPageLabel, parseMoney, sameEvidenceRect, tapeRunningCents,
  tapeSourceIdentity, toTapeEntry, type Session as BinderSession, type Tape,
  type TapeEntry, type TapeSource } from './session'
import { decimalFromCents } from './calculator-memory'

export interface GrandTotalResult {
  /** Arithmetic in exact safe cents, not a new evidence check or sign-off. */
  cents: number
  decimal: string
  rows: Array<{
    tapeId: string
    pageId: string
    pageNumber: number
    pageLabel: string
    title: string
    cents: number
    decimal: string
    /** Signed current tape result minus the recorded expected cents. Null means
     * no footing comparison was saved. This is arithmetic, not a new check. */
    currentDifferenceCents: number | null
    /** Original saved findings retain their own page and description even if
     * the tape moves or its current arithmetic later changes. Follow-ups do
     * not close a footing exception. Source pixels are not rechecked here. */
    openFindings: Array<{ id: string; pageId: string; detail: string }>
    /** Findings a human resolved or waived. Listed apart from open ones, only when present. */
    dispositionedFindings?: Array<{ id: string; pageId: string; detail: string; decision: 'resolved' | 'waived' }>
  }>
}

const MAX_TAPES = 100
const MAX_TAPE_LINES = 1000

function validEntries(tape: Tape): TapeEntry[] {
  if (!Array.isArray(tape.entries) || !tape.entries.length || tape.entries.length > MAX_TAPE_LINES) {
    throw new Error(`Tape ${tape.id} must have 1 to ${MAX_TAPE_LINES} valid lines.`)
  }
  return (tape.entries as Array<TapeEntry | number>).map((raw, index) => {
    if (typeof raw === 'number') {
      if (!Number.isFinite(raw)) throw new Error(`Tape ${tape.id} has an invalid line ${index + 1}.`)
    } else if (!raw || typeof raw !== 'object' || !Number.isFinite(raw.value) ||
      !['+', '-', '×', '÷'].includes(raw.op)) {
      throw new Error(`Tape ${tape.id} has an invalid line ${index + 1}.`)
    }
    return toTapeEntry(raw)
  })
}

/** Same per-step Math.round policy as tapeRunning, retaining its integer cents. */
function displayedCents(tape: Tape, entries: TapeEntry[]): number {
  const running = tapeRunningCents(entries)
  entries.forEach((entry, index) => {
    const value = entry.value
    if (Math.abs(value) >= 1e21) throw new Error(`Tape ${tape.id} exceeds the exact cent range.`)
    // A large binary Number can retain a plausible operand string while
    // multiplication by 100 changes its cents (for example .95 into .96).
    // Small sub-cent values retain the historical tape rounding policy.
    if (Math.abs(value) >= 1e12 && (index === 0 || entry.op === '+' || entry.op === '-')) {
      const match = /^-?(\d+)(?:\.(\d{1,2}))?$/.exec(String(value))
      const represented = match && BigInt(match[1]) * 100n +
        BigInt((match[2] ?? '').padEnd(2, '0'))
      const rounded = Math.round(Math.abs(value) * 100)
      if (!Number.isSafeInteger(rounded)) throw new Error(`Tape ${tape.id} exceeds the exact cent range.`)
      if (represented === null || represented !== BigInt(rounded)) {
        throw new Error(`Tape ${tape.id} has an ambiguous large money operand.`)
      }
    }
    if (index > 0 && entry.op === '÷' && value === 0) throw new Error(`Tape ${tape.id} divides by zero.`)
    const cents = running[index]
    if (!Number.isSafeInteger(cents)) throw new Error(`Tape ${tape.id} exceeds the exact cent range.`)
    // The tape card uses toFixed(2). Refuse the large-IEEE region where that
    // display cannot represent the integer cents produced by its own steps.
    if ((cents / 100).toFixed(2) !== decimalFromCents(cents)) {
      throw new Error(`Tape ${tape.id} has an unrepresentable displayed cent value.`)
    }
  })
  return running.at(-1) || 0
}

type SourceIdentity = ReturnType<typeof tapeSourceIdentity>
/** A source with its rectangle on the original page (`evidenceRect`). */
type EvidenceSource = Omit<TapeSource, 'rect'> & { rect: number[] }
type SourceBuckets = { byRect: Map<string, EvidenceSource>; pageIds: Set<string> }

const RECT_GRID = 100000
const OFFSETS = [-1, 0, 1] as const

function rectKey(coordinates: number[]): string {
  return coordinates.map((value) => Math.floor(value * RECT_GRID)).join(',')
}

function sourceCandidates(source: EvidenceSource, includeRotations: boolean): number[][] {
  const [l, t, r, b] = source.rect
  return includeRotations ? [source.rect, [1 - b, l, 1 - t, r],
    [1 - r, 1 - b, 1 - l, 1 - t], [t, 1 - r, b, 1 - l]] : [source.rect]
}

/** 4D grid lookup preserves samePrintedOccurrence's strict 1e-5 tolerance. */
function addUniqueSource(groups: Map<string, SourceBuckets>, source: EvidenceSource): void {
  const identity = `${source.fingerprint}:${source.sourceIndex}`
  let group = groups.get(identity)
  if (!group) {
    group = { byRect: new Map(), pageIds: new Set() }
    groups.set(identity, group)
  }
  const rotations = group.pageIds.size > 1 || (group.pageIds.size === 1 && !group.pageIds.has(source.page))
  for (const candidate of sourceCandidates(source, rotations)) {
    const q = candidate.map((value) => Math.floor(value * RECT_GRID))
    for (const a of OFFSETS) for (const b of OFFSETS) for (const c of OFFSETS) for (const d of OFFSETS) {
      const previous = group.byRect.get([q[0] + a, q[1] + b, q[2] + c, q[3] + d].join(','))
      if (previous && sameEvidenceRect(previous, source)) {
        throw new Error('Selected tapes count the same printed occurrence twice.')
      }
    }
  }
  group.byRect.set(rectKey(source.rect), source)
  group.pageIds.add(source.page)
}

/** Match the saved source schema and identity with one O(1) page lookup. */
function sourceIsCurrent(source: TapeSource, pages: Map<string, SourceIdentity>): boolean {
  if (!source || typeof source.page !== 'string' || !source.page ||
    !Array.isArray(source.rect) || source.rect.length !== 4 ||
    [0, 1, 2, 3].some((index) => typeof source.rect[index] !== 'number' ||
      !Number.isFinite(source.rect[index]) || source.rect[index] < 0 || source.rect[index] > 1) ||
    source.rect[0] >= source.rect[2] || source.rect[1] >= source.rect[3] ||
    typeof source.text !== 'string' || !source.text ||
    (source.context !== undefined && typeof source.context !== 'string') ||
    !Number.isSafeInteger(source.sourceIndex) || source.sourceIndex < 0 ||
    typeof source.fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(source.fingerprint)) return false
  const identity = pages.get(source.page)
  return !!identity?.fingerprint && identity.fingerprint === source.fingerprint &&
    identity.sourceIndex === source.sourceIndex
}

/** A source jump is not visual verification; at least its recorded figure must agree. */
function sourceAmountAgrees(entry: TapeEntry): boolean {
  if (!entry.source) return true
  const declared = parseMoney(String(entry.value))
  const printed = parseMoney(entry.source.text)
  return !!declared && !declared.as && Number.isSafeInteger(declared.cents) &&
    !!printed && !printed.as?.includes('rounded from') && Number.isSafeInteger(printed.cents) &&
    Math.abs(declared.cents) === Math.abs(printed.cents) &&
    // A positive printed figure may intentionally be subtracted. A printed
    // negative may not silently become a positive contribution.
    (printed.cents >= 0 || (entry.op === '-' ? -entry.value : entry.value) < 0) &&
    (entry.op === '+' || entry.op === '-' ||
      Math.sign(declared.cents) === Math.sign(printed.cents))
}

/** Sum displayed arithmetic. This does not recheck PDF pixels or certify a tape. */
export function grandTotal(session: BinderSession, tapeIds: string[]): GrandTotalResult {
  if (!Array.isArray(tapeIds) || !tapeIds.length || tapeIds.length > MAX_TAPES ||
    tapeIds.some((id) => typeof id !== 'string' || !id.trim() || id !== id.trim()) ||
    new Set(tapeIds).size !== tapeIds.length) {
    throw new Error(`Choose 1 to ${MAX_TAPES} distinct stable tape IDs in order.`)
  }
  const pagePositions = new Map<string, number>()
  const pageIdentities = new Map<string, SourceIdentity>()
  session.pages.forEach((page, index) => {
    if (pagePositions.has(page.id)) throw new Error(`Binder has duplicate page ID ${page.id}.`)
    pagePositions.set(page.id, index)
    pageIdentities.set(page.id, tapeSourceIdentity(session, page))
  })
  const usedSources = new Map<string, SourceBuckets>()
  const tapesById = new Map<string, Tape[]>()
  const findingsByTape = new Map<string, GrandTotalResult['rows'][number]['openFindings']>()
  const dispositionedByTape = new Map<string, NonNullable<GrandTotalResult['rows'][number]['dispositionedFindings']>>()
  for (const tape of session.tapes ?? []) {
    const list = tapesById.get(tape.id) ?? []
    list.push(tape)
    tapesById.set(tape.id, list)
  }
  for (const finding of session.footingExceptions ?? []) {
    if (!finding.tapeId) continue
    if (finding.disposition) {
      const closed = dispositionedByTape.get(finding.tapeId) ?? []
      closed.push({ id: finding.id, pageId: finding.page, detail: finding.detail, decision: finding.disposition.decision })
      dispositionedByTape.set(finding.tapeId, closed)
      continue
    }
    const list = findingsByTape.get(finding.tapeId) ?? []
    list.push({ id: finding.id, pageId: finding.page, detail: finding.detail })
    findingsByTape.set(finding.tapeId, list)
  }
  const rows: GrandTotalResult['rows'] = []
  let sum = 0n
  for (const id of tapeIds) {
    const matches = tapesById.get(id) ?? []
    if (matches.length !== 1) throw new Error(`Tape ID ${id} is missing or duplicated.`)
    const tape = matches[0]
    const pageIndex = pagePositions.get(tape.page)
    if (pageIndex === undefined) throw new Error(`Tape ${id} refers to a missing page.`)
    const entries = validEntries(tape)
    for (const entry of entries) {
      if (!entry.source) continue
      if (!sourceIsCurrent(entry.source, pageIdentities)) {
        throw new Error(`Tape ${id} has unavailable source evidence.`)
      }
      if (!sourceAmountAgrees(entry)) {
        throw new Error(`Tape ${id} has a linked figure that disagrees with its declared amount.`)
      }
      const sourcePage = session.pages[pagePositions.get(entry.source.page)!]
      addUniqueSource(usedSources, { ...entry.source, rect: evidenceRect([sourcePage], entry.source) })
    }
    const cents = displayedCents(tape, entries)
    sum += BigInt(cents)
    let currentDifferenceCents: number | null = null
    if (tape.footing) {
      const { expectedCents, toleranceCents } = tape.footing
      if (!Number.isSafeInteger(expectedCents) || !Number.isSafeInteger(toleranceCents) || toleranceCents < 0) {
        throw new Error(`Tape ${id} has an invalid recorded footing comparison.`)
      }
      const difference = BigInt(cents) - BigInt(expectedCents)
      if (difference > BigInt(Number.MAX_SAFE_INTEGER) || difference < -BigInt(Number.MAX_SAFE_INTEGER)) {
        throw new Error(`Tape ${id} has an unsafe current difference.`)
      }
      currentDifferenceCents = Number(difference)
    }
    rows.push({ tapeId: id, pageId: tape.page, pageNumber: pageIndex + 1,
      pageLabel: formatBinderPageLabel(session, pageIndex),
      title: tape.title?.trim() || 'Calculator tape', cents, decimal: decimalFromCents(cents),
      currentDifferenceCents, openFindings: findingsByTape.get(id) ?? [],
      ...(dispositionedByTape.has(id) ? { dispositionedFindings: dispositionedByTape.get(id) } : {}) })
  }
  if (sum > BigInt(Number.MAX_SAFE_INTEGER) || sum < -BigInt(Number.MAX_SAFE_INTEGER)) {
    throw new Error('Grand total exceeds the exact cent range.')
  }
  return { cents: Number(sum), decimal: decimalFromCents(Number(sum)), rows }
}
