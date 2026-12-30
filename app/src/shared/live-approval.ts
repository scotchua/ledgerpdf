/**
 * What a person is asked to approve when an agent wants to change the open binder.
 *
 * The words come from comparing the binder on screen with the exact binder the
 * agent handed over. Nothing the agent says about its own change is used as the
 * description: an agent that called a deletion "tidy up" would still be shown as
 * deleting pages. A part of the binder this file has no words for is named as
 * changed rather than left out, so a new field can never slip past unseen.
 */
import type {
  BinderPage, JournalEntry, Link, Mark, Session, Shape, SourceDoc, Tape, UserBookmark
} from '../renderer/src/session'

import { isPageCrop, marginsFromCrop, sameCrop, type PageCrop } from './page-crop'

/** 'direct' applies agent changes at once. 'ask' holds each one for a person. */
export type AgentWriteMode = 'direct' | 'ask'

/**
 * No saved choice means 'direct': that is what turning on live access has always
 * meant, and live access is already off at every launch. A saved value this
 * version does not recognize means 'ask', because a damaged safety setting must
 * not loosen.
 */
export function normalizeAgentWriteMode(value: unknown): AgentWriteMode {
  return value === undefined || value === 'direct' ? 'direct' : 'ask'
}

export interface LiveChangePage {
  id: string
  /** 1-based position: in the changed binder, or in the current one for a deleted page. */
  number: number
}

export interface LiveChangeDescription {
  lines: string[]
  pages: LiveChangePage[]
}

/** One waiting action as the window sees it. The agent's binder itself stays in main. */
export interface LiveApprovalItem extends LiveChangeDescription {
  id: string
  agent: string
  requestedAt: number
  expiresAt: number
}

export interface LiveApprovalView {
  /** The only action that can be decided now: the oldest one waiting. */
  current: LiveApprovalItem | null
  waiting: number
  /** Why the last action left without a decision, in words for the person. */
  notice?: string
}

/** The change was sent and no answer came back. Saying it failed would be a guess. */
export const LIVE_PUSH_UNCONFIRMED =
  'The binder window did not answer in time, so this change may or may not have been applied. ' +
  'Read the binder again before retrying, so the change is not made twice.'

const MAX_LINES = 200

/** Agent text sits beside an Approve button, so it cannot break or reorder its line. */
export function plainText(value: unknown, max = 140): string {
  if (typeof value !== 'string') return ''
  const flat = value
    .replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, ' ')
    .replace(/[\u061c\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
  return flat.length > max ? `${flat.slice(0, max - 1)}…` : flat
}

const quoted = (value: unknown, max?: number): string => `"${plainText(value, max)}"`

/** Turning a page twice and turning it once can differ in the last digits of a position. */
const TURN_ROUNDING = 1e-9

/** A missing key and an undefined one are the same thing once a session has crossed JSON. */
export function sameValue(a: unknown, b: unknown, rounding = 0): boolean {
  if (a === b || (a !== a && b !== b)) return true
  if (rounding && typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) <= rounding
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => sameValue(item, b[i], rounding))
  }
  const left = a as Record<string, unknown>
  const right = b as Record<string, unknown>
  for (const key of new Set([...Object.keys(left), ...Object.keys(right)])) {
    if (!sameValue(left[key], right[key], rounding)) return false
  }
  return true
}

const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : [])
const table = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
/** One spelling per value: key order and undefined keys do not count, and positions are rounded. */
const canonical = (value: unknown): string => JSON.stringify(value, (_key, part: unknown) => {
  if (typeof part === 'number') return Number(part.toFixed(8))
  return part && typeof part === 'object' && !Array.isArray(part)
    ? Object.fromEntries(Object.entries(part).sort(([x], [y]) => (x < y ? -1 : x > y ? 1 : 0))) : part
})
const plural = (n: number, one: string): string => `${n} ${one}${n === 1 ? '' : 's'}`
const money = (value: unknown): string =>
  Number(value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 6 })

const MARK_WORDS: Record<string, string> = {
  tick: 'tick mark', cross: 'cross mark', note: 'note mark', conn: 'connector mark',
  date: 'date stamp', graphic: 'graphic stamp mark'
}
const SHAPE_WORDS: Record<string, string> = {
  rect: 'rectangle', ellipse: 'ellipse', line: 'line', arrow: 'arrow', highlight: 'highlight', textbox: 'text box'
}
/** Top-level parts that need only one plain sentence. */
const PART_WORDS: Record<string, string> = {
  stamps: 'Change the custom stamp list',
  originals: 'Change which files are protected as originals',
  originalPaths: 'Change where the protected originals are',
  graphicAssets: 'Change the graphic stamp library',
  statusDefs: 'Change the page status choices',
  statusParts: 'Change how page statuses are drawn',
  numbering: 'Change page numbering',
  handoff: 'Change the compilation handoff record',
  cover: 'Change the cover memo record',
  formatVersion: 'Change the binder format version'
}
/** Parts described item by item below. Everything else falls through to PART_WORDS or a generic line. */
const DESCRIBED = new Set<string>([
  'pages', 'marks', 'tapes', 'shapes', 'graphicStamps', 'links', 'bookmarks', 'footingExceptions',
  'sources', 'statuses', 'titles', 'bookmarkPages', 'legend', 'reviewer', 'calculatorMemoryCents',
  'journal', 'seq', 'sectionSignoffs',
  // Never applied: the window drops it before the change lands (endRun).
  'activeRun'
])

/** What a shortened list is a list of. */
const ITEM_WORDS: Partial<Record<keyof Session, string>> = {
  marks: 'marks', tapes: 'calculator tapes', shapes: 'shapes', graphicStamps: 'graphic stamp designs',
  links: 'links', bookmarks: 'bookmarks', footingExceptions: 'footing exceptions', sources: 'source files',
  statuses: 'page statuses', titles: 'bookmark names', bookmarkPages: 'bookmark pages', legend: 'the legend'
}
/** Lists whose items carry an id. */
const ID_LISTS = ['pages', 'sources', 'marks', 'tapes', 'shapes', 'links', 'bookmarks',
  'footingExceptions', 'sectionSignoffs', 'statusDefs', 'journal']
const isTable = (value: unknown): boolean => !!value && typeof value === 'object' && !Array.isArray(value)
const listOf = (value: unknown, good: (item: Record<string, unknown>) => boolean): boolean =>
  Array.isArray(value) && value.every((item) => isTable(item) && good(item as Record<string, unknown>))

export const DAMAGED_CHANGE = 'The agent sent a damaged binder. It was refused.'

/**
 * Whether a binder holds something this file could not compare or describe. Such a change is
 * refused whole: a warning about data nobody can read would not help the person decide.
 */
export function isDamagedBinder(value: unknown): boolean {
  if (!isTable(value)) return true
  const session = value as Record<string, unknown>
  if (!Array.isArray(session.pages) || !Array.isArray(session.sources)) return true
  for (const key of ID_LISTS) {
    if (session[key] !== undefined && !listOf(session[key], (item) => typeof item.id === 'string')) return true
  }
  // Stamp designs go by their label.
  if (session.graphicStamps !== undefined && !listOf(session.graphicStamps, (item) => typeof item.label === 'string')) return true
  const pages = session.pages as Array<{ id: string; rotate?: unknown; crop?: unknown }>
  if (new Set(pages.map((page) => page.id)).size !== pages.length) return true
  if (pages.some((page) => page.rotate !== undefined && !Number.isFinite(page.rotate))) return true
  if (pages.some((page) => page.crop !== undefined && !isPageCrop(page.crop))) return true
  for (const key of ['statuses', 'titles', 'bookmarkPages', 'legend']) {
    if (session[key] !== undefined && !isTable(session[key])) return true
  }
  if (!Object.values(table(session.statuses)).every(isTable)) return true
  if (!list<Record<string, unknown>>(session.tapes).every((tape) =>
    listOf(tape.entries, (entry) => typeof entry.op === 'string' && Number.isFinite(entry.value)))) return true
  return !list<Record<string, unknown>>(session.footingExceptions).every((item) =>
    listOf(item.followUps, () => true) &&
    (item.proposals === undefined || listOf(item.proposals, () => true)) &&
    (item.disposition === undefined || isTable(item.disposition)) &&
    (item.removedPage === undefined || isTable(item.removedPage)))
}

/** The app's own page actions, so the effects of a turn, a crop or a deletion can be told from other changes. */
export interface PageActions {
  rotatePages: (session: Session, ids: string[], degrees: number) => Session
  deletePages: (session: Session, ids: string[]) => Session
  cropPages: (session: Session, changes: Array<{ id: string; crop?: PageCrop }>) => { session: Session } | { error: string }
}

const byAgent = (item: unknown): boolean => (item as { by?: unknown } | null)?.by === 'agent'
const NOT_AGENT = ' (not labelled as agent work)'
const NOW_AGENT = ' (now labelled as agent work)'
const NO_LONGER_AGENT = ' (no longer labelled as agent work)'

/**
 * `actions` come from session.ts. They are handed in because the agent server loads this file too,
 * and importing session.ts from here changes that server's load order and stops it starting.
 */
export function describeLiveChange(before: Session, after: Session, actions: PageActions): LiveChangeDescription {
  if (isDamagedBinder(after)) throw new Error(DAMAGED_CHANGE)
  if (isDamagedBinder(before)) {
    throw new Error('The open binder holds damaged data, so this change could not be checked. It was not applied.')
  }
  // Kept apart by subject, so a long list of one kind can never push another off the card.
  const groups: Array<{ name: string; warnings: string[]; lines: string[] }> = []
  let lines: string[] = []
  let warnings: string[] = []
  const group = (name: string): void => {
    lines = []
    warnings = []
    groups.push({ name, warnings, lines })
  }
  const touched = new Map<string, number>()
  const beforePages = list<BinderPage>(before.pages)
  const afterPages = list<BinderPage>(after.pages)
  const oldNumber = new Map(beforePages.map((page, i) => [page.id, i + 1]))
  const newNumber = new Map(afterPages.map((page, i) => [page.id, i + 1]))
  const at = (id: unknown): string => {
    const number = typeof id === 'string' ? newNumber.get(id) ?? oldNumber.get(id) : undefined
    if (number === undefined) return 'a page that is not in this binder'
    touched.set(id as string, number)
    return newNumber.has(id as string) ? `page ${number}` : `deleted page ${number}`
  }
  const numbers = (pages: BinderPage[], from: Map<string, number>): string => {
    const found = pages.map((page) => {
      const number = from.get(page.id) ?? 0
      touched.set(page.id, number)
      return number
    }).sort((x, y) => x - y)
    const runs: string[] = []
    for (let i = 0; i < found.length; i++) {
      const start = found[i]
      while (found[i + 1] === found[i] + 1) i++
      runs.push(start === found[i] ? String(start) : `${start}-${found[i]}`)
    }
    return `page${pages.length === 1 ? '' : 's'} ${runs.join(', ')}`
  }

  group('pages')
  // Pages first: these change the binder rather than annotate it.
  const sources = new Map([...list<SourceDoc>(before.sources), ...list<SourceDoc>(after.sources)]
    .map((source) => [source.id, source]))
  const removed = beforePages.filter((page) => !newNumber.has(page.id))
  if (removed.length) lines.push(`Delete ${numbers(removed, oldNumber)}`)
  const added = afterPages.filter((page) => !oldNumber.has(page.id))
  for (const sourceId of new Set(added.map((page) => page.source))) {
    const from = added.filter((page) => page.source === sourceId)
    lines.push(`Add ${plural(from.length, 'page')} from ${quoted(sources.get(sourceId)?.name ?? sourceId)} as ${numbers(from, newNumber)}`)
  }
  const oldOrder = beforePages.filter((page) => newNumber.has(page.id))
  const newOrder = afterPages.filter((page) => oldNumber.has(page.id))
  const moved = newOrder.filter((page, i) => page.id !== oldOrder[i]?.id)
  if (moved.length) {
    const moves = moved.slice(0, 8).map((page) => `page ${oldNumber.get(page.id)} becomes page ${newNumber.get(page.id)}`)
    for (const page of moved) touched.set(page.id, newNumber.get(page.id)!)
    lines.push(`Change the page order: ${moves.join(', ')}${moved.length > 8 ? `, and ${moved.length - 8} more` : ''}`)
  }
  const oldPage = new Map(beforePages.map((page) => [page.id, page]))
  const turns = new Map<number, BinderPage[]>()
  const crops = new Map<string, BinderPage[]>()
  const points = (value: number): string => String(Number(value.toFixed(1)))
  /** The hidden edges, measured on the page as it will be seen. */
  const cropped = (page: BinderPage): string => {
    if (!page.crop) return ''
    const m = marginsFromCrop(page.crop, { w: page.w ?? 612, h: page.h ?? 792 }, page.rotate)
    return `${points(m.left)} left, ${points(m.top)} top, ${points(m.right)} right, ${points(m.bottom)} bottom`
  }
  for (const page of afterPages) {
    const was = oldPage.get(page.id)
    if (!was ? page.crop : !sameCrop(was.crop, page.crop)) {
      const key = cropped(page)
      crops.set(key, [...(crops.get(key) ?? []), page])
    }
    if (!was || sameValue(was, page)) continue
    const degrees = ((((page.rotate ?? 0) - (was.rotate ?? 0)) % 360) + 360) % 360
    if (degrees) turns.set(degrees, [...(turns.get(degrees) ?? []), page])
    if (!sameValue({ ...was, rotate: 0, crop: undefined }, { ...page, rotate: 0, crop: undefined }) ||
        (!degrees && sameCrop(was.crop, page.crop))) {
      lines.push(`Change what ${at(page.id)} shows (its file, source page or size)`)
    }
  }
  for (const [degrees, pages] of turns) {
    lines.push(`Turn ${numbers(pages, newNumber)} ${degrees === 270 ? '90 degrees left' : `${degrees} degrees right`}`)
  }

  for (const [margins, pages] of crops) {
    lines.push(margins ? `Crop ${numbers(pages, newNumber)}, hiding these points: ${margins}`
      : `Remove the crop from ${numbers(pages, newNumber)}`)
  }

  // Turning or cropping a page carries its marks along. That is the turn or crop itself, not a change
  // to each mark, so items are compared with where it alone would have put them.
  let start = before
  for (const [degrees, pages] of turns) start = actions.rotatePages(start, pages.map((page) => page.id), degrees)
  if (crops.size) {
    const changes = [...crops.values()].flat().filter((page) => oldPage.has(page.id))
      .map((page) => ({ id: page.id, ...(page.crop ? { crop: page.crop } : {}) }))
    // A crop the app itself would refuse is left out, so each item it moved is listed on its own.
    const moved = actions.cropPages(start, changes)
    if ('session' in moved) start = moved.session
    else {
      // Work the same change deletes is listed on its own below.
      const staying = <T extends { id: string }>(items: T[] | undefined, now: { id: string }[] | undefined): T[] =>
        list<T>(items).filter((item) => list<{ id: string }>(now).some((other) => other.id === item.id))
      const hides = actions.cropPages({ ...start, marks: staying(start.marks, after.marks),
        tapes: staying(start.tapes, after.tapes), shapes: staying(start.shapes, after.shapes),
        links: staying(start.links, after.links) }, changes)
      if ('error' in hides) {
        warnings.push(`Hide work with a crop: ${hides.error.replace(/^Nothing was cropped\. /, '').replace(/ Crop less,.*$/, '')}`)
      }
    }
  }
  // Deleting a page likewise leaves its number and label on its exceptions, which stay in the binder.
  if (removed.length && before.footingExceptions) {
    const { footingExceptions } = actions.deletePages(before, removed.map((page) => page.id))
    const kept = list(footingExceptions).filter((item, i) => !sameValue(item, before.footingExceptions![i])).length
    if (kept) lines.push(`Keep ${plural(kept, 'footing exception record')} from the deleted page${removed.length === 1 ? '' : 's'}`)
    start = { ...start, footingExceptions }
  }

  /**
   * The one rule for agent labels: anything new or changed that does not clearly say it is agent
   * work is a warning. `inside` lets a kind that labels its parts answer for a change to them.
   */
  const items = <T extends { id: string }>(
    key: keyof Session, name: (item: T) => string, where: (item: T) => string,
    detail: (item: T) => string, agentLabel = true,
    inside: (prior: T | undefined, item: T) => { settled: boolean; text: string } = () => ({ settled: false, text: '' })
  ): void => {
    const was = list<T>(start[key])
    const now = list<T>(after[key])
    if (sameValue(was, now, TURN_ROUNDING)) return
    group(ITEM_WORDS[key] ?? 'items')
    // Paired one for one, so a second item under a used id is still a new item.
    const old = new Map<string, T[]>()
    for (const item of was) old.set(item.id, [...(old.get(item.id) ?? []), item])
    for (const item of now) {
      const prior = old.get(item.id)?.shift()
      if (prior && sameValue(prior, item, TURN_ROUNDING)) continue
      const parts = agentLabel ? inside(prior, item) : { settled: true, text: '' }
      const relabelled = agentLabel && prior !== undefined && byAgent(prior) !== byAgent(item)
      const own = relabelled ? (byAgent(item) ? NOW_AGENT : NO_LONGER_AGENT)
        : parts.settled || parts.text || byAgent(item) ? '' : NOT_AGENT
      const label = own + parts.text
      const to = `${name(item)}${where(item)}${detail(item)}`
      const from = prior && `${name(prior)}${where(prior)}${detail(prior)}`
      ;(label ? warnings : lines).push(`${from === undefined ? `Add ${to}`
        : from === to ? `Change the position or settings of ${from}` : `Change ${from} to ${to}`}${label}`)
    }
    for (const item of [...old.values()].flat()) lines.push(`Remove ${name(item)}${where(item)}${detail(item)}`)
    // A new order still counts: something differs, so say so.
    if (!lines.length && !warnings.length) lines.push(`Rearrange the binder's ${plainText(key)}`)
  }
  const on = (item: { page: string }): string => ` on ${at(item.page)}`
  const note = (value: unknown): string => (plainText(value) ? `: ${quoted(value)}` : '')
  const none = (): string => ''

  /**
   * Tape lines carry their own agent label, so a person's tape may gain labelled agent lines without
   * a warning. That is the only silent change to it. Lines have no id and are matched by content.
   */
  const tapeLines = (prior: Tape | undefined, item: Tape): { settled: boolean; text: string } => {
    const isAgent = (line: unknown): boolean => table(line).addedBy === 'agent'
    const count = (entries: unknown[]): Map<string, { agent: number; other: number }> => {
      const found = new Map<string, { agent: number; other: number }>()
      for (const line of entries) {
        const { addedBy, ...content } = table(line)
        // A label that is neither absent nor exactly 'agent' stays part of the content, so it never matches.
        const key = canonical(isAgent(line) || addedBy === undefined ? content : { ...content, addedBy })
        const tally = found.get(key) ?? { agent: 0, other: 0 }
        tally[isAgent(line) ? 'agent' : 'other'] += 1
        found.set(key, tally)
      }
      return found
    }
    const before = list<unknown>(prior?.entries)
    const now = list<unknown>(item.entries)
    const was = count(before)
    let lost = 0
    let gained = 0
    let unlabelled = 0
    for (const [key, tally] of count(now)) {
      const old = was.get(key) ?? { agent: 0, other: 0 }
      const stripped = Math.min(Math.max(0, tally.other - old.other), Math.max(0, old.agent - tally.agent))
      lost += stripped
      unlabelled += Math.max(0, tally.other - old.other) - stripped
      gained += Math.min(Math.max(0, tally.agent - old.agent), Math.max(0, old.other - tally.other))
    }
    // Every earlier line is still there, in order, and everything between them is labelled.
    let kept = 0
    const onlyAdded = now.every((line) => {
      if (kept < before.length && sameValue(before[kept], line, TURN_ROUNDING)) kept += 1
      else return isAgent(line)
      return true
    }) && kept === before.length
    return {
      settled: prior !== undefined && onlyAdded &&
        sameValue({ ...prior, entries: null }, { ...item, entries: null }, TURN_ROUNDING),
      text: (lost ? ` (${plural(lost, 'line')} no longer labelled as agent work)` : '') +
        (gained ? ` (${plural(gained, 'line')} now labelled as agent work)` : '') +
        (unlabelled ? ` (${plural(unlabelled, 'new or changed line')} not labelled as agent work)` : '')
    }
  }

  /**
   * An exception record labels itself, each follow-up, each proposal and its closing decision with
   * an actor. Only a person may close one, so any change to a closing decision warns. The app alone
   * writes the note a deleted page leaves, so a note it would not have written warns for any actor.
   */
  const exceptionParts = (prior: { id: string } | undefined, item: { id: string }): { settled: boolean; text: string } => {
    const split = (record: unknown): { own: Record<string, unknown>; added: unknown[][]; closing: unknown } => {
      const { followUps, proposals, disposition, ...own } = table(record)
      return { own, added: [list(followUps), list(proposals)], closing: disposition }
    }
    const isAgent = (part: unknown): boolean => table(part).actor === 'agent'
    const old = split(prior)
    const now = split(item)
    const expectedNote = prior ? old.own.removedPage : table(list(actions.deletePages(
      { ...before, footingExceptions: [{ ...item, removedPage: undefined }] } as unknown as Session,
      removed.map((page) => page.id)
    ).footingExceptions)[0]).removedPage
    const rewritten = old.added.some((parts, i) => parts.some((part, j) => !sameValue(part, now.added[i][j])))
    const forged = now.added.reduce((sum, parts, i) =>
      sum + parts.filter((part, j) => !sameValue(part, old.added[i][j]) && !isAgent(part)).length, 0)
    const text = (prior && isAgent(prior) !== isAgent(item) ? (isAgent(item) ? NOW_AGENT : NO_LONGER_AGENT)
      : !isAgent(item) && !sameValue(old.own, now.own) ? NOT_AGENT : '') +
      (sameValue(expectedNote, now.own.removedPage) ? '' : ' (its deleted page note is wrong or missing)') +
      (sameValue(old.closing, now.closing) ? '' : now.closing === undefined
        ? ' (its closing decision is removed)' : ' (its closing decision is not labelled as agent work)') +
      (rewritten ? ' (earlier entries in it are rewritten or removed)' : '') +
      (forged ? ` (${forged} new or changed ${forged === 1 ? 'entry' : 'entries'} not labelled as agent work)` : '')
    return { settled: text === '', text }
  }

  items<Mark>('marks', (mark) => mark.kind === 'text'
    ? `stamp ${quoted(mark.text, 40)}` : MARK_WORDS[mark.kind] ?? 'mark', on, (mark) => note(mark.note))
  items<Tape>('tapes', (tape) => `calculator tape${plainText(tape.title) ? ` ${quoted(tape.title, 60)}` : ''}`, on, (tape) => {
    const entries = list<Tape['entries'][number]>(tape.entries)
    const shown = entries.slice(0, 6).map((entry) => `${plainText(entry?.op, 2)} ${money(entry?.value)}`)
    return `: ${plural(entries.length, 'line')}${shown.length ? ` (${shown.join(', ')}${entries.length > 6 ? ', …' : ''})` : ''}`
  }, true, tapeLines)
  items<Shape>('shapes', (shape) => SHAPE_WORDS[shape.kind] ?? 'shape', on, (shape) => note(shape.text || shape.note))
  items<{ id: string }>('graphicStamps', () => 'a graphic stamp design', none, none, false)
  items<Link>('links', () => 'link', (link) => ` from ${at(link.page)} to ${at(link.target)}`, (link) => note(link.label))
  items<UserBookmark>('bookmarks', (bookmark) => `${bookmark.section ? 'section' : 'bookmark'} ${quoted(bookmark.title, 80)}`, on, none)
  items<{ id: string; page?: string }>('footingExceptions', () => 'a footing exception record',
    (item) => (item.page ? ` on ${at(item.page)}` : ''), none, true, exceptionParts)
  items<SourceDoc>('sources', (source) => `source file ${quoted(source.name)}`, none, none, false)

  const entries = (
    key: keyof Session, say: (name: string, was: unknown, now: unknown) => string,
    label: (was: unknown, now: unknown) => string = () => ''
  ): void => {
    const was = table(before[key])
    const now = table(after[key])
    group(ITEM_WORDS[key] ?? 'items')
    for (const name of new Set([...Object.keys(was), ...Object.keys(now)])) {
      if (sameValue(was[name], now[name])) continue
      const suffix = label(was[name], now[name])
      ;(suffix ? warnings : lines).push(`${say(name, was[name], now[name])}${suffix}`)
    }
  }
  entries('statuses', (page, was, now) => {
    if (now === undefined) return `Clear the status of ${at(page)}`
    const status = table(now).status
    const label = list<{ id: string; label: string }>(after.statusDefs).find((def) => def.id === status)?.label
    return `${was === undefined ? 'Set' : 'Change'} the status of ${at(page)} to ${quoted(label ?? status, 40)}`
  }, (was, now) => {
    if (now === undefined) return ''
    const agent = table(now).agent === true
    if (was === undefined || (table(was).agent === true) === agent) return agent ? '' : NOT_AGENT
    return agent ? NOW_AGENT : NO_LONGER_AGENT
  })
  entries('titles', (_key, was, now) => now === undefined
    ? `Remove the bookmark name ${quoted(was)}`
    : `Rename a bookmark${was === undefined ? '' : ` from ${quoted(was)}`} to ${quoted(now)}`)
  entries('bookmarkPages', (_key, _was, now) => now === undefined
    ? 'Return a bookmark to its original page' : `Point a bookmark at ${at(now)}`)
  entries('legend', (token, _was, now) => now === undefined
    ? `Remove the legend meaning of ${quoted(token, 40)}`
    : `Set the legend meaning of ${quoted(token, 40)} to ${quoted(now)}`)
  group('binder settings')
  if ((before.reviewer ?? '') !== (after.reviewer ?? '')) {
    lines.push(after.reviewer ? `Set the reviewer initials to ${quoted(after.reviewer, 40)}` : 'Clear the reviewer initials')
  }
  if (!sameValue(before.calculatorMemoryCents, after.calculatorMemoryCents)) {
    lines.push(typeof after.calculatorMemoryCents === 'number'
      ? `Set the calculator memory to ${money(after.calculatorMemoryCents / 100)}` : 'Clear the calculator memory')
  }

  group('the binder history')
  // Every action appends to the history. Only an ordinary agent entry goes unsaid.
  const oldJournal = list<JournalEntry>(before.journal)
  const newJournal = list<JournalEntry>(after.journal)
  if (oldJournal.some((entry, i) => !sameValue(entry, newJournal[i]))) {
    warnings.push('Rewrite or remove earlier entries in the binder history')
  }
  const fresh = newJournal.slice(oldJournal.length)
  for (const entry of fresh) {
    if (entry?.action === 'revert_run') lines.push(`Undo agent run ${quoted(entry.reverted, 40)}`)
    else if (entry?.by !== 'agent') warnings.push(`Add a history entry recorded as yours: ${quoted(entry?.what)}`)
    else if (entry.action === 'export_binder') lines.push(`Record an export in the binder history: ${quoted(entry.what)}`)
  }

  group('other binder data')
  // Agents cannot sign off, so a sign-off record is always in a person's name.
  if (!sameValue(before.sectionSignoffs, after.sectionSignoffs)) warnings.push(`Change section sign-offs${NOT_AGENT}`)
  const was = table(before)
  const now = table(after)
  for (const key of new Set([...Object.keys(was), ...Object.keys(now)])) {
    if (DESCRIBED.has(key) || sameValue(was[key], now[key])) continue
    lines.push(PART_WORDS[key] ?? `Change other binder data (${plainText(key, 40)})`)
  }
  if (typeof after.seq !== 'number' || after.seq < before.seq) warnings.push('Reset the numbering used for new items')
  if (!groups.some((g) => g.lines.length || g.warnings.length)) {
    lines.push(fresh.length
      ? `Add to the binder history: ${quoted(fresh[fresh.length - 1]?.what)}` : 'No visible change to the binder')
  }

  // Warnings are given room first. Ordinary lines share what is left.
  const total = (sizes: number[], each: number): number => sizes.reduce((sum, size) => sum + Math.min(size, each), 0)
  const share = (sizes: number[], room: number): number => {
    let each = room
    while (each > 0 && total(sizes, each) > room) each -= 1
    return each
  }
  const warningSizes = groups.map((g) => g.warnings.length)
  const perWarning = share(warningSizes, MAX_LINES)
  const perLine = share(groups.map((g) => g.lines.length), MAX_LINES - total(warningSizes, perWarning))
  const cut = (all: string[], each: number, what: string, subject: string): string[] => all.length > each
    ? [...all.slice(0, each), `And ${plural(all.length - each, what)} ${subject} not listed here`] : all

  return {
    lines: [
      ...groups.flatMap((g) => cut(g.warnings, perWarning, 'more warning', `about ${g.name}`)),
      ...groups.flatMap((g) => cut(g.lines, perLine, 'more change', `to ${g.name}`))
    ],
    pages: [...touched].map(([id, number]) => ({ id, number })).sort((x, y) => x.number - y.number)
  }
}
