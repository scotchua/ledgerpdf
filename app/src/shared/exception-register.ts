import { z } from 'zod'

const actor = z.enum(['human', 'agent'])
const cell = z.string().max(32_767)
const followUp = z.object({ reason: cell.min(1), by: cell.min(1), at: z.iso.datetime(), actor }).strict()
const finding = z.object({
  id: cell.min(1), location: z.enum(['current', 'removed', 'unavailable']),
  pageNumber: z.number().int().positive().max(999_999_999_999_999).nullable(), pageLabel: cell.nullable(),
  detail: cell.min(1), created: z.iso.datetime(), actor, author: cell.nullable(),
  followUps: z.array(followUp).max(5_000)
}).strict()
const planSchema = z.object({ exceptions: z.array(finding).min(1).max(1_000) }).strict()
export type ExceptionRegister = z.infer<typeof planSchema>
export const registerDigest = z.string().regex(/^[a-f0-9]{64}$/)
const previewSchema = z.object({
  previewId: registerDigest, exceptionCount: z.number().int().positive().max(1_000),
  followUpCount: z.number().int().nonnegative().max(5_000)
})
export type RegisterPreview = z.infer<typeof previewSchema>

export function parseRegister(raw: unknown): ExceptionRegister {
  const parsed = planSchema.safeParse(raw)
  if (!parsed.success) throw new Error('The register needs 1–1,000 saved exceptions with valid recorded fields.')
  const plan = parsed.data
  if (plan.exceptions.reduce((n, row) => n + row.followUps.length, 0) > 5_000 ||
      new TextEncoder().encode(JSON.stringify(plan)).byteLength > 512 * 1024)
    throw new Error('This exception register exceeds the workbook export limits.')
  return plan
}

export function checkedRegisterPreview(raw: unknown, plan: ExceptionRegister): RegisterPreview {
  const result = previewSchema.safeParse(raw)
  if (!result.success || result.data.exceptionCount !== plan.exceptions.length ||
      result.data.followUpCount !== plan.exceptions.reduce((n, row) => n + row.followUps.length, 0))
    throw new Error('The prepared workbook does not match the exception register.')
  return result.data
}
