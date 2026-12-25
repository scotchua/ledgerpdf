/**
 * The binder's review state, derived from the saved session.
 *
 * This module is deliberately pure and UI-free. The desktop Review Center,
 * send-out preflight, MCP review queue and generated cover must all describe
 * the same binder. Separate counts at those four doors will drift and make a
 * reviewer choose which one to believe.
 */

import {
  agentCreatedItems,
  connectorsUsed,
  resolvedConnectorPeers,
  coverIsStale,
  revertibleRunItems,
  retiredEntryIds,
  reversedEntryIds,
  statusCounts,
  statusDefs,
  statusOf,
  tapeSourceAvailable,
  type JournalEntry,
  type Mark,
  type PageStatus,
  type Session,
  type StatusDef
} from './session'
import { handoffItems, type HandoffItem, type CompilationHandoff } from './handoff'
import { footingExceptions, isFootingOpen, type FootingException } from './footing-exceptions'
import { sectionSignoffSummary, type SectionSignoffSummary } from './section-signoff'

export type ReviewFindingKind = 'note' | 'cross'

export interface ReviewFinding {
  id: string
  kind: ReviewFindingKind
  note?: string
  author?: string
  by?: 'human' | 'agent'
  run?: string
  created?: string
}

export interface ReviewPage {
  pageId: string
  pageNumber: number
  sourceId: string
  sourceName: string
  status: StatusDef | null
  statusRecord: PageStatus | null
  findings: ReviewFinding[]
  /** True means a reviewer status was applied after every finding on the page. */
  resolved: boolean
}

export interface ReviewFootingException extends FootingException {
  pageNumber: number | null
  sourceName: string
}

/** A former page number is historical and can never be used for navigation. */
export function footingPageLocation(item: ReviewFootingException): string {
  if (item.removedPage) return `Source page removed (formerly p.${item.removedPage.pageNumber})`
  return item.pageNumber === null ? 'Source page unavailable' : `p.${item.pageNumber}`
}

export function footingPageRemoval(session: Session, ids: string[]): { blocked: boolean; notice: string } {
  const findings = session.footingExceptions ?? []
  if (!findings.length) return { blocked: false, notice: '' }
  const removed = new Set(ids)
  if (session.pages.length && session.pages.every((page) => removed.has(page.id))) {
    return { blocked: true, notice: 'Add a replacement page before removing every page. The binder needs a page to save its open footing exceptions.' }
  }
  const count = findings.filter((item) => isFootingOpen(item) && !item.removedPage && removed.has(item.page)).length
  return { blocked: false, notice: count ? `${plural(count, 'footing exception')} will remain open in the Review center.` : '' }
}

export interface SourceCoverage {
  sourceId: string
  name: string
  expectedPages: number
  includedPages: number
  leftOut: number
  extra: number
  pageNumbers: number[]
}

export interface ConnectorIssue {
  label: string
  kind: 'unpaired' | 'too-many-ends' | 'broken-reference'
  pageIds: string[]
  pageNumbers: number[]
}

export interface ReviewRun {
  run: string
  entries: JournalEntry[]
  pageIds: string[]
  remainingItems: number
  structural: JournalEntry[]
  firstAt?: string
  lastAt?: string
}

export type ReadinessLevel = 'attention' | 'advisory'
export type ReadinessKind =
  | 'open-items'
  | 'footing-exceptions'
  | 'unavailable-tape-sources'
  | 'connector-integrity'
  | 'stale-cover'
  | 'source-coverage'
  | 'cropped-pages'
  | 'without-status'
  | 'missing-attribution'
  | 'compilation-handoff'
  | 'section-signoffs-changed'
  | 'sections-without-reviewer-signoff'

export interface ReadinessFinding {
  kind: ReadinessKind
  level: ReadinessLevel
  count: number
  message: string
  pageIds: string[]
}

export interface ReviewSnapshot {
  pageCount: number
  pageNumbers: Record<string, number>
  sourceCount: number
  statusDefs: StatusDef[]
  statuses: ReturnType<typeof statusCounts>
  /** Agent-proposed statuses are displayed separately from human statuses. */
  agentStatuses: Record<string, number>
  active: ReviewPage[]
  resolved: ReviewPage[]
  /** Findings still needing a human decision. Never includes a dispositioned one. */
  footingExceptions: ReviewFootingException[]
  /** Findings a human resolved or waived. Original evidence and history are retained. */
  dispositionedFootingExceptions: ReviewFootingException[]
  sources: SourceCoverage[]
  connectorIssues: ConnectorIssue[]
  coverStale: boolean
  attributionGaps: number
  agentCreatedItems: number
  runs: ReviewRun[]
  readiness: ReadinessFinding[]
  handoff?: CompilationHandoff
  handoffPending: HandoffItem[]
  /** Human section sign-offs. Separate from page status, findings and decisions. */
  sectionSignoffs: SectionSignoffSummary
}

function parsedTime(value?: string): number | null {
  if (!value) return null
  const n = Date.parse(value)
  return Number.isFinite(n) ? n : null
}

/**
 * Reviewed/N/A resolves observations only when it happened AFTER them.
 *
 * This is what lets a note remain as evidence without remaining an open item.
 * A later agent note becomes active again automatically. Missing/legacy dates
 * stay unresolved rather than pretending the order is known.
 */
function pageResolved(status: StatusDef | null, record: PageStatus | null, findings: ReviewFinding[]): boolean {
  if (!findings.length) return false
  if (status?.id !== 'reviewed' && status?.id !== 'na') return false
  // An agent may propose Reviewed/N/A, but it cannot close the queue whose
  // contract is "what still needs a human." The status remains attributed and
  // visible; a person confirms it by applying the status in the Review Center.
  if (record?.agent) return false
  const reviewedAt = parsedTime(record?.at)
  if (reviewedAt === null) return false
  return findings.every((finding) => {
    const foundAt = parsedTime(finding.created)
    return foundAt !== null && reviewedAt >= foundAt
  })
}

export function reviewPages(session: Session): { active: ReviewPage[]; resolved: ReviewPage[] } {
  const active: ReviewPage[] = []
  const resolved: ReviewPage[] = []
  const exceptions = footingExceptions(session)
  const exceptionMarkIds = new Set(exceptions.map((item) => item.markId))
  session.pages.forEach((page, index) => {
    const source = session.sources.find((candidate) => candidate.id === page.source)
    const marks = (session.marks ?? []).filter(
      (mark): mark is Mark & { kind: ReviewFindingKind } =>
        mark.page === page.id && (mark.kind === 'note' || mark.kind === 'cross')
    )
    const findings: ReviewFinding[] = marks.filter((mark) => !exceptionMarkIds.has(mark.id)).map((mark) => ({
      id: mark.id,
      kind: mark.kind,
      ...(mark.note ? { note: mark.note } : {}),
      ...(mark.author ? { author: mark.author } : {}),
      ...(mark.by ? { by: mark.by } : {}),
      ...(mark.run ? { run: mark.run } : {}),
      ...(mark.created ? { created: mark.created } : {})
    }))
    const status = statusOf(session, page.id)
    const statusRecord = session.statuses?.[page.id] ?? null
    if (!findings.length && status?.id === 'open' &&
      exceptions.some((item) => item.page === page.id && item.id === statusRecord?.footingExceptionId)) return

    // A plain reviewed/N/A page is coverage, not an issue. A plain Open page
    // is still a handoff even if its explanatory note has not been added yet.
    const agentResolution =
      statusRecord?.agent === true && (status?.id === 'reviewed' || status?.id === 'na')
    if (!findings.length && status?.id !== 'open' && !agentResolution) return

    const item: ReviewPage = {
      pageId: page.id,
      pageNumber: index + 1,
      sourceId: page.source,
      sourceName: source?.name ?? '(missing source)',
      status,
      statusRecord,
      findings,
      resolved: pageResolved(status, statusRecord, findings)
    }
    if (item.resolved) resolved.push(item)
    else active.push(item)
  })
  return { active, resolved }
}

export function sourceCoverage(session: Session): SourceCoverage[] {
  return session.sources.map((source) => {
    const pageNumbers = session.pages
      .map((page, index) => (page.source === source.id ? index + 1 : null))
      .filter((n): n is number => n !== null)
    return {
      sourceId: source.id,
      name: source.name,
      expectedPages: source.nPages,
      includedPages: pageNumbers.length,
      leftOut: Math.max(0, source.nPages - pageNumbers.length),
      extra: Math.max(0, pageNumbers.length - source.nPages),
      pageNumbers
    }
  })
}

function reciprocalLinkExists(session: Session, from: string, to: string): boolean {
  return (session.links ?? []).some((link) => link.page === from && link.target === to)
}

export function connectorIssues(session: Session): ConnectorIssue[] {
  const issues: ConnectorIssue[] = []
  const exactPeers = resolvedConnectorPeers(session)
  const pageNumberById = new Map(session.pages.map((page, index) => [page.id, index + 1]))
  const issue = (
    label: string,
    kind: ConnectorIssue['kind'],
    pageIds: string[]
  ): ConnectorIssue => ({
    label,
    kind,
    pageIds,
    pageNumbers: pageIds
      .map((pageId) => pageNumberById.get(pageId))
      .filter((pageNumber): pageNumber is number => pageNumber !== undefined)
  })
  for (const [label, marks] of connectorsUsed(session)) {
    const pageIds = [...new Set(marks.map((mark) => mark.page))]
    if (marks.some((mark) => mark.peerMarkId)) {
      const broken = marks.filter((mark) => mark.peerMarkId &&
        exactPeers.get(mark.id)?.id !== mark.peerMarkId)
      if (broken.length) {
        issues.push(issue(label, 'broken-reference', [...new Set(broken.map((mark) => mark.page))]))
      }
      const loose = marks.filter((mark) => !mark.peerMarkId)
      if (loose.length) {
        issues.push(issue(label, loose.length === 1 ? 'unpaired' : 'too-many-ends',
          [...new Set(loose.map((mark) => mark.page))]))
      }
      continue
    }
    if (marks.length === 1) {
      issues.push(issue(label, 'unpaired', pageIds))
      continue
    }
    if (marks.length !== 2) {
      issues.push(issue(label, 'too-many-ends', pageIds))
      continue
    }
    const [a, b] = marks
    if (a.page === b.page) continue
    const intact =
      a.refTarget === b.page &&
      b.refTarget === a.page &&
      reciprocalLinkExists(session, a.page, b.page) &&
      reciprocalLinkExists(session, b.page, a.page)
    if (!intact) issues.push(issue(label, 'broken-reference', pageIds))
  }
  return issues
}

export function reviewRuns(session: Session): ReviewRun[] {
  const journal = session.journal ?? []
  const settled = retiredEntryIds(session)
  const reversed = reversedEntryIds(session)
  const runOrder: string[] = []
  const seen = new Set<string>()
  const notice = (run?: string): void => {
    if (!run || seen.has(run)) return
    seen.add(run)
    runOrder.push(run)
  }
  // Preserve the existing history view's small "Your changes" group for
  // legacy/non-agent journal entries while keeping agent runs identifiable.
  for (const entry of journal) notice(entry.run ?? 'you')
  for (const item of [
    ...(session.marks ?? []),
    ...(session.tapes ?? []),
    ...(session.shapes ?? []),
    ...(session.links ?? []),
    ...(session.bookmarks ?? [])
  ]) notice(item.run)
  for (const record of Object.values(session.statuses ?? {})) notice(record.run)

  return runOrder
    .map((run) => {
      const entries = journal.filter((entry) =>
        run === 'you' ? !entry.run : entry.run === run
      )
      const pages = new Set<string>()
      for (const item of session.marks ?? []) if (item.run === run) pages.add(item.page)
      for (const item of session.tapes ?? []) if (item.run === run) pages.add(item.page)
      for (const item of session.shapes ?? []) if (item.run === run) pages.add(item.page)
      for (const item of session.links ?? []) {
        if (item.run !== run) continue
        pages.add(item.page)
        pages.add(item.target)
      }
      for (const item of session.bookmarks ?? []) if (item.run === run) pages.add(item.page)
      for (const [pageId, status] of Object.entries(session.statuses ?? {})) {
        if (status.run === run) pages.add(pageId)
      }
      return {
        run,
        entries,
        pageIds: session.pages.filter((page) => pages.has(page.id)).map((page) => page.id),
        // A page move or rotation with a recorded inverse counts as undoable;
        // revert still declines a reorder a person has since overtaken. Once a
        // revert has settled a change it no longer counts, reversed or not.
        remainingItems: run === 'you' ? 0
          : revertibleRunItems(session, run) +
            entries.filter((entry) => entry.structural && entry.undo && !settled.has(entry.id)).length,
        structural: entries.filter((entry) => entry.structural &&
          (!entry.undo || (settled.has(entry.id) && !reversed.has(entry.id)))),
        ...(entries[0]?.at ? { firstAt: entries[0].at } : {}),
        ...(entries.at(-1)?.at ? { lastAt: entries.at(-1)!.at } : {})
      }
    })
    .reverse()
}

function attributionGapCount(session: Session): number {
  const empty = (author?: string): boolean => !author?.trim()
  return (
    (session.marks ?? []).filter((item) => empty(item.author)).length +
    (session.tapes ?? []).filter((item) => empty(item.author)).length +
    (session.shapes ?? []).filter((item) => empty(item.author)).length
  )
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}

export function reviewFootingExceptions(session: Session): ReviewFootingException[] {
  return footingExceptions(session).map((item) => {
    const index = item.removedPage ? -1 : session.pages.findIndex((page) => page.id === item.page)
    const page = session.pages[index]
    return {
      ...item,
      pageNumber: page ? index + 1 : null,
      sourceName: page ? session.sources.find((source) => source.id === page.source)?.name ?? '(missing source)' : ''
    }
  }).sort((a, b) => (a.pageNumber ?? Number.MAX_SAFE_INTEGER) - (b.pageNumber ?? Number.MAX_SAFE_INTEGER) ||
    a.created.localeCompare(b.created) || a.id.localeCompare(b.id))
}

export function reviewSnapshot(session: Session): ReviewSnapshot {
  const pages = reviewPages(session)
  const allExceptions = reviewFootingExceptions(session)
  const exceptions = allExceptions.filter(isFootingOpen)
  const dispositioned = allExceptions.filter((item) => !isFootingOpen(item))
  const sources = sourceCoverage(session)
  const connectors = connectorIssues(session)
  const stale = coverIsStale(session)
  const attributionGaps = attributionGapCount(session)
  const statuses = statusCounts(session)
  const agentStatuses: Record<string, number> = {}
  for (const page of session.pages) {
    const record = session.statuses?.[page.id]
    if (record?.agent) agentStatuses[record.status] = (agentStatuses[record.status] ?? 0) + 1
  }
  const readiness: ReadinessFinding[] = []
  const missingSources = (session.tapes ?? []).flatMap((tape) => [
    ...tape.entries.filter((entry) => entry.source && !tapeSourceAvailable(session, entry.source)).map(() => tape.page),
    ...(tape.footing?.statedSource && !tapeSourceAvailable(session, tape.footing.statedSource) ? [tape.page] : [])
  ])
  if (missingSources.length) readiness.push({
    kind: 'unavailable-tape-sources', level: 'attention', count: missingSources.length,
    message: `${plural(missingSources.length, 'tape figure')} with unavailable source evidence, including stated totals. Relink before sending.`,
    pageIds: [...new Set(missingSources)]
  })
  const handoffPending = handoffItems(session).filter((item) => !item.resolved)
  if (handoffPending.length) readiness.push({
    kind: 'compilation-handoff', level: 'attention', count: handoffPending.length,
    message: `${plural(handoffPending.length, 'compilation item')} needs human review`,
    pageIds: [...new Set(handoffPending.flatMap((item) => item.pageIds))]
  })

  if (pages.active.length) {
    readiness.push({
      kind: 'open-items',
      level: 'attention',
      count: pages.active.length,
      message: `${plural(pages.active.length, 'page')} ${pages.active.length === 1 ? 'needs' : 'need'} attention`,
      pageIds: pages.active.map((page) => page.pageId)
    })
  }
  if (exceptions.length) readiness.push({
    kind: 'footing-exceptions',
    level: 'attention',
    count: exceptions.length,
    message: `${plural(exceptions.length, 'footing exception')} still open${exceptions.some((item) => item.followUps.length) ? ' (follow-up recorded)' : ''}` +
      (exceptions.some((item) => item.proposals?.length) ? ' (AI proposal awaiting human decision)' : ''),
    pageIds: [...new Set(exceptions.filter((item) => item.pageNumber !== null).map((item) => item.page))]
  })
  // A binder that has never been signed reads exactly as it did before.
  const signoffs = sectionSignoffSummary(session)
  if (signoffs.stale.length) {
    const live = new Set(session.pages.map((page) => page.id))
    readiness.push({
      kind: 'section-signoffs-changed',
      level: 'attention',
      count: signoffs.stale.length,
      message: `${plural(signoffs.stale.length, 'section sign-off')} no longer ${signoffs.stale.length === 1 ? 'matches' : 'match'} the pages that were signed. Review the change and sign the section again.`,
      pageIds: [...new Set(signoffs.stale.flatMap((view) => view.record.pages.map((page) => page.id)))]
        .filter((id) => live.has(id))
    })
  }
  if (signoffs.recorded) {
    const unsigned = signoffs.sections.filter((section) => !section.reviewer)
    if (unsigned.length) readiness.push({
      kind: 'sections-without-reviewer-signoff',
      level: 'advisory',
      count: unsigned.length,
      message: `${plural(unsigned.length, 'section')} without a current reviewer sign-off`,
      pageIds: unsigned.map((section) => section.pageIds[0]!)
    })
  }
  if (connectors.length) {
    readiness.push({
      kind: 'connector-integrity',
      level: 'attention',
      count: connectors.length,
      message: `${plural(connectors.length, 'connector')} incomplete or inconsistent`,
      pageIds: [...new Set(connectors.flatMap((issue) => issue.pageIds))]
    })
  }
  if (stale) {
    readiness.push({
      kind: 'stale-cover',
      level: 'attention',
      count: 1,
      message: 'Cover summary is out of date',
      pageIds: []
    })
  }
  const omitted = sources.reduce((total, source) => total + source.leftOut + source.extra, 0)
  if (omitted) {
    readiness.push({
      kind: 'source-coverage',
      level: 'advisory',
      count: omitted,
      message: `${plural(omitted, 'source page')} deliberately or accidentally differs from its imported source`,
      pageIds: []
    })
  }
  const cropped = session.pages.filter((page) => page.crop || page.evidenceOrigin?.kept)
  if (cropped.length) {
    readiness.push({
      kind: 'cropped-pages',
      level: 'advisory',
      count: cropped.length,
      message: `${plural(cropped.length, 'page')} cropped. The hidden part is still inside the file and can be brought back by whoever receives it. Cropping is not redaction`,
      pageIds: cropped.map((page) => page.id)
    })
  }
  if (statuses.unset) {
    readiness.push({
      kind: 'without-status',
      level: 'advisory',
      count: statuses.unset,
      message: `${plural(statuses.unset, 'page')} without a review status`,
      pageIds: session.pages.filter((page) => !session.statuses?.[page.id]).map((page) => page.id)
    })
  }
  if (attributionGaps) {
    readiness.push({
      kind: 'missing-attribution',
      level: 'advisory',
      count: attributionGaps,
      message: `${plural(attributionGaps, 'page item')} without reviewer initials`,
      pageIds: [
        ...(session.marks ?? []).filter((item) => !item.author?.trim()).map((item) => item.page),
        ...(session.tapes ?? []).filter((item) => !item.author?.trim()).map((item) => item.page),
        ...(session.shapes ?? []).filter((item) => !item.author?.trim()).map((item) => item.page)
      ]
    })
  }

  return {
    pageCount: session.pages.length,
    pageNumbers: Object.fromEntries(session.pages.map((page, index) => [page.id, index + 1])),
    sourceCount: session.sources.length,
    statusDefs: statusDefs(session),
    statuses,
    agentStatuses,
    handoff: session.handoff,
    handoffPending,
    active: pages.active,
    resolved: pages.resolved,
    footingExceptions: exceptions,
    dispositionedFootingExceptions: dispositioned,
    sources,
    connectorIssues: connectors,
    coverStale: stale,
    attributionGaps,
    agentCreatedItems: agentCreatedItems(session),
    runs: reviewRuns(session),
    readiness,
    sectionSignoffs: signoffs
  }
}
