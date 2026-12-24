import { z } from 'zod'
import { isPageCrop, type PageCrop } from './page-crop'

export interface IndexBookmark {
  title: string
  page: string
  children: IndexBookmark[]
}

const id = z.string().min(1).max(256)
const digest = z.string().regex(/^[0-9a-f]{64}$/i)
const page = z.object({
  id, source: id, index: z.number().int().min(0).max(1_000_000),
  rotate: z.number().int().refine(value => [0, 90, 180, 270].includes(value)),
  crop: z.custom<PageCrop>(isPageCrop).optional(),
  label: z.string().max(2048).optional()
}).strict()
const node = z.object({ title: z.string().min(1).max(1024), page: id, children: z.array(z.unknown()).max(500) }).strict()
const planSchema = z.object({
  pages: z.array(page).min(1).max(5_000), bookmarks: z.array(z.unknown()).max(500),
  source_fingerprints: z.record(id, z.object({ sha256: digest }).strict())
}).strict()

export interface BookmarkIndexPlan {
  pages: z.infer<typeof page>[]
  bookmarks: IndexBookmark[]
  source_fingerprints: Record<string, { sha256: string }>
}

/** Verify the wire payload before it reaches the engine. It contains no file paths. */
export function parseIndexPlan(raw: unknown): BookmarkIndexPlan {
  const parsed = planSchema.safeParse(raw)
  if (!parsed.success) throw Error('The binder cannot be represented within the printable index limits.')
  const plan = parsed.data
  if (plan.bookmarks.length === 0) throw Error('Add at least one bookmark to print a workpaper index.')
  let count = 0
  function walk(items: unknown[], depth: number): IndexBookmark[] {
    if (items.length && (depth > 12 || items.length > 500 - count)) throw Error('The index exceeds its bookmark limits.')
    return items.map(item => {
      if (++count > 500) throw Error('The index exceeds 500 rows.')
      const validated = node.safeParse(item)
      if (!validated.success) throw Error('A bookmark exceeds the printable index limits.')
      const next = validated.data
      return { title: next.title, page: next.page, children: walk(next.children, depth + 1) }
    })
  }
  return { ...plan, bookmarks: walk(plan.bookmarks, 0) }
}

const previewSchema = z.object({
  preview_id: z.string().regex(/^[0-9a-f]{64}$/), binder_page_count: z.number().int().min(1).max(5_000),
  outline_title: z.string().min(1).max(128),
  index_page_count: z.number().int().min(1).max(64),
  index_labels: z.array(z.string().min(1).max(256)).min(1).max(64),
  rows: z.array(z.object({
    depth: z.number().int().min(0).max(12), title: z.string().min(1).max(1024),
    page_number: z.number().int().min(1).max(5_000), page_label: z.string().max(2048),
    index_page: z.number().int().min(1).max(64)
  })).min(1).max(500)
})
export type BookmarkIndexPreview = z.infer<typeof previewSchema>

export function checkedIndexPreview(raw: unknown, plan: BookmarkIndexPlan): BookmarkIndexPreview {
  const result = previewSchema.parse(raw)
  const positions = new Map(plan.pages.map((entry, index) => [entry.id, index]))
  const usedLabels = new Set(plan.pages.map((p, i) => p.label ?? String(i + 1)))
  let row = 0
  let lastIndexPage = 0
  function check(items: IndexBookmark[], depth: number): boolean {
    return items.every(item => {
      const index = positions.get(item.page)
      const printed = result.rows[row++]
      if (index === undefined || !printed || printed.depth !== depth || printed.title !== item.title.trim() ||
          printed.page_number !== index + 1 || printed.page_label !== (plan.pages[index].label ?? String(index + 1)) ||
          printed.index_page < lastIndexPage || printed.index_page > lastIndexPage + 1) return false
      lastIndexPage = printed.index_page
      return check(item.children, depth + 1)
    })
  }
  if (result.binder_page_count !== plan.pages.length || result.index_page_count !== result.index_labels.length ||
      new Set(result.index_labels).size !== result.index_labels.length || result.index_labels.some(label => usedLabels.has(label)) ||
      plan.bookmarks.some(bookmark => bookmark.title.trim() === result.outline_title) ||
      !check(plan.bookmarks, 0) || row !== result.rows.length || lastIndexPage !== result.index_page_count)
    throw Error('The printable index preview does not match the current binder.')
  return result
}
