/** Portable local palette of text stamps and their meanings. No binder marks. */

import {
  STAMP_MAX_LEN,
  markToken,
  normalizeStamp,
  type Session
} from '../renderer/src/session'

export const STAMP_LIBRARY_FORMAT = 'ledgerpdf-stamp-library'
export const STAMP_LIBRARY_VERSION = 1
export const STAMP_LIBRARY_MAX_BYTES = 64 * 1024
const MAX_ITEMS = 256
const MAX_MEANING = 120

export interface StampLibrary {
  format: typeof STAMP_LIBRARY_FORMAT
  version: typeof STAMP_LIBRARY_VERSION
  /** Custom text stamps. Built-in tick/cross/note meanings live below. */
  stamps: string[]
  meanings: Record<string, string>
}

export interface StampLibraryPreviewItem {
  stamp: string
  existingMeaning?: string
  incomingMeaning?: string
  custom: boolean
}

export interface StampLibraryConflict extends StampLibraryPreviewItem {
  existingMeaning?: string
  incomingMeaning: string
  inUse: boolean
}

export interface StampLibraryPreview {
  additions: StampLibraryPreviewItem[]
  unchanged: StampLibraryPreviewItem[]
  conflicts: StampLibraryConflict[]
}

export type StampLibraryDecision = 'keep-existing' | 'use-imported'

const hasOwn = (object: object, key: string): boolean => Object.prototype.hasOwnProperty.call(object, key)
const validToken = (token: string): boolean =>
  token.length > 0 && token.length <= STAMP_MAX_LEN && token === normalizeStamp(token) &&
  !['__proto__', 'prototype', 'constructor', 'toString', 'valueOf'].includes(token)

/** Validate untrusted JSON without silently truncating or redefining a token. */
export function parseStampLibrary(raw: unknown): StampLibrary {
  let value: unknown = raw
  if (typeof value === 'string') {
    if (new TextEncoder().encode(value).length > STAMP_LIBRARY_MAX_BYTES) throw new Error('stamp library is too large')
    try { value = JSON.parse(value) } catch { throw new Error('invalid stamp library JSON') }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('invalid stamp library')
  const item = value as Record<string, unknown>
  if (item.format !== STAMP_LIBRARY_FORMAT || item.version !== STAMP_LIBRARY_VERSION) {
    throw new Error('unsupported stamp library format or version')
  }
  if (!Array.isArray(item.stamps) || item.stamps.length > MAX_ITEMS ||
      !item.meanings || typeof item.meanings !== 'object' || Array.isArray(item.meanings)) {
    throw new Error('invalid stamp library entries')
  }
  const stamps: string[] = []
  const seen = new Set<string>()
  for (const stamp of item.stamps) {
    if (typeof stamp !== 'string' || !validToken(stamp) || seen.has(stamp)) {
      throw new Error('invalid or duplicate stamp token')
    }
    stamps.push(stamp)
    seen.add(stamp)
  }
  const meanings: Record<string, string> = Object.create(null)
  const rows = Object.entries(item.meanings as Record<string, unknown>)
  if (rows.length > MAX_ITEMS) throw new Error('too many stamp meanings')
  for (const [token, meaning] of rows) {
    if (!validToken(token) || typeof meaning !== 'string' || !meaning.trim() ||
        meaning.length > MAX_MEANING || /[\x00-\x1f\x7f]/.test(meaning)) {
      throw new Error('invalid stamp meaning')
    }
    meanings[token] = meaning
  }
  const library: StampLibrary = {
    format: STAMP_LIBRARY_FORMAT,
    version: STAMP_LIBRARY_VERSION,
    stamps,
    meanings
  }
  if (new TextEncoder().encode(JSON.stringify(library)).length > STAMP_LIBRARY_MAX_BYTES) {
    throw new Error('stamp library is too large')
  }
  return library
}

export function exportStampLibrary(session: Session): StampLibrary {
  return parseStampLibrary({
    format: STAMP_LIBRARY_FORMAT,
    version: STAMP_LIBRARY_VERSION,
    stamps: [...new Set(session.stamps ?? [])],
    meanings: session.legend ?? {}
  })
}

export function previewStampLibraryImport(session: Session, input: StampLibrary): StampLibraryPreview {
  const library = parseStampLibrary(input)
  const used = new Set((session.marks ?? []).map(markToken).filter((token): token is string => !!token))
  const currentStamps = new Set(session.stamps ?? [])
  const tokens = [...new Set([...library.stamps, ...Object.keys(library.meanings)])]
  const preview: StampLibraryPreview = { additions: [], unchanged: [], conflicts: [] }
  for (const stamp of tokens) {
    const custom = library.stamps.includes(stamp)
    const existingMeaning = hasOwn(session.legend ?? {}, stamp) ? session.legend![stamp] : undefined
    const incomingMeaning = hasOwn(library.meanings, stamp) ? library.meanings[stamp] : undefined
    const item: StampLibraryPreviewItem = { stamp, custom, existingMeaning, incomingMeaning }
    if (incomingMeaning !== undefined && incomingMeaning !== existingMeaning &&
        (existingMeaning !== undefined || used.has(stamp))) {
      preview.conflicts.push({ ...item, incomingMeaning, inUse: used.has(stamp) })
    } else if ((custom && !currentStamps.has(stamp)) ||
               (incomingMeaning !== undefined && incomingMeaning !== existingMeaning)) {
      preview.additions.push(item)
    } else {
      preview.unchanged.push(item)
    }
  }
  return preview
}

/** Add only; conflicting meanings need a per-token decision and marked tokens are immutable. */
export function applyStampLibraryImport(
  session: Session,
  input: StampLibrary,
  decisions: Record<string, StampLibraryDecision> = {}
): Session {
  const library = parseStampLibrary(input)
  const preview = previewStampLibraryImport(session, library)
  for (const conflict of preview.conflicts) {
    const choice = hasOwn(decisions, conflict.stamp) ? decisions[conflict.stamp] : undefined
    if (choice !== 'keep-existing' && choice !== 'use-imported') {
      throw new Error(`unresolved stamp meaning conflict: ${conflict.stamp}`)
    }
    if (choice === 'use-imported' && conflict.inUse) {
      throw new Error(`cannot redefine a stamp already used on a page: ${conflict.stamp}`)
    }
  }
  const stamps = [...(session.stamps ?? [])]
  for (const stamp of library.stamps) if (!stamps.includes(stamp)) stamps.push(stamp)
  const legend = { ...(session.legend ?? {}) }
  for (const [stamp, meaning] of Object.entries(library.meanings)) {
    if (!hasOwn(legend, stamp) && !preview.conflicts.some((c) => c.stamp === stamp)) {
      legend[stamp] = meaning
    } else if (decisions[stamp] === 'use-imported') {
      legend[stamp] = meaning
    }
  }
  if (stamps.length === (session.stamps?.length ?? 0) &&
      Object.entries(legend).every(([token, meaning]) => session.legend?.[token] === meaning)) return session
  return { ...session, stamps, legend }
}

/** The "Add one" field uses the same meaning protections as an import. */
export function addPaletteStamp(session: Session, raw: string, meaning: string): Session {
  const token = normalizeStamp(raw)
  if (!token) return session
  return applyStampLibraryImport(session, {
    format: STAMP_LIBRARY_FORMAT,
    version: STAMP_LIBRARY_VERSION,
    stamps: [token],
    meanings: meaning.trim() ? { [token]: meaning.trim() } : {}
  })
}
