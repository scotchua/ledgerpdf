import { useEffect, useRef, useState } from 'react'
import { useDiscardGuard } from './DiscardPrompt'
import { createPortal } from 'react-dom'
import type {
  FormAuthorDraftFillResult,
  FormAuthorKind,
  FormAuthorOptionSpec,
  FormAuthorTabOrderMode,
  FormAuthorWidgetSpec,
  FormCalculationSpec,
  FormDateFormat,
  FormFormatSpec,
  FormAcrobatCalcStatus
} from '../../../shared/form-author'
import { inTabOrder } from '../../../shared/form-tab-order'
import { fieldBoxes, freeSpot, moveBox, overlapProblems, parseFieldList } from '../../../shared/form-author-layout'
import type { EditCopyOriginalRequest } from '../../../shared/edit-copy'
import type { BinderPageOriginal } from '../edit-copy-original'

/** Top-left normalized rectangle: [left, top, width, height], each 0..1 of the physical page. */
export type FormAuthorRect = [number, number, number, number]
export type FormAuthorFieldKind = FormAuthorKind

export interface FormAuthorSource { sourceId: string; name: string }

export interface FormAuthorPage {
  source_token: string
  page_index: number
  page_count: number
  png: string
  width_pt: number
  height_pt: number
}

export interface FormAuthorFieldDefinition {
  name: string
  kind: FormAuthorFieldKind
  page_index: number
  rect: FormAuthorRect
  description?: string
  required?: boolean
  read_only?: boolean
  default_value?: string | boolean
  options?: FormAuthorOptionSpec[]
  date_format?: FormDateFormat
  format?: FormFormatSpec
  calculation?: FormCalculationSpec
  allow_override?: boolean
  tab_index?: number
  widgets?: FormAuthorWidgetSpec[]
}

export interface FormAuthorPlan {
  source_token: string
  fields: FormAuthorFieldDefinition[]
  tab_order_mode?: FormAuthorTabOrderMode
}

export interface FormAuthorDraft extends FormAuthorFieldDefinition { id: string; autoReadOnly?: boolean }

export interface FormAuthorPreview {
  preview_id: string
  source_token: string
  fields: FormAuthorFieldDefinition[]
  preview_page_index?: number
  acrobat_calculations?: FormAcrobatCalcStatus[]
  raster?: { png: string; width: number; height: number }
}

export interface FormAuthorSaveResult { output: string }

export interface FormAuthorAdapter {
  chooseSource(): Promise<FormAuthorSource | null>
  openOriginal?(request: EditCopyOriginalRequest): Promise<FormAuthorSource & { pageIndex: number }>
  inspectPage(sourceId: string, pageIndex: number): Promise<FormAuthorPage>
  preview(sourceId: string, plan: FormAuthorPlan): Promise<FormAuthorPreview>
  draftFill?(
    sourceId: string,
    plan: FormAuthorPlan,
    draftValues: Record<string, string | boolean>,
    overrides?: Record<string, string>,
    resetOverrides?: string[]
  ): Promise<FormAuthorDraftFillResult>
  save(sourceId: string, plan: FormAuthorPlan, previewId: string): Promise<FormAuthorSaveResult | null>
  discardPreview?(sourceId: string, previewId: string): Promise<void> | void
  closeSource?(sourceId: string): Promise<void> | void
}

export interface FormAuthorWorkspaceProps {
  adapter: FormAuthorAdapter
  binderPage?: BinderPageOriginal | null
  onClose: () => void
  onUnsavedChange?: (unsaved: boolean) => void
}

type Axis = 'x' | 'y' | 'w' | 'h'
interface PreviewState { plan: FormAuthorPlan; result: FormAuthorPreview }
interface DragState {
  mode: 'move' | 'resize'
  id: string
  optionIndex?: number
  pointerId: number
  sx: number
  sy: number
  start: FormAuthorRect
  moved?: boolean
}

const MIN_SIZE: Record<FormAuthorFieldKind, [number, number]> = {
  text: [24, 12],
  date: [24, 12],
  dropdown: [24, 12],
  choice: [24, 12],
  signature: [40, 14],
  checkbox: [8, 8],
  radio: [8, 8]
}
const MAX_FIELDS = 100
const MAX_HISTORY = 50
const MAX_NAME_CHARS = 120
const NAME_RE = /^[\x21-\x2d\x2f-\x7e](?:[\x20-\x2d\x2f-\x7e]*[\x21-\x2d\x2f-\x7e])?$/
const RADIO_EXPORT_RE = /^[A-Za-z0-9_.-]{1,120}$/
const validName = (name: string): boolean => name.length <= MAX_NAME_CHARS && NAME_RE.test(name)
const kindLabel: Record<FormAuthorFieldKind, string> = {
  text: 'Text field',
  checkbox: 'Checkbox',
  dropdown: 'Dropdown',
  choice: 'Dropdown',
  radio: 'Radio group',
  date: 'Date field',
  signature: 'Blank signature slot'
}
const FOCUSABLE = 'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]'

const clamp = (n: number, lo: number, hi: number): number => Math.min(Math.max(n, lo), Math.max(lo, hi))
const round6 = (n: number): number => Math.round(n * 1e6) / 1e6
const fmt = (n: number): string => String(Math.round(n * 10) / 10)
const fmtInput = (n: number): string => String(Math.round(n * 100) / 100)
const pct = (n: number): string => `${Math.round(n * 1000) / 10}%`
function message(error: unknown): string {
  if (!(error instanceof Error) || !error.message) return 'This request could not be completed. Try again.'
  const cleaned = error.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim()
  return cleaned || 'This request could not be completed. Try again.'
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

function calcDependencies(calc: FormCalculationSpec | undefined): string[] {
  if (!calc) return []
  const refs = new Set<string>()
  const push = (v?: string): void => { if (v && v.trim()) refs.add(v.trim()) }
  calc.fields?.forEach(push)
  push(calc.minuend)
  calc.subtrahends?.forEach(push)
  push(calc.numerator)
  push(calc.denominator)
  push(calc.field)
  push(calc.then_field)
  push(calc.else_field)
  if (calc.op === 'formula' && calc.expression) {
    const clean = calc.expression.replace(/\[([^\]]+)\]/g, (_, n: string) => { push(n); return ' ' })
    const words = clean.match(/\b[A-Za-z_][A-Za-z0-9_]*\b/g) ?? []
    const fns = new Set(['SUM', 'DIFF', 'PROD', 'RATIO', 'PCT', 'ROUND', 'MIN', 'MAX', 'ABS', 'IF_BLANK', 'BLANK'])
    for (const w of words) if (!fns.has(w.toUpperCase())) push(w)
  }
  return [...refs]
}

function detectCalcIssues(drafts: FormAuthorDraft[]): string[] {
  const issues: string[] = []
  const byName = new Map(drafts.map(d => [d.name, d]))
  const depsMap = new Map<string, string[]>()
  for (const d of drafts) {
    if (!d.calculation) continue
    const deps = calcDependencies(d.calculation)
    depsMap.set(d.name, deps)
    for (const dep of deps) {
      if (!byName.has(dep)) issues.push(`Field "${d.name}" calculation references unknown field "${dep}".`)
    }
  }
  const color = new Map<string, number>()
  const dfs = (n: string): boolean => {
    color.set(n, 1)
    for (const dep of depsMap.get(n) ?? []) {
      if (!depsMap.has(dep)) continue
      if (color.get(dep) === 1) { issues.push(`Calculation cycle involving "${n}" and "${dep}".`); return true }
      if (!color.get(dep) && dfs(dep)) return true
    }
    color.set(n, 2)
    return false
  }
  for (const k of depsMap.keys()) if (!color.get(k)) dfs(k)
  return issues
}

function NumberField({ label, unit, value, min, max, disabled, onCommit }: {
  label: string; unit: string; value: number; min: number; max: number; disabled: boolean
  onCommit: (value: number) => void
}): React.JSX.Element {
  const [text, setText] = useState(fmtInput(value))
  const focused = useRef(false)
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

/** Keeps what is typed, commas and spaces included, and passes on the names it holds. */
function FieldListInput({ names, disabled, onNames }: {
  names: string[]; disabled: boolean; onNames: (names: string[]) => void
}): React.JSX.Element {
  const [text, setText] = useState(names.join(', '))
  const joined = names.join(',')
  useEffect(() => {
    setText(typed => parseFieldList(typed).join(',') === joined ? typed : joined.split(',').join(', '))
  }, [joined])
  return <input type="text" id="form-author-calc-fields" disabled={disabled} value={text}
    onChange={(event) => { setText(event.target.value); onNames(parseFieldList(event.target.value)) }}
    onBlur={() => setText(parseFieldList(text).join(', '))} />
}

const STYLES = `
.form-author-backdrop { position: fixed; inset: 0; z-index: 500; padding: 16px; display: grid; place-items: center; background: rgb(17 30 34 / 0.55); }
.form-author-workspace { display: flex; flex-direction: column; gap: 10px; width: min(1220px, 100%); max-height: calc(100dvh - 24px); overflow-y: auto; overscroll-behavior: contain; padding: 14px; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; box-shadow: 0 20px 60px rgb(0 0 0 / 0.28); }
.form-author-workspace > * { flex-shrink: 0; }
.form-author-workspace h2, .form-author-workspace h3, .form-author-workspace h4, .form-author-workspace p { margin: 0; }
.form-author-workspace h2 { font-size: 19px; }
.form-author-workspace h3 { font-size: 14px; }
.form-author-workspace h4 { font-size: 13px; }
.form-author-workspace button { min-height: 32px; }
.form-author-head, .form-author-source, .form-author-pages, .form-author-actions, .form-author-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.form-author-head, .form-author-pages { justify-content: space-between; }
.form-author-head { border-bottom: 1px solid var(--border); padding-bottom: 8px; }
.form-author-head p, .form-author-foot, .form-author-hint { color: var(--muted); }
.form-author-source span { font-weight: 600; overflow-wrap: anywhere; }
.form-author-pages label { display: flex; align-items: center; gap: 6px; }
.form-author-pages input { width: 68px; text-align: center; }
.form-author-toolbar { padding: 6px 8px; background: var(--bg-subtle, #f4f7f8); border: 1px solid var(--border); border-radius: 6px; justify-content: space-between; }
.form-author-toolbar-group { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.form-author-content { display: grid; grid-template-columns: minmax(280px, 48%) minmax(300px, 1fr); gap: 14px; }
.form-author-stage { align-self: start; min-width: 0; overflow: auto; max-height: 76dvh; border: 1px solid var(--border); padding: 6px; background: #e8ecee; }
.form-author-page { position: relative; margin: 0 auto; background: #eee; border: 1px solid var(--border); box-shadow: 0 2px 8px rgb(0 0 0 / 0.12); touch-action: pan-y; }
.form-author-page img { position: absolute; inset: 0; display: block; width: 100%; height: 100%; user-select: none; -webkit-user-drag: none; pointer-events: none; }
.form-author-box { position: absolute; box-sizing: border-box; border: 1px solid #12687e; background: rgb(31 160 192 / 0.16); cursor: move; touch-action: none; font-size: 11px; line-height: 1.2; }
.form-author-box.is-checkbox, .form-author-box.is-radio { border-style: dashed; }
.form-author-box.is-signature { border-style: dotted; background: rgb(220 170 60 / 0.16); }
.form-author-box.is-selected { border: 2px solid #b84e00; background: rgb(255 172 55 / 0.26); }
.form-author-box.is-multi { outline: 2px dashed #0d5c6f; }
.form-author-box:focus-visible { outline: 3px solid #1a1a1a; outline-offset: 1px; }
.form-author-box > span { display: block; box-sizing: border-box; max-height: 100%; padding: 1px 3px; pointer-events: none; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.form-author-box > span.form-author-handle { pointer-events: auto; }
.form-author-box > .form-author-tab-badge { position: absolute; z-index: 1; top: -7px; right: -7px; max-height: none; overflow: visible; background: #0e4f60; color: #fff; font-size: 10px; padding: 0 4px; pointer-events: none; }
.form-author-handle { position: absolute; right: 0; bottom: 0; width: 14px; height: 14px; cursor: nwse-resize; touch-action: none; background: #b84e00; }
.form-author-detail { display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.form-author-add { display: flex; flex-wrap: wrap; gap: 6px; }
.form-author-list { display: flex; flex-direction: column; gap: 4px; max-height: min(26dvh, 220px); overflow-y: auto; border: 1px solid var(--border); padding: 4px; }
.form-author-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto auto auto; gap: 4px; align-items: center; }
.form-author-row button.form-author-pick { display: grid; gap: 2px; text-align: left; white-space: normal; min-width: 0; }
.form-author-row button.is-selected { background: #fff0dd; border-color: #b84e00; }
.form-author-row strong, .form-author-row small { overflow-wrap: anywhere; }
.form-author-row small, .form-author-count { font-size: 12px; color: var(--muted); }
.form-author-editor { display: grid; gap: 8px; padding: 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); }
.form-author-editor label:not(.form-author-number):not(.form-author-inline-check) { display: grid; gap: 4px; font-size: 13px; }
.form-author-editor input[type='text'], .form-author-editor input[type='number'] { width: 100%; font: 13px var(--ui); padding: 6px 8px; box-sizing: border-box; }
.form-author-editor select { width: 100%; min-height: 36px; font: 13px var(--ui); padding: 4px 6px; }
.form-author-inline-row { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
.form-author-inline-check { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer; }
.form-author-numbers { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.form-author-number { display: grid; gap: 4px; font-size: 12px; }
.form-author-subbox { border-top: 1px solid var(--border); padding-top: 8px; display: grid; gap: 6px; }
.form-author-opt-row { display: grid; grid-template-columns: 1fr 1fr auto; gap: 6px; align-items: center; }
.form-author-actions { justify-content: flex-end; }
.form-author-primary { background: var(--primary); color: white; }
.form-author-problems { margin: 0; padding-left: 18px; color: var(--warning); font-size: 13px; }
.form-author-error, .form-author-warn { color: var(--warning); font-size: 13px; }
.form-author-notice { color: var(--primary); font-size: 13px; }
.form-author-draft-panel { border: 2px solid var(--primary); border-radius: 6px; padding: 12px; display: grid; gap: 10px; background: var(--surface); }
.form-author-draft-grid { display: grid; grid-template-columns: minmax(240px, 44%) minmax(260px, 1fr); gap: 12px; }
.form-author-preview { display: grid; gap: 8px; border-top: 1px solid var(--border); padding-top: 10px; }
.form-author-preview ol { margin: 0; padding-left: 22px; display: grid; gap: 4px; }
.form-author-preview li { overflow-wrap: anywhere; }
.form-author-foot { border-top: 1px solid var(--border); padding-top: 8px; font-size: 12px; }
.form-author-saved { display: grid; gap: 12px; padding: 24px 0; }
.form-author-saved p { overflow-wrap: anywhere; user-select: text; }
@media (prefers-contrast: more) {
  .form-author-workspace, .form-author-editor, .form-author-box { border-width: 2px; border-color: CanvasText; }
  .form-author-box.is-selected { outline: 3px solid Highlight; }
}
@media (pointer: coarse), (max-width: 820px) {
  .form-author-backdrop { padding: 0; }
  .form-author-workspace { width: 100%; min-height: 100dvh; max-height: 100dvh; border: 0; border-radius: 0; padding: 10px; }
  .form-author-workspace button { min-height: 44px; }
  .form-author-handle { width: 22px; height: 22px; }
}
@media (max-width: 820px) {
  .form-author-content, .form-author-draft-grid { grid-template-columns: 1fr; }
}
`

export function FormAuthorWorkspace({ adapter, binderPage = null, onClose, onUnsavedChange }: FormAuthorWorkspaceProps): React.JSX.Element {
  const adapterRef = useRef(adapter)
  adapterRef.current = adapter
  const initialBinderPageRef = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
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
  const pendingFocus = useRef<{ id: string; select: boolean } | null>(null)

  const [source, setSource] = useState<FormAuthorSource | null>(null)
  const [pageIndex, setPageIndex] = useState(0)
  const [pageDraft, setPageDraft] = useState('1')
  const [pageCount, setPageCount] = useState<number | null>(null)
  const [page, setPage] = useState<FormAuthorPage | null>(null)
  const [drafts, setDrafts] = useState<FormAuthorDraft[]>([])
  const [undoStack, setUndoStack] = useState<FormAuthorDraft[][]>([])
  const [redoStack, setRedoStack] = useState<FormAuthorDraft[][]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [selectedOptIdx, setSelectedOptIdx] = useState<number>(0)
  const [multiIds, setMultiIds] = useState<Set<string>>(new Set())
  const [tabMode, setTabMode] = useState<FormAuthorTabOrderMode>('explicit')
  const [showTabOrder, setShowTabOrder] = useState(false)
  const [zoomPct, setZoomPct] = useState(100)
  const [preview, setPreview] = useState<PreviewState | null>(null)
  const [draftMode, setDraftMode] = useState(false)
  const [draftValues, setDraftValues] = useState<Record<string, string | boolean>>({})
  const [draftOverrides, setDraftOverrides] = useState<Record<string, string>>({})
  const [draftResult, setDraftResult] = useState<FormAuthorDraftFillResult | null>(null)
  const [draftTesting, setDraftTesting] = useState(false)
  const [mirrorPage, setMirrorPage] = useState('2')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [saved, setSaved] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [loading, setLoading] = useState(false)
  const [choosing, setChoosing] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [saving, setSaving] = useState(false)
  const draftsRef = useRef<FormAuthorDraft[]>(drafts)
  draftsRef.current = drafts
  sourceRef.current = source
  previewRef.current = preview

  const current = page && page.page_index === pageIndex ? page : null
  const selected = drafts.find(item => item.id === selectedId) ?? null
  const editing = current && selected &&
    (selected.page_index === pageIndex ||
      (selected.kind === 'radio' && selected.options?.some(o => (o.page_number ?? selected.page_index + 1) - 1 === pageIndex)))
    ? selected : null
  const working = choosing || loading || saving || draftTesting
  const locked = saving || choosing || draftTesting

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
    if (item.kind === 'radio') {
      if (!item.options || item.options.length < 2) return 'Radio group needs at least 2 options.'
      for (const opt of item.options) {
        const r = opt.rect ?? item.rect
        const d = pageSizes.current.get((opt.page_number ?? item.page_index + 1) - 1) ?? dims
        if (r[2] * d[0] < minW - 0.05 || r[3] * d[1] < minH - 0.05)
          return `Radio option "${opt.label}" must be at least ${minW} by ${minH} points.`
      }
      return ''
    }
    const w = item.rect[2] * dims[0], h = item.rect[3] * dims[1]
    return w < minW - 0.05 || h < minH - 0.05
      ? `${kindLabel[item.kind]} must be at least ${minW} by ${minH} points (now ${fmt(w)} by ${fmt(h)}).` : ''
  }

  const optionsMessage = (item: FormAuthorDraft): string => {
    if (item.kind !== 'dropdown' && item.kind !== 'choice' && item.kind !== 'radio') return ''
    const opts = item.options ?? []
    if (item.kind === 'radio' && opts.length < 2) return 'Radio group requires at least 2 options.'
    if ((item.kind === 'dropdown' || item.kind === 'choice') && opts.length < 1) return 'Dropdown requires at least 1 option.'
    const vals = new Set<string>(), lbls = new Set<string>()
    for (const o of opts) {
      if (!o.value.trim() || !o.label.trim()) return 'Option values and labels cannot be blank.'
      if (item.kind === 'radio' && !RADIO_EXPORT_RE.test(o.value)) return `Radio value "${o.value}" must use ASCII letters, digits, _, . or -.`
      if (vals.has(o.value) || lbls.has(o.label)) return 'Option export values and visible labels must be unique.'
      vals.add(o.value); lbls.add(o.label)
    }
    if (opts.some(o => opts.some(other => other !== o && o.value === other.label)))
      return 'An option export value cannot equal another option display label.'
    return ''
  }

  const problems: string[] = []
  if (drafts.length > MAX_FIELDS) problems.push(`A form can hold at most ${MAX_FIELDS} new fields. Remove ${drafts.length - MAX_FIELDS}.`)
  drafts.forEach((item, index) => {
    const label = `Field ${index + 1} on page ${item.page_index + 1}`
    const nm = nameMessage(item.name)
    if (nm) problems.push(`${label}${item.name ? ` ("${item.name}")` : ''}: ${nm}`)
    const sz = sizeMessage(item)
    if (sz) problems.push(`${label}: ${sz}`)
    const om = optionsMessage(item)
    if (om) problems.push(`${label}: ${om}`)
  })
  problems.push(...detectCalcIssues(drafts), ...overlapProblems(drafts))

  const canPreview = !!source && !!tokenRef.current && !stale && drafts.length > 0 && problems.length === 0 &&
    !saving && !choosing && !previewing && !draftTesting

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
    setDraftResult(null)
    setError('')
    setNotice('')
  }

  const lost = saved || !drafts.length ? null
    : `${drafts.length} ${drafts.length === 1 ? 'field is' : 'fields are'} not saved in a PDF yet.`
  const guard = useDiscardGuard(saving || previewing || draftTesting, !!lost, onUnsavedChange)

  const close = (): void => {
    if (saveInFlight.current) return
    if (guard.asking) { guard.keep(); return }
    guard.guard(lost && `${lost} Close and lose ${drafts.length === 1 ? 'it' : 'them'}?`, 'Close without saving', leave)
  }
  const leave = (): void => {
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
  }, [choosing, loading, previewing, saving, page, saved, preview, draftMode])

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

  const pushHistory = (snapshot: FormAuthorDraft[]): void => {
    setUndoStack(prev => [...prev.slice(-(MAX_HISTORY - 1)), snapshot])
    setRedoStack([])
  }

  const mutate = (change: (rows: FormAuthorDraft[]) => FormAuthorDraft[], recordHistory = true): void => {
    if (locked) return
    invalidate()
    const prev = draftsRef.current
    const next = change(prev)
    if (recordHistory) pushHistory(prev)
    draftsRef.current = next
    setDrafts(next)
  }
  const updateDraft = (id: string, patch: Partial<FormAuthorDraft>, recordHistory = true): void =>
    mutate(rows => rows.map(row => row.id === id ? { ...row, ...patch } : row), recordHistory)

  const undo = (): void => {
    if (!undoStack.length || locked) return
    invalidate()
    const currentSnapshot = draftsRef.current
    const prev = undoStack[undoStack.length - 1]
    setUndoStack(s => s.slice(0, -1))
    setRedoStack(r => [...r, currentSnapshot])
    draftsRef.current = prev
    setDrafts(prev)
    setNotice('Undid last form edit.')
  }
  const redo = (): void => {
    if (!redoStack.length || locked) return
    invalidate()
    const currentSnapshot = draftsRef.current
    const nxt = redoStack[redoStack.length - 1]
    setRedoStack(r => r.slice(0, -1))
    setUndoStack(s => [...s, currentSnapshot])
    draftsRef.current = nxt
    setDrafts(nxt)
    setNotice('Redid form edit.')
  }

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setNotice(initial.reason)
      return
    }
    const openOriginal = adapterRef.current.openOriginal
    if (!openOriginal) return
    const run = ++opGen.current
    setChoosing(true)
    setError('')
    setNotice('')
    void (async () => {
      try {
        const opened = await openOriginal(initial.request)
        if (run !== opGen.current) {
          try { void Promise.resolve(adapterRef.current.closeSource?.(opened.sourceId)).catch(() => {}) } catch { /* ignore */ }
          return
        }
        const prior = sourceRef.current
        if (prior) { try { void Promise.resolve(adapterRef.current.closeSource?.(prior.sourceId)).catch(() => {}) } catch { /* ignore */ } }
        discard()
        ++inspectGen.current
        tokenRef.current = null
        pageSizes.current.clear()
        pendingFocus.current = null
        setSource({ sourceId: opened.sourceId, name: opened.name })
        setPageIndex(opened.pageIndex)
        setPageDraft(String(opened.pageIndex + 1))
        setPageCount(null)
        setPage(null)
        setDrafts([])
        setUndoStack([])
        setRedoStack([])
        setSelectedId(null)
        setMultiIds(new Set())
        setDraftMode(false)
        setDraftValues({})
        setDraftOverrides({})
        setDraftResult(null)
        setPreview(null)
        setSaved(null)
        setStale(false)
        setNotice('')
      } catch (reason) {
        if (run === opGen.current) setNotice(message(reason))
      } finally {
        if (run === opGen.current) setChoosing(false)
      }
    })()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openAgain])

  const choose = async (): Promise<void> => {
    if (saving || draftTesting || previewing) return
    const trigger = chooser.current
    const run = ++opGen.current
    setDraftTesting(false)
    setChoosing(true)
    setError('')
    try {
      const picked = await adapterRef.current.chooseSource()
      if (run !== opGen.current) {
        if (picked) { try { void Promise.resolve(adapterRef.current.closeSource?.(picked.sourceId)).catch(() => {}) } catch { /* ignore */ } }
        return
      }
      if (!picked) {
        setNotice('No PDF was chosen. Nothing changed.')
        if (!sourceRef.current) setOpenAgain(n => n + 1)
        return
      }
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
      setUndoStack([])
      setRedoStack([])
      setSelectedId(null)
      setMultiIds(new Set())
      setDraftMode(false)
      setDraftValues({})
      setDraftOverrides({})
      setDraftResult(null)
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

  const uniqueName = (base: string, list: FormAuthorDraft[]): string => {
    const taken = new Set(list.map(item => item.name))
    let n = 1
    while (taken.has(`${base}_${n}`)) ++n
    return `${base}_${n}`
  }

  const takenOn = (page: number, list: FormAuthorDraft[]): FormAuthorRect[] =>
    list.flatMap(fieldBoxes).filter(box => box.page_index === page).map(box => box.rect)

  const addDraft = (kind: FormAuthorFieldKind): void => {
    if (!current || locked || stale || drafts.length >= MAX_FIELDS) return
    const W = current.width_pt, H = current.height_pt
    const baseMap: Record<FormAuthorFieldKind, string> = {
      text: 'Text_field',
      checkbox: 'Checkbox',
      dropdown: 'Dropdown',
      choice: 'Dropdown',
      radio: 'Radio_group',
      date: 'Date_field',
      signature: 'Signature_slot'
    }
    const name = uniqueName(baseMap[kind], drafts)
    const dims: Record<FormAuthorFieldKind, [number, number]> = {
      text: [144, 24],
      date: [120, 24],
      dropdown: [144, 24],
      choice: [144, 24],
      signature: [180, 32],
      checkbox: [14, 14],
      radio: [160, 20]
    }
    const [rw, rh] = dims[kind]
    const w = Math.min(rw, W), h = Math.min(rh, H)
    const start: FormAuthorRect = [round6(clamp(0.1, 0, 1 - w / W)), round6(clamp(0.1, 0, 1 - h / H)), round6(w / W), round6(h / H)]
    const rect = moveBox(start, freeSpot([start], takenOn(pageIndex, drafts), [12 / W, 12 / H]))

    const hasCustomTabs = drafts.some(d => d.tab_index !== undefined)
    const draft: FormAuthorDraft = {
      id: `draft-${++counter.current}`,
      kind,
      name,
      page_index: pageIndex,
      rect,
      ...(hasCustomTabs ? { tab_index: drafts.length } : {}),
      ...(kind === 'dropdown' || kind === 'choice' ? {
        options: [
          { value: 'opt1', label: 'Option 1' },
          { value: 'opt2', label: 'Option 2' }
        ]
      } : {}),
      ...(kind === 'radio' ? {
        options: [
          { value: 'yes', label: 'Yes', page_number: pageIndex + 1, rect: [rect[0], rect[1], round6(14 / W), round6(14 / H)] },
          { value: 'no', label: 'No', page_number: pageIndex + 1, rect: [round6(clamp(rect[0] + 0.10, 0, 1 - 14 / W)), rect[1], round6(14 / W), round6(14 / H)] }
        ]
      } : {}),
      ...(kind === 'date' ? { date_format: 'YYYY-MM-DD' as FormDateFormat } : {})
    }
    pageSizes.current.set(pageIndex, [W, H])
    pendingFocus.current = { id: draft.id, select: true }
    mutate(rows => [...rows, draft])
    setSelectedId(draft.id)
    setSelectedOptIdx(0)
    setMultiIds(new Set([draft.id]))
    setNotice(`${draft.name} added on page ${pageIndex + 1}.`)
  }

  const duplicateSelected = (): void => {
    if (!current || locked || drafts.length >= MAX_FIELDS) return
    const targets = drafts.filter(d => d.id === selectedId || multiIds.has(d.id))
    if (!targets.length) return
    if (drafts.length + targets.length > MAX_FIELDS) {
      setError(`Cannot duplicate: would exceed ${MAX_FIELDS} fields.`); return
    }
    const created: FormAuthorDraft[] = []
    const currentPool = [...drafts]
    const hasCustomTabs = drafts.some(d => d.tab_index !== undefined)
    for (const src of targets) {
      const nextName = uniqueName(`${src.name}_copy`, currentPool)
      const dims = pageSizes.current.get(src.page_index) ?? [612, 792]
      const group = fieldBoxes(src).filter(box => box.page_index === src.page_index).map(box => box.rect)
      const by = freeSpot(group.length ? group : [src.rect], takenOn(src.page_index, currentPool), [12 / dims[0], 12 / dims[1]])
      const shift = (rect: FormAuthorRect): FormAuthorRect => {
        const moved = moveBox(rect, by)
        return [round6(clamp(moved[0], 0, 1 - rect[2])), round6(clamp(moved[1], 0, 1 - rect[3])), rect[2], rect[3]]
      }
      const nr = shift(src.rect)
      const clone: FormAuthorDraft = {
        ...structuredClone(src),
        id: `draft-${++counter.current}`,
        name: nextName,
        rect: nr,
        ...(hasCustomTabs ? { tab_index: currentPool.length } : { tab_index: undefined }),
        ...(src.widgets?.length ? {
          widgets: [{ ...src.widgets[0], page_number: src.page_index + 1, rect: nr }, ...src.widgets.slice(1)]
        } : {}),
        ...(src.kind === 'radio' && src.options ? {
          options: src.options.map((o) => ({
            ...o,
            rect: o.rect ? shift(o.rect) : undefined
          }))
        } : {})
      }
      currentPool.push(clone)
      created.push(clone)
    }
    mutate(rows => {
      const next = [...rows, ...created]
      return hasCustomTabs ? next.map((r, i) => ({ ...r, tab_index: i })) : next
    })
    const last = created[created.length - 1]
    setSelectedId(last.id)
    setSelectedOptIdx(0)
    setMultiIds(new Set(created.map(c => c.id)))
    setNotice(`Duplicated ${created.length} field${created.length === 1 ? '' : 's'}.`)
  }

  const alignSelected = (mode: 'left' | 'top' | 'center' | 'width' | 'distribute'): void => {
    if (!current || locked) return
    const targets = drafts.filter(d => d.page_index === pageIndex && d.kind !== 'radio' && (d.id === selectedId || multiIds.has(d.id)))
    if (targets.length < 2) return
    const ids = new Set(targets.map(t => t.id))
    const anchor = targets[0].rect
    const withSyncedRect = (r: FormAuthorDraft, nr: FormAuthorRect): FormAuthorDraft => ({
      ...r,
      rect: nr,
      ...(r.widgets?.length ? { widgets: [{ ...r.widgets[0], page_number: r.page_index + 1, rect: nr }, ...r.widgets.slice(1)] } : {})
    })
    if (mode === 'left') {
      mutate(rows => rows.map(r => ids.has(r.id) ? withSyncedRect(r, [anchor[0], r.rect[1], round6(clamp(r.rect[2], 0, 1 - anchor[0])), r.rect[3]]) : r))
    } else if (mode === 'top') {
      mutate(rows => rows.map(r => ids.has(r.id) ? withSyncedRect(r, [r.rect[0], anchor[1], r.rect[2], round6(clamp(r.rect[3], 0, 1 - anchor[1]))]) : r))
    } else if (mode === 'center') {
      const cx = anchor[0] + anchor[2] / 2
      mutate(rows => rows.map(r => {
        if (!ids.has(r.id)) return r
        const nx = round6(clamp(cx - r.rect[2] / 2, 0, 1 - r.rect[2]))
        return withSyncedRect(r, [nx, r.rect[1], r.rect[2], r.rect[3]])
      }))
    } else if (mode === 'width') {
      mutate(rows => rows.map(r => ids.has(r.id) ? withSyncedRect(r, [r.rect[0], r.rect[1], round6(clamp(anchor[2], 0, 1 - r.rect[0])), r.rect[3]]) : r))
    } else if (mode === 'distribute' && targets.length >= 3) {
      const sorted = [...targets].sort((a, b) => a.rect[1] - b.rect[1])
      const firstY = sorted[0].rect[1]
      const lastY = sorted[sorted.length - 1].rect[1]
      const step = (lastY - firstY) / (sorted.length - 1)
      const posMap = new Map(sorted.map((s, idx) => [s.id, round6(clamp(firstY + idx * step, 0, 1 - s.rect[3]))]))
      mutate(rows => rows.map(r => posMap.has(r.id) ? withSyncedRect(r, [r.rect[0], posMap.get(r.id)!, r.rect[2], r.rect[3]]) : r))
    }
    setNotice(`Aligned ${targets.length} selected fields (${mode}).`)
  }

  const moveTabOrder = (id: string, delta: -1 | 1): void => {
    if (locked) return
    const shown = inTabOrder(drafts, tabMode)
    const idx = shown.findIndex(d => d.id === id)
    if (idx < 0 || shown[idx + delta]?.page_index !== shown[idx].page_index) return
    setTabMode('explicit')
    mutate(rows => {
      const copy = inTabOrder(rows, tabMode)
      const [item] = copy.splice(idx, 1)
      copy.splice(idx + delta, 0, item)
      return copy.map((r, i) => ({ ...r, tab_index: i }))
    })
  }

  const sortTabOrderByReading = (dir: 'row' | 'column'): void => {
    if (locked) return
    mutate(rows => {
      return inTabOrder(rows, dir).map((r, i) => ({ ...r, tab_index: i }))
    })
    setTabMode(dir)
    setNotice(`Sorted tab order by ${dir}.`)
  }

  const selectDraft = (item: FormAuthorDraft, shift = false): void => {
    if (locked) return
    if (shift) {
      setMultiIds(prev => {
        const next = new Set(prev)
        if (next.has(item.id)) next.delete(item.id)
        else next.add(item.id)
        return next
      })
      setSelectedId(item.id)
      return
    }
    setMultiIds(new Set([item.id]))
    setSelectedOptIdx(0)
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
    if (locked) return
    const index = drafts.findIndex(row => row.id === item.id)
    const neighbour = drafts[index + 1] ?? drafts[index - 1] ?? null
    mutate(rows => {
      const kept = rows.filter(row => row.id !== item.id)
      const hasCustom = kept.some(r => r.tab_index !== undefined)
      return hasCustom ? kept.map((r, i) => ({ ...r, tab_index: i })) : kept
    })
    if (selectedId === item.id) setSelectedId(null)
    setMultiIds(prev => { const n = new Set(prev); n.delete(item.id); return n })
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

  const beginDrag = (event: React.PointerEvent<HTMLElement>, item: FormAuthorDraft,
    mode: DragState['mode'], optionIndex?: number): void => {
    if (locked || (event.pointerType === 'mouse' && event.button !== 0)) return
    event.stopPropagation()
    if (event.shiftKey) {
      selectDraft(item, true)
      return
    }
    setSelectedId(item.id)
    setSelectedOptIdx(optionIndex ?? 0)
    setMultiIds(new Set([item.id]))
    const startRect = optionIndex !== undefined && item.options?.[optionIndex]?.rect
      ? item.options[optionIndex].rect!
      : item.rect
    drag.current = { mode, id: item.id, optionIndex, pointerId: event.pointerId, sx: event.clientX, sy: event.clientY, start: startRect, moved: false }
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
    if (!row) return
    if (sameRect(active.start, next) && !active.moved) return
    if (!active.moved) {
      active.moved = true
      pushHistory(draftsRef.current)
    }
    if (active.optionIndex !== undefined && row.options) {
      const opts = row.options.map((o, idx) => idx === active.optionIndex ? { ...o, rect: next } : o)
      updateDraft(active.id, { options: opts }, false)
    } else if (!sameRect(row.rect, next)) {
      const syncedWidgets = row.widgets?.length
        ? [{ ...row.widgets[0], page_number: row.page_index + 1, rect: next }, ...row.widgets.slice(1)]
        : undefined
      updateDraft(active.id, { rect: next, ...(syncedWidgets ? { widgets: syncedWidgets } : {}) }, false)
    }
  }

  const endDrag = (event: React.PointerEvent<HTMLElement>): void => {
    if (drag.current?.pointerId === event.pointerId) drag.current = null
  }

  const boxKeys = (event: React.KeyboardEvent<HTMLElement>, item: FormAuthorDraft, optionIndex?: number): void => {
    const mod = event.ctrlKey || event.metaKey
    if (mod && event.key.toLowerCase() === 'd') { event.preventDefault(); duplicateSelected(); return }
    if (mod && event.key.toLowerCase() === 'z') {
      event.preventDefault()
      if (event.shiftKey) redo(); else undo()
      return
    }
    const delta: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
    const step = delta[event.key]
    if (!step || !current || locked || mod) return
    event.preventDefault()
    const amount = event.altKey ? 10 : 1
    const baseRect = (item.kind === 'radio' && optionIndex !== undefined && item.options?.[optionIndex]?.rect)
      ? item.options[optionIndex].rect!
      : item.rect
    const [x, y, w, h] = baseRect
    const dx = step[0] * amount / current.width_pt, dy = step[1] * amount / current.height_pt
    const [minW, minH] = MIN_SIZE[item.kind]
    const next: FormAuthorRect = event.shiftKey
      ? [x, y, round6(clamp(w + dx, minW / current.width_pt, 1 - x)), round6(clamp(h + dy, minH / current.height_pt, 1 - y))]
      : [round6(clamp(x + dx, 0, 1 - w)), round6(clamp(y + dy, 0, 1 - h)), w, h]
    if (item.kind === 'radio' && optionIndex !== undefined && item.options) {
      if (!sameRect(baseRect, next)) {
        const opts = item.options.map((o, idx) => idx === optionIndex ? { ...o, rect: next } : o)
        updateDraft(item.id, { options: opts })
      }
      return
    }
    if (!sameRect(item.rect, next)) {
      const syncedWidgets = item.widgets?.length
        ? [{ ...item.widgets[0], page_number: item.page_index + 1, rect: next }, ...item.widgets.slice(1)]
        : undefined
      updateDraft(item.id, { rect: next, ...(syncedWidgets ? { widgets: syncedWidgets } : {}) })
    }
  }

  const planFrom = (rows: FormAuthorDraft[], token: string): FormAuthorPlan => {
    const isSimple = rows.every(r =>
      (r.kind === 'text' || r.kind === 'checkbox') &&
      !r.description && !r.required && !r.read_only && r.default_value === undefined &&
      !r.options && !r.date_format && (!r.format || r.format.kind === 'none') &&
      !r.calculation && r.allow_override !== false && r.tab_index === undefined && !r.widgets
    ) && tabMode === 'explicit'
    return {
      source_token: token,
      ...(isSimple ? {} : { tab_order_mode: tabMode }),
      fields: rows.map((row) => {
        const base: FormAuthorFieldDefinition = {
          name: row.name,
          kind: row.kind,
          page_index: row.page_index,
          rect: [...row.rect] as FormAuthorRect
        }
        if (row.description) base.description = row.description
        if (row.required) base.required = true
        if (row.read_only) base.read_only = true
        if (row.default_value !== undefined) base.default_value = row.default_value
        if ((row.kind === 'dropdown' || row.kind === 'choice' || row.kind === 'radio') && row.options) base.options = row.options
        if (row.kind === 'date' && row.date_format) base.date_format = row.date_format
        if (row.kind === 'text' && row.format && row.format.kind !== 'none') base.format = row.format
        if (row.kind === 'text' && row.calculation) base.calculation = row.calculation
        if (row.kind === 'text' && row.calculation && row.allow_override === false) base.allow_override = false
        if (row.tab_index !== undefined) base.tab_index = row.tab_index
        if (row.kind !== 'radio' && row.widgets) base.widgets = row.widgets
        return base
      })
    }
  }

  const runDraftFillTest = async (): Promise<void> => {
    const token = tokenRef.current
    if (!source || !token || !adapterRef.current.draftFill || problems.length > 0 || draftTesting) return
    const run = ++opGen.current
    setDraftTesting(true)
    setError('')
    try {
      const plan = planFrom(drafts, token)
      const res = await adapterRef.current.draftFill(source.sourceId, plan, draftValues, draftOverrides)
      if (run !== opGen.current) return
      setDraftResult(res)
      setNotice('Draft test fill evaluated in memory (no PDF written to disk).')
    } catch (reason) {
      if (run === opGen.current) setError(message(reason))
    } finally {
      setDraftTesting(false)
    }
  }

  const makePreview = async (): Promise<void> => {
    const token = tokenRef.current
    if (!source || !token || !canPreview) return
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const plan = planFrom(drafts, token)
    const sid = source.sourceId
    discard()
    const run = ++opGen.current
    setDraftTesting(false)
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

  const activeRadioOpt = editing?.kind === 'radio' ? (
    (editing.options?.[selectedOptIdx] && ((editing.options[selectedOptIdx].page_number ?? editing.page_index + 1) - 1 === pageIndex))
      ? editing.options[selectedOptIdx]
      : editing.options?.find(o => (o.page_number ?? editing.page_index + 1) - 1 === pageIndex)
  ) : undefined
  const activeRect = (activeRadioOpt?.rect ?? editing?.rect)
  const rectPt = editing && current && activeRect ? {
    x: activeRect[0] * current.width_pt, y: activeRect[1] * current.height_pt,
    w: activeRect[2] * current.width_pt, h: activeRect[3] * current.height_pt
  } : null
  const commit = (axis: Axis) => (value: number): void => {
    if (!editing || !current || !activeRect) return
    const next = rectFromPoints(activeRect, current, axis, value, editing.kind)
    if (!next || sameRect(next, activeRect)) return
    if (editing.kind === 'radio' && editing.options) {
      const idx = activeRadioOpt ? editing.options.indexOf(activeRadioOpt) : 0
      const opts = editing.options.map((o, j) => j === idx ? { ...o, rect: next } : o)
      updateDraft(editing.id, { options: opts })
      return
    }
    const syncedWidgets = editing.widgets?.length
      ? [{ ...editing.widgets[0], page_number: editing.page_index + 1, rect: next }, ...editing.widgets.slice(1)]
      : undefined
    updateDraft(editing.id, { rect: next, ...(syncedWidgets ? { widgets: syncedWidgets } : {}) })
  }
  const tabOrdered = inTabOrder(drafts, tabMode)
  const effectiveTabOrder = new Map(tabOrdered.map((d, idx) => [d.id, idx + 1]))
  const nameProblem = editing ? nameMessage(editing.name) : ''
  const sizeProblem = editing ? sizeMessage(editing) : ''
  const optProblem = editing ? optionsMessage(editing) : ''
  const here = current ? drafts.filter(item =>
    item.page_index === pageIndex ||
    (item.kind === 'radio' && item.options?.some(o => (o.page_number ?? item.page_index + 1) - 1 === pageIndex))
  ) : []
  const multiOnPage = here.filter(d => d.kind !== 'radio' && (d.id === selectedId || multiIds.has(d.id))).length

  return createPortal(<div className="form-author-backdrop" data-testid="form-author-backdrop">
    <style>{STYLES}</style>
    <section ref={dialog} role="dialog" aria-modal="true" aria-label="Create a fillable PDF" tabIndex={-1}
      id="form-author-workspace" data-testid="form-author-workspace" className="form-author-workspace" onKeyDown={trapKeys}>
      <header className="form-author-head">
        <div><h2>Create a fillable PDF</h2>
          <p>Choose a saved PDF and design accessible, calculated fields. Saving creates a separate copy.</p></div>
        <button type="button" aria-label="Close fillable PDF workspace" id="form-author-close" onClick={close} disabled={saving}>Close</button>
      </header>
      {guard.prompt}
      {saved ? <div className="form-author-saved" role="status" data-testid="form-author-saved">
        <h3>Fillable PDF saved</h3><p>{saved}</p>
        <button ref={doneButton} type="button" id="form-author-done" onClick={close}>Done</button>
      </div> : <>
        <div className="form-author-source">
          <button ref={chooser} type="button" id="form-author-choose" onClick={() => guard.guard(
            lost && `${lost} Another PDF replaces ${drafts.length === 1 ? 'it' : 'them'}.`, 'Continue without saving', () => void choose())} disabled={saving || previewing || draftTesting}>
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

          <div className="form-author-toolbar" role="toolbar" aria-label="Form layout and editing controls">
            <div className="form-author-toolbar-group">
              <button type="button" id="form-author-undo" onClick={undo} disabled={locked || !undoStack.length}>Undo</button>
              <button type="button" id="form-author-redo" onClick={redo} disabled={locked || !redoStack.length}>Redo</button>
              <button type="button" id="form-author-duplicate" onClick={duplicateSelected}
                disabled={locked || !selected || drafts.length >= MAX_FIELDS}>Duplicate</button>
              <button type="button" onClick={() => alignSelected('left')} disabled={locked || multiOnPage < 2}>Align left</button>
              <button type="button" onClick={() => alignSelected('top')} disabled={locked || multiOnPage < 2}>Align top</button>
              <button type="button" onClick={() => alignSelected('center')} disabled={locked || multiOnPage < 2}>Align center</button>
              <button type="button" onClick={() => alignSelected('width')} disabled={locked || multiOnPage < 2}>Match width</button>
              <button type="button" onClick={() => alignSelected('distribute')} disabled={locked || multiOnPage < 3}>Distribute</button>
            </div>
            <div className="form-author-toolbar-group">
              <button type="button" aria-label="Zoom out" onClick={() => setZoomPct(z => clamp(z - 25, 50, 200))}>-</button>
              <span aria-label="Canvas zoom">{zoomPct}%</span>
              <button type="button" aria-label="Zoom in" onClick={() => setZoomPct(z => clamp(z + 25, 50, 200))}>+</button>
              <button type="button" onClick={() => setZoomPct(100)}>Fit</button>
              <button type="button" id="form-author-tab-toggle" aria-pressed={showTabOrder}
                onClick={() => setShowTabOrder(v => !v)}>Tab order</button>
              {adapterRef.current.draftFill && <button type="button" id="form-author-test-draft"
                aria-pressed={draftMode} disabled={!drafts.length || problems.length > 0 || locked}
                onClick={() => { setDraftMode(v => !v); setDraftResult(null) }}>
                {draftMode ? 'Back to design' : 'Test fill draft'}
              </button>}
            </div>
          </div>

          {loading && <p role="status">Reading page {pageIndex + 1}…</p>}
          {notice && <p className="form-author-notice" role="status" data-testid="form-author-notice">{notice}</p>}

          {draftMode ? <section className="form-author-draft-panel" role="region" aria-label="Draft fill mode test">
            <h3>Draft Fill-Mode Test (In Memory Only)</h3>
            <p className="form-author-hint">Enter test values to verify validation, date formats, tab order, and live calculation formulas before saving.</p>
            <div className="form-author-draft-grid">
              <div>
                {tabOrdered.map((f, idx) => {
                  const val = draftValues[f.name] ?? f.default_value ?? (f.kind === 'checkbox' ? false : '')
                  return <div key={f.id} style={{ marginBottom: 8 }}>
                    <label style={{ display: 'grid', gap: 3, fontSize: 13 }}>
                      <span>{idx + 1}. {f.description || f.name} ({kindLabel[f.kind]})</span>
                      {f.kind === 'checkbox' ? (
                        <input type="checkbox" checked={val === true}
                          onChange={(e) => setDraftValues(prev => ({ ...prev, [f.name]: e.target.checked }))} />
                      ) : (f.kind === 'dropdown' || f.kind === 'choice' || f.kind === 'radio') ? (
                        <select value={String(val)}
                          onChange={(e) => setDraftValues(prev => ({ ...prev, [f.name]: e.target.value }))}>
                          <option value="">(blank)</option>
                          {f.options?.map(o => <option key={o.value} value={o.value}>{o.label} ({o.value})</option>)}
                        </select>
                      ) : f.kind === 'signature' ? (
                        <small>Blank unsigned signature slot (non-fillable)</small>
                      ) : f.calculation ? (
                        <div className="form-author-inline-row">
                          <small>Calculated ({f.calculation.op})</small>
                          {f.allow_override !== false && <input type="text" placeholder="Optional test override"
                            value={draftOverrides[f.name] ?? ''}
                            onChange={(e) => setDraftOverrides(prev => {
                              const nxt = { ...prev }
                              if (e.target.value) nxt[f.name] = e.target.value
                              else delete nxt[f.name]
                              return nxt
                            })} />}
                        </div>
                      ) : (
                        <input type="text" value={String(val)}
                          placeholder={f.kind === 'date' ? (f.date_format ?? 'YYYY-MM-DD') : ''}
                          onChange={(e) => setDraftValues(prev => ({ ...prev, [f.name]: e.target.value }))} />
                      )}
                    </label>
                  </div>
                })}
                <div className="form-author-actions">
                  <button type="button" onClick={() => setDraftMode(false)}>Return to editor</button>
                  <button type="button" id="form-author-run-draft" className="form-author-primary"
                    disabled={draftTesting} onClick={() => void runDraftFillTest()}>
                    {draftTesting ? 'Evaluating…' : 'Run draft recalculation'}</button>
                </div>
              </div>
              <div>
                {draftResult ? <div data-testid="form-author-draft-result">
                  <h4>Evaluated Draft Results (Order: {draftResult.calculation_order.join(' → ') || 'none'})</h4>
                  <ul>{draftResult.evaluated.map(ev => <li key={ev.name}>
                    <strong>{ev.name}</strong>: {typeof ev.value === 'boolean' ? (ev.value ? 'Checked' : 'Unchecked') : (ev.value || '(blank)')}
                    {ev.calculated_value !== undefined && ev.overridden && ` (overridden; calculated: ${ev.calculated_value})`}
                  </li>)}</ul>
                  {draftResult.acrobat_calculations && draftResult.acrobat_calculations.length > 0 && (
                    <div role="note" data-testid="form-author-acrobat-calc-status" style={{ marginTop: 8 }}>
                      <strong>Acrobat recalculation support:</strong>
                      <ul>{draftResult.acrobat_calculations.map(c => (
                        <li key={c.name}>
                          <strong>{c.name}</strong> (<em>{c.label}</em>): {c.reason}
                        </li>
                      ))}</ul>
                    </div>
                  )}
                  {draftResult.raster?.png && <img src={imageUrl(draftResult.raster.png)} alt="Draft test preview"
                    style={{ maxWidth: '100%', maxHeight: '45dvh', border: '1px solid var(--border)' }} />}
                </div> : <p className="form-author-hint">Run draft recalculation to inspect formatted totals and rendered preview.</p>}
              </div>
            </div>
          </section> : current && <div className="form-author-content">
            <div className="form-author-stage">
              <div ref={pageBox} className="form-author-page" id="form-author-page" data-testid="form-author-page"
                data-width-pt={current.width_pt} data-height-pt={current.height_pt}
                role="group" aria-label={`Worksheet page ${pageIndex + 1} of ${current.page_count}, ${fmt(current.width_pt)} by ${fmt(current.height_pt)} points, field placement area`}
                style={{ aspectRatio: `${current.width_pt} / ${current.height_pt}`,
                  width: `${Math.round(520 * zoomPct / 100)}px`,
                  maxWidth: zoomPct <= 100 ? '100%' : undefined,
                  minWidth: `${Math.round(460 * zoomPct / 100)}px` }}
                onPointerMove={moveDrag} onPointerUp={endDrag} onPointerCancel={endDrag}>
                <img src={imageUrl(current.png)} data-testid="form-author-image"
                  alt={`Worksheet page ${pageIndex + 1}`} draggable={false} />
                {here.map(item => {
                  const tabNum = effectiveTabOrder.get(item.id) ?? ((item.tab_index ?? drafts.indexOf(item)) + 1)
                  if (item.kind === 'radio' && item.options) {
                    return item.options.map((opt, optIdx) => {
                      const optPageIdx = (opt.page_number ?? item.page_index + 1) - 1
                      if (optPageIdx !== pageIndex || !opt.rect) return null
                      const isSel = item.id === selectedId && selectedOptIdx === optIdx
                      return <div key={`${item.id}:${opt.value}`} role="button" tabIndex={0} aria-pressed={isSel}
                        className={`form-author-box is-radio${isSel ? ' is-selected' : ''}`}
                        data-draft-id={item.id} data-kind="radio" data-option={opt.value}
                        aria-label={`Radio option ${opt.label} for ${item.name}, ${describe(opt.rect)}. Arrow keys move, Shift plus arrow keys resize, Alt for larger steps.`}
                        style={{ left: `${opt.rect[0] * 100}%`, top: `${opt.rect[1] * 100}%`,
                          width: `${opt.rect[2] * 100}%`, height: `${opt.rect[3] * 100}%` }}
                        onPointerDown={(e) => beginDrag(e, item, 'move', optIdx)}
                        onFocus={() => { if (!locked) { setSelectedId(item.id); setSelectedOptIdx(optIdx) } }}
                        onKeyDown={(e) => boxKeys(e, item, optIdx)}>
                        <span>{opt.label}</span>
                        {showTabOrder && <span className="form-author-tab-badge">{tabNum}.{optIdx + 1}</span>}
                      </div>
                    })
                  }
                  const isSel = item.id === selectedId
                  const isMulti = multiIds.has(item.id) && multiIds.size > 1
                  return <div key={item.id} role="button" tabIndex={0} aria-pressed={isSel}
                    className={`form-author-box${item.kind === 'checkbox' ? ' is-checkbox' : ''}${item.kind === 'signature' ? ' is-signature' : ''}${isSel ? ' is-selected' : ''}${isMulti ? ' is-multi' : ''}`}
                    data-draft-id={item.id} data-kind={item.kind}
                    aria-label={`${kindLabel[item.kind]} ${item.name || '(unnamed)'}, ${describe(item.rect)}. Arrow keys move, Shift plus arrow keys resize, Alt for larger steps.`}
                    style={{ left: `${item.rect[0] * 100}%`, top: `${item.rect[1] * 100}%`,
                      width: `${item.rect[2] * 100}%`, height: `${item.rect[3] * 100}%` }}
                    onPointerDown={(event) => beginDrag(event, item, 'move')}
                    onFocus={() => { if (!locked) setSelectedId(item.id) }}
                    onKeyDown={(event) => boxKeys(event, item)}>
                    <span>{item.name}</span>
                    {showTabOrder && <span className="form-author-tab-badge">{tabNum}</span>}
                    {isSel && <span className="form-author-handle" data-handle="resize" aria-hidden="true"
                      onPointerDown={(event) => beginDrag(event, item, 'resize')} />}
                  </div>
                })}
              </div>
              <p className="form-author-hint">Drag fields to move or resize; Shift+Click to multi-select; Alt+Arrows nudges 10pt. Page fields: {here.length}.</p>
            </div>
            <div className="form-author-detail">
              <h3>Fields</h3>
              <div className="form-author-add">
                <button ref={addText} type="button" id="form-author-add-text" onClick={() => addDraft('text')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add text field</button>
                <button type="button" id="form-author-add-checkbox" onClick={() => addDraft('checkbox')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add checkbox</button>
                <button type="button" id="form-author-add-dropdown" onClick={() => addDraft('dropdown')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add dropdown</button>
                <button type="button" id="form-author-add-radio" onClick={() => addDraft('radio')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add radio</button>
                <button type="button" id="form-author-add-date" onClick={() => addDraft('date')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add date</button>
                <button type="button" id="form-author-add-signature" onClick={() => addDraft('signature')}
                  disabled={locked || stale || drafts.length >= MAX_FIELDS}>Add signature</button>
              </div>

              {showTabOrder && <div className="form-author-subbox" role="region" aria-label="Tab order editor">
                <div className="form-author-inline-row">
                  <label>Tab mode <select value={tabMode} disabled={locked} onChange={(e) => setTabMode(e.target.value as FormAuthorTabOrderMode)}>
                    <option value="explicit">Explicit order</option>
                    <option value="row">Row order</option>
                    <option value="column">Column order</option>
                    <option value="structure">Structure tree (/S)</option>
                  </select></label>
                  <button type="button" disabled={locked} onClick={() => sortTabOrderByReading('row')}>Sort rows</button>
                  <button type="button" disabled={locked} onClick={() => sortTabOrderByReading('column')}>Sort columns</button>
                </div>
              </div>}

              <div className="form-author-list" aria-label="Drafted fields" id="form-author-field-list">
                {drafts.length ? tabOrdered.map((item, index) => <div className="form-author-row" key={item.id}>
                  <input type="checkbox" aria-label={`Multi-select ${item.name}`} disabled={locked}
                    checked={multiIds.has(item.id)}
                    onChange={(e) => setMultiIds(prev => {
                      const n = new Set(prev)
                      if (e.target.checked) n.add(item.id); else n.delete(item.id)
                      return n
                    })} />
                  <button type="button" data-draft-edit={item.id} className={`form-author-pick${item.id === selectedId ? ' is-selected' : ''}`}
                    aria-pressed={item.id === selectedId} disabled={locked} onClick={(e) => selectDraft(item, e.shiftKey)}
                    aria-label={`Edit field ${index + 1}: ${item.name || '(unnamed)'}, ${kindLabel[item.kind].toLowerCase()}, page ${item.page_index + 1}`}>
                    <strong>{index + 1}. {item.name || '(unnamed)'}{item.calculation ? ' [fx]' : ''}{item.required ? ' *' : ''}</strong>
                    <small>{kindLabel[item.kind]}, p.{item.page_index + 1} · {describe(item.rect)}</small>
                  </button>
                  <button type="button" aria-label={`Move ${item.name} earlier in tab order`}
                    disabled={locked || tabOrdered[index - 1]?.page_index !== item.page_index} onClick={() => moveTabOrder(item.id, -1)}>Up</button>
                  <button type="button" aria-label={`Move ${item.name} later in tab order`}
                    disabled={locked || tabOrdered[index + 1]?.page_index !== item.page_index} onClick={() => moveTabOrder(item.id, 1)}>Down</button>
                  <button type="button" disabled={locked} onClick={() => removeDraft(item)}
                    aria-label={`Remove field ${index + 1}: ${item.name || '(unnamed)'}`}>Remove</button>
                </div>) : <p>No fields yet. Add a field above to begin.</p>}
              </div>
              <p className="form-author-count" role="status">{drafts.length} new field{drafts.length === 1 ? '' : 's'} drafted.</p>

              {editing && rectPt && <div className="form-author-editor" id="form-author-editor" role="group" aria-label={`Edit ${editing.name || 'field'}`}>
                <h3>Edit field: {editing.name}</h3>
                <label>Field name
                  <input ref={nameInput} type="text" id="form-author-field-name" aria-label="Field name" value={editing.name}
                    disabled={locked} aria-invalid={!!nameProblem} aria-describedby={nameProblem ? 'form-author-name-problem' : undefined}
                    onFocus={() => { pendingFocus.current = null }}
                    onChange={(event) => { pendingFocus.current = null; updateDraft(editing.id, { name: event.target.value }) }} />
                  {nameProblem && <small id="form-author-name-problem" className="form-author-warn" role="alert">{nameProblem}</small>}
                </label>

                <label>Field type
                  <select id="form-author-field-kind" aria-label="Field type" value={editing.kind === 'choice' ? 'dropdown' : editing.kind} disabled={locked}
                    onChange={(event) => {
                      const nextKind = event.target.value as FormAuthorFieldKind
                      const patch: Partial<FormAuthorDraft> = { kind: nextKind }
                      if (nextKind !== 'text') {
                        patch.calculation = undefined
                        patch.format = undefined
                        patch.allow_override = undefined
                        if (editing.autoReadOnly) patch.read_only = false
                        patch.autoReadOnly = undefined
                      }
                      if (nextKind !== 'date') patch.date_format = undefined
                      if (nextKind !== 'dropdown' && nextKind !== 'choice' && nextKind !== 'radio') {
                        patch.options = undefined
                      }
                      if (nextKind === 'radio') patch.widgets = undefined
                      if (nextKind === 'checkbox') {
                        patch.default_value = typeof editing.default_value === 'boolean' ? editing.default_value : undefined
                      } else if (typeof editing.default_value === 'boolean') {
                        patch.default_value = undefined
                      }
                      if ((nextKind === 'dropdown' || nextKind === 'choice')) {
                        const validOpts = editing.options?.length ? editing.options.map(o => ({ value: o.value, label: o.label })) : [{ value: 'opt1', label: 'Option 1' }, { value: 'opt2', label: 'Option 2' }]
                        patch.options = validOpts
                        if (typeof patch.default_value === 'string' && !validOpts.some(o => o.value === patch.default_value)) patch.default_value = undefined
                      } else if (nextKind === 'radio') {
                        const baseOpts = editing.options && editing.options.length >= 2 && editing.options.every(o => o.rect)
                          ? editing.options
                          : [
                            { value: 'opt1', label: 'Option 1', page_number: editing.page_index + 1, rect: [editing.rect[0], editing.rect[1], 0.03, 0.03] as FormAuthorRect },
                            { value: 'opt2', label: 'Option 2', page_number: editing.page_index + 1, rect: [round6(clamp(editing.rect[0] + 0.08, 0, 0.97)), editing.rect[1], 0.03, 0.03] as FormAuthorRect }
                          ]
                        patch.options = baseOpts
                        if (typeof patch.default_value === 'string' && !baseOpts.some(o => o.value === patch.default_value)) patch.default_value = undefined
                      } else if (nextKind === 'date') {
                        patch.date_format = editing.date_format ?? 'YYYY-MM-DD'
                      }
                      if (nextKind === 'signature') {
                        patch.default_value = undefined
                      }
                      setSelectedOptIdx(0)
                      updateDraft(editing.id, patch)
                    }}>
                    <option value="text">Single-line text field</option>
                    <option value="checkbox">Checkbox</option>
                    <option value="dropdown">Dropdown</option>
                    <option value="radio">Radio group</option>
                    <option value="date">Date field</option>
                    <option value="signature">Blank unsigned signature slot</option>
                  </select>
                </label>

                <label>Description (/TU tooltip)
                  <input type="text" id="form-author-field-desc" value={editing.description ?? ''} disabled={locked}
                    onChange={(e) => updateDraft(editing.id, { description: e.target.value || undefined })} />
                </label>

                <div className="form-author-inline-row">
                  <label className="form-author-inline-check">
                    <input type="checkbox" checked={!!editing.required} disabled={locked}
                      onChange={(e) => updateDraft(editing.id, { required: e.target.checked })} />
                    Required
                  </label>
                  <label className="form-author-inline-check">
                    <input type="checkbox" checked={!!editing.read_only} disabled={locked || editing.kind === 'signature'}
                      onChange={(e) => updateDraft(editing.id, { read_only: e.target.checked, autoReadOnly: false })} />
                    Read-only
                  </label>
                </div>

                {editing.kind === 'signature' && (
                  <p className="form-author-notice" role="note">
                    Blank unsigned signature slot only: saving writes an unsigned /FT /Sig widget and never claims a cryptographic signature.
                  </p>
                )}

                {editing.kind === 'date' && <label>Date format
                  <select id="form-author-date-format" value={editing.date_format ?? 'YYYY-MM-DD'} disabled={locked}
                    onChange={(e) => updateDraft(editing.id, { date_format: e.target.value as FormDateFormat })}>
                    <option value="YYYY-MM-DD">YYYY-MM-DD (ISO)</option>
                    <option value="MM/DD/YYYY">MM/DD/YYYY (US)</option>
                    <option value="DD/MM/YYYY">DD/MM/YYYY (EU)</option>
                    <option value="MMM DD, YYYY">MMM DD, YYYY</option>
                  </select>
                </label>}

                {editing.kind !== 'signature' && (editing.kind === 'checkbox' ? (
                  <label className="form-author-inline-check">
                    <input type="checkbox" checked={editing.default_value === true} disabled={locked}
                      onChange={(e) => updateDraft(editing.id, { default_value: e.target.checked })} />
                    Default checked
                  </label>
                ) : (
                  <label>Default value
                    <input type="text" id="form-author-default-value"
                      value={typeof editing.default_value === 'string' ? editing.default_value : ''} disabled={locked}
                      onChange={(e) => updateDraft(editing.id, { default_value: e.target.value === '' ? undefined : e.target.value })} />
                  </label>
                ))}

                {(editing.kind === 'dropdown' || editing.kind === 'choice' || editing.kind === 'radio') && (
                  <div className="form-author-subbox">
                    <h4>{editing.kind === 'radio' ? 'Radio Options (Export Value / Label)' : 'Dropdown Options (Export Value / Label)'}</h4>
                    {(editing.options ?? []).map((opt, oi) => <div className="form-author-opt-row" key={oi}>
                      <input type="text" aria-label={`Option ${oi + 1} export value`} placeholder="Export" value={opt.value} disabled={locked}
                        onChange={(e) => {
                          const opts = (editing.options ?? []).map((row, idx) => idx === oi ? { ...row, value: e.target.value } : row)
                          updateDraft(editing.id, { options: opts })
                        }} />
                      <input type="text" aria-label={`Option ${oi + 1} display label`} placeholder="Label" value={opt.label} disabled={locked}
                        onChange={(e) => {
                          const opts = (editing.options ?? []).map((row, idx) => idx === oi ? { ...row, label: e.target.value } : row)
                          updateDraft(editing.id, { options: opts })
                        }} />
                      <button type="button" disabled={locked || (editing.options?.length ?? 0) <= (editing.kind === 'radio' ? 2 : 1)}
                        onClick={() => updateDraft(editing.id, { options: (editing.options ?? []).filter((_, idx) => idx !== oi) })}>Del</button>
                    </div>)}
                    {optProblem && <small className="form-author-warn" role="alert">{optProblem}</small>}
                    <button type="button" disabled={locked} onClick={() => {
                      const opts = editing.options ?? []
                      const n = opts.length + 1
                      const nextOpt: FormAuthorOptionSpec = editing.kind === 'radio' ? {
                        value: `opt${n}`, label: `Option ${n}`, page_number: editing.page_index + 1,
                        rect: [round6(clamp(editing.rect[0] + 0.05 * n, 0, 0.96)), editing.rect[1], 0.03, 0.03]
                      } : { value: `opt${n}`, label: `Option ${n}` }
                      updateDraft(editing.id, { options: [...opts, nextOpt] })
                    }}>Add option</button>
                  </div>
                )}

                {editing.kind === 'text' && <div className="form-author-subbox">
                  <h4>Number Formatting & Calculation (Exact Decimal)</h4>
                  <div className="form-author-numbers">
                    <label className="form-author-number"><span>Display format</span>
                      <select id="form-author-format-kind" value={editing.format?.kind ?? 'none'} disabled={locked}
                        onChange={(e) => {
                          const fk = e.target.value as FormFormatSpec['kind']
                          updateDraft(editing.id, {
                            format: fk === 'none' ? undefined : {
                              kind: fk, decimals: 2, rounding: 'half_up', thousands_sep: true,
                              negative_style: fk === 'currency' ? 'parens' : 'minus',
                              ...(fk === 'currency' ? { currency_symbol: '$' } : {})
                            }
                          })
                        }}>
                        <option value="none">Plain text</option>
                        <option value="number">Number</option>
                        <option value="currency">Currency ($)</option>
                        <option value="percent">Percent (%)</option>
                      </select>
                    </label>
                    <label className="form-author-number"><span>Calculation</span>
                      <select id="form-author-calc-op" value={editing.calculation?.op ?? ''} disabled={locked}
                        onChange={(e) => {
                          const op = e.target.value as FormCalculationSpec['op'] | ''
                          if (!op) {
                            updateDraft(editing.id, {
                              calculation: undefined,
                              allow_override: undefined,
                              ...(editing.autoReadOnly ? { read_only: false } : {}),
                              autoReadOnly: undefined
                            })
                            return
                          }
                          const otherNames = drafts.filter(d => d.id !== editing.id).map(d => d.name)
                          const initCalc: FormCalculationSpec = op === 'formula'
                            ? { op: 'formula', expression: otherNames.length >= 2 ? `${otherNames[0]} + ${otherNames[1]}` : (otherNames[0] ?? '0'), blank_mode: 'skip' }
                            : op === 'ratio' || op === 'percent'
                              ? { op, numerator: otherNames[0] ?? '', denominator: otherNames[1] ?? '' }
                              : op === 'round' || op === 'if_blank'
                                ? { op, field: otherNames[0] ?? '', decimals: 2 }
                                : { op, fields: otherNames.slice(0, 2) }
                          updateDraft(editing.id, {
                            calculation: initCalc,
                            read_only: true,
                            autoReadOnly: editing.autoReadOnly ?? !editing.read_only
                          })
                        }}>
                        <option value="">None (manual input)</option>
                        <option value="sum">Sum of fields</option>
                        <option value="difference">Difference (A - B...)</option>
                        <option value="product">Product of fields</option>
                        <option value="ratio">Ratio (A / B)</option>
                        <option value="percent">Percent (A / B)</option>
                        <option value="round">Round field</option>
                        <option value="if_blank">Conditional blank (If Blank)</option>
                        <option value="formula">Custom safe formula AST</option>
                      </select>
                    </label>
                  </div>

                  {editing.format && editing.format.kind !== 'none' && <div className="form-author-numbers">
                    <label className="form-author-number"><span>Decimals (0-6)</span>
                      <input type="number" min={0} max={6} step={1} value={editing.format.decimals ?? 2} disabled={locked}
                        onChange={(e) => updateDraft(editing.id, {
                          format: { ...editing.format!, decimals: Math.trunc(clamp(Number(e.target.value) || 0, 0, 6)) }
                        })} />
                    </label>
                    <label className="form-author-number"><span>Rounding mode</span>
                      <select value={editing.format.rounding ?? 'half_up'} disabled={locked}
                        onChange={(e) => updateDraft(editing.id, {
                          format: { ...editing.format!, rounding: e.target.value as FormFormatSpec['rounding'] }
                        })}>
                        <option value="half_up">Half Up (standard)</option>
                        <option value="half_even">Half Even (banker)</option>
                        <option value="half_down">Half Down</option>
                        <option value="floor">Floor</option>
                        <option value="ceiling">Ceiling</option>
                        <option value="truncate">Truncate</option>
                      </select>
                    </label>
                  </div>}

                  {editing.calculation && <div style={{ display: 'grid', gap: 6 }}>
                    {editing.calculation.op === 'formula' ? <label>Formula expression
                      <input type="text" id="form-author-calc-expr" disabled={locked}
                        value={editing.calculation.expression ?? ''}
                        onChange={(e) => updateDraft(editing.id, {
                          calculation: { ...editing.calculation!, expression: e.target.value }
                        })} />
                    </label> : (editing.calculation.op === 'ratio' || editing.calculation.op === 'percent') ? (
                      <div className="form-author-numbers">
                        <label className="form-author-number"><span>Numerator field</span>
                          <input type="text" disabled={locked} value={editing.calculation.numerator ?? ''}
                            onChange={(e) => updateDraft(editing.id, {
                              calculation: { ...editing.calculation!, numerator: e.target.value }
                            })} />
                        </label>
                        <label className="form-author-number"><span>Denominator field</span>
                          <input type="text" disabled={locked} value={editing.calculation.denominator ?? ''}
                            onChange={(e) => updateDraft(editing.id, {
                              calculation: { ...editing.calculation!, denominator: e.target.value }
                            })} />
                        </label>
                      </div>
                    ) : <label>Referenced fields (comma-separated)
                      <FieldListInput key={`${editing.id}-${editing.calculation.op}`} disabled={locked}
                        names={editing.calculation.fields ?? (editing.calculation.field ? [editing.calculation.field] : [])}
                        onNames={(list) => {
                          const patch: FormCalculationSpec = editing.calculation!.op === 'round' || editing.calculation!.op === 'if_blank'
                            ? { ...editing.calculation!, field: list[0] ?? '' }
                            : { ...editing.calculation!, fields: list }
                          updateDraft(editing.id, { calculation: patch })
                        }} />
                    </label>}
                    {['sum', 'difference', 'product', 'formula'].includes(editing.calculation.op) && <label>Blank boxes
                      <select id="form-author-calc-blank" disabled={locked}
                        value={editing.calculation.blank_mode ?? (editing.calculation.op === 'formula' ? 'propagate_blank' : 'skip')}
                        onChange={(e) => updateDraft(editing.id, {
                          calculation: { ...editing.calculation!, blank_mode: e.target.value as FormCalculationSpec['blank_mode'] }
                        })}>
                        <option value="skip">Skip them</option>
                        <option value="zero">Count as zero (needed for Acrobat to recalculate)</option>
                        <option value="propagate_blank">Leave the result blank</option>
                      </select>
                    </label>}
                    <label className="form-author-inline-check">
                      <input type="checkbox" checked={editing.allow_override !== false} disabled={locked}
                        onChange={(e) => updateDraft(editing.id, { allow_override: e.target.checked })} />
                      Allow transparent manual override when filling
                    </label>
                    <small className="form-author-count">
                      Source dependencies: {calcDependencies(editing.calculation).join(', ') || '(none)'}
                    </small>
                  </div>}
                </div>}

                {pageCount && pageCount > 1 && editing.kind !== 'radio' && <div className="form-author-subbox">
                  <div className="form-author-inline-row">
                    <span>Linked widgets: {editing.widgets?.length ?? 1}</span>
                    <input type="number" min={1} max={pageCount} style={{ width: 64 }} value={mirrorPage} disabled={locked}
                      aria-label="Target page number for linked widget"
                      onChange={(e) => setMirrorPage(e.target.value)} />
                    <button type="button" disabled={locked} onClick={() => {
                      const p = Number(mirrorPage)
                      if (!Number.isInteger(p) || p < 1 || p > pageCount) return
                      const baseList: FormAuthorWidgetSpec[] = editing.widgets ?? [{ page_number: editing.page_index + 1, rect: editing.rect }]
                      const nr: FormAuthorRect = [editing.rect[0], round6(clamp(editing.rect[1] + 0.05 * baseList.length, 0, 1 - editing.rect[3])), editing.rect[2], editing.rect[3]]
                      updateDraft(editing.id, { widgets: [...baseList, { page_number: p, rect: nr }] })
                    }}>Mirror on page</button>
                  </div>
                </div>}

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
            {preview.result.acrobat_calculations && preview.result.acrobat_calculations.length > 0 && (
              <div role="note" data-testid="form-author-preview-acrobat-status">
                <strong>Acrobat recalculation support:</strong>
                <ul>{preview.result.acrobat_calculations.map(c => (
                  <li key={c.name}>
                    <strong>{c.name}</strong> (<em>{c.label}</em>): {c.reason}
                  </li>
                ))}</ul>
              </div>
            )}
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
        {!source && notice && <p className="form-author-notice" role="status" data-testid="form-author-notice">{notice}</p>}
        {error && <p className="form-author-error" role="alert" data-testid="form-author-error">{error}</p>}
        <footer className="form-author-foot">Tab moves between controls. Ctrl/Cmd+Z undo, Ctrl/Cmd+D duplicate, Escape closes. Saving creates a separate PDF.</footer>
      </>}
    </section>
  </div>, document.body)
}
