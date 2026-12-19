/**
 * Human preparer and reviewer sign-off on workpaper sections.
 *
 * Identity model (inspected before this was built):
 *  - Page IDs are permanent and survive save, reopen and reorder.
 *  - A page's evidence identity is its source SHA-256 and source page index
 *    (`tapeSourceIdentity`). A reopened binder carries it as `evidenceOrigin`
 *    unchanged. The engine measures every signed page (linked tape or not) at
 *    save and reports it on reopen when its printed text or a LedgerPDF edit
 *    record (text or image) changed; only then is the identity replaced.
 *  - Bookmark keys and titles are NOT stable: a reopened binder rebuilds its
 *    outline from the PDF, so `u:bm_4` becomes `o:binder:2` and renames are
 *    folded into titles. Ordinals shift with every reorder.
 *
 * So a sign-off records the exact ordered page IDs of the section a person
 * reviewed plus each page's evidence identity. It is CURRENT only while one live
 * top-level section covers exactly those pages with exactly that evidence. A
 * bookmark key, title or position is used only to find and label a live
 * section, never to attach an old signature to it.
 *
 * Independence. Signing reads pages and bookmarks and writes only
 * `sectionSignoffs`. Page status (including Reviewed), marks, tapes, footing
 * findings and their decisions, and handoff resolutions are neither read to
 * decide a sign-off nor changed by one, and none of them changes a sign-off.
 *
 * Human only. No agent tool signs; the only writer is the Review center control
 * a person uses in the app window; the saved schema has no agent form; and a
 * live agent update that adds, changes or removes one is refused
 * (`liveSignoffChange`). `activeRun` is process-local: it is set only while a
 * run is open in the same process as this session, so it is a defensive guard,
 * not a test of whether an agent is connected to the binder.
 */

import {
  buildBookmarks, localCalendarDate, stripPageCount, tapeSourceIdentity,
  type BinderPage, type BookmarkNode, type Session
} from './session'
import {
  canonicalSignoffs, sectionSignoffsSchema, SIGNOFF_ID_PATTERN, SIGNOFF_INITIALS_PATTERN, SIGNOFF_PAGE_ID_PATTERN,
  SIGNOFF_RECORDS_MAX, SIGNOFF_ROLES, SIGNOFF_SUPERSEDES_MAX, SIGNOFF_TITLE_MAX, SIGNOFF_PAGES_MAX,
  validSignoffDate, type SectionSignoff, type SignoffPage, type SignoffRole
} from './section-signoff-record'

export type { SectionSignoff, SignoffPage, SignoffRole } from './section-signoff-record'

export interface SignoffSection {
  /** Live bookmark key. Locates the section in this session only; never saved. */
  key: string
  /** Live title, for display only. */
  title: string
  pageIds: string[]
  /** 1-based binder position of the section's first page. */
  firstPageNumber: number
  /** Evidence identity of every page, or null when any page cannot be bound. */
  evidence: SignoffPage[] | null
  /** Another top-level bookmark covers exactly the same pages. */
  ambiguous: boolean
  /**
   * What the person is looking at. A sign-off must present this exact token, so
   * a draft opened before the section or its evidence changed cannot commit.
   */
  token: string | null
}

export type SignoffState = 'current' | 'evidence-changed' | 'section-changed' | 'superseded'

export interface SignoffView {
  record: SectionSignoff
  state: SignoffState
  /** The live section with exactly the signed pages, when one exists. */
  sectionKey?: string
  sectionTitle?: string
  supersededBy?: string
  /** Signed pages that are gone or whose evidence identity differs now. */
  changedPageIds: string[]
}

export interface SignoffSectionStatus extends SignoffSection {
  preparer?: SignoffView
  reviewer?: SignoffView
  /** Unsuperseded, no-longer-current sign-offs per role that cover any of these pages. */
  staleOverlap: Record<SignoffRole, string[]>
}

export interface SectionSignoffSummary {
  sections: SignoffSectionStatus[]
  views: SignoffView[]
  /** Recorded, not superseded, and no longer matching their reviewed pages. */
  stale: SignoffView[]
  recorded: number
}

function codePoints(value: string): string[] {
  return Array.from(value)
}

function signoffTitle(raw: string): string {
  const title = stripPageCount(raw).trim() || 'Untitled'
  const chars = codePoints(title)
  return chars.length <= SIGNOFF_TITLE_MAX ? title : chars.slice(0, SIGNOFF_TITLE_MAX).join('')
}

const pagesById = (session: Session): Map<string, BinderPage> =>
  new Map(session.pages.map((page) => [page.id, page]))

/** Each page's evidence identity, or null when one of them cannot be proven. */
export function sectionEvidence(session: Session, pageIds: string[]): SignoffPage[] | null {
  return evidenceOf(session, pagesById(session), pageIds)
}

function evidenceOf(session: Session, byId: Map<string, BinderPage>, pageIds: string[]): SignoffPage[] | null {
  if (!pageIds.length || pageIds.length > SIGNOFF_PAGES_MAX) return null
  const out: SignoffPage[] = []
  for (const id of pageIds) {
    const page = byId.get(id)
    if (!page || !SIGNOFF_PAGE_ID_PATTERN.test(id)) return null
    const identity = tapeSourceIdentity(session, page)
    if (typeof identity.fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(identity.fingerprint) ||
        !Number.isSafeInteger(identity.sourceIndex) || identity.sourceIndex < 0) return null
    out.push({ id, fingerprint: identity.fingerprint, sourceIndex: identity.sourceIndex })
  }
  return out
}

const pageListKey = (ids: string[]): string => JSON.stringify(ids)
const evidenceKey = (pages: SignoffPage[]): string =>
  JSON.stringify(pages.map((page) => [page.id, page.fingerprint, page.sourceIndex]))

interface FlatBookmark { key: string; page: string; depth: number }

function flattenBookmarks(nodes: BookmarkNode[]): FlatBookmark[] {
  const out: FlatBookmark[] = []
  const walk = (list: BookmarkNode[], depth: number): void => {
    for (const node of list) {
      out.push({ key: node.key, page: node.page, depth })
      walk(node.children, depth + 1)
    }
  }
  walk(nodes, 0)
  return out
}

/**
 * `bookmarkSection(session, node.key)` for every top-level node, from ONE
 * outline build. Calling bookmarkSection per node rebuilt the whole outline
 * each time, which made every review render cubic in the number of sections.
 *
 * Same rule, same order: a section runs from its bookmark's page up to the
 * first later bookmark at the same or shallower depth whose page comes after
 * it, or to the end of the binder. For top-level entries that is the next
 * strictly greater page index among later top-level entries, found for all of
 * them in one right-to-left pass with a monotonic stack.
 */
export function topLevelSectionPages(session: Session, tree: BookmarkNode[]): string[][] {
  const flat = flattenBookmarks(tree)
  const ids = session.pages.map((page) => page.id)
  const indexOf = new Map(ids.map((id, index) => [id, index]))
  const firstAt = new Map<string, number>()
  flat.forEach((entry, at) => { if (!firstAt.has(entry.key)) firstAt.set(entry.key, at) })

  const endAt = new Map<number, number>()
  const stack: number[] = []
  for (let at = flat.length - 1; at >= 0; at--) {
    if (flat[at]!.depth !== 0) continue
    const start = indexOf.get(flat[at]!.page)
    // A bookmark on a page that is not in the binder can neither own nor bound a section.
    if (start === undefined) continue
    while (stack.length && stack[stack.length - 1]! <= start) stack.pop()
    endAt.set(at, stack.length ? stack[stack.length - 1]! : ids.length)
    stack.push(start)
  }

  return tree.map((node) => {
    const at = firstAt.get(node.key)
    if (at === undefined) return []
    const start = indexOf.get(flat[at]!.page)
    if (start === undefined) return []
    let end = endAt.get(at)
    if (end === undefined) {
      // Only reachable if a top-level key also appears earlier and deeper in
      // the outline; bookmarkSection resolves that first occurrence, so scan it.
      end = ids.length
      for (let i = at + 1; i < flat.length; i++) {
        if (flat[i]!.depth > flat[at]!.depth) continue
        const next = indexOf.get(flat[i]!.page)
        if (next !== undefined && next > start) { end = next; break }
      }
    }
    return ids.slice(start, end)
  })
}

/** The binder's top-level sections as they are right now. */
export function signoffSections(session: Session): SignoffSection[] {
  const position = new Map(session.pages.map((page, index) => [page.id, index + 1]))
  const byId = pagesById(session)
  const tree = buildBookmarks(session, { pageCounts: false })
  const spans = topLevelSectionPages(session, tree)
  const sections = tree.flatMap((node, index) => {
    const pageIds = spans[index]!
    if (!pageIds.length) return []
    const evidence = evidenceOf(session, byId, pageIds)
    return [{
      key: node.key,
      title: signoffTitle(node.title),
      pageIds,
      firstPageNumber: position.get(pageIds[0]!) ?? 0,
      evidence,
      ambiguous: false,
      token: evidence ? evidenceKey(evidence) : null
    }]
  })
  const keys = sections.map((section) => pageListKey(section.pageIds))
  const counts = new Map<string, number>()
  for (const key of keys) counts.set(key, (counts.get(key) ?? 0) + 1)
  return sections.map((section, index) => counts.get(keys[index]!)! > 1
    ? { ...section, ambiguous: true, token: null }
    : section)
}

function evaluate(session: Session, sections: SignoffSection[]): SignoffView[] {
  const records = session.sectionSignoffs ?? []
  if (!records.length) return []
  const supersededBy = new Map<string, string>()
  for (const record of records) for (const id of record.supersedes ?? []) supersededBy.set(id, record.id)
  const byPages = new Map<string, SignoffSection[]>()
  for (const section of sections) {
    const key = pageListKey(section.pageIds)
    const list = byPages.get(key)
    if (list) list.push(section)
    else byPages.set(key, [section])
  }
  const live = pagesById(session)
  return records.map((record) => {
    const signedIds = record.pages.map((page) => page.id)
    const now = evidenceOf(session, live, signedIds.filter((id) => live.has(id))) ?? []
    const nowById = new Map(now.map((page) => [page.id, page]))
    const changedPageIds = record.pages.filter((page) => {
      const current = nowById.get(page.id)
      return !current || current.fingerprint !== page.fingerprint || current.sourceIndex !== page.sourceIndex
    }).map((page) => page.id)
    const replacedBy = supersededBy.get(record.id)
    if (replacedBy) return { record, state: 'superseded' as const, supersededBy: replacedBy, changedPageIds }
    const matches = byPages.get(pageListKey(signedIds)) ?? []
    const section = matches.length === 1 && !matches[0]!.ambiguous ? matches[0]! : undefined
    if (!section) return { record, state: 'section-changed' as const, changedPageIds }
    const state = section.evidence && evidenceKey(section.evidence) === evidenceKey(record.pages) && !changedPageIds.length
      ? 'current' as const : 'evidence-changed' as const
    return { record, state, sectionKey: section.key, sectionTitle: section.title, changedPageIds }
  })
}

/** Everything the review surfaces need, derived only from the session. */
export function sectionSignoffSummary(session: Session): SectionSignoffSummary {
  const sections = signoffSections(session)
  const views = evaluate(session, sections)
  const stale = views.filter((view) => view.state === 'evidence-changed' || view.state === 'section-changed')
  // Indexed once, so the cost follows records and pages, not sections times records.
  const latest = new Map<string, SignoffView>()
  for (const view of views) {
    if (view.state === 'current' && view.sectionKey !== undefined) latest.set(`${view.record.role}\n${view.sectionKey}`, view)
  }
  const staleByPage = new Map<string, SignoffView[]>()
  for (const view of stale) {
    for (const page of view.record.pages) {
      const list = staleByPage.get(page.id)
      if (list) list.push(view)
      else staleByPage.set(page.id, [view])
    }
  }
  return {
    views,
    stale,
    recorded: views.length,
    sections: sections.map((section) => {
      const overlap: Record<SignoffRole, Set<string>> = { preparer: new Set(), reviewer: new Set() }
      if (staleByPage.size) {
        for (const id of section.pageIds) {
          for (const view of staleByPage.get(id) ?? []) overlap[view.record.role].add(view.record.id)
        }
      }
      const preparer = latest.get(`preparer\n${section.key}`)
      const reviewer = latest.get(`reviewer\n${section.key}`)
      return {
        ...section,
        ...(preparer ? { preparer } : {}),
        ...(reviewer ? { reviewer } : {}),
        staleOverlap: { preparer: [...overlap.preparer].sort(), reviewer: [...overlap.reviewer].sort() }
      }
    })
  }
}

export function signoffRoleLabel(role: SignoffRole): string {
  return role === 'preparer' ? 'Preparer' : 'Reviewer'
}

export function signoffStateLabel(state: SignoffState): string {
  return state === 'current' ? 'Current'
    : state === 'evidence-changed' ? 'Page evidence changed after sign-off'
      : state === 'section-changed' ? 'Section pages changed after sign-off'
        : 'Superseded by a later sign-off'
}

export interface SignSectionInput {
  sectionKey: string
  role: string
  initials: string
  /** Sign-off date as YYYY-MM-DD. */
  date: string
  /** The section token the person reviewed (`SignoffSection.token`). */
  seenToken: string | null
  /**
   * Earlier same-role sign-offs that no longer match and cover any of these
   * pages. The person must name exactly these to replace them; they are kept
   * and marked superseded, never moved or erased.
   */
  supersedes?: string[]
  /** Local calendar date at the keyboard. Injectable for tests. */
  today?: string
}

/**
 * Record one human sign-off on one live section.
 *
 * Retry-safe: the identical sign-off again changes nothing. A second, different
 * sign-off in the same role on the same unchanged section is refused; records
 * are immutable. Signing a section whose pages or evidence changed after an
 * earlier sign-off requires naming that earlier sign-off explicitly.
 */
export function signSection(
  session: Session, input: SignSectionInput
): { session: Session; id: string; unchanged?: true } | { error: string } {
  // The same signal every other attribution uses. Initials cannot override it.
  if (session.activeRun) {
    return { error: 'An AI run is attached to this binder. Only a person can sign off a section; nothing was recorded.' }
  }
  if (!(SIGNOFF_ROLES as readonly string[]).includes(input.role)) return { error: 'Choose Preparer or Reviewer.' }
  const role = input.role as SignoffRole
  const initials = typeof input.initials === 'string' ? input.initials.trim() : ''
  if (!SIGNOFF_INITIALS_PATTERN.test(initials)) {
    return { error: 'Enter your initials (letters, up to 12 characters).' }
  }
  const date = typeof input.date === 'string' ? input.date.trim() : ''
  if (!validSignoffDate(date)) return { error: 'Enter the sign-off date as YYYY-MM-DD.' }
  const today = input.today ?? localCalendarDate()
  if (date > today) return { error: 'A sign-off date cannot be in the future.' }

  const sections = signoffSections(session)
  const section = sections.find((candidate) => candidate.key === input.sectionKey)
  if (!section) return { error: 'That section is no longer in this binder. Nothing was recorded.' }
  if (section.ambiguous) {
    return { error: `Another bookmark covers exactly the same pages as ${section.title}. Remove the duplicate before signing.` }
  }
  if (!section.evidence || !section.token) {
    return { error: `${section.title} has a page without recorded source evidence, so a sign-off cannot be bound to it.` }
  }
  if (input.seenToken !== section.token) {
    return { error: `${section.title} changed after you opened it. Review the section again; nothing was recorded.` }
  }

  const views = evaluate(session, sections)
  const existing = [...views].reverse().find((view) =>
    view.record.role === role && view.state === 'current' && view.sectionKey === section.key)
  if (existing) {
    if (existing.record.initials === initials && existing.record.date === date) {
      return { session, id: existing.record.id, unchanged: true }
    }
    return { error: `${section.title} already has a current ${role} sign-off by ${existing.record.initials} dated ${existing.record.date}. A sign-off cannot be replaced here.` }
  }

  const pages = new Set(section.pageIds)
  const required = views.filter((view) => view.record.role === role &&
    (view.state === 'evidence-changed' || view.state === 'section-changed') &&
    view.record.pages.some((page) => pages.has(page.id))).map((view) => view.record.id).sort()
  const named = [...new Set(input.supersedes ?? [])].sort()
  if (JSON.stringify(required) !== JSON.stringify(named)) {
    return {
      error: required.length
        ? `Earlier ${role} sign-off ${required.join(', ')} covered these pages before they changed. Review it and confirm it is replaced; nothing was recorded.`
        : 'Only an earlier sign-off whose section changed can be replaced. Nothing was recorded.'
    }
  }

  // Refuse here, before any commit, anything a save or reopen would refuse.
  // Otherwise the signature would sit in the live binder and then stop the
  // next Save (toSaved) or make the saved file unreadable.
  const records = session.sectionSignoffs ?? []
  if (records.length >= SIGNOFF_RECORDS_MAX) {
    return { error: `This binder already holds the maximum of ${SIGNOFF_RECORDS_MAX} section sign-offs. Nothing was recorded.` }
  }
  if (named.length > SIGNOFF_SUPERSEDES_MAX) {
    return { error: `One sign-off can replace at most ${SIGNOFF_SUPERSEDES_MAX} earlier sign-offs; this one would replace ${named.length}. Nothing was recorded.` }
  }
  const seq = session.seq + 1
  const id = `so_${seq}`
  if (!Number.isSafeInteger(seq) || seq < 1 || !SIGNOFF_ID_PATTERN.test(id)) {
    return { error: 'This binder has no sign-off ID left that a saved binder can carry. Nothing was recorded.' }
  }
  const record: SectionSignoff = {
    id,
    role,
    initials,
    date,
    at: new Date().toISOString(),
    actor: 'human',
    title: section.title,
    pages: section.evidence.map((page) => ({ ...page })),
    ...(named.length ? { supersedes: named } : {})
  }
  const next = [...records, record]
  if (!sectionSignoffsSchema.safeParse(next).success) {
    return { error: 'This sign-off could not be saved with the binder, so nothing was recorded.' }
  }
  return { session: { ...session, seq, sectionSignoffs: next }, id }
}

export type SignoffCommitOutcome =
  | { ok: true; committed: boolean; message: string }
  | { ok: false; error: string }

/**
 * The commit boundary for a person's sign-off, the same compare-and-set the
 * footing decision uses: decide once from the session held now, then write only
 * if that session is still the one in the store.
 */
export function commitHumanSectionSignoff(
  store: { read: () => Session; commit: (base: Session, next: Session) => boolean },
  input: SignSectionInput
): SignoffCommitOutcome {
  const base = store.read()
  const result = signSection(base, input)
  if ('error' in result) return { ok: false, error: result.error }
  if (result.unchanged) return { ok: true, committed: false, message: 'This section already has that sign-off.' }
  if (!store.commit(base, result.session)) {
    return { ok: false, error: 'The binder changed while the sign-off was being saved, so nothing was recorded. Review the section and sign again.' }
  }
  const record = result.session.sectionSignoffs!.at(-1)!
  return {
    ok: true,
    committed: true,
    message: `${signoffRoleLabel(record.role)} sign-off recorded on ${record.title} by ${record.initials} dated ${record.date}.`
  }
}

/**
 * A live agent update must carry the person's sign-offs through unchanged.
 * Returns a refusal message when it would add, change or remove one.
 */
export function liveSignoffChange(current: Session, pushed: unknown): string | undefined {
  const incoming = pushed && typeof pushed === 'object'
    ? (pushed as { sectionSignoffs?: unknown }).sectionSignoffs : undefined
  if (incoming !== undefined && !Array.isArray(incoming)) {
    return 'The agent update carried damaged section sign-offs. It was refused; nothing was applied.'
  }
  if (canonicalSignoffs(current.sectionSignoffs) !== canonicalSignoffs(incoming)) {
    return 'An agent cannot add, change or remove a section sign-off. The update was refused; nothing was applied.'
  }
  return undefined
}
