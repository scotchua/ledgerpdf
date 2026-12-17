import { z } from 'zod'

/**
 * The saved shape of a workpaper section sign-off (format 15).
 *
 * Kept free of session imports so the session model can validate it at save
 * and reopen without a module cycle. The rules here are mirrored exactly by
 * engine/workpaper_engine/session_store.py, which refuses to embed or recover
 * a payload that breaks them.
 *
 * Identity. A sign-off is bound to the exact ordered page IDs of the section a
 * person reviewed and to each page's evidence identity (source SHA-256 and
 * source page index). Page IDs and evidence identity survive save and reopen;
 * bookmark keys and titles do not (a reopened binder rebuilds its outline from
 * the PDF). `title` is a display snapshot only and is never used to match.
 */
export const SECTION_SIGNOFF_SESSION_VERSION = 15

export const SIGNOFF_ROLES = ['preparer', 'reviewer'] as const
export type SignoffRole = (typeof SIGNOFF_ROLES)[number]

/** ASCII initials such as "JD", "J.D." or "MK2". At most 12 characters. */
export const SIGNOFF_INITIALS_PATTERN = /^[A-Za-z](?:[A-Za-z0-9.' -]{0,10}[A-Za-z0-9.])?$/
/** Page IDs that can be carried in a sign-off byte-for-byte by both readers. */
export const SIGNOFF_PAGE_ID_PATTERN = /^[A-Za-z0-9_.:-]{1,128}$/
export const SIGNOFF_ID_PATTERN = /^so_[0-9]{1,16}$/
export const SIGNOFF_TITLE_MAX = 240
export const SIGNOFF_PAGES_MAX = 10000
/** Saved sign-off records per binder. A save or reopen refuses more. */
export const SIGNOFF_RECORDS_MAX = 10000
/** Earlier sign-offs one record can supersede. */
export const SIGNOFF_SUPERSEDES_MAX = 1000

/** A real proleptic Gregorian calendar date written as YYYY-MM-DD. */
export function validSignoffDate(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const match = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(value)
  if (!match) return false
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  if (year < 1 || month < 1 || month > 12) return false
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0)
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]!
  return day >= 1 && day <= days
}

const codePoints = (value: string): number => Array.from(value).length

export const signoffPageSchema = z.object({
  id: z.string().regex(SIGNOFF_PAGE_ID_PATTERN),
  fingerprint: z.string().regex(/^[a-f0-9]{64}$/),
  sourceIndex: z.number().int().min(0).max(Number.MAX_SAFE_INTEGER)
}).strict()

export type SignoffPage = z.infer<typeof signoffPageSchema>

export const sectionSignoffSchema = z.object({
  id: z.string().regex(SIGNOFF_ID_PATTERN),
  role: z.enum(SIGNOFF_ROLES),
  initials: z.string().regex(SIGNOFF_INITIALS_PATTERN),
  date: z.string().refine(validSignoffDate, 'invalid sign-off date'),
  at: z.iso.datetime(),
  // Only a person signs. There is no agent form of this record and no run.
  actor: z.literal('human'),
  title: z.string().refine((value) => codePoints(value) >= 1 && codePoints(value) <= SIGNOFF_TITLE_MAX,
    'invalid section title snapshot'),
  pages: z.array(signoffPageSchema).min(1).max(SIGNOFF_PAGES_MAX),
  supersedes: z.array(z.string().regex(SIGNOFF_ID_PATTERN)).min(1).max(SIGNOFF_SUPERSEDES_MAX).optional()
}).strict()

export type SectionSignoff = z.infer<typeof sectionSignoffSchema>

export const sectionSignoffsSchema = z.array(sectionSignoffSchema).max(SIGNOFF_RECORDS_MAX).superRefine((items, ctx) => {
  const seen = new Map<string, { index: number; role: SignoffRole }>()
  const supersededBy = new Map<string, string>()
  items.forEach((item, index) => {
    if (seen.has(item.id)) {
      ctx.addIssue({ code: 'custom', path: [index, 'id'], message: 'duplicate sign-off id' })
    }
    if (new Set(item.pages.map((page) => page.id)).size !== item.pages.length) {
      ctx.addIssue({ code: 'custom', path: [index, 'pages'], message: 'a page appears twice in one sign-off' })
    }
    const replaced = item.supersedes ?? []
    if (new Set(replaced).size !== replaced.length) {
      ctx.addIssue({ code: 'custom', path: [index, 'supersedes'], message: 'duplicate superseded sign-off' })
    }
    for (const id of replaced) {
      // Only an EARLIER sign-off in the same role can be superseded, and only once.
      const earlier = seen.get(id)
      if (!earlier || earlier.role !== item.role || supersededBy.has(id)) {
        ctx.addIssue({ code: 'custom', path: [index, 'supersedes'], message: 'invalid superseded sign-off' })
        continue
      }
      supersededBy.set(id, item.id)
    }
    seen.set(item.id, { index, role: item.role })
  })
})

/** Which records a format 15 reader needs. An empty list is not written. */
export function hasSectionSignoffs(value: unknown): boolean {
  return Array.isArray(value) && value.length > 0
}

/**
 * Key-order independent text of the saved records. Used to prove that a live
 * agent update carries the person's sign-offs through byte-for-byte.
 */
export function canonicalSignoffs(value: unknown): string {
  const stable = (input: unknown): unknown => {
    if (Array.isArray(input)) return input.map(stable)
    if (input && typeof input === 'object') {
      return Object.fromEntries(Object.keys(input as Record<string, unknown>).sort()
        .filter((key) => (input as Record<string, unknown>)[key] !== undefined)
        .map((key) => [key, stable((input as Record<string, unknown>)[key])]))
    }
    return input
  }
  return JSON.stringify(stable(Array.isArray(value) ? value : []))
}
