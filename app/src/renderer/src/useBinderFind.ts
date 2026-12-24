import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { BinderFindBatchRequest, BinderFindHit } from '../../shared/binder-find'
import { sourceOf, type Session } from './session'
export type { BinderFindHit } from '../../shared/binder-find'

type Batch = Pick<BinderFindBatchRequest, 'path' | 'sha256' | 'pages'>
type Plan = { key: string; batches: Batch[]; pageOrder: string[]; searchable: number; unsearchable: number; imageNeedsOcr: number }
export type BinderFindState = { key: string; hits: BinderFindHit[]; scanned: number;
  skipped: number; truncated: number; unlocatable: number; capped: boolean; searching: boolean; error: string;
  ocrErrors: Array<{ pageId: string; error: string }>; failedSources: number }

const MAX_RESULTS = 200
const BATCH_PAGES = 16
const empty = (key: string): BinderFindState => ({ key, hits: [], scanned: 0,
  skipped: 0, truncated: 0, unlocatable: 0, capped: false, searching: false, error: '', ocrErrors: [], failedSources: 0 })

export function binderFindHitKey(hit: BinderFindHit): string {
  return `${hit.pageId}:${hit.rect.join(',')}:${hit.source}:${hit.text}`
}

function validHit(value: unknown, pageIds: Set<string>): value is BinderFindHit {
  if (!value || typeof value !== 'object') return false
  const hit = value as Partial<BinderFindHit>
  return typeof hit.pageId === 'string' && pageIds.has(hit.pageId) &&
    typeof hit.text === 'string' && typeof hit.row === 'string' &&
    (hit.source === 'native' || hit.source === 'ocr' || hit.source === 'unverified') &&
    Array.isArray(hit.rect) && hit.rect.length === 4 &&
    hit.rect.every((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1) &&
    hit.rect[0] < hit.rect[2] && hit.rect[1] < hit.rect[3]
}

function makePlan(session: Session, binderPath: string | null, documentKey: string, ocr: boolean): Plan {
  const pageSources = session.pages.map((page) => {
    const source = sourceOf(session, page)
    return { pageId: page.id, sourceId: page.source, index: page.index, rotate: page.rotate, crop: page.crop,
      path: source?.path, sha256: source?.fingerprint?.sha256, kind: source?.kind }
  })
  const key = JSON.stringify({ binderPath, documentKey, pageSources, ocr })
  const batches: Batch[] = []
  const wanted = (page: (typeof pageSources)[number]): Batch['pages'][number] =>
    ({ pageId: page.pageId, index: page.index, rotate: page.rotate, ...(page.crop ? { crop: page.crop } : {}) })
  let unsearchable = 0
  let searchable = 0
  let imageNeedsOcr = 0
  for (const page of pageSources) {
    if (!page.path || !page.sha256 || (page.kind === 'image' && !ocr)) {
      unsearchable += 1
      if (page.kind === 'image' && page.path && page.sha256 && !ocr) imageNeedsOcr += 1
      continue
    }
    searchable += 1
    const last = batches[batches.length - 1]
    if (last && last.path === page.path && last.sha256 === page.sha256 && last.pages.length < BATCH_PAGES) {
      last.pages.push(wanted(page))
    } else {
      batches.push({ path: page.path, sha256: page.sha256, pages: [wanted(page)] })
    }
  }
  return { key, batches, pageOrder: pageSources.map((page) => page.pageId), searchable, unsearchable, imageNeedsOcr }
}

export function useBinderFind(session: Session, binderPath: string | null, documentKey: string,
  open: boolean, rawQuery: string, ocr: boolean): {
    state: BinderFindState; searchable: number; unsearchable: number; imageNeedsOcr: number;
    snapshotKey: string; stop: () => void
  } {
  const candidatePlan = useMemo(() => makePlan(session, binderPath, documentKey, ocr),
    [session.pages, session.sources, binderPath, documentKey, ocr])
  // A live status/mark refresh can replace arrays with equal page/source data.
  // Keep the search itself alive when its source snapshot is unchanged.
  const planRef = useRef(candidatePlan)
  if (planRef.current.key !== candidatePlan.key) planRef.current = candidatePlan
  const plan = planRef.current
  const query = rawQuery.trim()
  const key = `${plan.key}\u0000${query}\u0000${ocr}\u0000${open}`
  const [state, setState] = useState<BinderFindState>(() => empty(key))
  const generation = useRef(0)
  const currentKey = useRef(key)
  currentKey.current = key
  const stop = useCallback(() => {
    generation.current += 1
    setState((previous) => ({ ...previous, searching: false }))
  }, [])

  useEffect(() => {
    const run = ++generation.current
    setState({ ...empty(key), searching: open && !!query && plan.searchable > 0 })
    if (!open || !query || !plan.searchable) return
    const timer = window.setTimeout(() => {
      void (async () => {
        let count = 0
        let allHits: BinderFindHit[] = []
        const failed = new Set<string>()
        const sourceKey = (batch: Batch): string => `${batch.path}\u0000${batch.sha256}`
        const order = new Map(plan.pageOrder.map((pageId, index) => [pageId, index]))
        const isCurrent = (): boolean => generation.current === run && currentKey.current === key
        for (const batch of plan.batches) {
          if (!isCurrent()) return
          if (failed.has(sourceKey(batch))) continue
          try {
            const reply = await window.wpt.findBinderBatch({ ...batch, query, ocr, limit: MAX_RESULTS - count })
            if (import.meta.env.DEV) {
              const seam = (window as Window & { __WPT_DEV_FIND_DELAY?: { query: string; ms: number } }).__WPT_DEV_FIND_DELAY
              if (seam?.query === query && seam.ms > 0 && seam.ms <= 10000) {
                await new Promise((resolve) => window.setTimeout(resolve, seam.ms))
              }
            }
            if (!isCurrent()) return
            const allowed = new Set(batch.pages.map((page) => page.pageId))
            const seen = new Set(allHits.map(binderFindHitKey))
            const incoming = (Array.isArray(reply.hits) ? reply.hits : []).filter((hit) => validHit(hit, allowed))
              .filter((hit) => { const id = binderFindHitKey(hit); if (seen.has(id)) return false; seen.add(id); return true })
            count = Math.min(MAX_RESULTS, count + incoming.length)
            allHits = [...allHits, ...incoming].slice(0, MAX_RESULTS).sort((a, b) =>
              (order.get(a.pageId) ?? Infinity) - (order.get(b.pageId) ?? Infinity) ||
              a.rect[1] - b.rect[1] || a.rect[0] - b.rect[0])
            const capped = !!reply.capped || count >= MAX_RESULTS
            setState((previous) => ({ key, hits: allHits, scanned: previous.scanned + batch.pages.length,
              skipped: previous.skipped + (Number.isFinite(reply.skipped) ? reply.skipped : 0),
              truncated: previous.truncated + (Number.isFinite(reply.truncated) ? reply.truncated : 0),
              unlocatable: previous.unlocatable + (Number.isFinite(reply.unlocatable) ? reply.unlocatable! : 0),
              ocrErrors: [...previous.ocrErrors, ...(Array.isArray(reply.ocrErrors) ? reply.ocrErrors : [])],
              capped, searching: !capped && previous.scanned + batch.pages.length < plan.searchable,
              error: failed.size ? `${failed.size} source${failed.size === 1 ? '' : 's'} could not be read; partial results shown.` : '',
              failedSources: failed.size }))
            if (capped) return
          } catch {
            if (!isCurrent()) return
            failed.add(sourceKey(batch))
            const affected = new Set(plan.batches.filter((item) => sourceKey(item) === sourceKey(batch))
              .flatMap((item) => item.pages.map((page) => page.pageId)))
            allHits = allHits.filter((hit) => !affected.has(hit.pageId))
            count = allHits.length
            setState((previous) => ({ ...previous, hits: allHits, scanned: previous.scanned + batch.pages.length,
              failedSources: failed.size, searching: true,
              error: `${failed.size} source${failed.size === 1 ? '' : 's'} could not be read; partial results shown.` }))
          }
        }
        if (isCurrent()) setState((previous) => ({ ...previous, searching: false }))
      })()
    }, 180)
    return () => { ++generation.current; window.clearTimeout(timer) }
  }, [plan, key, open, query, ocr])

  return { state: state.key === key ? state : empty(key), searchable: plan.searchable,
    unsearchable: plan.unsearchable, imageNeedsOcr: plan.imageNeedsOcr, snapshotKey: plan.key, stop }
}
