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
  followUps: z.array(followUpSchema)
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
  })
})

export type FootingException = z.infer<typeof footingExceptionSchema>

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
  if (!session.footingExceptions?.some((item) => item.id === id)) return { error: `unknown footing exception: ${id}` }
  if (!reason.trim()) return { error: 'follow-up reason is required' }
  if (!by.trim()) return { error: 'reviewer initials are required' }
  const followUp = {
    reason: reason.trim(), by: by.trim(), at: new Date().toISOString(), ...provenance(session)
  }
  return {
    session: {
      ...session,
      footingExceptions: session.footingExceptions.map((item) =>
        item.id === id ? { ...item, followUps: [...item.followUps, followUp] } : item
      )
    }
  }
}

/** Findings remain open after the physical page is removed. */
export function footingExceptions(session: Session): FootingException[] {
  return session.footingExceptions ?? []
}

/** Stable cover freshness key for the facts the printed summary actually uses. */
export function footingExceptionCoverSnapshot(session: Session): string {
  const findings = footingExceptions(session)
  const current = findings.filter((item) => !item.removedPage)
    .map((item) => ({ id: item.id, page: item.page, detail: item.detail, followUpCount: item.followUps.length }))
    .sort((a, b) => a.id.localeCompare(b.id))
  const removedCount = findings.length - current.length
  return JSON.stringify(removedCount ? { current, removedCount } : current)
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
