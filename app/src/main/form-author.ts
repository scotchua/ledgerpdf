import { randomUUID } from 'node:crypto'
import { realpath, realpathSync, statSync } from 'node:fs'
import { lstat, stat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { extractInfoSchema } from '../shared/extract-pages'
import { cropPageInfoSchema, type CropPageInfo } from '../shared/crop-page'
import { formAuthorDraftFillSchema, formAuthorNativeApplySchema, formAuthorNativeDraftFillSchema,
  formAuthorNativePreviewSchema, formAuthorPlanSchema, rasterMatchesDisplay,
  type FormAuthorDraftFillResult, type FormAuthorField, type FormAuthorInspection,
  type FormAuthorNativePreview, type FormAuthorPlan, type FormAuthorPreview,
  type FormAuthorRaster, type FormAuthorSaved, type FormAuthorSelection } from '../shared/form-author'
import { cleanupEditCopyStage, createEditCopyStage, publishEditCopyStage,
  sha256FileSync } from '../mcp/edit-copy-file'
import {
  isApplicationPrivateOriginal,
  reverifyOpenDocumentOriginal,
  reverifyOpenDocumentOriginalSync,
  verifyOpenDocumentOriginal,
  type VerifiedOpenDocument
} from './open-document-original'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024

interface PickedPdf { chosen: string; canonical: string; dev: bigint; ino: bigint }
interface SourceGrant extends PickedPdf {
  id: string
  /** Document digest verified by main at choose time and rechecked before every use. */
  sha256: string
  pageCount: number
  /** Bumped by every request that replaces state, and by close or revocation. */
  generation: number
  revoked: boolean
  inspections: Map<number, { info: CropPageInfo; raster: FormAuthorRaster }>
  /** The exact verified inputs main will hand to the engine at save time. */
  preview?: { plan: FormAuthorPlan; result: FormAuthorNativePreview }
  saving: boolean
  openOriginal?: VerifiedOpenDocument
}
interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
  /** Person-opened binder original grant check (no agent roots or agent-pushed sources). */
  authorizeOriginal?: (path: string) => string
  /** The open binder's private de-marked sibling, held by the main process. */
  isActiveWorkingCopy?: (canonical: string) => boolean
  /** Test seam; the production cleanup still pins the private directory. */
  removeStage?: (directory: string) => void
}

/** A message safe to show; `stale` means the pinned preview can no longer be trusted. */
class FormAuthorError extends Error {
  constructor(message: string, readonly stale = false) { super(message) }
}
const refuse = (message: string, stale = false): FormAuthorError => new FormAuthorError(message, stale)

// Native realpath resolves Windows 8.3 short names and junctions the same way at pick and recheck.
const nativeRealpath = (file: string): Promise<string> => new Promise((resolve, reject) =>
  realpath.native(file, (error, resolved) => error ? reject(error) : resolve(resolved)))

async function picked(chosen: string): Promise<PickedPdf> {
  const canonical = await nativeRealpath(chosen)
  const info = await stat(canonical, { bigint: true })
  if (!info.isFile() || info.size > BigInt(MAX_SOURCE_BYTES) || path.extname(chosen).toLowerCase() !== '.pdf')
    throw refuse('Choose a saved PDF up to 128 MiB.')
  return { chosen, canonical, dev: info.dev, ino: info.ino }
}

async function stillPicked(file: PickedPdf): Promise<boolean> {
  try {
    const current = await picked(file.chosen)
    return current.canonical === file.canonical && current.dev === file.dev && current.ino === file.ino
  } catch { return false }
}

function isApplicationPrivatePdf(file: PickedPdf, isActiveWorkingCopy?: (canonical: string) => boolean): boolean {
  return isApplicationPrivateOriginal(file.chosen, file.canonical, isActiveWorkingCopy)
}

/** Engine failures are reduced to a code; raw text may contain a client path. */
function engineError(reason: unknown, family: 'FORM' | 'CROP' | 'EXTRACT'): FormAuthorError {
  const code = typeof reason === 'string' ? new RegExp(`\\b${family}_[A-Z_]+\\b`).exec(reason)?.[0] : undefined
  switch (code) {
    case 'FORM_SOURCE_CHANGED': case 'CROP_SOURCE_CHANGED': case 'EXTRACT_SOURCE_CHANGED':
      return refuse('The selected PDF changed. Choose it again before authoring a form.', true)
    case 'FORM_OUTPUT_EXISTS':
      return refuse('That destination already exists. Choose a new PDF filename.')
    case 'FORM_NAME_CONFLICT':
      return refuse('This PDF already has a field with one of these names. Rename the new field and preview again.')
    case 'FORM_INVALID_VALUE':
      if (/overlap/i.test(String(reason)))
        return refuse('A new field overlaps a field already in this PDF. Move the new field and preview again.')
      return refuse('A field name, type, page or position is not valid. Review the fields and preview again.')
    case 'FORM_CALC_CYCLE':
      return refuse('A calculation cycle was detected between fields. Remove the circular reference and try again.')
    case 'FORM_CALC_UNKNOWN_REF':
      return refuse('A calculation references a field that does not exist. Check referenced field names.')
    case 'FORM_CALC_DIV_ZERO':
      return refuse('A calculation divided by zero. Check the denominator or configure blank-on-zero.')
    case 'FORM_CALC_OVERFLOW':
      return refuse('A calculated value exceeded the supported decimal range.')
    case 'FORM_CALC_INVALID_INPUT': case 'FORM_CALC_INVALID_SPEC':
      return refuse('A numeric input or calculation formula is not valid. Check the field values and syntax.')
    case 'FORM_INVALID_DATE':
      return refuse('A default date value is not a valid calendar date for the selected format.')
    case 'FORM_PROTECTED_FIELD':
      return refuse('A protected or blank signature field cannot accept a direct value.')
    case 'FORM_UNSAFE_DOCUMENT': case 'FORM_UNSUPPORTED_FIELD': case 'FORM_UNSUPPORTED_PAGE':
    case 'CROP_UNSUPPORTED_PDF': case 'EXTRACT_UNSUPPORTED_PDF':
      return refuse('This PDF cannot safely receive form fields. Choose an ordinary static PDF without signatures, scripts or dynamic forms.')
    case 'FORM_RENDER_MISMATCH':
      return refuse('The fillable copy could not be verified. The source PDF was not modified.')
    case 'FORM_WRITE_FAILED':
      return refuse('The fillable PDF could not be saved at that destination. Choose another filename or folder.')
    default:
      return refuse('The fillable form could not be prepared safely. The source PDF was not modified.')
  }
}

/** Static strings from the staging helper; none can contain a path. */
const STAGE_MESSAGES = /^(Choose a destination outside the private|The destination folder changed|The prepared PDF changed|The private destination folder changed|This destination drive cannot|Refusing to overwrite an existing destination)/

function boundaryError(error: unknown): FormAuthorError {
  if (error instanceof FormAuthorError) return error
  if (error instanceof Error && STAGE_MESSAGES.test(error.message)) {
    return refuse(/Refusing to overwrite/.test(error.message)
      ? 'That destination already exists. Choose a new PDF filename.' : error.message)
  }
  if ((error as NodeJS.ErrnoException | null)?.code === 'EEXIST')
    return refuse('That destination already exists. Choose a new PDF filename.')
  return refuse('The fillable PDF could not be prepared safely. The source PDF was not modified.')
}

function requestedPlan(raw: unknown, source: SourceGrant): FormAuthorPlan {
  const parsed = formAuthorPlanSchema.safeParse(raw)
  if (!parsed.success || parsed.data.source_sha256 !== source.sha256 ||
      parsed.data.preview_page_number > source.pageCount ||
      parsed.data.fields.some(field => field.page_number > source.pageCount))
    throw refuse('Review 1–100 uniquely named text or checkbox fields on pages of the selected PDF.')
  if (!source.inspections.has(parsed.data.preview_page_number))
    throw refuse('Inspect this page before previewing its fields.')
  return parsed.data
}

function deepSame(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length &&
      a.every((item, index) => deepSame(item, b[index]))
  }
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false
  const ao = a as Record<string, unknown>, bo = b as Record<string, unknown>
  const aKeys = Object.keys(ao).filter(k => ao[k] !== undefined)
  const bKeys = Object.keys(bo).filter(k => bo[k] !== undefined)
  return aKeys.length === bKeys.length && aKeys.every(k => Object.prototype.hasOwnProperty.call(bo, k) && deepSame(ao[k], bo[k]))
}

function sameFields(a: readonly FormAuthorField[], b: readonly FormAuthorField[]): boolean {
  return deepSame(a, b)
}

function partialObjectMatch(
  expected: Record<string, unknown>,
  actual: Record<string, unknown>,
  allowedEngineDefaults: ReadonlyMap<string, (val: unknown) => boolean> = new Map()
): boolean {
  const expKeys = Object.keys(expected).filter(k => expected[k] !== undefined)
  const actKeys = Object.keys(actual).filter(k => actual[k] !== undefined)
  return expKeys.every(k => Object.prototype.hasOwnProperty.call(actual, k) && deepSame(expected[k], actual[k])) &&
    actKeys.every(k => {
      if (Object.prototype.hasOwnProperty.call(expected, k)) return true
      const check = allowedEngineDefaults.get(k)
      return check ? check(actual[k]) : false
    })
}

const FORMAT_ENGINE_DEFAULTS = new Map<string, (v: unknown) => boolean>([
  ['currency_symbol', v => v === '$'],
  ['decimals', v => v === 2],
  ['rounding', v => v === 'half_up'],
  ['thousands_sep', v => v === true],
  ['negative_style', v => v === 'minus'],
  ['date_format', v => v === 'YYYY-MM-DD']
])

function calcEngineDefaultsFor(calc: Record<string, unknown>): ReadonlyMap<string, (v: unknown) => boolean> {
  const op = String(calc.op ?? '')
  const defaultBlank = (op === 'sum' || op === 'difference' || op === 'product') ? 'skip' : 'propagate_blank'
  return new Map<string, (v: unknown) => boolean>([
    ['blank_mode', v => v === defaultBlank],
    ['rounding', v => v === 'half_up'],
    ['decimals', v => v === 2],
    ['zero_denominator', v => v === 'error'],
    ['scale', v => v === '1'],
    ['dependencies', v => Array.isArray(v) && v.every(item => typeof item === 'string' && item.length > 0)]
  ])
}

function optionEngineDefaultsFor(fieldPageNumber: number): ReadonlyMap<string, (v: unknown) => boolean> {
  return new Map<string, (v: unknown) => boolean>([
    ['page_number', v => v === fieldPageNumber]
  ])
}

function engineFieldsMatch(echoed: readonly FormAuthorField[], requested: readonly FormAuthorField[]): boolean {
  if (echoed.length !== requested.length) return false
  return requested.every((r, idx) => {
    const e = echoed[idx]
    if (e.name !== r.name || e.kind !== r.kind || e.page_number !== r.page_number || !deepSame(e.rect, r.rect))
      return false
    if ((e.description ?? '') !== (r.description ?? '')) return false
    if (Boolean(e.required) !== Boolean(r.required) || Boolean(e.read_only) !== Boolean(r.read_only)) return false
    if (!deepSame(e.default_value, r.default_value)) return false
    if ((e.allow_override ?? true) !== (r.allow_override ?? true)) return false
    if (e.tab_index !== r.tab_index) return false
    if (r.kind === 'date' && e.date_format !== (r.date_format ?? 'YYYY-MM-DD')) return false
    if (r.date_format !== undefined && e.date_format !== r.date_format) return false
    if (r.format !== undefined && r.format.kind !== 'none' && r.kind !== 'date') {
      if (!e.format || !partialObjectMatch(
        r.format as Record<string, unknown>, e.format as Record<string, unknown>, FORMAT_ENGINE_DEFAULTS))
        return false
    } else if (r.kind !== 'date' && e.format && e.format.kind !== 'none') {
      return false
    }
    if (r.calculation !== undefined) {
      const calcRec = r.calculation as Record<string, unknown>
      if (!e.calculation || !partialObjectMatch(
        calcRec, e.calculation as Record<string, unknown>, calcEngineDefaultsFor(calcRec)))
        return false
    } else if (e.calculation !== undefined) {
      return false
    }
    if (r.options !== undefined) {
      const optDefs = optionEngineDefaultsFor(r.page_number)
      if (!e.options || e.options.length !== r.options.length ||
          !r.options.every((opt, j) => partialObjectMatch(
            opt as Record<string, unknown>, e.options![j] as Record<string, unknown>, optDefs)))
        return false
    } else if (e.options !== undefined) {
      return false
    }
    if (r.widgets !== undefined) {
      if (!e.widgets || e.widgets.length !== r.widgets.length ||
          !r.widgets.every((w, j) => partialObjectMatch(
            w as Record<string, unknown>, e.widgets![j] as Record<string, unknown>)))
        return false
    } else if (e.widgets !== undefined) {
      return false
    }
    return true
  })
}

function samePlan(a: FormAuthorPlan, b: FormAuthorPlan): boolean {
  return a.source_sha256 === b.source_sha256 && a.preview_page_number === b.preview_page_number &&
    (a.tab_order_mode ?? 'explicit') === (b.tab_order_mode ?? 'explicit') &&
    sameFields(a.fields, b.fields)
}

function matchesInfo(raw: unknown, source: SourceGrant, pageNumber: number):
    { info: CropPageInfo; raster: FormAuthorRaster } {
  const parsed = cropPageInfoSchema.safeParse(raw)
  if (!parsed.success || !parsed.data.before_png || parsed.data.source_sha256 !== source.sha256 ||
      parsed.data.page_count !== source.pageCount || parsed.data.page_index !== pageNumber - 1)
    throw refuse('The physical page preview could not be verified. Choose the PDF again.')
  const size = rasterMatchesDisplay(parsed.data.before_png, parsed.data.display_size)
  if (!size) throw refuse('The physical page preview could not be verified. Choose the PDF again.')
  return { info: parsed.data, raster: { png: parsed.data.before_png, width: size[0], height: size[1] } }
}

function matchesPreview(raw: unknown, source: SourceGrant, plan: FormAuthorPlan):
    { native: FormAuthorNativePreview; client: FormAuthorPreview } {
  const parsed = formAuthorNativePreviewSchema.safeParse(raw)
  const inspected = source.inspections.get(plan.preview_page_number)
  if (!parsed.success || !inspected || parsed.data.page_count !== source.pageCount ||
      parsed.data.source_sha256 !== source.sha256 ||
      parsed.data.preview_page_number !== plan.preview_page_number ||
      (parsed.data.tab_order_mode ?? 'explicit') !== (plan.tab_order_mode ?? 'explicit') ||
      !engineFieldsMatch(parsed.data.fields, plan.fields))
    throw refuse('The form preview does not match these fields. Preview again.', true)
  const size = rasterMatchesDisplay(parsed.data.page_png, inspected.info.display_size)
  if (!size) throw refuse('The form preview does not match these fields. Preview again.', true)
  return { native: parsed.data, client: { preview_id: parsed.data.preview_id, source_sha256: source.sha256,
    page_count: source.pageCount, preview_page_number: plan.preview_page_number,
    fields: plan.fields.map(field => ({ ...field, rect: [...field.rect] as FormAuthorField['rect'] })),
    ...(parsed.data.acrobat_calculations ? { acrobat_calculations: parsed.data.acrobat_calculations } : {}),
    raster: { png: parsed.data.page_png, width: size[0], height: size[1] } } }
}

function matchesApply(raw: unknown, source: SourceGrant, pin: NonNullable<SourceGrant['preview']>, staged: string): string {
  const parsed = formAuthorNativeApplySchema.safeParse(raw)
  // Native realpath on both sides, so Windows 8.3 names and junctions compare equal.
  let sameOutput = false
  if (parsed.success) {
    try { sameOutput = realpathSync.native(parsed.data.output_path) === realpathSync.native(staged) }
    catch { sameOutput = false }
  }
  if (!parsed.success || !sameOutput ||
      parsed.data.preview_id !== pin.result.preview_id || parsed.data.page_count !== source.pageCount ||
      parsed.data.source_sha256 !== source.sha256 ||
      parsed.data.preview_page_number !== pin.plan.preview_page_number ||
      (parsed.data.tab_order_mode ?? 'explicit') !== (pin.plan.tab_order_mode ?? 'explicit') ||
      !engineFieldsMatch(parsed.data.fields, pin.plan.fields))
    throw refuse('The engine reported a save, but the fillable PDF could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

/** Case-fold on platforms whose default volumes are case-insensitive. */
const folded = (file: string): string =>
  process.platform === 'win32' || process.platform === 'darwin' ? file.normalize('NFC').toLowerCase() : file

/**
 * A new, absent name beside a real folder. Any existing entry (file, symlink,
 * hard link, dangling link or case variant of the source) is refused, and the
 * source's own identity is named explicitly.
 */
async function destination(requested: string, source: SourceGrant): Promise<string> {
  const selected = path.resolve(requested)
  if (path.extname(selected).toLowerCase() !== '.pdf') throw refuse('Choose a new PDF filename for the fillable copy.')
  let parent: string
  try { parent = await nativeRealpath(path.dirname(selected)) }
  catch { throw refuse('Choose a destination folder that exists.') }
  const final = path.join(parent, path.basename(selected))
  if ([source.chosen, source.canonical].some(known => folded(known) === folded(final) || folded(known) === folded(selected)))
    throw refuse('Choose a new PDF filename for the fillable copy. It cannot replace the source.')
  const existing = await lstat(final, { bigint: true }).catch((error: unknown) => {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw boundaryError(error)
  })
  if (!existing) return final
  let sameFile = existing.dev === source.dev && existing.ino === source.ino
  if (!sameFile) {
    try { const target = await stat(final, { bigint: true }); sameFile = target.dev === source.dev && target.ino === source.ino }
    catch { /* a dangling link is still an existing name */ }
  }
  throw refuse(sameFile ? 'Choose a new PDF filename for the fillable copy. It cannot replace the source.'
    : 'That destination already exists. Choose a new PDF filename.')
}

/** A person-selected static PDF and a fresh output, separate from the open binder. */
export function registerFormAuthorIpc({ assertTrusted, runEngine, dialog, hiddenDevTest,
  authorizeOriginal, isActiveWorkingCopy, removeStage }: Dependencies): void {
  const sources = new WeakMap<WebContents, SourceGrant>()
  const choices = new WeakMap<WebContents, number>()
  const watched = new WeakSet<WebContents>()
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  function retire(source: SourceGrant): void {
    source.revoked = true
    ++source.generation
    delete source.preview
    source.inspections.clear()
  }

  function watch(sender: WebContents): void {
    if (watched.has(sender)) return
    const revoke = (): void => {
      const grant = sources.get(sender)
      if (grant) retire(grant)
      sources.delete(sender)
      choices.set(sender, (choices.get(sender) ?? 0) + 1)
    }
    sender.on('did-navigate', revoke)
    sender.on('render-process-gone', revoke)
    sender.once('destroyed', revoke)
    watched.add(sender)
  }

  async function sourceFor(event: IpcMainInvokeEvent, id: unknown): Promise<SourceGrant> {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (!source || typeof id !== 'string' || source.id !== id || event.sender.isDestroyed?.())
      throw refuse('Choose the saved PDF again.')
    if (!await stillPicked(source) || source.revoked || sources.get(event.sender) !== source)
      throw refuse('Choose the saved PDF again.', true)
    if (source.openOriginal) {
      try {
        await reverifyOpenDocumentOriginal(source.openOriginal, {
          authorizeOriginal,
          isActiveWorkingCopy,
          maxBytes: MAX_SOURCE_BYTES
        })
      } catch {
        throw refuse('The selected PDF changed. Choose it again before authoring a form.', true)
      }
    }
    return source
  }

  /** Synchronous, so it can run inside the publication turn with no await gap. */
  function currentSync(event: IpcMainInvokeEvent, source: SourceGrant, generation?: number,
    pin?: NonNullable<SourceGrant['preview']>): void {
    try {
      assertTrusted(event)
      if (event.sender.isDestroyed?.() || source.revoked || sources.get(event.sender) !== source ||
          (generation !== undefined && source.generation !== generation) || (pin && source.preview !== pin))
        throw refuse('The form plan changed. Choose the PDF and preview again.', true)
      if (source.openOriginal) {
        try {
          reverifyOpenDocumentOriginalSync(source.openOriginal, {
            authorizeOriginal,
            isActiveWorkingCopy,
            maxBytes: MAX_SOURCE_BYTES
          })
        } catch {
          throw refuse('The selected PDF changed. Choose it again before authoring a form.', true)
        }
      }
      const canonical = realpathSync.native(source.chosen)
      const info = statSync(canonical, { bigint: true })
      if (canonical !== source.canonical || !info.isFile() || info.dev !== source.dev ||
          info.ino !== source.ino || info.size > BigInt(MAX_SOURCE_BYTES) ||
          sha256FileSync(canonical, MAX_SOURCE_BYTES) !== source.sha256)
        throw refuse('The selected PDF changed. Choose it again before authoring a form.', true)
    } catch (error) { throw boundaryError(error) }
  }

  async function engine(command: object, family: 'FORM' | 'CROP' | 'EXTRACT'): Promise<unknown> {
    try {
      const reply = await runEngine(command)
      if (!reply.ok || !reply.result) throw engineError(reply.error, family)
      return reply.result
    } catch (error) {
      if (error instanceof FormAuthorError) throw error
      throw engineError(undefined, family)
    }
  }

  function pageNumberOf(raw: unknown, source: SourceGrant): number {
    if (typeof raw !== 'number' || !Number.isSafeInteger(raw) || raw < 1 || raw > source.pageCount)
      throw refuse('Choose a physical page in this PDF.')
    return raw
  }

  ipcMain.handle('formAuthor:choose', async (event): Promise<FormAuthorSelection | null> => {
    assertTrusted(event)
    watch(event.sender)
    if (sources.get(event.sender)?.saving) throw refuse('Finish saving the current form first.')
    const choice = (choices.get(event.sender) ?? 0) + 1
    choices.set(event.sender, choice)
    let chosen: string | null
    try {
      const scripted = hiddenDevTest && process.env.WPT_DEV_FORM_AUTHOR_SOURCE
      if (scripted) chosen = path.resolve(scripted)
      else {
        const options: Electron.OpenDialogOptions = { title: 'Choose a static PDF to make fillable',
          properties: ['openFile'], filters: pdfFilter }
        const parent = BrowserWindow.fromWebContents(event.sender)
        const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
        chosen = result.canceled || !result.filePaths[0] ? null : path.resolve(result.filePaths[0])
      }
    } catch { throw refuse('The PDF picker could not open. Try again.') }
    if (!chosen) return null
    assertTrusted(event)
    if (choices.get(event.sender) !== choice || sources.get(event.sender)?.saving)
      throw refuse('The PDF selection changed. Choose it again.')
    let file: PickedPdf
    try { file = await picked(chosen) }
    catch (error) {
      if (error instanceof FormAuthorError) throw error
      throw refuse('Choose an available saved PDF.')
    }
    if (isApplicationPrivatePdf(file, isActiveWorkingCopy))
      throw refuse('Choose an ordinary saved PDF, not a binder working copy or temporary draft.')
    // The static-document check and digest come from the existing page-info command.
    const checked = extractInfoSchema.safeParse(await engine({ cmd: 'extract_info', path: file.canonical }, 'EXTRACT'))
    if (!checked.success) throw refuse('The PDF page count could not be verified. Choose it again.')
    let latest: PickedPdf
    try { latest = await picked(chosen) }
    catch { throw refuse('The selected PDF changed while it was being inspected. Choose it again.') }
    assertTrusted(event)
    if (choices.get(event.sender) !== choice || latest.canonical !== file.canonical ||
        latest.dev !== file.dev || latest.ino !== file.ino || sources.get(event.sender)?.saving)
      throw refuse('The PDF selection changed. Choose it again.')
    try {
      if (sha256FileSync(file.canonical, MAX_SOURCE_BYTES) !== checked.data.source_sha256)
        throw refuse('The selected PDF changed while it was being inspected. Choose it again.')
    } catch (error) { throw boundaryError(error) }
    const prior = sources.get(event.sender)
    if (prior) retire(prior)
    const grant: SourceGrant = { ...file, id: randomUUID(), sha256: checked.data.source_sha256,
      pageCount: checked.data.page_count, generation: 0, revoked: false, inspections: new Map(), saving: false }
    sources.set(event.sender, grant)
    return { sourceId: grant.id, name: path.basename(chosen), page_count: grant.pageCount,
      source_sha256: grant.sha256 }
  })

  ipcMain.handle(
    'formAuthor:openOriginal',
    async (event, raw: unknown): Promise<FormAuthorSelection & { pageIndex: number }> => {
      assertTrusted(event)
      watch(event.sender)
      if (sources.get(event.sender)?.saving) throw refuse('Finish saving the current form first.')
      const choice = (choices.get(event.sender) ?? 0) + 1
      choices.set(event.sender, choice)
      const verified = await verifyOpenDocumentOriginal(raw, {
        authorizeOriginal,
        isActiveWorkingCopy,
        maxBytes: MAX_SOURCE_BYTES
      })
      const checked = extractInfoSchema.safeParse(
        await engine({ cmd: 'extract_info', path: verified.canonical }, 'EXTRACT')
      )
      if (!checked.success) throw refuse('The PDF page count could not be verified. Choose it again.')
      if (
        checked.data.source_sha256 !== verified.sha256 ||
        checked.data.page_count !== verified.pageCount
      ) {
        throw refuse('The original PDF has changed since it was added to the binder. Choose the PDF yourself.')
      }
      await reverifyOpenDocumentOriginal(verified, {
        authorizeOriginal,
        isActiveWorkingCopy,
        maxBytes: MAX_SOURCE_BYTES
      })
      assertTrusted(event)
      if (choices.get(event.sender) !== choice || sources.get(event.sender)?.saving) {
        throw refuse('The PDF selection changed. Choose it again.')
      }
      const prior = sources.get(event.sender)
      if (prior) retire(prior)
      const grant: SourceGrant = {
        chosen: verified.chosen,
        canonical: verified.canonical,
        dev: verified.dev,
        ino: verified.ino,
        id: randomUUID(),
        sha256: checked.data.source_sha256,
        pageCount: checked.data.page_count,
        generation: 0,
        revoked: false,
        inspections: new Map(),
        saving: false,
        openOriginal: verified
      }
      sources.set(event.sender, grant)
      return {
        sourceId: grant.id,
        name: path.basename(verified.chosen),
        page_count: grant.pageCount,
        source_sha256: grant.sha256,
        pageIndex: verified.sourceIndex
      }
    }
  )

  ipcMain.handle('formAuthor:close', (event, id: unknown): void => {
    assertTrusted(event)
    const source = sources.get(event.sender)
    // Retiring a saving grant stops its late publication at the next synchronous recheck.
    if (source && source.id === id) {
      retire(source)
      sources.delete(event.sender)
    }
  })

  ipcMain.handle('formAuthor:inspect', async (event, id: unknown, rawPage: unknown): Promise<FormAuthorInspection> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current form first.')
    const pageNumber = pageNumberOf(rawPage, source)
    const generation = ++source.generation
    delete source.preview
    const native = await engine({ cmd: 'crop_page_info', path: source.canonical,
      source_sha256: source.sha256, page_index: pageNumber - 1, include_images: true }, 'CROP')
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw refuse('The selected page changed. Inspect it again.', true)
    const inspected = matchesInfo(native, source, pageNumber)
    currentSync(event, source, generation)
    source.inspections.set(pageNumber, inspected)
    const { info, raster } = inspected
    return { source_sha256: source.sha256, page_count: source.pageCount, page_number: pageNumber,
      label: info.label, display_size: [info.display_size[0], info.display_size[1]], rotation: info.rotation,
      raster: { ...raster } }
  })

  ipcMain.handle('formAuthor:preview', async (event, id: unknown, raw: unknown): Promise<FormAuthorPreview> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current form first.')
    const plan = requestedPlan(raw, source)
    const generation = ++source.generation
    delete source.preview
    const native = await engine({ cmd: 'form_author_preview', path: source.canonical,
      expected_sha256: source.sha256, fields: plan.fields, preview_page_number: plan.preview_page_number,
      ...(plan.tab_order_mode ? { tab_order_mode: plan.tab_order_mode } : {}) },
    'FORM')
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw refuse('The form preview changed while it was being prepared. Preview again.', true)
    const result = matchesPreview(native, source, plan)
    currentSync(event, source, generation)
    source.preview = { plan, result: result.native }
    return result.client
  })

  ipcMain.handle('formAuthor:draftFill', async (event, id: unknown, raw: unknown): Promise<FormAuthorDraftFillResult> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current form first.')
    const parsed = formAuthorDraftFillSchema.safeParse(raw)
    if (!parsed.success || parsed.data.source_sha256 !== source.sha256 ||
        parsed.data.preview_page_number > source.pageCount ||
        parsed.data.fields.some(field => field.page_number > source.pageCount))
      throw refuse('Check the draft fields and test values before previewing.')
    if (!source.inspections.has(parsed.data.preview_page_number))
      throw refuse('Inspect this page before running a draft fill test.')
    const generation = source.generation
    const native = await engine({
      cmd: 'form_author_draft_fill',
      path: source.canonical,
      expected_sha256: source.sha256,
      fields: parsed.data.fields,
      preview_page_number: parsed.data.preview_page_number,
      ...(parsed.data.tab_order_mode ? { tab_order_mode: parsed.data.tab_order_mode } : {}),
      draft_values: parsed.data.draft_values,
      ...(parsed.data.overrides ? { overrides: parsed.data.overrides } : {}),
      ...(parsed.data.reset_overrides ? { reset_overrides: parsed.data.reset_overrides } : {})
    }, 'FORM')
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw refuse('The draft changed while it was being tested. Run draft test again.', true)
    const reply = formAuthorNativeDraftFillSchema.safeParse(native)
    const inspected = source.inspections.get(parsed.data.preview_page_number)
    if (!reply.success || !inspected || reply.data.source_sha256 !== source.sha256 ||
        reply.data.page_count !== source.pageCount ||
        reply.data.preview_page_number !== parsed.data.preview_page_number)
      throw refuse('The draft test preview could not be verified. Check your fields and try again.')
    const size = rasterMatchesDisplay(reply.data.page_png, inspected.info.display_size)
    if (!size) throw refuse('The draft test preview image could not be verified.')
    return {
      source_sha256: reply.data.source_sha256,
      page_count: reply.data.page_count,
      preview_page_number: reply.data.preview_page_number,
      raster: { png: reply.data.page_png, width: size[0], height: size[1] },
      evaluated: reply.data.evaluated,
      calculation_order: reply.data.calculation_order,
      ...(reply.data.acrobat_calculations ? { acrobat_calculations: reply.data.acrobat_calculations } : {})
    }
  })

  ipcMain.handle('formAuthor:apply', async (event, id: unknown, raw: unknown,
    previewId: unknown): Promise<FormAuthorSaved | null> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw refuse('Finish saving the current form first.')
    const plan = requestedPlan(raw, source)
    // Reserved before any further await: a second save, inspect or preview is refused.
    source.saving = true
    const generation = source.generation
    try {
      const pin = source.preview
      if (!pin || typeof previewId !== 'string' || previewId !== pin.result.preview_id || !samePlan(plan, pin.plan))
        throw refuse('Preview this exact field plan before saving.')
      const { dir, name } = path.parse(source.chosen)
      let requested: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_FORM_AUTHOR_SAVE
        if (scripted) requested = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save fillable form as a new PDF',
            defaultPath: path.join(dir, name + ' - fillable.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          requested = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw refuse('The save dialog could not open. Try again.') }
      if (!requested) return null // Cancel keeps this exact preview available to retry.
      if (await sourceFor(event, id) !== source || source.preview !== pin || source.generation !== generation)
        throw refuse('Preview this field plan again before saving.', true)
      const output = await destination(requested, source)
      currentSync(event, source, generation, pin)
      const stage = createEditCopyStage(output)
      let saved: FormAuthorSaved | undefined
      try {
        const native = await engine({ cmd: 'form_author_apply', path: source.canonical,
          expected_sha256: source.sha256, fields: pin.plan.fields,
          preview_page_number: pin.plan.preview_page_number, preview_id: pin.result.preview_id,
          ...(pin.plan.tab_order_mode ? { tab_order_mode: pin.plan.tab_order_mode } : {}),
          output_path: stage.file }, 'FORM')
        const outputSha256 = matchesApply(native, source, pin, stage.file)
        currentSync(event, source, generation, pin)
        // Hashes the staged bytes and links them into an absent final name. The
        // callback runs in the same turn as the link, so a late source swap,
        // close or renderer teardown cannot publish old work.
        publishEditCopyStage(stage, output, outputSha256, () => currentSync(event, source, generation, pin))
        saved = { outputName: path.basename(output), outputSha256, field_count: pin.plan.fields.length }
        delete source.preview
        return saved
      } finally {
        let cleaned = false
        try { cleaned = cleanupEditCopyStage(stage, removeStage) } catch { /* report only the result status */ }
        if (!cleaned && saved) saved.cleanupIncomplete = true
      }
    } catch (error) {
      const safe = boundaryError(error)
      if (safe.stale) delete source.preview
      throw safe
    } finally {
      source.saving = false
    }
  })
}
