import { bookmarkSection, buildBookmarks, stripPageCount, type BookmarkNode, type Session } from './session'

/** A template describes explicit page groups in its source binder and portable title paths elsewhere. */
export interface RepaginationTemplate {
  version: 1
  id: string
  name: string
  originSourceSignature?: string
  sections: Array<{
    id: string
    path: string[]
    anchorKey: string
    anchorPageId: string
    pageIds: string[]
  }>
}

export type RepaginationIssue = {
  kind: 'missing-anchor' | 'ambiguous-path' | 'moved-anchor' | 'missing-page' | 'conflict' | 'unfiled' | 'invalid-mapping'
  severity: 'error' | 'warning'
  message: string
  sectionId?: string
  suggestedBookmarkKey?: string
  pageIds?: string[]
}

export interface RepaginationPreview {
  ok: boolean
  template: RepaginationTemplate
  mappings: Record<string, string>
  snapshot: string
  targetPageIds: string[]
  groups: Array<{ sectionId: string; bookmarkKey: string; matchedPath: string[]; pageIds: string[] }>
  unfiledPageIds: string[]
  moves: Array<{ pageId: string; oldPosition: number; newPosition: number; sourcePage: string;
    matchedSection: string; sectionId?: string }>
  issues: RepaginationIssue[]
}

type BookmarkPath = { key: string; page: string; path: string[] }

function paths(nodes: BookmarkNode[], parent: string[] = []): BookmarkPath[] {
  return nodes.flatMap((node) => {
    const path = [...parent, node.title.trim()]
    return [{ key: node.key, page: node.page, path }, ...paths(node.children, path)]
  })
}

function pathKey(path: string[]): string { return JSON.stringify(path) }

/** Only fingerprinted sources can establish same-binder identity across sessions. */
function sourceSignature(session: Session): string | undefined {
  if (!session.sources.length || session.sources.some((source) => !source.fingerprint?.sha256)) return undefined
  return JSON.stringify(session.sources.map((source) => [source.id, source.fingerprint!.sha256]).sort((a, b) => a[0].localeCompare(b[0])))
}

function structureSnapshot(session: Session): string {
  return JSON.stringify({
    pages: session.pages.map((page) => [page.id, page.source, page.index, page.rotate, ...(page.crop ? [page.crop] : [])]),
    bookmarks: paths(buildBookmarks(session, { pageCounts: false })).map((node) => [node.key, node.page, node.path]),
    sourceSignature: sourceSignature(session)
  })
}

/** Validate JSON from storage or agent/file interchange before use. */
export function parseRepaginationTemplate(raw: unknown): { template: RepaginationTemplate } | { error: string } {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return { error: 'Template must be an object.' }
  const value = raw as Record<string, unknown>
  const keys = Object.keys(value)
  if (keys.some((key) => !['version', 'id', 'name', 'originSourceSignature', 'sections'].includes(key))) return { error: 'Template has unsupported fields.' }
  if (value.version !== 1 || typeof value.id !== 'string' || !value.id.trim() ||
      typeof value.name !== 'string' || !value.name.trim() || value.name.length > 120 ||
      (value.originSourceSignature !== undefined && typeof value.originSourceSignature !== 'string') ||
      !Array.isArray(value.sections) || value.sections.length === 0 || value.sections.length > 100) {
    return { error: 'Template header or sections are invalid.' }
  }
  const ids = new Set<string>()
  const sections: RepaginationTemplate['sections'] = []
  for (const item of value.sections) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return { error: 'Template section is invalid.' }
    const section = item as Record<string, unknown>
    if (Object.keys(section).some((key) => !['id', 'path', 'anchorKey', 'anchorPageId', 'pageIds'].includes(key)) ||
        typeof section.id !== 'string' || !section.id.trim() || ids.has(section.id) ||
        typeof section.anchorKey !== 'string' || !section.anchorKey ||
        typeof section.anchorPageId !== 'string' || !section.anchorPageId ||
        !Array.isArray(section.path) || !section.path.length || section.path.length > 32 ||
        !section.path.every((part) => typeof part === 'string' && !!part.trim() && part.length <= 240) ||
        !Array.isArray(section.pageIds) || !section.pageIds.length || section.pageIds.length > 10000 ||
        !section.pageIds.every((id) => typeof id === 'string' && !!id) ||
        new Set(section.pageIds).size !== section.pageIds.length) return { error: 'Template section is invalid or duplicated.' }
    ids.add(section.id)
    sections.push({ id: section.id, path: [...section.path] as string[], anchorKey: section.anchorKey,
      anchorPageId: section.anchorPageId, pageIds: [...section.pageIds] as string[] })
  }
  return { template: { version: 1, id: value.id, name: value.name,
    ...(value.originSourceSignature ? { originSourceSignature: value.originSourceSignature as string } : {}), sections } }
}

/** Create from bookmarks selected by a user, in the exact order supplied. */
export function createRepaginationTemplate(session: Session, name: string, bookmarkKeys: string[]):
  { template: RepaginationTemplate } | { error: string } {
  if (!name.trim()) return { error: 'Name the template.' }
  if (name.trim().length > 120) return { error: 'Template name is too long.' }
  if (!bookmarkKeys.length) return { error: 'Choose at least one bookmark section.' }
  if (bookmarkKeys.length > 100) return { error: 'A template can contain at most 100 sections.' }
  if (new Set(bookmarkKeys).size !== bookmarkKeys.length) return { error: 'Choose each section once.' }
  const available = paths(buildBookmarks(session, { pageCounts: false }))
  const selected = bookmarkKeys.map((key) => available.find((node) => node.key === key))
  if (selected.some((node) => !node)) return { error: 'A selected bookmark is missing.' }
  const allPaths = available.map((node) => pathKey(node.path))
  const usedPages = new Set<string>()
  const sections: RepaginationTemplate['sections'] = []
  for (let i = 0; i < selected.length; i++) {
    const anchor = selected[i]!
    if (anchor.path.length > 32 || anchor.path.some((part) => !part || part.length > 240)) {
      return { error: `Bookmark path “${anchor.path.join(' / ')}” is too long for a reusable template.` }
    }
    if (allPaths.filter((path) => path === pathKey(anchor.path)).length !== 1) {
      return { error: `Bookmark path “${anchor.path.join(' / ')}” is ambiguous. Rename or map it explicitly.` }
    }
    const pageIds = bookmarkSection(session, anchor.key)
    if (!pageIds.length) return { error: `Bookmark “${anchor.path.join(' / ')}” has no live pages.` }
    if (pageIds.some((id) => usedPages.has(id))) return { error: 'Selected bookmark sections overlap. Choose nonoverlapping groups.' }
    pageIds.forEach((id) => usedPages.add(id))
    sections.push({ id: `section_${i + 1}`, path: anchor.path, anchorKey: anchor.key,
      anchorPageId: anchor.page, pageIds })
  }
  return { template: { version: 1, id: crypto.randomUUID(), name: name.trim(),
    ...(sourceSignature(session) ? { originSourceSignature: sourceSignature(session) } : {}), sections } }
}

/** Preview never mutates the session. Unfiled pages remain in their existing relative order. */
export function previewRepagination(session: Session, template: RepaginationTemplate,
  mappings: Record<string, string> = {}): RepaginationPreview {
  const snapshot = structureSnapshot(session)
  const issues: RepaginationIssue[] = []
  const all = paths(buildBookmarks(session, { pageCounts: false }))
  const byKey = new Map(all.map((node) => [node.key, node]))
  const byPath = new Map<string, BookmarkPath[]>()
  all.forEach((node) => byPath.set(pathKey(node.path), [...(byPath.get(pathKey(node.path)) ?? []), node]))
  const sameOrigin = !!template.originSourceSignature && template.originSourceSignature === sourceSignature(session)
  // An anchor move changes neighboring section boundaries too. Recompute ALL
  // groups from today's bookmarks once any selected anchor moved or was mapped.
  const useCapturedGroups = sameOrigin && Object.keys(mappings).length === 0 &&
    template.sections.every((section) => byKey.get(section.anchorKey)?.page === section.anchorPageId)
  const livePages = new Set(session.pages.map((page) => page.id))
  const usedPages = new Set<string>()
  const usedAnchors = new Set<string>()
  const groups: RepaginationPreview['groups'] = []
  for (const section of template.sections) {
    const mapped = Object.hasOwn(mappings, section.id) ? mappings[section.id] : undefined
    let anchor: BookmarkPath | undefined
    if (mapped) {
      anchor = byKey.get(mapped)
      if (!anchor) issues.push({ kind: 'invalid-mapping', severity: 'error', sectionId: section.id,
        message: `Mapped bookmark for ${section.path.join(' / ')} is missing.` })
    } else if (sameOrigin && byKey.get(section.anchorKey)?.page === section.anchorPageId) {
      anchor = byKey.get(section.anchorKey)
    } else {
      const matches = byPath.get(pathKey(section.path)) ?? []
      if (matches.length === 1) anchor = matches[0]
      else if (matches.length) {
        issues.push({ kind: 'ambiguous-path', severity: 'error', sectionId: section.id,
          message: `Multiple bookmarks match ${section.path.join(' / ')}. Map this section explicitly.` })
      } else {
        // A saved PDF can display page counts. An author can also type the
        // same suffix, so let the reviewer confirm it before moving pages.
        const canonical = pathKey(section.path.map(stripPageCount))
        const similar = all.filter((node) => pathKey(node.path.map(stripPageCount)) === canonical)
        const suggestion = similar.length === 1 ? similar[0] : undefined
        issues.push({ kind: 'missing-anchor', severity: 'error', sectionId: section.id,
          ...(suggestion ? { suggestedBookmarkKey: suggestion.key } : {}),
          message: suggestion
            ? `Confirm the page-count title “${suggestion.path.join(' / ')}” in the section mapping.`
            : `Bookmark ${section.path.join(' / ')} is missing. Map this section explicitly.` })
      }
    }
    if (!anchor) continue
    if (sameOrigin && anchor.key === section.anchorKey && anchor.page !== section.anchorPageId) {
      issues.push({ kind: 'moved-anchor', severity: 'warning', sectionId: section.id,
        message: `Bookmark ${anchor.path.join(' / ')} moved. This preview uses its current page section.` })
    }
    if (usedAnchors.has(anchor.key)) issues.push({ kind: 'conflict', severity: 'error', sectionId: section.id,
      message: `Bookmark ${anchor.path.join(' / ')} is assigned to more than one template section.` })
    usedAnchors.add(anchor.key)
    const pageIds = useCapturedGroups && anchor.key === section.anchorKey
      ? section.pageIds : bookmarkSection(session, anchor.key)
    const missing = pageIds.filter((id) => !livePages.has(id))
    if (missing.length) issues.push({ kind: 'missing-page', severity: 'error', sectionId: section.id,
      pageIds: missing, message: `${missing.length} page(s) from ${section.path.join(' / ')} are missing.` })
    const overlap = pageIds.filter((id) => usedPages.has(id))
    if (overlap.length) issues.push({ kind: 'conflict', severity: 'error', sectionId: section.id,
      pageIds: overlap, message: `${section.path.join(' / ')} overlaps another selected section.` })
    pageIds.forEach((id) => usedPages.add(id))
    groups.push({ sectionId: section.id, bookmarkKey: anchor.key, matchedPath: anchor.path, pageIds })
  }
  for (const key of Object.keys(mappings)) {
    if (!template.sections.some((section) => section.id === key)) issues.push({ kind: 'invalid-mapping', severity: 'error',
      message: `Unknown template section ${key} was mapped.` })
  }
  const unfiledPageIds = session.pages.map((page) => page.id).filter((id) => !usedPages.has(id))
  if (unfiledPageIds.length) issues.push({ kind: 'unfiled', severity: 'warning', pageIds: unfiledPageIds,
    message: `${unfiledPageIds.length} unfiled page(s) go to the end in their current order.` })
  const targetPageIds = [...groups.flatMap((group) => group.pageIds).filter((id) => livePages.has(id)), ...unfiledPageIds]
  const ok = !issues.some((issue) => issue.severity === 'error') &&
    targetPageIds.length === session.pages.length && new Set(targetPageIds).size === session.pages.length
  if (!ok && !issues.some((issue) => issue.severity === 'error')) issues.push({ kind: 'conflict', severity: 'error',
    message: 'The proposed order does not contain each page exactly once.' })
  const sectionOf = new Map(groups.flatMap((group) => group.pageIds.map((id) => [id, group.sectionId] as const)))
  const sectionName = new Map(groups.map((group) => [group.sectionId, group.matchedPath.join(' / ')]))
  const oldPosition = new Map(session.pages.map((page, index) => [page.id, index + 1]))
  const pagesById = new Map(session.pages.map((page) => [page.id, page]))
  const sourceName = new Map(session.sources.map((source) => [source.id, source.name]))
  const moves = targetPageIds.map((pageId, index) => {
    const page = pagesById.get(pageId)!
    const sectionId = sectionOf.get(pageId)
    return { pageId, oldPosition: oldPosition.get(pageId) ?? 0, newPosition: index + 1,
      sourcePage: `${sourceName.get(page.source) ?? 'Unknown source'} · source p.${page.index + 1}`,
      matchedSection: sectionId ? sectionName.get(sectionId)! : 'Unfiled',
      ...(sectionId ? { sectionId } : {}) }
  })
  return { ok, template, mappings: { ...mappings }, snapshot, targetPageIds, groups, unfiledPageIds, moves, issues }
}

export function repaginationPreviewIsStale(session: Session, preview: RepaginationPreview): boolean {
  return preview.snapshot !== structureSnapshot(session)
}

/** Apply only the exact previewed structural state; App records this as one undo step. */
export function applyRepagination(session: Session, preview: RepaginationPreview): { session: Session } | { error: string } {
  if (repaginationPreviewIsStale(session, preview)) return { error: 'The binder changed after preview. Preview again before applying.' }
  const checked = parseRepaginationTemplate(preview.template)
  if ('error' in checked) return checked
  const fresh = previewRepagination(session, checked.template, preview.mappings)
  if (!fresh.ok || !preview.ok || JSON.stringify(fresh.targetPageIds) !== JSON.stringify(preview.targetPageIds)) {
    return { error: 'The preview no longer resolves to one safe page order. Preview again.' }
  }
  const byId = new Map(session.pages.map((page) => [page.id, page]))
  return { session: { ...session, pages: fresh.targetPageIds.map((id) => byId.get(id)!) } }
}
