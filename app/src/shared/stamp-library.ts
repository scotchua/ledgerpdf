/** Portable local palette of text and graphic stamps. No binder marks. */

import {
  STAMP_MAX_LEN,
  markToken,
  normalizeStamp,
  type Session
} from '../renderer/src/session'
import {
  checkGraphicState,
  GRAPHIC_LIBRARY_BYTES,
  MAX_GRAPHIC_ASSETS,
  type GraphicAsset,
  type GraphicStamp
} from './graphic-stamps'

export const STAMP_LIBRARY_FORMAT = 'ledgerpdf-stamp-library'
export const STAMP_LIBRARY_VERSION = 1
export const STAMP_LIBRARY_MAX_BYTES = 64 * 1024
export const STAMP_LIBRARY_GRAPHIC_VERSION = 2
export const STAMP_LIBRARY_GRAPHIC_MAX_BYTES = GRAPHIC_LIBRARY_BYTES
const MAX_ITEMS = 256
const MAX_MEANING = 120

export interface StampLibraryV1 {
  format: typeof STAMP_LIBRARY_FORMAT
  version: typeof STAMP_LIBRARY_VERSION
  /** Custom text stamps. Built-in tick/cross/note meanings live below. */
  stamps: string[]
  meanings: Record<string, string>
}

export interface StampLibraryV2 extends Omit<StampLibraryV1, 'version'> {
  version: typeof STAMP_LIBRARY_GRAPHIC_VERSION
  graphicAssets: Record<string, GraphicAsset>
  graphicStamps: GraphicStamp[]
}

export type StampLibrary = StampLibraryV1 | StampLibraryV2
export type VerifyGraphicAsset = (asset: GraphicAsset) => Promise<GraphicAsset>

export interface StampLibraryGraphicItem {
  /** Distinct from every text-stamp decision key, even for the same label. */
  key: string
  label: string
  existing?: GraphicStamp
  incoming: GraphicStamp
  inUse: boolean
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
  graphicAdditions: StampLibraryGraphicItem[]
  graphicUnchanged: StampLibraryGraphicItem[]
  graphicConflicts: StampLibraryGraphicItem[]
}

export type StampLibraryDecision = 'keep-existing' | 'use-imported'

const hasOwn = (object: object, key: string): boolean => Object.prototype.hasOwnProperty.call(object, key)
const validToken = (token: string): boolean =>
  token.length > 0 && token.length <= STAMP_MAX_LEN && token === normalizeStamp(token) &&
  !['__proto__', 'prototype', 'constructor', 'toString', 'valueOf'].includes(token)

/** Validate untrusted JSON without silently truncating or redefining a token. */
export function parseStampLibrary(raw: unknown): StampLibrary {
  let value: unknown = raw
  let inputBytes: number | undefined
  if (typeof value === 'string') {
    inputBytes = new TextEncoder().encode(value).length
    if (inputBytes > STAMP_LIBRARY_GRAPHIC_MAX_BYTES) throw new Error('stamp library is too large')
    try { value = JSON.parse(value) } catch { throw new Error('invalid stamp library JSON') }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('invalid stamp library')
  const item = value as Record<string, unknown>
  if (item.format !== STAMP_LIBRARY_FORMAT ||
      (item.version !== STAMP_LIBRARY_VERSION && item.version !== STAMP_LIBRARY_GRAPHIC_VERSION)) {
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
  const textEntries: StampLibraryV1 = {
    format: STAMP_LIBRARY_FORMAT,
    version: STAMP_LIBRARY_VERSION,
    stamps,
    meanings
  }
  if (item.version === STAMP_LIBRARY_VERSION) {
    if ((inputBytes ?? 0) > STAMP_LIBRARY_MAX_BYTES ||
        new TextEncoder().encode(JSON.stringify(textEntries)).length > STAMP_LIBRARY_MAX_BYTES) {
      throw new Error('stamp library is too large')
    }
    return textEntries
  }
  if (Object.keys(item).some((key) => !['format', 'version', 'stamps', 'meanings', 'graphicAssets', 'graphicStamps'].includes(key)) ||
      !item.graphicAssets || typeof item.graphicAssets !== 'object' || Array.isArray(item.graphicAssets) ||
      Object.keys(item.graphicAssets).length > MAX_GRAPHIC_ASSETS ||
      !Array.isArray(item.graphicStamps)) {
    throw new Error('invalid graphic stamp library entries')
  }
  const graphicAssets: Record<string, GraphicAsset> = Object.create(null)
  for (const [id, rawAsset] of Object.entries(item.graphicAssets)) {
    if (!rawAsset || typeof rawAsset !== 'object' || Array.isArray(rawAsset) ||
        Object.keys(rawAsset).some((key) => !['id', 'width', 'height', 'pngBase64'].includes(key))) {
      throw new Error('invalid graphic stamp artwork')
    }
    graphicAssets[id] = { ...(rawAsset as GraphicAsset) }
  }
  const graphicStamps: GraphicStamp[] = []
  for (const rawStamp of item.graphicStamps) {
    if (!rawStamp || typeof rawStamp !== 'object' || Array.isArray(rawStamp) ||
        Object.keys(rawStamp).some((key) => !['label', 'meaning', 'assetId'].includes(key))) {
      throw new Error('invalid graphic stamp definition')
    }
    graphicStamps.push({ ...(rawStamp as GraphicStamp) })
  }
  checkGraphicState({ graphicAssets, graphicStamps, marks: [] })
  const referenced = new Set(graphicStamps.map((stamp) => stamp.assetId))
  if (Object.keys(graphicAssets).some((id) => !referenced.has(id))) {
    throw new Error('graphic stamp library contains unused artwork')
  }
  const library: StampLibraryV2 = {
    ...textEntries, version: STAMP_LIBRARY_GRAPHIC_VERSION, graphicAssets, graphicStamps
  }
  if (new TextEncoder().encode(JSON.stringify(library)).length > STAMP_LIBRARY_GRAPHIC_MAX_BYTES) {
    throw new Error('stamp library is too large')
  }
  return library
}

export function exportStampLibrary(session: Session): StampLibrary {
  const textEntries = {
    format: STAMP_LIBRARY_FORMAT,
    version: STAMP_LIBRARY_VERSION,
    stamps: [...new Set(session.stamps ?? [])],
    meanings: session.legend ?? {}
  }
  const graphicStamps = session.graphicStamps ?? []
  if (!graphicStamps.length) return parseStampLibrary(textEntries)
  const graphicAssets = Object.fromEntries([...new Set(graphicStamps.map((stamp) => stamp.assetId))]
    .map((id) => [id, session.graphicAssets?.[id]]))
  return parseStampLibrary({ ...textEntries, version: STAMP_LIBRARY_GRAPHIC_VERSION,
    graphicStamps, graphicAssets })
}

/** The engine attests pixels and strips encoder-dependent bytes before a v2 file or session changes. */
export async function verifyStampLibraryAssets(
  input: StampLibrary,
  verifyAsset: VerifyGraphicAsset
): Promise<StampLibrary> {
  const library = parseStampLibrary(input)
  if (library.version === 1) return library
  const graphicAssets: Record<string, GraphicAsset> = Object.create(null)
  for (const asset of Object.values(library.graphicAssets)) {
    const verified = await verifyAsset(asset)
    if (verified.id !== asset.id || verified.width !== asset.width ||
        verified.height !== asset.height) {
      throw new Error('graphic stamp artwork differs from its engine-verified identity')
    }
    graphicAssets[asset.id] = verified
  }
  return parseStampLibrary({ ...library, graphicAssets })
}

export function previewStampLibraryImport(session: Session, input: StampLibrary): StampLibraryPreview {
  const library = parseStampLibrary(input)
  const used = new Set((session.marks ?? []).map(markToken).filter((token): token is string => !!token))
  const currentStamps = new Set(session.stamps ?? [])
  const tokens = [...new Set([...library.stamps, ...Object.keys(library.meanings)])]
  const preview: StampLibraryPreview = {
    additions: [], unchanged: [], conflicts: [],
    graphicAdditions: [], graphicUnchanged: [], graphicConflicts: []
  }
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
  if (library.version === 2) {
    for (const incoming of library.graphicStamps) {
      const existing = session.graphicStamps?.find((stamp) => stamp.label === incoming.label)
      const item: StampLibraryGraphicItem = {
        key: `graphic:${incoming.label}`,
        label: incoming.label,
        ...(existing ? { existing } : {}),
        incoming,
        inUse: !!session.marks?.some((mark) => mark.kind === 'graphic' && mark.text === incoming.label)
      }
      if (!existing) preview.graphicAdditions.push(item)
      else if (existing.meaning === incoming.meaning && existing.assetId === incoming.assetId) {
        preview.graphicUnchanged.push(item)
      } else preview.graphicConflicts.push(item)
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
  if (library.version === 2) {
    throw new Error('graphic stamp libraries require engine verification before import')
  }
  return applyCheckedStampLibraryImport(session, library, decisions)
}

export async function applyVerifiedStampLibraryImport(
  session: Session,
  input: StampLibrary,
  decisions: Record<string, StampLibraryDecision>,
  verifyAsset: VerifyGraphicAsset
): Promise<Session> {
  const library = await verifyStampLibraryAssets(input, verifyAsset)
  return applyCheckedStampLibraryImport(session, library, decisions)
}

function applyCheckedStampLibraryImport(
  session: Session,
  library: StampLibrary,
  decisions: Record<string, StampLibraryDecision>
): Session {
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
  for (const conflict of preview.graphicConflicts) {
    const choice = hasOwn(decisions, conflict.key) ? decisions[conflict.key] : undefined
    if (choice !== 'keep-existing' && choice !== 'use-imported') {
      throw new Error(`unresolved graphic stamp conflict: ${conflict.label}`)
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
  const textChanged = stamps.length !== (session.stamps?.length ?? 0) ||
    !Object.entries(legend).every(([token, meaning]) => session.legend?.[token] === meaning)
  if (library.version === 1) return textChanged ? { ...session, stamps, legend } : session

  const graphicStamps = [...(session.graphicStamps ?? [])]
  const graphicAssets = { ...(session.graphicAssets ?? {}) }
  const replaced = new Set<string>()
  let graphicChanged = false
  for (const incoming of library.graphicStamps) {
    const at = graphicStamps.findIndex((stamp) => stamp.label === incoming.label)
    const current = graphicStamps[at]
    if (current && current.assetId === incoming.assetId && current.meaning === incoming.meaning) continue
    if (current && decisions[`graphic:${incoming.label}`] === 'keep-existing') continue
    if (current) replaced.add(current.assetId)
    else graphicChanged = true
    graphicStamps.splice(at < 0 ? graphicStamps.length : at, at < 0 ? 0 : 1, { ...incoming })
    graphicAssets[incoming.assetId] ??= library.graphicAssets[incoming.assetId]
    graphicChanged = true
  }
  const needed = new Set([
    ...graphicStamps.map((stamp) => stamp.assetId),
    ...(session.marks ?? []).filter((mark) => mark.kind === 'graphic').map((mark) => mark.assetId!)
  ])
  for (const id of replaced) if (!needed.has(id)) delete graphicAssets[id]
  if (!graphicChanged && !textChanged) return session
  const next: Session = { ...session,
    ...(textChanged ? { stamps, legend } : {}),
    ...(graphicChanged ? { graphicAssets, graphicStamps,
      formatVersion: session.calculatorMemoryCents === undefined ? 9 : 10 } : {})
  }
  checkGraphicState(next)
  return next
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
