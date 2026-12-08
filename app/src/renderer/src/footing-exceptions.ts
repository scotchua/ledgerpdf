import { z } from 'zod'
import type { Session } from './session'

const attributionSchema = z.object({
  actor: z.enum(['human', 'agent']),
  run: z.string().min(1).optional()
}).strict()

const followUpSchema = attributionSchema.extend({
  reason: z.string().trim().min(1),
  by: z.string().trim().min(1),
  at: z.iso.datetime()
}).strict()

/**
 * One explicit Resolve or Waive decision on a finding. Immutable once saved.
 * `disposition` is the human-confirmed outcome that closes a finding; an agent
 * can only leave a `proposals` entry, which never closes anything.
 */
export const dispositionSchema = attributionSchema.extend({
  decision: z.enum(['resolved', 'waived']),
  reason: z.string().trim().min(1),
  by: z.string().trim().min(1),
  at: z.iso.datetime()
}).strict()

export type Disposition = z.infer<typeof dispositionSchema>
export type FootingDecision = Disposition['decision']

export const footingExceptionSchema = attributionSchema.extend({
  id: z.string().min(1),
  page: z.string().min(1),
  removedPage: z.object({
    pageNumber: z.number().int().min(1).max(Number.MAX_SAFE_INTEGER),
    label: z.string().max(2048).refine((value) => Array.from(value).length <= 1024)
  }).strict().optional(),
  detail: z.string().trim().min(1),
  tapeId: z.string().min(1).optional(),
  markId: z.string().min(1).optional(),
  author: z.string().optional(),
  created: z.iso.datetime(),
  followUps: z.array(followUpSchema),
  disposition: dispositionSchema.optional(),
  // An empty list is not a record: the native writer refuses it too, so it is damaged here.
  proposals: z.array(dispositionSchema).min(1).optional()
}).strict()

export const footingExceptionsSchema = z.array(footingExceptionSchema).superRefine((items, ctx) => {
  const ids = new Set<string>()
  items.forEach((item, index) => {
    if (ids.has(item.id)) {
      ctx.addIssue({ code: 'custom', path: [index, 'id'], message: 'duplicate footing exception id' })
    }
    ids.add(item.id)
    const checkActor = (actor: 'human' | 'agent', run: string | undefined, path: (string | number)[]): void => {
      if ((actor === 'agent') !== Boolean(run)) {
        ctx.addIssue({ code: 'custom', path, message: 'agent attribution requires a run; human attribution cannot have one' })
      }
    }
    checkActor(item.actor, item.run, [index, 'actor'])
    item.followUps.forEach((followUp, followUpIndex) =>
      checkActor(followUp.actor, followUp.run, [index, 'followUps', followUpIndex, 'actor'])
    )
    if (item.disposition) {
      checkActor(item.disposition.actor, item.disposition.run, [index, 'disposition', 'actor'])
      // Only a person closes a finding. A file claiming an agent did is damaged.
      if (item.disposition.actor !== 'human') {
        ctx.addIssue({ code: 'custom', path: [index, 'disposition', 'actor'], message: 'a disposition must be a human decision' })
      }
    }
    item.proposals?.forEach((proposal, proposalIndex) => {
      checkActor(proposal.actor, proposal.run, [index, 'proposals', proposalIndex, 'actor'])
      if (proposal.actor !== 'agent') {
        ctx.addIssue({ code: 'custom', path: [index, 'proposals', proposalIndex, 'actor'], message: 'a proposal must be agent work' })
      }
    })
  })
})

export type FootingException = z.infer<typeof footingExceptionSchema>

/** A finding is open until a human saves a Resolve or Waive decision. */
export function isFootingOpen(item: FootingException): boolean {
  return !item.disposition
}

export function openFootingExceptions(session: Session): FootingException[] {
  return (session.footingExceptions ?? []).filter(isFootingOpen)
}

export function dispositionedFootingExceptions(session: Session): FootingException[] {
  return (session.footingExceptions ?? []).filter((item) => !isFootingOpen(item))
}

export function footingDecisionLabel(decision: FootingDecision): string {
  return decision === 'resolved' ? 'Resolved' : 'Waived'
}

function provenance(session: Session): { actor: 'human' | 'agent'; run?: string } {
  return session.activeRun ? { actor: 'agent', run: session.activeRun } : { actor: 'human' }
}

/** The exception is a saved finding, independent of its tape, mark and page status. */
export function recordFootingException(
  session: Session,
  input: { page: string; detail: string; tapeId?: string; markId?: string; author?: string }
): { session: Session; id: string } {
  if (!session.pages.some((page) => page.id === input.page)) throw new Error('unknown page id')
  if (!input.detail.trim()) throw new Error('footing exception detail is required')
  const seq = session.seq + 1
  const id = `fx_${seq}`
  const item: FootingException = {
    id,
    page: input.page,
    detail: input.detail.trim(),
    ...(input.tapeId ? { tapeId: input.tapeId } : {}),
    ...(input.markId ? { markId: input.markId } : {}),
    author: input.author ?? session.reviewer ?? '',
    created: new Date().toISOString(),
    ...provenance(session),
    followUps: []
  }
  return { session: { ...session, seq, footingExceptions: [...(session.footingExceptions ?? []), item] }, id }
}

/** A response documents work on one exception. It does not close the finding. */
export function followUpFootingException(
  session: Session, id: string, reason: string, by: string
): { session: Session } | { error: string } {
  const existing = session.footingExceptions?.find((item) => item.id === id)
  if (!existing) return { error: `unknown footing exception: ${id}` }
  if (existing.disposition) return { error: `${id} is already ${existing.disposition.decision}; its record is closed to new follow-ups` }
  if (!reason.trim()) return { error: 'follow-up reason is required' }
  if (!by.trim()) return { error: 'reviewer initials are required' }
  const followUp = {
    reason: reason.trim(), by: by.trim(), at: new Date().toISOString(), ...provenance(session)
  }
  return {
    session: {
      ...session,
      footingExceptions: (session.footingExceptions ?? []).map((item) =>
        item.id === id ? { ...item, followUps: [...item.followUps, followUp] } : item
      )
    }
  }
}

/**
 * Record an explicit Resolve or Waive decision on one finding.
 *
 * Only the decision is added. The detail, tape, mark, page anchor and every
 * follow-up stay exactly as recorded, so the original variance and its
 * evidence remain reviewable. A human decision closes the finding and is final.
 * Agent work is saved as a proposal and the finding stays open: whether a
 * variance is explained is a human judgment.
 *
 * Retry-safe: repeating the identical decision changes nothing. A different
 * decision on an already decided finding, or one made against a follow-up
 * history the reviewer has not seen (`seenFollowUps`, and `seenProposals` for
 * AI disposition proposals), is refused.
 */
export function dispositionFootingException(
  session: Session,
  id: string,
  input: { decision: string; reason: string; by: string; seenFollowUps?: number; seenProposals?: number }
): { session: Session; unchanged?: true } | { error: string } {
  const item = session.footingExceptions?.find((candidate) => candidate.id === id)
  if (!item) return { error: `unknown footing exception: ${id}` }
  if (input.decision !== 'resolved' && input.decision !== 'waived') {
    return { error: 'choose Resolve or Waive' }
  }
  const decision: FootingDecision = input.decision
  const reason = typeof input.reason === 'string' ? input.reason.trim() : ''
  const by = typeof input.by === 'string' ? input.by.trim() : ''
  if (!reason) return { error: 'a reason is required to resolve or waive a footing exception' }
  if (!by) return { error: 'reviewer initials are required' }
  const who = provenance(session)
  const same = (other: Disposition): boolean =>
    other.decision === decision && other.reason === reason && other.by === by
  if (who.actor === 'agent') {
    if (item.proposals?.some(same)) return { session, unchanged: true }
    if (item.disposition) {
      return { error: `${id} was already ${item.disposition.decision} by ${item.disposition.by}; an agent cannot change a human decision` }
    }
  } else if (item.disposition) {
    if (same(item.disposition)) return { session, unchanged: true }
    return { error: `${id} was already ${item.disposition.decision} by ${item.disposition.by} at ${item.disposition.at}; the conflicting decision was refused` }
  }
  if (input.seenFollowUps !== undefined && input.seenFollowUps !== item.followUps.length) {
    return { error: `${id} changed since it was opened (${item.followUps.length} follow-up(s) now recorded); review it again` }
  }
  const proposalCount = item.proposals?.length ?? 0
  if (input.seenProposals !== undefined && input.seenProposals !== proposalCount) {
    return { error: `${id} changed since it was opened (${proposalCount} AI proposal(s) now recorded); review it again` }
  }
  const entry: Disposition = { decision, reason, by, at: new Date().toISOString(), ...who }
  return {
    session: {
      ...session,
      footingExceptions: session.footingExceptions!.map((candidate) => candidate.id !== id ? candidate
        : who.actor === 'agent'
          ? { ...candidate, proposals: [...(candidate.proposals ?? []), entry] }
          : { ...candidate, disposition: entry })
    }
  }
}

export type HumanDecisionOutcome =
  | { ok: true; committed: boolean; message: string }
  | { ok: false; error: string }

/**
 * The commit boundary for a person's Resolve or Waive.
 *
 * The decision is computed once from the session the store holds now, then
 * written with a compare-and-set against that same session. Nothing is decided
 * inside a state updater, so success is reported only when the write really
 * landed; any refusal (a stale draft, a conflicting decision, or a session that
 * moved between the read and the write) leaves the finding open and untouched.
 */
export function commitHumanFootingDecision(
  store: { read: () => Session; commit: (base: Session, next: Session) => boolean },
  id: string,
  input: { decision: string; reason: string; by: string; seenFollowUps?: number; seenProposals?: number }
): HumanDecisionOutcome {
  const base = store.read()
  // A decision made here is a person's. With an AI run attached it would be saved as a proposal.
  if (base.activeRun) {
    return { ok: false, error: 'An AI run is attached to this binder, so a person cannot decide here yet. Nothing was recorded.' }
  }
  const result = dispositionFootingException(base, id, input)
  if ('error' in result) return { ok: false, error: result.error }
  if (result.unchanged) return { ok: true, committed: false, message: `Footing exception ${id} already has this decision.` }
  if (!store.commit(base, result.session)) {
    return { ok: false, error: `${id} changed while this decision was being saved, so nothing was recorded. Review it and decide again.` }
  }
  return {
    ok: true,
    committed: true,
    message: `Footing exception ${id} ${input.decision === 'resolved' ? 'resolved' : 'waived'}. The original finding is kept; review the cover before saving.`
  }
}

/** Every saved finding, open or dispositioned, including after page removal. */
export function footingExceptions(session: Session): FootingException[] {
  return session.footingExceptions ?? []
}

/**
 * Stable cover freshness key for the facts the printed summary actually uses:
 * open findings, plus a count of dispositioned ones. Disposition notes are
 * private and never part of it. Sessions without dispositions keep their
 * earlier key, so existing printed covers are not made stale.
 */
export function footingExceptionCoverSnapshot(session: Session): string {
  const findings = openFootingExceptions(session)
  const current = findings.filter((item) => !item.removedPage)
    .map((item) => ({ id: item.id, page: item.page, detail: item.detail, followUpCount: item.followUps.length }))
    .sort((a, b) => a.id.localeCompare(b.id))
  const removedCount = findings.length - current.length
  const dispositionedCount = dispositionedFootingExceptions(session).length
  return JSON.stringify(removedCount || dispositionedCount
    ? { current, ...(removedCount ? { removedCount } : {}), ...(dispositionedCount ? { dispositionedCount } : {}) }
    : current)
}

/**
 * Version 7 binder_foot left a structured journal entry immediately before its
 * tape and note. IDs were allocated in that order. Recover only an exact
 * journal/note pair with those IDs, checking the tape too when it survives,
 * so an ordinary note that copies the wording is never promoted.
 * Undoing an agent run removes the tape/note but retains this saved finding.
 */
export function migrateLegacyFootingExceptions(session: Session): Session {
  const items = [...(session.footingExceptions ?? [])]
  const knownMarks = new Set(items.map((item) => item.markId))
  const journalPattern = /^DID NOT foot (.*): (\d+) line\(s\) = (.+) against (.+) stated \(difference (.+)\)$/
  for (const entry of session.journal ?? []) {
    if (entry.action !== 'foot' || entry.by !== 'agent' || !entry.run) continue
    const sequence = /^je_(\d+)$/.exec(entry.id)
    const parts = journalPattern.exec(entry.what)
    if (!sequence || !parts) continue
    const base = Number(sequence[1])
    if (!Number.isSafeInteger(base)) continue
    const tapeId = `tp_${base + 1}`
    const markId = `mk_${base + 2}`
    if (knownMarks.has(markId)) continue
    const detail = `${parts[1]} — DOES NOT FOOT. The ${parts[2]} lines add to ${parts[3]}, ` +
      `the page states ${parts[4]}. Difference ${parts[5]}.`
    const mark = session.marks?.find((item) => item.id === markId)
    const tape = session.tapes?.find((item) => item.id === tapeId)
    if (!mark || mark.kind !== 'note' || mark.note !== detail || mark.by !== 'agent' ||
      mark.run !== entry.run || !mark.created || !Number.isFinite(Date.parse(mark.created)) ||
      (tape && (tape.page !== mark.page || tape.run !== entry.run))) continue
    if (!session.pages.some((page) => page.id === mark.page)) continue
    items.push({
      id: `fx_legacy_${base}`,
      page: mark.page,
      detail,
      ...(tape ? { tapeId } : {}),
      markId,
      author: mark.author ?? '',
      created: new Date(mark.created).toISOString(),
      actor: 'agent',
      run: entry.run,
      followUps: []
    })
    knownMarks.add(markId)
  }
  return items.length === (session.footingExceptions?.length ?? 0)
    ? session
    : { ...session, footingExceptions: items }
}
