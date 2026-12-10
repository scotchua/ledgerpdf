import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

/** Top-left normalized rectangle: [left, top, width, height], each 0..1 of the physical page. */
export type FormAuthorRect = [number, number, number, number]
export type FormAuthorFieldKind = 'text' | 'checkbox'

export interface FormAuthorSource { sourceId: string; name: string }

export interface FormAuthorPage {
  source_token: string
  page_index: number
  page_count: number
  /** Base64 PNG of the whole physical page, without a data: prefix. */
  png: string
  width_pt: number
  height_pt: number
}

export interface FormAuthorFieldDefinition {
  name: string
  kind: FormAuthorFieldKind
  page_index: number
  rect: FormAuthorRect
}

export interface FormAuthorPlan { source_token: string; fields: FormAuthorFieldDefinition[] }

export interface FormAuthorDraft extends FormAuthorFieldDefinition { id: string }

export interface FormAuthorPreview {
  preview_id: string
  source_token: string
  /** The complete list of new field definitions the engine will write, in order. */
  fields: FormAuthorFieldDefinition[]
  /** Zero-based page the returned raster shows. */
  preview_page_index?: number
  /** The actual raster returned for the preview page. */
  raster?: { png: string; width: number; height: number }
}

export interface FormAuthorSaveResult { output: string }

export interface FormAuthorAdapter {
  /** Choose a saved original PDF. Resolve null when the chooser is cancelled. */
  chooseSource(): Promise<FormAuthorSource | null>
  inspectPage(sourceId: string, pageIndex: number): Promise<FormAuthorPage>
  preview(sourceId: string, plan: FormAuthorPlan): Promise<FormAuthorPreview>
  /** Choose the separate destination and save exactly the previewed plan. Resolve null when cancelled. */
  save(sourceId: string, plan: FormAuthorPlan, previewId: string): Promise<FormAuthorSaveResult | null>
  discardPreview?(sourceId: string, previewId: string): Promise<void> | void
  closeSource?(sourceId: string): Promise<void> | void
}

export interface FormAuthorWorkspaceProps { adapter: FormAuthorAdapter; onClose: () => void }

type Axis = 'x' | 'y' | 'w' | 'h'
interface PreviewState { plan: FormAuthorPlan; result: FormAuthorPreview }
interface DragState {
  mode: 'move' | 'resize'; id: string; pointerId: number; sx: number; sy: number; start: FormAuthorRect
}

/** Limits mirrored from engine form_author.py (the engine remains the authority). */
const MIN_SIZE: Record<FormAuthorFieldKind, [number, number]> = { text: [24, 12], checkbox: [8, 8] }
const MAX_FIELDS = 100
const MAX_NAME_CHARS = 120
/** Printable ASCII, no period, no leading or trailing space. */
const NAME_RE = /^[\x21-\x2d\x2f-\x7e](?:[\x20-\x2d\x2f-\x7e]*[\x21-\x2d\x2f-\x7e])?$/
const validName = (name: string): boolean => name.length <= MAX_NAME_CHARS && NAME_RE.test(name)
const kindLabel: Record<FormAuthorFieldKind, string> = { text: 'Text field', checkbox: 'Checkbox' }
const FOCUSABLE = 'button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]'

const clamp = (n: number, lo: number, hi: number): number => Math.min(Math.max(n, lo), Math.max(lo, hi))
const round6 = (n: number): number => Math.round(n * 1e6) / 1e6
const fmt = (n: number): string => String(Math.round(n * 10) / 10)
const fmtInput = (n: number): string => String(Math.round(n * 100) / 100)
const pct = (n: number): string => `${Math.round(n * 1000) / 10}%`
function message(error: unknown): string {
  return error instanceof Error && error.message ? error.message : 'This request could not be completed. Try again.'
}
function imageUrl(png: string): string { return `data:image/png;base64,${png}` }
function describe(rect: FormAuthorRect): string {
  return `${pct(rect[0])} from left, ${pct(rect[1])} from top, ${pct(rect[2])} wide, ${pct(rect[3])} tall`
}
function sameRect(a: FormAuthorRect, b: FormAuthorRect): boolean {
  return a.every((value, index) => Math.abs(value - b[index]) < 1e-6)
}
function validPage(page: FormAuthorPage, requested: number): boolean {
  return !!page && typeof page.source_token === 'string' && page.source_token !== '' &&
    typeof page.png === 'string' && page.png !== '' &&
    Number.isInteger(page.page_count) && page.page_count >= 1 &&
    Number.isInteger(page.page_index) && page.page_index === requested && requested < page.page_count &&
    Number.isFinite(page.width_pt) && page.width_pt > 0 && Number.isFinite(page.height_pt) && page.height_pt > 0
}

/** Candidate rect from a numeric edit in points; null when the value is not acceptable. */
function rectFromPoints(rect: FormAuthorRect, page: FormAuthorPage, axis: Axis, value: number,
  kind: FormAuthorFieldKind): FormAuthorRect | null {
  const W = page.width_pt, H = page.height_pt
  const [minW, minH] = MIN_SIZE[kind]
  let x = rect[0] * W, y = rect[1] * H, w = rect[2] * W, h = rect[3] * H
  if (axis === 'x') x = value; else if (axis === 'y') y = value
  else if (axis === 'w') w = value; else h = value
  const eps = 0.05
  if (!Number.isFinite(value) || x < -eps || y < -eps || w < minW - eps || h < minH - eps ||
    x + w > W + eps || y + h > H + eps) return null
  const nx = clamp(x / W, 0, 1), ny = clamp(y / H, 0, 1)
  return [round6(nx), round6(ny), round6(clamp(w / W, 0, 1 - nx)), round6(clamp(h / H, 0, 1 - ny))]
}

function NumberField({ label, unit, value, min, max, disabled, onCommit }: {
  label: string; unit: string; value: number; min: number; max: number; disabled: boolean
  onCommit: (value: number) => void
}): React.JSX.Element {
  const [text, setText] = useState(fmtInput(value))
  const focused = useRef(false)
  // Never reformat a partial entry the user is still typing.
  useEffect(() => { if (!focused.current) setText(fmtInput(value)) }, [value])
  const lo = Math.ceil(min * 10) / 10, hi = Math.floor(max * 10) / 10
  return <label className="form-author-number">
    <span>{label} ({unit})</span>
    <input type="number" inputMode="decimal" step="any" min={lo} max={hi} value={text} disabled={disabled}
      onFocus={() => { focused.current = true }}
      aria-label={`${label}, ${unit}, range ${fmt(lo)} to ${fmt(hi)}`}
      onChange={(event) => {
        setText(event.target.value)
        const n = Number(event.target.value)
        if (event.target.value.trim() !== '' && Number.isFinite(n) && n >= lo - 1e-9 && n <= hi + 1e-9) onCommit(n)
      }}
      onBlur={() => { focused.current = false; setText(fmtInput(value)) }} />
  </label>
}

const STYLES = `
.form-author-backdrop { position: fixed; inset: 0; z-index: 500; padding: 16px; display: grid; place-items: center; background: rgb(17 30 34 / 0.55); }
.form-author-workspace { display: flex; flex-direction: column; gap: 12px; width: min(1120px, 100%); max-height: calc(100dvh - 32px); overflow-y: auto; overscroll-behavior: contain; padding: 16px; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; box-shadow: 0 20px 60px rgb(0 0 0 / 0.28); }
.form-author-workspace > * { flex-shrink: 0; }
.form-author-workspace h2, .form-author-workspace h3, .form-author-workspace p { margin: 0; }
.form-author-workspace h2 { font-size: 19px; }
.form-author-workspace h3 { font-size: 14px; }
.form-author-workspace button { min-height: 34px; }
.form-author-head, .form-author-source, .form-author-pages, .form-author-actions { display: flex; align-items: center; gap: 10px; }
.form-author-head, .form-author-pages { justify-content: space-between; }
.form-author-head { border-bottom: 1px solid var(--border); padding-bottom: 10px; }
.form-author-head p, .form-author-foot, .form-author-hint { color: var(--muted); }
.form-author-source { flex-wrap: wrap; }
.form-author-source span { font-weight: 600; overflow-wrap: anywhere; }
.form-author-pages label { display: flex; align-items: center; gap: 6px; }
.form-author-pages input { width: 72px; text-align: center; }
.form-author-content { display: grid; grid-template-columns: minmax(260px, 50%) minmax(280px, 1fr); gap: 14px; }
.form-author-stage { align-self: start; min-width: 0; }
.form-author-page { position: relative; margin: 0 auto; background: #eee; border: 1px solid var(--border); box-shadow: 0 2px 8px rgb(0 0 0 / 0.12); touch-action: pan-y; }
.form-author-page img { position: absolute; inset: 0; display: block; width: 100%; height: 100%; user-select: none; -webkit-user-drag: none; pointer-events: none; }
.form-author-box { position: absolute; box-sizing: border-box; border: 1px solid #12687e; background: rgb(31 160 192 / 0.16); cursor: move; touch-action: none; overflow: hidden; font-size: 11px; line-height: 1.2; }
.form-author-box.is-checkbox { border-style: dashed; }
.form-author-box.is-selected { border: 2px solid #b84e00; background: rgb(255 172 55 / 0.26); }
.form-author-box:focus-visible { outline: 3px solid #1a1a1a; outline-offset: 1px; }
.form-author-box > span { display: block; padding: 1px 3px; pointer-events: none; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.form-author-box > span.form-author-handle { pointer-events: auto; }
.form-author-handle { position: absolute; right: 0; bottom: 0; width: 14px; height: 14px; cursor: nwse-resize; touch-action: none; background: #b84e00; }
.form-author-detail { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.form-author-add { display: flex; flex-wrap: wrap; gap: 8px; }
.form-author-list { display: flex; flex-direction: column; gap: 4px; max-height: min(32dvh, 280px); overflow-y: auto; border: 1px solid var(--border); padding: 4px; }
.form-author-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px; }
.form-author-row button:first-child { display: grid; gap: 2px; text-align: left; white-space: normal; min-width: 0; }
.form-author-row button.is-selected { background: #fff0dd; border-color: #b84e00; }
.form-author-row strong, .form-author-row small { overflow-wrap: anywhere; }
.form-author-row small, .form-author-count { font-size: 12px; color: var(--muted); }
.form-author-editor { display: grid; gap: 8px; padding-top: 8px; border-top: 1px solid var(--border); }
.form-author-editor label:not(.form-author-number) { display: grid; gap: 5px; }
.form-author-editor input[type='text'] { width: 100%; font: 14px var(--ui); padding: 8px; box-sizing: border-box; }
.form-author-editor select { width: 100%; min-height: 40px; font: 14px var(--ui); padding: 6px; }
.form-author-numbers { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.form-author-number { display: grid; gap: 4px; font-size: 13px; }
.form-author-number input { width: 100%; font: 14px var(--ui); padding: 6px; box-sizing: border-box; }
.form-author-actions { flex-wrap: wrap; justify-content: flex-end; }
.form-author-primary { background: var(--primary); color: white; }
.form-author-problems { margin: 0; padding-left: 18px; color: var(--warning); }
.form-author-error, .form-author-warn { color: var(--warning); }
.form-author-notice { color: var(--primary); }
.form-author-preview { display: grid; gap: 8px; border-top: 1px solid var(--border); padding-top: 10px; }
.form-author-preview ol { margin: 0; padding-left: 22px; display: grid; gap: 4px; }
.form-author-preview li { overflow-wrap: anywhere; }
.form-author-foot { border-top: 1px solid var(--border); padding-top: 8px; font-size: 12px; }
.form-author-saved { display: grid; gap: 12px; padding: 24px 0; }
.form-author-saved p { overflow-wrap: anywhere; user-select: text; }
@media (pointer: coarse), (max-width: 820px) {
  .form-author-backdrop { padding: 0; }
  .form-author-workspace { width: 100%; min-height: 100dvh; max-height: 100dvh; border: 0; border-radius: 0; padding: 12px; }
  .form-author-workspace button { min-height: 44px; }
  .form-author-handle { width: 22px; height: 22px; }
}
@media (max-width: 820px) { .form-author-content { grid-template-columns: 1fr; } }
`

export function FormAuthorWorkspace({ adapter, onClose }: FormAuthorWorkspaceProps): React.JSX.Element {
  const adapterRef = useRef(adapter)
  adapterRef.current = adapter
  const dialog = useRef<HTMLElement>(null)
  const chooser = useRef<HTMLButtonElement>(null)
  const addText = useRef<HTMLButtonElement>(null)
  const nameInput = useRef<HTMLInputElement>(null)
  const pageBox = useRef<HTMLDivElement>(null)
  const previewSection = useRef<HTMLElement>(null)
  const doneButton = useRef<HTMLButtonElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const opGen = useRef(0)
  const inspectGen = useRef(0)
  const saveInFlight = useRef(false)
  const tokenRef = useRef<string | null>(null)
  const sourceRef = useRef<FormAuthorSource | null>(null)
  const previewRef = useRef<PreviewState | null>(null)
  const drag = useRef<DragState | null>(null)
  const counter = useRef(0)
  const pageSizes = useRef(new Map<number, [number, number]>())
  /** Name-input focus owed to a draft once its editor has committed to the DOM. */
  const pendingFocus = useRef<{ id: string; select: boolean } | null>(null)
  const [source, setSource] = useState<FormAuthorSource | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [pageDraft, setPageDraft] = useState('1')
  const [pageCount, setPageCount] = useState<number | null>(null)
  const [page, setPage] = useState<FormAuthorPage | null>(null)
  const [drafts, setDrafts] = useState<FormAuthorDraft[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [preview, setPreview] = useState<PreviewState | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [saved, setSaved] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [loading, setLoading] = useState(false)
  const [choosing, setChoosing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  sourceRef.current = source
  previewRef.current = preview

  const current = page && page.page_index === pageIndex ? page : null
  const selected = drafts.find(item => item.id === selectedId) ?? null
  const editing = current && selected && selected.page_index === pageIndex ? selected : null
  const working = choosing || loading || saving
  const locked = saving || choosing

  const names = new Map<string, number>()
  for (const item of drafts) names.set(item.name, (names.get(item.name) ?? 0) + 1)
  const nameMessage = (name: string): string =>
    !name ? 'Enter a field name.'
      : !validName(name) ? `Use 1 to ${MAX_NAME_CHARS} printable ASCII characters, no periods, and no spaces at the start or end.`
      : (names.get(name) ?? 0) > 1 ? 'Another field already uses this name (names are case-sensitive).' : ''
  const sizeMessage = (item: FormAuthorDraft): string => {
    const dims = pageSizes.current.get(item.page_index)
    if (!dims) return ''
    const [minW, minH] = MIN_SIZE[item.kind]
    const w = item.rect[2] * dims[0], h = item.rect[3] * dims[1]
    return w < minW - 0.05 || h < minH - 0.05
      ? `${kindLabel[item.kind]} must be at least ${minW} by ${minH} points (now ${fmt(w)} by ${fmt(h)}).` : ''
  }
  const problems: string[] = []
  if (drafts.length > MAX_FIELDS) problems.push(`A form can hold at most ${MAX_FIELDS} new fields. Remove ${drafts.length - MAX_FIELDS}.`)
  drafts.forEach((item, index) => {
    const label = `Field ${index + 1} on page ${item.page_index + 1}`
    const name = nameMessage(item.name)
    if (name) problems.push(`${label}${item.name ? ` ("${item.name}")` : ''}: ${name}`)
    const size = sizeMessage(item)
    if (size) problems.push(`${label}: ${size}`)
  })
  const canPreview = !!source && !!tokenRef.current && !stale && drafts.length > 0 && problems.length === 0 &&
    !saving && !choosing && !previewing

  // Runs after every commit, before the browser can deliver further input, so focus and
  // selection land deterministically and never after the user has started typing.
  useEffect(() => {
    const owed = pendingFocus.current
    if (!owed) return
    if (selectedId !== owed.id) { pendingFocus.current = null; return }
    const input = nameInput.current
    if (!editing || editing.id !== owed.id || !input) return
    pendingFocus.current = null
    input.focus({ preventScroll: true })
    if (owed.select) input.select()
  })

  const restoreFocus = (element: HTMLElement | null): void => {
    requestAnimationFrame(() => {
      if (element?.isConnected && !(element as HTMLButtonElement).disabled) element.focus({ preventScroll: true })
      else if (dialog.current && !dialog.current.contains(document.activeElement)) dialog.current.focus({ preventScroll: true })
    })
  }

  const discard = (): void => {
    const held = previewRef.current, src = sourceRef.current
    if (held && src) {
      try { void Promise.resolve(adapterRef.current.discardPreview?.(src.sourceId, held.result.preview_id)).catch(() => {}) } catch { /* ignore */ }
    }
  }
  const invalidate = (): void => {
    ++opGen.current
    discard()
    setPreview(null)
    setPreviewing(false)
    setError('')
    setNotice('')
  }

  const close = (): void => {
    if (saveInFlight.current) return
    ++opGen.current
    ++inspectGen.current
    onClose()
  }
  closeRef.current = close

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    chooser.current?.focus({ preventScroll: true })
    return () => {
      ++opGen.current
      ++inspectGen.current
      const src = sourceRef.current
      if (src) { try { void Promise.resolve(adapterRef.current.closeSource?.(src.sourceId)).catch(() => {}) } catch { /* ignore */ } }
      if (background) background.inert = false
      if (prior?.isConnected) prior.focus({ preventScroll: true })
    }
  }, [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.isComposing) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeRef.current()
      } else if (event.key === 'Tab' && dialog.current && !dialog.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...dialog.current.querySelectorAll<HTMLElement>(FOCUSABLE)]
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  useEffect(() => { if (saved) doneButton.current?.focus() }, [saved])
  useEffect(() => {
    if (!preview) return
    previewSection.current?.scrollIntoView?.({ block: 'start', behavior: 'auto' })
    previewSection.current?.focus({ preventScroll: true })
  }, [preview])
  useEffect(() => {
    if (dialog.current && !dialog.current.contains(document.activeElement))
      dialog.current.focus({ preventScroll: true })
  }, [choosing, loading, previewing, saving, page, saved, preview])

  useEffect(() => {
    if (!source) return
    const run = ++inspectGen.current
    const sid = source.sourceId
    setLoading(true)
    setPage(null)
    void Promise.resolve().then(() => adapterRef.current.inspectPage(sid, pageIndex))
      .then((result) => {
        if (run !== inspectGen.current) return
        if (!validPage(result, pageIndex)) throw new Error('This page could not be read. Choose the PDF again.')
        if (tokenRef.current && result.source_token !== tokenRef.current) {
          ++opGen.current
          discard()
          setPreview(null)
          setPreviewing(false)
          setStale(true)
          throw new Error('The saved PDF changed. Choose it again.')
        }
        tokenRef.current = result.source_token
        pageSizes.current.set(pageIndex, [result.width_pt, result.height_pt])
        setPageCount(result.page_count)
        setPage(result)
        setPageDraft(String(pageIndex + 1))
      })
      .catch((reason: unknown) => { if (run === inspectGen.current) setError(message(reason)) })
      .finally(() => { if (run === inspectGen.current) setLoading(false) })
    return () => { ++inspectGen.current }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source, pageIndex])

  const choose = async (): Promise<void> => {
    if (choosing || saving || previewing) return
    const trigger = chooser.current
    const run = ++opGen.current
    setChoosing(true)
    setError('')
    try {
      const picked = await adapterRef.current.chooseSource()
      if (run !== opGen.current) {
        if (picked) { try { void Promise.resolve(adapterRef.current.closeSource?.(picked.sourceId)).catch(() => {}) } catch { /* ignore */ } }
        return
      }
      if (!picked) { setNotice('No PDF was chosen. Nothing changed.'); return }
      const prior = sourceRef.current
      if (prior) { try { void Promise.resolve(adapterRef.current.closeSource?.(prior.sourceId)).catch(() => {}) } catch { /* ignore */ } }
      discard()
      ++inspectGen.current
      tokenRef.current = null
      pageSizes.current.clear()
      pendingFocus.current = null
      setSource(picked)
      setPageIndex(0)
      setPageDraft('1')
      setPageCount(null)
      setPage(null)
      setDrafts([])
      setSelectedId(null)
      setPreview(null)
      setSaved(null)
      setStale(false)
      setNotice('')
    } catch (reason) {
      if (run === opGen.current) setError(message(reason))
    } finally {
      if (run === opGen.current) { setChoosing(false); restoreFocus(trigger) }
    }
  }

  const goToPage = (next: number): void => {
    if (loading || locked || pageCount === null || next < 0 || next >= pageCount || next === pageIndex) return
    if (selected && selected.page_index !== next) setSelectedId(null)
    setPageIndex(next)
    setPageDraft(String(next + 1))
  }
  const submitPage = (): void => {
    const next = Number(pageDraft)
    if (pageCount === null || !Number.isInteger(next) || next < 1 || next > pageCount) {
      setPageDraft(String(pageIndex + 1))
      return
    }
    goToPage(next - 1)
  }

  const mutate = (change: (rows: FormAuthorDraft[]) => FormAuthorDraft[]): void => {
    if (saving || choosing) return
    invalidate()
    setDrafts(change)
  }
  const updateDraft = (id: string, patch: Partial<FormAuthorFieldDefinition>): void =>
    mutate(rows => rows.map(row => row.id === id ? { ...row, ...patch } : row))

  const addDraft = (kind: FormAuthorFieldKind): void => {
    if (!current || saving || choosing || stale || drafts.length >= MAX_FIELDS) return
    const W = current.width_pt, H = current.height_pt
    const base = kind === 'text' ? 'Text_field' : 'Checkbox'
    const taken = new Set(drafts.map(item => item.name))
    let n = 1
    while (taken.has(`${base}_${n}`)) ++n
    const w = Math.min(kind === 'text' ? 144 : 14, W), h = Math.min(kind === 'text' ? 24 : 14, H)
    const offset = (drafts.filter(item => item.page_index === pageIndex).length % 8) * 0.025
    const nx = clamp(0.1 + offset, 0, 1 - w / W), ny = clamp(0.1 + offset, 0, 1 - h / H)
    const draft: FormAuthorDraft = {
      id: `draft-${++counter.current}`, kind, name: `${base}_${n}`, page_index: pageIndex,
      rect: [round6(nx), round6(ny), round6(w / W), round6(h / H)]
    }
    pageSizes.current.set(pageIndex, [W, H])
    pendingFocus.current = { id: draft.id, select: true }
    mutate(rows => [...rows, draft])
    setSelectedId(draft.id)
    setNotice(`${draft.name} added on page ${pageIndex + 1}. Place it with the pointer or the position controls.`)
  }

  const selectDraft = (item: FormAuthorDraft): void => {
    if (saving || choosing) return
    if (selectedId === item.id && item.page_index === pageIndex && nameInput.current) {
      nameInput.current.focus({ preventScroll: true })
      return
    }
    setSelectedId(item.id)
    if (item.page_index !== pageIndex) {
      if (loading) return
      setPageIndex(item.page_index)
      setPageDraft(String(item.page_index + 1))
    }
    pendingFocus.current = { id: item.id, select: false }
  }

  const removeDraft = (item: FormAuthorDraft): void => {
    if (saving || choosing) return
    const index = drafts.findIndex(row => row.id === item.id)
    const neighbour = drafts[index + 1] ?? drafts[index - 1] ?? null
    mutate(rows => rows.filter(row => row.id !== item.id))
    if (selectedId === item.id) setSelectedId(null)
    setNotice(`${item.name || 'Field'} removed.`)
    requestAnimationFrame(() => {
      const target = neighbour
        ? [...(dialog.current?.querySelectorAll<HTMLButtonElement>('button[data-draft-edit]') ?? [])]
          .find(button => button.dataset.draftEdit === neighbour.id)
        : addText.current
      if (target) target.focus({ preventScroll: true })
      else dialog.current?.focus({ preventScroll: true })
    })
  }

  /* Pointer placement and sizing, in normalized page units. */
  const beginDrag = (event: React.PointerEvent<HTMLElement>, item: FormAuthorDraft, mode: DragState['mode']): void => {
    if (saving || choosing || (event.pointerType === 'mouse' && event.button !== 0)) return
    event.stopPropagation()
    setSelectedId(item.id)
    drag.current = { mode, id: item.id, pointerId: event.pointerId, sx: event.clientX, sy: event.clientY, start: item.rect }
    try { event.currentTarget.setPointerCapture?.(event.pointerId) } catch { /* ignore */ }
  }
  const moveDrag = (event: React.PointerEvent<HTMLElement>): void => {
    const active = drag.current
    if (!active || active.pointerId !== event.pointerId || !current || !pageBox.current) return
    const box = pageBox.current.getBoundingClientRect()
    if (!box.width || !box.height) return
    const dx = (event.clientX - active.sx) / box.width, dy = (event.clientY - active.sy) / box.height
    const [x, y, w, h] = active.start
    const row = drafts.find(item => item.id === active.id)
    const [minW, minH] = MIN_SIZE[row?.kind ?? 'text']
    const next: FormAuthorRect = active.mode === 'move'
      ? [round6(clamp(x + dx, 0, 1 - w)), round6(clamp(y + dy, 0, 1 - h)), w, h]
      : [x, y, round6(clamp(w + dx, minW / current.width_pt, 1 - x)), round6(clamp(h + dy, minH / current.height_pt, 1 - y))]
    if (row && !sameRect(row.rect, next)) updateDraft(active.id, { rect: next })
  }
  const endDrag = (event: React.PointerEvent<HTMLElement>): void => {
    if (drag.current?.pointerId === event.pointerId) drag.current = null
  }
  const boxKeys = (event: React.KeyboardEvent<HTMLElement>, item: FormAuthorDraft): void => {
    const delta: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
    const step = delta[event.key]
    if (!step || !current || saving || choosing || event.ctrlKey || event.metaKey) return
    event.preventDefault()
    const amount = event.altKey ? 10 : 1
    const [x, y, w, h] = item.rect
    const dx = step[0] * amount / current.width_pt, dy = step[1] * amount / current.height_pt
    const [minW, minH] = MIN_SIZE[item.kind]
    const next: FormAuthorRect = event.shiftKey
      ? [x, y, round6(clamp(w + dx, minW / current.width_pt, 1 - x)), round6(clamp(h + dy, minH / current.height_pt, 1 - y))]
      : [round6(clamp(x + dx, 0, 1 - w)), round6(clamp(y + dy, 0, 1 - h)), w, h]
    if (!sameRect(item.rect, next)) updateDraft(item.id, { rect: next })
  }

  const planFrom = (rows: FormAuthorDraft[], token: string): FormAuthorPlan => ({
    source_token: token,
    fields: rows.map(({ name, kind, page_index, rect }) => ({ name, kind, page_index, rect: [...rect] as FormAuthorRect }))
  })

  const makePreview = async (): Promise<void> => {
    const token = tokenRef.current
    if (!source || !token || !canPreview) return
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const plan = planFrom(drafts, token)
    const sid = source.sourceId
    discard()
    const run = ++opGen.current
    setPreview(null)
    setPreviewing(true)
    setError('')
    setNotice('')
    try {
      const result = await adapterRef.current.preview(sid, plan)
      if (run !== opGen.current) {
        if (result?.preview_id) { try { void Promise.resolve(adapterRef.current.discardPreview?.(sid, result.preview_id)).catch(() => {}) } catch { /* ignore */ } }
        return
      }
      const echoed = result?.fields
      if (!result || typeof result.preview_id !== 'string' || !result.preview_id || result.source_token !== plan.source_token ||
        !Array.isArray(echoed) || echoed.length !== plan.fields.length ||
        echoed.some((field, index) => field.name !== plan.fields[index].name || field.kind !== plan.fields[index].kind ||
          field.page_index !== plan.fields[index].page_index || !sameRect(field.rect, plan.fields[index].rect)))
        throw new Error('The preview no longer matches your fields. Preview them again.')
      setPreview({ plan, result })
    } catch (reason) {
      if (run === opGen.current) {
        const detail = message(reason)
        setError(detail)
        if (/changed|choose (it|the saved pdf) again/i.test(detail)) setStale(true)
        restoreFocus(trigger)
      }
    } finally {
      if (run === opGen.current) setPreviewing(false)
    }
  }

  const save = async (): Promise<void> => {
    if (!source || !preview || working || previewing || saveInFlight.current) return
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
    saveInFlight.current = true
    const snapshot = preview
    const sid = source.sourceId
    const run = ++opGen.current
    setSaving(true)
    setError('')
    setNotice('')
    try {
      const result = await adapterRef.current.save(sid, snapshot.plan, snapshot.result.preview_id)
      if (run !== opGen.current) return
      if (result && typeof result.output === 'string') setSaved(result.output)
      else {
        setNotice('Save canceled. Your preview is still ready; choose Save when you are ready.')
        restoreFocus(trigger)
      }
    } catch (reason) {
      if (run === opGen.current) {
        const detail = message(reason)
        setError(detail)
        if (/changed|choose (it|the saved pdf) again|preview/i.test(detail)) { discard(); setPreview(null); setStale(/changed/i.test(detail)) }
        restoreFocus(trigger)
      }
    } finally {
      saveInFlight.current = false
      if (run === opGen.current) setSaving(false)
    }
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])]
    if (!controls.length) return
    if (document.activeElement === dialog.current) {
      event.preventDefault()
      ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
    } else if (event.shiftKey && document.activeElement === controls[0]) {
      event.preventDefault(); controls.at(-1)?.focus()
    } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
      event.preventDefault(); controls[0].focus()
    }
  }

  const rectPt = editing && current ? {
    x: editing.rect[0] * current.width_pt, y: editing.rect[1] * current.height_pt,
    w: editing.rect[2] * current.width_pt, h: editing.rect[3] * current.height_pt
  } : null
  const commit = (axis: Axis) => (value: number): void => {
    if (!editing || !current) return
    const next = rectFromPoints(editing.rect, current, axis, value, editing.kind)
    if (next && !sameRect(next, editing.rect)) updateDraft(editing.id, { rect: next })
  }
  const nameProblem = editing ? nameMessage(editing.name) : ''
  const sizeProblem = editing ? sizeMessage(editing) : ''
  const here = current ? drafts.filter(item => item.page_index === pageIndex) : []

  return createPortal(<div className="form-author-backdrop" data-testid="form-author-backdrop">
    <style>{STYLES}</style>
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Create a fillable PDF" tabIndex={-1}
      id="form-author-workspace" data-testid="form-author-workspace" className="form-author-workspace" onKeyDown={trapKeys}>
      <header className="form-author-head">
        <div><h2>Create a fillable PDF</h2>
          <p>Choose a saved PDF and add fields. The original stays unchanged; saving creates a separate PDF.</p></div>
        <button type="button" aria-label="Close fillable PDF workspace" id="form-author-close" onClick={close} disabled={saving}>Close</button>
      </header>
      {saved ? <div className="form-author-saved" role="status" data-testid="form-author-saved">
        <h3>Fillable PDF saved</h3><p>{saved}</p>
        <button ref={doneButton} type="button" id="form-author-done" onClick={close}>Done</button>
      </div> : <>
        <div className="form-author-source">
          <button ref={chooser} type="button" id="form-author-choose" onClick={() => void choose()} disabled={choosing || saving || previewing}>
            {choosing ? 'Choosing…' : source ? 'Choose another PDF…' : 'Choose a saved PDF…'}</button>
          <span data-testid="form-author-source-name">{source?.name ?? 'Select a saved PDF to add fillable fields to.'}</span>
        </div>
        {source && <>
          <nav className="form-author-pages" aria-label="Worksheet pages">
            <button type="button" onClick={() => goToPage(pageIndex - 1)}
              disabled={working || pageCount === null || pageIndex === 0}>Previous page</button>
            <label>Page <input aria-label="Worksheet page number" id="form-author-page-number" type="number" inputMode="numeric"
              min={1} max={pageCount ?? undefined} value={pageDraft} disabled={working || pageCount === null}
              onChange={(event) => setPageDraft(event.target.value)} onBlur={submitPage}
              onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); submitPage() } }} />
              {pageCount === null ? '' : `of ${pageCount}`}</label>
            <button type="button" onClick={() => goToPage(pageIndex + 1)}
              disabled={working || pageCount === null || pageIndex >= pageCount - 1}>Next page</button>
          </nav>
          {loading && <p role="status">Reading page {pageIndex + 1}…</p>}
          {notice && <p className="form-author-notice" role="status" data-testid="form-author-notice">{notice}</p>}
          {current && <div className="form-author-content">
            <div className="form-author-stage">
              <div ref={pageBox} className="form-author-page" id="form-author-page" data-testid="form-author-page"
                data-width-pt={current.width_pt} data-height-pt={current.height_pt}
                role="group" aria-label={`Worksheet page ${pageIndex + 1} of ${current.page_count}, ${fmt(current.width_pt)} by ${fmt(current.height_pt)} points, field placement area`}
                style={{ aspectRatio: `${current.width_pt} / ${current.height_pt}`,
                  width: `min(100%, calc(72dvh * ${current.width_pt / current.height_pt}))` }}
                onPointerMove={moveDrag} onPointerUp={endDrag} onPointerCancel={endDrag}>
                <img src={imageUrl(current.png)} data-testid="form-author-image"
                  alt={`Worksheet page ${pageIndex + 1}`} draggable={false} />
                {here.map(item => <div key={item.id} role="button" tabIndex={0} aria-pressed={item.id === selectedId}
                  className={`form-author-box${item.kind === 'checkbox' ? ' is-checkbox' : ''}${item.id === selectedId ? ' is-selected' : ''}`}
                  data-draft-id={item.id} data-kind={item.kind}
                  aria-label={`${kindLabel[item.kind]} ${item.name || '(unnamed)'}, ${describe(item.rect)}. Arrow keys move, Shift plus arrow keys resize, Alt for larger steps.`}
                  style={{ left: `${item.rect[0] * 100}%`, top: `${item.rect[1] * 100}%`,
                    width: `${item.rect[2] * 100}%`, height: `${item.rect[3] * 100}%` }}
                  onPointerDown={(event) => beginDrag(event, item, 'move')}
                  onFocus={() => { if (!saving && !choosing) setSelectedId(item.id) }}
                  onKeyDown={(event) => boxKeys(event, item)}>
                  <span>{item.name}</span>
                  {item.id === selectedId && <span className="form-author-handle" data-handle="resize" aria-hidden="true"
                    onPointerDown={(event) => beginDrag(event, item, 'resize')} />}
                </div>)}
              </div>
              <p className="form-author-hint">Drag a field to place it. Drag the corner square to resize. Fields on this page: {here.length}.</p>
            </div>
            <div className="form-author-detail">
              <h3>Fields</h3>
              <div className="form-author-add">
                <button ref={addText} type="button" id="form-author-add-text" onClick={() => addDraft('text')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add text field</button>
                <button type="button" id="form-author-add-checkbox" onClick={() => addDraft('checkbox')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add checkbox</button>
              </div>
              <div className="form-author-list" aria-label="Drafted fields" id="form-author-field-list">
                {drafts.length ? drafts.map((item, index) => <div className="form-author-row" key={item.id}>
                  <button type="button" data-draft-edit={item.id} className={item.id === selectedId ? 'is-selected' : ''}
                    aria-pressed={item.id === selectedId} disabled={locked} onClick={() => selectDraft(item)}
                    aria-label={`Edit field ${index + 1}: ${item.name || '(unnamed)'}, ${kindLabel[item.kind].toLowerCase()}, page ${item.page_index + 1}`}>
                    <strong>{index + 1}. {item.name || '(unnamed)'}</strong>
                    <small>{kindLabel[item.kind]}, page {item.page_index + 1}, {describe(item.rect)}</small>
                  </button>
                  <button type="button" disabled={locked} onClick={() => removeDraft(item)}
                    aria-label={`Remove field ${index + 1}: ${item.name || '(unnamed)'}`}>Remove</button>
                </div>) : <p>No fields yet. Add a text field or checkbox to begin.</p>}
              </div>
              <p className="form-author-count" role="status">{drafts.length} new field{drafts.length === 1 ? '' : 's'} drafted.</p>
              {editing && rectPt && <div className="form-author-editor" role="group" aria-label={`Edit ${editing.name || 'field'}`}>
                <h3>Edit field</h3>
                <label>Field name
                  <input ref={nameInput} type="text" id="form-author-field-name" aria-label="Field name" value={editing.name}
                    disabled={locked} aria-invalid={!!nameProblem} aria-describedby={nameProblem ? 'form-author-name-problem' : undefined}
                    onFocus={() => { pendingFocus.current = null }}
                    onChange={(event) => { pendingFocus.current = null; updateDraft(editing.id, { name: event.target.value }) }} />
                  {nameProblem && <small id="form-author-name-problem" className="form-author-warn" role="alert">{nameProblem}</small>}
                </label>
                <label>Field type
                  <select id="form-author-field-kind" aria-label="Field type" value={editing.kind} disabled={locked}
                    onChange={(event) => updateDraft(editing.id, { kind: event.target.value as FormAuthorFieldKind })}>
                    <option value="text">Single-line text field</option>
                    <option value="checkbox">Checkbox</option>
                  </select>
                </label>
                <div className="form-author-numbers" role="group" aria-label="Position and size in points from the top-left corner of the page">
                  <NumberField label="Left edge" unit="points from left" value={rectPt.x} min={0}
                    max={current.width_pt - rectPt.w} disabled={locked} onCommit={commit('x')} />
                  <NumberField label="Top edge" unit="points from top" value={rectPt.y} min={0}
                    max={current.height_pt - rectPt.h} disabled={locked} onCommit={commit('y')} />
                  <NumberField label="Width" unit="points" value={rectPt.w} min={MIN_SIZE[editing.kind][0]}
                    max={current.width_pt - rectPt.x} disabled={locked} onCommit={commit('w')} />
                  <NumberField label="Height" unit="points" value={rectPt.h} min={MIN_SIZE[editing.kind][1]}
                    max={current.height_pt - rectPt.y} disabled={locked} onCommit={commit('h')} />
                </div>
                {sizeProblem && <small className="form-author-warn" role="alert">{sizeProblem}</small>}
                <div className="form-author-actions">
                  <button type="button" onClick={() => removeDraft(editing)} disabled={locked}>Remove field</button>
                  <button type="button" onClick={() => { setSelectedId(null); restoreFocus(addText.current) }} disabled={locked}>Done editing</button>
                </div>
              </div>}
            </div>
          </div>}
          {problems.length > 0 && <ul className="form-author-problems" role="status" aria-label="Fields to fix before previewing">
            {problems.map(problem => <li key={problem}>{problem}</li>)}</ul>}
          <div className="form-author-actions">
            <button type="button" className="form-author-primary" id="form-author-preview" onClick={() => void makePreview()}
              disabled={!canPreview}>
              {previewing ? 'Previewing…' : `Preview ${drafts.length || ''} new field${drafts.length === 1 ? '' : 's'}`.replace('  ', ' ')}</button>
          </div>
          {preview && <section ref={previewSection} className="form-author-preview" role="region" id="form-author-preview-region"
            aria-label="New field preview" tabIndex={-1} data-testid="form-author-preview">
            <h3>Review all {preview.result.fields.length} new field{preview.result.fields.length === 1 ? '' : 's'} before saving</h3>
            <ol aria-label="New field definitions">{preview.result.fields.map((field, index) =>
              <li key={`${index}:${field.name}`}>
                <strong>{field.name}</strong>, {kindLabel[field.kind].toLowerCase()}, page {field.page_index + 1}, {describe(field.rect)}
              </li>)}</ol>
            {preview.result.raster?.png && <img src={imageUrl(preview.result.raster.png)} data-testid="form-author-preview-image"
              id="form-author-preview-image" style={{ maxWidth: '100%', maxHeight: '60dvh', objectFit: 'contain', justifySelf: 'center', border: '1px solid var(--border)' }}
              alt={`Preview of page ${(preview.result.preview_page_index ?? pageIndex) + 1} with the new fields`} />}
            <p className="form-author-hint">Saving writes these fields into a separate PDF. You choose its name and location next.</p>
            <div className="form-author-actions">
              <button type="button" id="form-author-change" onClick={() => { invalidate(); restoreFocus(addText.current) }}
                disabled={locked || previewing}>Change fields</button>
              <button type="button" className="form-author-primary" id="form-author-save" onClick={() => void save()}
                disabled={working || previewing}>{saving ? 'Saving…' : 'Save a separate PDF…'}</button>
            </div>
          </section>}
        </>}
        {error && <p className="form-author-error" role="alert" data-testid="form-author-error">{error}</p>}
        <footer className="form-author-foot">Tab moves between controls. Escape closes this workspace. Saving creates a separate PDF.</footer>
      </>}
    </section>
  </div>, document.body)
}
