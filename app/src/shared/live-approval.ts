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
  BinderPage, JournalEntry, Link, Mark, PageStatus, Session, Shape, SourceDoc, Tape, UserBookmark
} from '../renderer/src/session'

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

/** A missing key and an undefined one are the same thing once a session has crossed JSON. */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b || (a !== a && b !== b)) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => sameValue(item, b[i]))
  }
  const left = a as Record<string, unknown>
  const right = b as Record<string, unknown>
  for (const key of new Set([...Object.keys(left), ...Object.keys(right)])) {
    if (!sameValue(left[key], right[key])) return false
  }
  return true
}

const list = <T>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : [])
const table = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {}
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
  graphicAssets: 'Change the graphic stamp library',
  statusDefs: 'Change the page status choices',
  statusParts: 'Change how page statuses are drawn',
  numbering: 'Change page numbering',
  handoff: 'Change the compilation handoff record',
  cover: 'Change the cover memo record',
  sectionSignoffs: 'Change section sign-offs',
  formatVersion: 'Change the binder format version'
}
/** Parts described item by item below. Everything else falls through to PART_WORDS or a generic line. */
const DESCRIBED = new Set<string>([
  'pages', 'marks', 'tapes', 'shapes', 'graphicStamps', 'links', 'bookmarks', 'footingExceptions',
  'sources', 'statuses', 'titles', 'bookmarkPages', 'legend', 'reviewer', 'calculatorMemoryCents',
  'journal', 'seq',
  // Never applied: the window drops it before the change lands (endRun).
  'activeRun'
])

/** What a shortened list is a list of. */
const ITEM_WORDS: Partial<Record<keyof Session, string>> = {
  marks: 'marks', tapes: 'calculator tapes', shapes: 'shapes', graphicStamps: 'graphic stamp designs',
  links: 'links', bookmarks: 'bookmarks', footingExceptions: 'footing exceptions', sources: 'source files',
  statuses: 'page statuses', titles: 'bookmark names', bookmarkPages: 'bookmark pages', legend: 'the legend'
}
const byAgent = (item: unknown): boolean => (item as { by?: unknown } | null)?.by === 'agent'

export function describeLiveChange(before: Session, after: Session): LiveChangeDescription {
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
  for (const page of afterPages) {
    const was = oldPage.get(page.id)
    if (!was || sameValue(was, page)) continue
    const degrees = ((((page.rotate ?? 0) - (was.rotate ?? 0)) % 360) + 360) % 360
    if (degrees) turns.set(degrees, [...(turns.get(degrees) ?? []), page])
    if (!degrees || !sameValue({ ...was, rotate: 0 }, { ...page, rotate: 0 })) {
      lines.push(`Change what ${at(page.id)} shows (its file, source page or size)`)
    }
  }
  for (const [degrees, pages] of turns) {
    lines.push(`Turn ${numbers(pages, newNumber)} ${degrees === 270 ? '90 degrees left' : `${degrees} degrees right`}`)
  }

  const items = <T extends { id: string }>(
    key: keyof Session, name: (item: T) => string, where: (item: T) => string,
    detail: (item: T) => string, agentLabel = true, inside: (prior: T, item: T) => string = () => ''
  ): void => {
    const was = list<T>(before[key])
    const now = list<T>(after[key])
    if (sameValue(was, now)) return
    group(ITEM_WORDS[key] ?? 'items')
    const old = new Map(was.map((item) => [item.id, item]))
    const next = new Map(now.map((item) => [item.id, item]))
    for (const item of now) {
      const prior = old.get(item.id)
      if (!prior) {
        const unlabelled = agentLabel && !byAgent(item)
        ;(unlabelled ? warnings : lines)
          .push(`Add ${name(item)}${where(item)}${detail(item)}${unlabelled ? ' (not labelled as agent work)' : ''}`)
      } else if (!sameValue(prior, item)) {
        const from = `${name(prior)}${where(prior)}${detail(prior)}`
        const to = `${name(item)}${where(item)}${detail(item)}`
        const relabelled = agentLabel && byAgent(prior) !== byAgent(item)
        const label = (!relabelled ? '' : byAgent(item) ? ' (now labelled as agent work)' : ' (no longer labelled as agent work)') +
          inside(prior, item)
        ;(label ? warnings : lines)
          .push(`${from === to ? `Change the position or settings of ${from}` : `Change ${from} to ${to}`}${label}`)
      }
    }
    for (const item of was) if (!next.has(item.id)) lines.push(`Remove ${name(item)}${where(item)}${detail(item)}`)
    // Repeated ids or a new order still count: something differs, so say so.
    if (!lines.length && !warnings.length) lines.push(`Rearrange the binder's ${plainText(key)}`)
  }
  const on = (item: { page: string }): string => ` on ${at(item.page)}`
  const note = (value: unknown): string => (plainText(value) ? `: ${quoted(value)}` : '')
  const none = (): string => ''

  /** Tape lines carry their own agent label. Matched by content, since a line has no id. */
  const lineLabels = (prior: Tape, item: Tape): string => {
    const count = (tape: Tape): Map<string, { agent: number; other: number }> => {
      const found = new Map<string, { agent: number; other: number }>()
      for (const line of list<Tape['entries'][number]>(tape.entries)) {
        const key = JSON.stringify([line?.op, line?.value, line?.note ?? null, line?.source ?? null])
        const tally = found.get(key) ?? { agent: 0, other: 0 }
        tally[line?.addedBy === 'agent' ? 'agent' : 'other'] += 1
        found.set(key, tally)
      }
      return found
    }
    const was = count(prior)
    let lost = 0
    let gained = 0
    let unlabelled = 0
    for (const [key, now] of count(item)) {
      const old = was.get(key) ?? { agent: 0, other: 0 }
      const stripped = Math.min(Math.max(0, now.other - old.other), Math.max(0, old.agent - now.agent))
      lost += stripped
      unlabelled += Math.max(0, now.other - old.other) - stripped
      gained += Math.min(Math.max(0, now.agent - old.agent), Math.max(0, old.other - now.other))
    }
    return (lost ? ` (${plural(lost, 'line')} no longer labelled as agent work)` : '') +
      (gained ? ` (${plural(gained, 'line')} now labelled as agent work)` : '') +
      (unlabelled ? ` (${plural(unlabelled, 'new or changed line')} not labelled as agent work)` : '')
  }

  items<Mark>('marks', (mark) => mark.kind === 'text'
    ? `stamp ${quoted(mark.text, 40)}` : MARK_WORDS[mark.kind] ?? 'mark', on, (mark) => note(mark.note))
  items<Tape>('tapes', (tape) => `calculator tape${plainText(tape.title) ? ` ${quoted(tape.title, 60)}` : ''}`, on, (tape) => {
    const entries = list<Tape['entries'][number]>(tape.entries)
    const shown = entries.slice(0, 6).map((entry) => `${plainText(entry?.op, 2)} ${money(entry?.value)}`)
    return `: ${plural(entries.length, 'line')}${shown.length ? ` (${shown.join(', ')}${entries.length > 6 ? ', …' : ''})` : ''}`
  }, true, lineLabels)
  items<Shape>('shapes', (shape) => SHAPE_WORDS[shape.kind] ?? 'shape', on, (shape) => note(shape.text || shape.note))
  items<{ id: string }>('graphicStamps', () => 'a graphic stamp design', none, none, false)
  items<Link>('links', () => 'link', (link) => ` from ${at(link.page)} to ${at(link.target)}`, (link) => note(link.label))
  items<UserBookmark>('bookmarks', (bookmark) => `${bookmark.section ? 'section' : 'bookmark'} ${quoted(bookmark.title, 80)}`, on, none)
  items<{ id: string; page?: string }>('footingExceptions', () => 'a footing exception record',
    (item) => (item.page ? ` on ${at(item.page)}` : ''), none, false)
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
    const status = (now as Partial<PageStatus>).status
    const label = list<{ id: string; label: string }>(after.statusDefs).find((def) => def.id === status)?.label
    return `${was === undefined ? 'Set' : 'Change'} the status of ${at(page)} to ${quoted(label ?? status, 40)}`
  }, (was, now) => {
    if (now === undefined) return ''
    const agent = Boolean((now as Partial<PageStatus> | null)?.agent)
    if (was === undefined) return agent ? '' : ' (not labelled as agent work)'
    if (Boolean((was as Partial<PageStatus> | null)?.agent) === agent) return agent ? '' : ' (not labelled as agent work)'
    return agent ? ' (now labelled as agent work)' : ' (no longer labelled as agent work)'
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
