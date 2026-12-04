import type { Mark, Session } from '../renderer/src/session'

export interface GraphicAsset {
  id: string
  width: number
  height: number
  pngBase64: string
}

export interface GraphicStamp {
  label: string
  meaning: string
  assetId: string
}

export const MAX_GRAPHIC_ASSETS = 32
export const GRAPHIC_LIBRARY_BYTES = 8 * 1024 * 1024
const MAX_ENCODED_ASSET = 4 * Math.ceil((1024 * 1024) / 3)
const idPattern = /^[0-9a-f]{64}$/
const clean = (v: unknown, limit: number): v is string =>
  typeof v === 'string' && v.trim() === v && v.length > 0 && v.length <= limit && !/[\u0000-\u001f\u007f]/.test(v)

/** Removed artwork travels only while a placed mark or a palette definition still needs it. */
export function usedGraphicAssets(session: Session, includePalette: boolean): Record<string, GraphicAsset> {
  const referenced = new Set(session.marks?.filter(mark => mark.kind === 'graphic').map(mark => mark.assetId))
  if (includePalette) for (const stamp of session.graphicStamps ?? []) referenced.add(stamp.assetId)
  return Object.fromEntries(Object.entries(session.graphicAssets ?? {}).filter(([id]) => referenced.has(id)))
}

/** The engine additionally decodes and verifies the canonical pixel hash at file boundaries. */
export function checkGraphicAsset(key: string, asset: GraphicAsset): void {
  if (!asset || !idPattern.test(key) || asset.id !== key ||
      Object.keys(asset).some(field => !['id', 'width', 'height', 'pngBase64'].includes(field)) ||
      !Number.isInteger(asset.width) || !Number.isInteger(asset.height) ||
      asset.width < 1 || asset.height < 1 || Math.max(asset.width, asset.height) > 1024 ||
      asset.width * asset.height > 524288 || typeof asset.pngBase64 !== 'string' ||
      asset.pngBase64.length > MAX_ENCODED_ASSET || !asset.pngBase64.startsWith('iVBORw0KGgo')) {
    throw new Error('Invalid graphic stamp artwork.')
  }
}

export function checkGraphicState(session: Partial<Pick<Session, 'graphicAssets' | 'graphicStamps' | 'marks' | 'pages'>>): void {
  if (session.graphicAssets === null || session.graphicStamps === null) throw new Error('Missing graphic stamp library.')
  const assets = session.graphicAssets ?? {}
  const stamps = session.graphicStamps ?? []
  if ((Object.keys(assets).length || stamps.length) && session.marks !== undefined && !Array.isArray(session.marks)) {
    throw new Error('Invalid saved graphic marks.')
  }
  if (typeof assets !== 'object' || Array.isArray(assets) || !Array.isArray(stamps) ||
      Object.keys(assets).length > MAX_GRAPHIC_ASSETS || stamps.length > 256) {
    throw new Error('Graphic stamp library exceeds its limits or has an invalid format.')
  }
  let encoded = 0
  for (const [key, asset] of Object.entries(assets)) {
    checkGraphicAsset(key, asset)
    encoded += asset.pngBase64.length
  }
  if (encoded > GRAPHIC_LIBRARY_BYTES) throw new Error('Graphic stamp artwork exceeds 8 MiB.')
  const labels = new Set<string>()
  for (const stamp of stamps) {
    if (!stamp || Object.keys(stamp).some(field => !['label', 'meaning', 'assetId'].includes(field)) ||
        !clean(stamp.label, 60) || !clean(stamp.meaning, 120) ||
        !Object.hasOwn(assets, stamp.assetId) || labels.has(stamp.label)) {
      throw new Error('Graphic stamp definition is missing, invalid or duplicated.')
    }
    labels.add(stamp.label)
  }
  const graphicMarks = Array.isArray(session.marks) ? session.marks.filter(mark => mark?.kind === 'graphic') : []
  if (!graphicMarks.length) return
  const pages = new Set((session.pages ?? []).map(page => page.id))
  for (const mark of graphicMarks) {
    if (!clean(mark.text, 60) || !clean(mark.meaning, 120) || !mark.assetId || !Object.hasOwn(assets, mark.assetId) ||
        !pages.has(mark.page) || !Number.isFinite(mark.size) || mark.size < 10 || mark.size > 72 ||
        ![mark.nx, mark.ny].every(n => Number.isFinite(n) && n >= 0 && n <= 1)) {
      throw new Error('A placed graphic stamp has invalid artwork, meaning, page or position.')
    }
  }
}

/** Replacing a palette entry never modifies the graphic or meaning pinned to an existing mark. */
export function addGraphicStamp(session: Session, stamp: GraphicStamp, asset: GraphicAsset,
  decision?: 'keep-existing' | 'use-imported'): Session {
  checkGraphicAsset(stamp.assetId, asset)
  const palette = session.graphicStamps ?? []
  const current = palette.find(item => item.label === stamp.label)
  if (current) {
    if ((current.assetId === stamp.assetId && current.meaning === stamp.meaning) || decision === 'keep-existing') return session
    if (decision !== 'use-imported') throw new Error(`Choose which graphic definition to keep for “${stamp.label}”.`)
  }
  const graphicStamps = current ? palette.map(item => item.label === stamp.label ? { ...stamp } : item)
    : [...palette, { ...stamp }]
  // A hash key already in this binder belongs to its existing artwork. Do
  // not replace a pinned asset object even if an import supplies new bytes.
  const graphicAssets = { ...session.graphicAssets, [asset.id]: session.graphicAssets?.[asset.id] ?? asset }
  if (current && current.assetId !== asset.id && !graphicStamps.some(item => item.assetId === current.assetId) &&
      !session.marks?.some(mark => mark.kind === 'graphic' && mark.assetId === current.assetId)) {
    delete graphicAssets[current.assetId]
  }
  const next = { ...session, formatVersion: session.calculatorMemoryCents === undefined ? 9 : 10,
    graphicStamps, graphicAssets }
  next.graphicAssets = usedGraphicAssets(next, true)
  checkGraphicState(next)
  return next
}

/** Restore the artwork captured when a graphic tool was armed before placing it. */
export function ensureGraphicAsset(session: Session, asset: GraphicAsset): Session {
  checkGraphicAsset(asset.id, asset)
  if (session.graphicAssets?.[asset.id]) return session
  const next = { ...session, formatVersion: session.calculatorMemoryCents === undefined ? 9 : 10,
    graphicAssets: { ...usedGraphicAssets(session, true), [asset.id]: asset } }
  checkGraphicState(next)
  return next
}

export function graphicDimensions(asset: Pick<GraphicAsset, 'width' | 'height'>, size: number): { width: number; height: number } {
  const scale = size / Math.max(asset.width, asset.height)
  return { width: asset.width * scale, height: asset.height * scale }
}

export function removeGraphicStamp(session: Session, label: string): Session {
  const removed = session.graphicStamps?.find(stamp => stamp.label === label)
  if (!removed) return session
  const graphicStamps = session.graphicStamps!.filter(stamp => stamp.label !== label)
  const graphicAssets = { ...session.graphicAssets }
  if (!graphicStamps.some(stamp => stamp.assetId === removed.assetId) &&
      !session.marks?.some(mark => mark.kind === 'graphic' && mark.assetId === removed.assetId)) {
    delete graphicAssets[removed.assetId]
  }
  return { ...session, graphicStamps, graphicAssets }
}

export function placedGraphic(stamp: GraphicStamp): Pick<Mark, 'kind' | 'text' | 'assetId' | 'meaning'> {
  return { kind: 'graphic', text: stamp.label, assetId: stamp.assetId, meaning: stamp.meaning }
}
