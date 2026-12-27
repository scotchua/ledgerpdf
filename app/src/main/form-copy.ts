import { randomUUID } from 'node:crypto'
import { lstat, realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import type { FormBatchChange, FormBatchPlan, FormBatchPreview, FormCalcPreviewResult, FormCopyChange,
  FormCopyFields, FormCopyPreview, FormCopySaved, FormCopySelection } from '../shared/form-copy'
import { FORM_TEXT_LIMIT, formBatchApplySchema, formBatchPlanSchema, formBatchPreviewSchema,
  formCalcPreviewPlanSchema, formCalcPreviewSchema, formCopyApplySchema, formCopyFieldsSchema,
  formCopyPreviewSchema, valuesMatchFormRequest } from '../shared/form-copy'
import {
  isApplicationPrivateOriginal,
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal
} from './open-document-original'

const MAX_SOURCE_BYTES = 128 * 1024 * 1024

interface PickedPdf { chosen: string; canonical: string; dev: bigint; ino: bigint }
interface SourceGrant extends PickedPdf {
  id: string
  generation: number
  listing?: FormCopyFields
  listings: Map<number, FormCopyFields>
  preview?: { change: FormCopyChange; result: FormCopyPreview }
  batchPreview?: { plan: FormBatchPlan; result: FormBatchPreview }
  saving: boolean
}

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy?: (canonical: string) => boolean
}

function sha(value: unknown): string {
  if (typeof value !== 'string' || !/^[0-9a-f]{64}$/.test(value))
    throw new Error('The selected PDF revision is unavailable. Choose it again.')
  return value
}

function page(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0 || value >= 1_000_000)
    throw new Error('Choose a valid physical PDF page.')
  return value
}

function change(raw: unknown): FormCopyChange {
  if (!raw || typeof raw !== 'object') throw new Error('Choose a native form field and value.')
  const { page_index, source_sha256, field_id, value } = raw as FormCopyChange
  if (typeof field_id !== 'string' || !field_id || field_id.length > 256 ||
      !(typeof value === 'boolean' || (typeof value === 'string' && value.length <= FORM_TEXT_LIMIT &&
        /^[\x20-\x7e]*$/.test(value)))) {
    throw new Error('Choose a native form field and value.')
  }
  return { page_index: page(page_index), source_sha256: sha(source_sha256), field_id, value }
}

function sameChange(a: FormCopyChange, b: FormCopyChange): boolean {
  return a.page_index === b.page_index && a.source_sha256 === b.source_sha256 &&
    a.field_id === b.field_id && a.value === b.value
}

async function picked(chosen: string): Promise<PickedPdf> {
  const canonical = await realpath(chosen)
  const info = await stat(canonical, { bigint: true })
  if (!info.isFile() || info.size > BigInt(MAX_SOURCE_BYTES) ||
      path.extname(chosen).toLowerCase() !== '.pdf') throw new Error('Choose a saved PDF up to 128 MiB.')
  return { chosen, canonical, dev: info.dev, ino: info.ino }
}

async function stillPicked(file: PickedPdf): Promise<boolean> {
  try {
    const current = await picked(file.chosen)
    return current.canonical === file.canonical && current.dev === file.dev && current.ino === file.ino
  } catch { return false }
}

function formError(reason: string | undefined): Error {
  const code = /\bFORM_[A-Z_]+\b/.exec(reason ?? '')?.[0]
  switch (code) {
    case 'FORM_UNSAFE_DOCUMENT':
      if (/encrypt/i.test(reason ?? '')) return new Error('This PDF is encrypted. Unlock it outside this workspace before filling a copy.')
      if (/signed, scripted or dynamic|signed or scripted/i.test(reason ?? ''))
        return new Error('This PDF has a signature or scripted form behavior that cannot be safely copied here.')
      if (/signed/i.test(reason ?? '')) return new Error('This PDF has a signature. Filling it could invalidate that signature, so no copy was made.')
      if (/script|dynamic/i.test(reason ?? '')) return new Error('This PDF has scripted or dynamic form behavior that cannot be safely copied here.')
      if (/private review binder/i.test(reason ?? '')) return new Error('This is a private review binder; use a separate ordinary PDF form.')
      return new Error('This PDF is protected or has forms this editor cannot safely change. The original was not modified.')
    case 'FORM_PROTECTED_FIELD':
      return new Error('This form contains a protected field. Its value was not read or changed.')
    case 'FORM_UNSUPPORTED_FIELD': {
      const held = /Manual overrides saved with more decimal places than they show: (.+)\. Replace or reset each one/.exec(reason ?? '')?.[1]
      if (held) return new Error(`These manual overrides are saved with more decimal places than they show: ${held}. ` +
        'Open each one and choose Queue override or Reset to calculated, then preview again. No copy was written.')
      if (/no ordinary AcroForm/i.test(reason ?? '')) return new Error('This PDF has no ordinary native form fields to fill.')
      if (/grouped widget/i.test(reason ?? '')) return new Error('This form groups several widgets under one field; exact single-widget editing is unavailable.')
      return new Error('This form has a field that cannot be read or filled safely here, so nothing was filled. The original was not changed.')
    }
    case 'FORM_SOURCE_CHANGED':
      return new Error('The saved PDF changed. Choose it again before filling a form.')
    case 'FORM_INVALID_VALUE':
      if (/cannot be shown/i.test(reason ?? '')) return new Error('That text does not fit in the field. Shorten it.')
      if (/length limit/i.test(reason ?? '')) return new Error('That text is longer than this field allows.')
      if (/already has that value/i.test(reason ?? '')) return new Error('The field already has that value.')
      return new Error('That value is not allowed. Use single-line standard keyboard characters that fit the field, or a checkbox value.')
    case 'FORM_CALC_CYCLE':
      return new Error('A calculation cycle prevents computing totals safely. Review the form formulas.')
    case 'FORM_CALC_UNKNOWN_REF':
      return new Error('A calculated field references an unknown source field.')
    case 'FORM_CALC_DIV_ZERO':
      return new Error('A calculation divided by zero. Adjust the denominator input and preview again.')
    case 'FORM_CALC_OVERFLOW':
      return new Error('A calculated value exceeded the supported decimal limit.')
    case 'FORM_CALC_INVALID_INPUT': case 'FORM_CALC_INVALID_SPEC':
      return new Error('An input value is not valid for numeric calculation or formatting.')
    case 'FORM_INVALID_DATE':
      return new Error('Enter a valid calendar date in the expected format.')
    case 'FORM_OUTPUT_EXISTS':
      return new Error('That destination already exists. Choose a new PDF filename.')
    case 'FORM_RENDER_MISMATCH':
      return new Error('The filled page did not match the preview. No new copy was written.')
    default:
      return new Error('This form could not be read or filled safely. The original was not modified.')
  }
}

function nativeFields(raw: unknown, pageIndex: number): FormCopyFields {
  const parsed = formCopyFieldsSchema.safeParse(raw)
  if (!parsed.success || parsed.data.page_index !== pageIndex)
    throw new Error('The form field list was incomplete. Choose the PDF again.')
  return parsed.data
}

function nativePreview(raw: unknown, request: FormCopyChange, listed: FormCopyFields): FormCopyPreview {
  const parsed = formCopyPreviewSchema.safeParse(raw)
  const selected = listed.fields.find(field => field.id === request.field_id)
  if (!parsed.success || !selected || listed.page_index !== request.page_index ||
      listed.source_sha256 !== request.source_sha256 ||
      parsed.data.source_sha256 !== request.source_sha256 ||
      parsed.data.page_index !== request.page_index || parsed.data.page_count !== listed.page_count ||
      parsed.data.field_id !== request.field_id || parsed.data.after !== request.value ||
      parsed.data.before !== selected.value || typeof request.value !== typeof selected.value ||
      parsed.data.rect.some((value, index) => value !== selected.rect[index]))
    throw new Error('The form preview changed. Choose the field and preview it again.')
  return parsed.data
}

function nativeApply(raw: unknown, pin: NonNullable<SourceGrant['preview']>, output: string): string {
  const parsed = formCopyApplySchema.safeParse(raw)
  if (!parsed.success || parsed.data.output_path !== output ||
      parsed.data.source_sha256 !== pin.change.source_sha256 ||
      parsed.data.page_index !== pin.change.page_index ||
      parsed.data.page_count !== pin.result.page_count ||
      parsed.data.field_id !== pin.change.field_id ||
      parsed.data.before !== pin.result.before || parsed.data.after !== pin.result.after ||
      parsed.data.preview_id !== pin.result.preview_id ||
      parsed.data.rect.some((value, index) => value !== pin.result.rect[index]))
    throw new Error('The engine reported a save, but the new PDF could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

function batchPlan(raw: unknown, source: SourceGrant, allowEmpty = false): FormBatchPlan {
  // Accept empty changes only for calculation inspection or override-only batches.
  const parsed = (allowEmpty ? formCalcPreviewPlanSchema : formBatchPlanSchema).safeParse(raw)
  if (!parsed.success || parsed.data.changes.some(item =>
      typeof item.value === 'string' &&
      (item.value.length > FORM_TEXT_LIMIT || !/^[\x20-\x7e]*$/.test(item.value))) ||
      new Set(parsed.data.changes.map(item => `${item.page_index}:${item.field_id}`)).size !== parsed.data.changes.length)
    throw new Error('Queue 1–24 distinct supported form fields with valid values.')
  const plan = parsed.data
  const knownSha = source.listing?.source_sha256 ?? [...source.listings.values()][0]?.source_sha256
  if (!knownSha || plan.source_sha256 !== knownSha)
    throw new Error('The saved PDF changed. Choose it again before filling a form.')
  if (plan.preview_field_id && plan.changes.length > 0 && !plan.changes.some(item => item.field_id === plan.preview_field_id))
    throw new Error('Choose a queued field to inspect its preview.')
  for (const item of plan.changes) {
    const listing = source.listings.get(item.page_index)
    const original = listing?.fields.find(field => field.id === item.field_id)
    if (!listing || listing.source_sha256 !== plan.source_sha256 || !original ||
        typeof original.value !== typeof item.value ||
        // Like the workspace, compare with what the box shows: 0.00 is a real edit of a printed -0.00.
        (original.display_value ?? original.value) === item.value)
      throw new Error('The form field queue changed. Read the page and queue it again.')
  }
  const listedFields = [...source.listings.values()].flatMap(l => l.fields)
  const totalPages = source.listing?.page_count ?? [...source.listings.values()][0]?.page_count
  const allPagesListed = totalPages !== undefined && source.listings.size >= totalPages
  const resetSet = new Set(plan.reset_overrides ?? [])
  if (plan.overrides) {
    for (const [k, v] of Object.entries(plan.overrides)) {
      if (resetSet.has(k) || typeof v !== 'string' || v.length > FORM_TEXT_LIMIT || !/^[\x20-\x7e]*$/.test(v))
        throw new Error('Check override field names and printable ASCII values.')
      const f = listedFields.find(item => item.name === k)
      if (!f && allPagesListed)
        throw new Error('Overrides apply only to calculated fields that allow overrides.')
      if (f && (f.kind !== 'text' || !f.calculation || f.allow_override === false))
        throw new Error('Overrides apply only to calculated fields that allow overrides.')
    }
  }
  for (const k of resetSet) {
    const f = listedFields.find(item => item.name === k)
    if (!f && allPagesListed)
      throw new Error('Reset targets must be calculated text fields.')
    if (f && (f.kind !== 'text' || !f.calculation))
      throw new Error('Reset targets must be calculated text fields.')
  }
  return plan
}

function verifyOverridesInReply(
  recalculated: readonly { name: string; after: string; overridden: boolean }[] | undefined,
  plan: Pick<FormBatchPlan, 'overrides' | 'reset_overrides'>,
  listedFields: readonly { name?: string; format?: FormCopyFields['fields'][number]['format'] }[]
): void {
  if (!plan.overrides && !plan.reset_overrides) return
  const byName = new Map((recalculated ?? []).map(r => [r.name, r]))
  const metaByName = new Map(listedFields.filter(f => f.name).map(f => [f.name!, f]))
  for (const [key, reqVal] of Object.entries(plan.overrides ?? {})) {
    const rec = byName.get(key)
    const meta = metaByName.get(key)
    if (!rec || rec.overridden !== true ||
        !valuesMatchFormRequest('text', reqVal, rec.after, { format: meta?.format }))
      throw new Error('The form packet preview did not apply the requested override.')
  }
  for (const key of plan.reset_overrides ?? []) {
    const rec = byName.get(key)
    if (!rec || rec.overridden !== false)
      throw new Error('The form packet preview did not clear the reset override.')
  }
}

function sameOverrides(a?: Record<string, string>, b?: Record<string, string>): boolean {
  const ak = a ? Object.keys(a).sort() : []
  const bk = b ? Object.keys(b).sort() : []
  return ak.length === bk.length && ak.every((k, i) => k === bk[i] && a?.[k] === b?.[k])
}

function sameResets(a?: string[], b?: string[]): boolean {
  const al = a ? [...a].sort() : []
  const bl = b ? [...b].sort() : []
  return al.length === bl.length && al.every((v, i) => v === bl[i])
}

function sameBatch(a: FormBatchPlan, b: FormBatchPlan): boolean {
  return a.source_sha256 === b.source_sha256 &&
    (a.preserve_input_precision ?? false) === (b.preserve_input_precision ?? false) &&
    a.changes.length === b.changes.length &&
    a.changes.every((item, index) =>
      item.page_index === b.changes[index].page_index &&
      item.field_id === b.changes[index].field_id &&
      item.value === b.changes[index].value) &&
    sameOverrides(a.overrides, b.overrides) &&
    sameResets(a.reset_overrides, b.reset_overrides)
}

function nativeBatch(raw: unknown, plan: FormBatchPlan, source: SourceGrant): FormBatchPreview {
  const parsed = formBatchPreviewSchema.safeParse(raw)
  const knownSha = source.listing?.source_sha256 ?? [...source.listings.values()][0]?.source_sha256
  if (!parsed.success || !knownSha || parsed.data.source_sha256 !== knownSha ||
      parsed.data.changes.length !== plan.changes.length ||
      (plan.preview_field_id && parsed.data.preview_field_id !== plan.preview_field_id))
    throw new Error('The form packet preview changed. Preview the queue again.')
  const result = parsed.data
  if (result.preview_field_id !== undefined) {
    const allowedPreview = plan.changes.some(item => item.field_id === result.preview_field_id) ||
      (plan.changes.length === 0 && (result.recalculated ?? []).some(r => r.field_id === result.preview_field_id))
    if (!allowedPreview)
      throw new Error('The form packet preview does not match the queued fields.')
  }
  for (let index = 0; index < plan.changes.length; ++index) {
    const requested = plan.changes[index]
    const actual = result.changes[index]
    const listing = source.listings.get(requested.page_index)
    const original = listing?.fields.find(field => field.id === requested.field_id)
    if (!original || listing?.page_count !== result.page_count ||
        actual.page_index !== requested.page_index || actual.field_id !== requested.field_id ||
        actual.kind !== original.kind || actual.label !== original.label ||
        actual.before !== original.value || actual.display_before !== original.display_value ||
        !valuesMatchFormRequest(original.kind, requested.value, actual.after, {
          format: original.format,
          preserve_input_precision: plan.preserve_input_precision,
          date_format: original.date_format
        }) ||
        actual.rect.some((value, rectIndex) => value !== original.rect[rectIndex]))
      throw new Error('The form packet preview does not match the queued fields.')
  }
  verifyOverridesInReply(result.recalculated, plan, [...source.listings.values()].flatMap(l => l.fields))
  return result
}

function nativeBatchApply(raw: unknown, pin: NonNullable<SourceGrant['batchPreview']>, output: string): string {
  const parsed = formBatchApplySchema.safeParse(raw)
  if (!parsed.success || parsed.data.output_path !== output ||
      parsed.data.source_sha256 !== pin.result.source_sha256 ||
      parsed.data.page_count !== pin.result.page_count ||
      parsed.data.preview_id !== pin.result.preview_id ||
      parsed.data.changes.length !== pin.result.changes.length ||
      parsed.data.changes.some((item, index) => {
        const original = pin.result.changes[index]
        return item.page_index !== original.page_index || item.field_id !== original.field_id ||
          item.label !== original.label || item.kind !== original.kind ||
          item.before !== original.before || item.display_before !== original.display_before ||
          item.after !== original.after ||
          item.rect.some((value, rectIndex) => value !== original.rect[rectIndex])
      }))
    throw new Error('The engine reported a save, but the new PDF could not be verified. Check the destination before trying again.')
  return parsed.data.output_sha256
}

async function destination(output: string, source: SourceGrant): Promise<string> {
  const selected = path.resolve(output)
  if (path.extname(selected).toLowerCase() !== '.pdf' ||
      selected === source.chosen || selected === source.canonical)
    throw new Error('Choose a new PDF filename for the filled copy.')
  try {
    await lstat(selected)
    throw new Error('That destination already exists. Choose a new PDF filename.')
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  return selected
}

/** A separate, source-granted workflow; it does not authorize binder edits. */
export function registerFormCopyIpc({ assertTrusted, runEngine, dialog, hiddenDevTest, authorizeOriginal, isActiveWorkingCopy }: Dependencies): void {
  const sources = new WeakMap<WebContents, SourceGrant>()
  const chooserGeneration = new WeakMap<WebContents, number>()
  const watched = new WeakSet<WebContents>()
  const pdfFilter = [{ name: 'PDF document', extensions: ['pdf'] }]

  async function sourceFor(event: IpcMainInvokeEvent, id: unknown): Promise<SourceGrant> {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (!source || source.id !== id || !await stillPicked(source))
      throw new Error('Choose the saved PDF again.')
    return source
  }

  async function engine<T>(command: object): Promise<T> {
    let reply: Awaited<ReturnType<typeof runEngine>>
    try { reply = await runEngine(command) }
    catch { throw formError(undefined) }
    if (!reply.ok || !reply.result) throw formError(reply.error)
    return reply.result as T
  }

  function watchSender(sender: WebContents): void {
    if (watched.has(sender)) return
    const revoke = (): void => {
      sources.delete(sender)
      chooserGeneration.set(sender, (chooserGeneration.get(sender) ?? 0) + 1)
    }
    sender.on('did-navigate', revoke)
    sender.on('render-process-gone', revoke)
    sender.once('destroyed', revoke)
    watched.add(sender)
  }

  ipcMain.handle('formCopy:open', async (event): Promise<FormCopySelection | null> => {
    assertTrusted(event)
    watchSender(event.sender)
    if (sources.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    const choice = (chooserGeneration.get(event.sender) ?? 0) + 1
    chooserGeneration.set(event.sender, choice)
    let chosen: string | null
    try {
      const scripted = hiddenDevTest && process.env.WPT_DEV_FORM_COPY_SOURCE
      if (scripted) chosen = path.resolve(scripted)
      else {
        const options: Electron.OpenDialogOptions = { title: 'Choose a saved PDF form',
          properties: ['openFile'], filters: pdfFilter }
        const parent = BrowserWindow.fromWebContents(event.sender)
        const result = parent ? await dialog.showOpenDialog(parent, options) : await dialog.showOpenDialog(options)
        chosen = result.canceled || !result.filePaths[0] ? null : path.resolve(result.filePaths[0])
      }
    } catch { throw new Error('The PDF picker could not open. Try again.') }
    if (!chosen) return null
    assertTrusted(event)
    if (chooserGeneration.get(event.sender) !== choice)
      throw new Error('The PDF selection changed. Choose it again.')
    if (sources.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
    let file: PickedPdf
    try { file = await picked(chosen) }
    catch (error) {
      if (error instanceof Error && error.message.includes('128 MiB')) throw error
      throw new Error('Choose an available saved PDF form.')
    }
    if (isApplicationPrivateOriginal(chosen, file.canonical, isActiveWorkingCopy))
      throw new Error('Choose an ordinary saved PDF, not a binder working copy or temporary draft.')
    if (chooserGeneration.get(event.sender) !== choice)
      throw new Error('The PDF selection changed. Choose it again.')
    const prior = sources.get(event.sender)
    if (prior) { ++prior.generation; delete prior.preview; delete prior.batchPreview; delete prior.listing }
    const grant: SourceGrant = { ...file, id: randomUUID(), generation: 0,
      listings: new Map(), saving: false }
    sources.set(event.sender, grant)
    return { sourceId: grant.id, name: path.basename(chosen) }
  })

  ipcMain.handle(
    'formCopy:openOriginal',
    async (event, raw: unknown): Promise<FormCopySelection & { pageIndex: number; sha256: string }> => {
      assertTrusted(event)
      watchSender(event.sender)
      if (sources.get(event.sender)?.saving) throw new Error('Finish saving the current copy first.')
      const request = parseOpenDocumentOriginalRequest(raw)
      const choice = (chooserGeneration.get(event.sender) ?? 0) + 1
      chooserGeneration.set(event.sender, choice)
      const verified = await verifyOpenDocumentOriginal(request, {
        authorizeOriginal,
        isActiveWorkingCopy,
        maxBytes: MAX_SOURCE_BYTES
      })
      let file: PickedPdf
      try { file = await picked(verified.chosen) }
      catch (error) {
        if (error instanceof Error && error.message.includes('128 MiB')) throw error
        throw new Error('The original PDF is no longer available. Choose the PDF yourself.')
      }
      if (file.canonical !== verified.canonical || file.dev !== verified.dev || file.ino !== verified.ino)
        throw new Error('The original PDF moved or was replaced. Choose the PDF yourself.')
      await reverifyOpenDocumentOriginal(verified, {
        authorizeOriginal,
        isActiveWorkingCopy,
        maxBytes: MAX_SOURCE_BYTES
      })
      assertTrusted(event)
      if (chooserGeneration.get(event.sender) !== choice || sources.get(event.sender)?.saving)
        throw new Error('The PDF selection changed. Choose it again.')
      const prior = sources.get(event.sender)
      if (prior) { ++prior.generation; delete prior.preview; delete prior.batchPreview; delete prior.listing }
      const grant: SourceGrant = { ...file, id: randomUUID(), generation: 0,
        listings: new Map(), saving: false }
      sources.set(event.sender, grant)
      return { sourceId: grant.id, name: path.basename(verified.chosen), pageIndex: verified.sourceIndex, sha256: verified.sha256 }
    }
  )

  ipcMain.handle('formCopy:close', (event, id: unknown) => {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (source && source.id === id && !source.saving) {
      ++source.generation
      sources.delete(event.sender)
    }
  })

  ipcMain.handle('formCopy:invalidate', (event, id: unknown) => {
    assertTrusted(event)
    const source = sources.get(event.sender)
    if (source && source.id === id && !source.saving) {
      ++source.generation
      delete source.preview
      delete source.batchPreview
    }
  })

  ipcMain.handle('formCopy:fields', async (event, id: unknown, index: unknown, expected: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const selectedPage = page(index)
    const expectedSha = expected === undefined ? undefined : sha(expected)
    const generation = ++source.generation
    delete source.preview
    delete source.batchPreview
    delete source.listing
    const raw = await engine<unknown>({ cmd: 'form_fields', path: source.canonical,
      page_index: selectedPage, include_page_image: true })
    const result = nativeFields(raw, selectedPage)
    if (await sourceFor(event, id) !== source || source.generation !== generation ||
        (expectedSha !== undefined && result.source_sha256 !== expectedSha))
      throw new Error('The saved PDF changed. Choose it again.')
    if ([...source.listings.values()].some(prior => prior.source_sha256 !== result.source_sha256 ||
        prior.page_count !== result.page_count)) {
      source.listings.clear()
      throw new Error('The saved PDF changed. Choose it again.')
    }
    source.listing = result
    source.listings.set(selectedPage, result)
    return result
  })

  ipcMain.handle('formCopy:preview', async (event, id: unknown, raw: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const request = change(raw)
    const generation = ++source.generation
    delete source.preview
    const listed = source.listing
    if (!listed) throw new Error('List the form fields before previewing.')
    const rawResult = await engine<unknown>({ cmd: 'form_fill_preview', path: source.canonical,
      ...request, include_images: true })
    if (await sourceFor(event, id) !== source || source.generation !== generation || source.listing !== listed) {
      throw new Error('The form preview changed. Choose the field and preview it again.')
    }
    const result = nativePreview(rawResult, request, listed)
    source.preview = { change: request, result }
    return result
  })

  ipcMain.handle('formCopy:save', async (event, id: unknown, raw: unknown, previewId: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const request = change(raw)
    source.saving = true // Reserve this grant before any awaited file check or dialog.
    try {
      const pin = source.preview
      if (!pin || previewId !== pin.result.preview_id || !sameChange(request, pin.change))
        throw new Error('Preview this exact form value before saving.')
      const { dir, name } = path.parse(source.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_FORM_COPY_SAVE
        if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save filled form as a new PDF',
            defaultPath: path.join(dir, name + ' - filled.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw new Error('The save dialog could not open. Try again.') }
      if (!output) return null
      if (await sourceFor(event, id) !== source || source.preview !== pin)
        throw new Error('Preview this form value again before saving.')
      output = await destination(output, source)
      // The engine reads one immutable <=128 MiB source snapshot, builds the
      // output privately, and rechecks its SHA immediately before exclusive
      // publication. Its result is still treated as untrusted here.
      const result = await engine<unknown>({
        cmd: 'form_fill_apply', path: source.canonical, ...request,
        preview_id: pin.result.preview_id, output_path: output, include_images: false })
      const saved: FormCopySaved = { output, outputSha256: nativeApply(result, pin, output) }
      delete source.preview
      return saved
    } catch (error) {
      delete source.preview
      throw error
    } finally {
      source.saving = false
    }
  })

  ipcMain.handle('formCopy:calcPreview', async (event, id: unknown, raw: unknown): Promise<FormCalcPreviewResult> => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const plan = batchPlan(raw, source, true)
    const knownSha = source.listing?.source_sha256 ?? [...source.listings.values()][0]?.source_sha256
    const generation = source.generation
    const rawResult = await engine<unknown>({
      cmd: 'form_calc_preview',
      path: source.canonical,
      source_sha256: knownSha,
      changes: plan.changes,
      preserve_input_precision: plan.preserve_input_precision,
      ...(plan.overrides ? { overrides: plan.overrides } : {}),
      ...(plan.reset_overrides ? { reset_overrides: plan.reset_overrides } : {})
    })
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw new Error('The form changed while calculating totals. Refresh and try again.')
    const checked = formCalcPreviewSchema.safeParse(rawResult)
    if (!checked.success || checked.data.source_sha256 !== knownSha)
      throw new Error('The calculation preview could not be verified.')
    const listedCount = [...source.listings.values()][0]?.page_count
    if (listedCount !== undefined && checked.data.page_count !== listedCount)
      throw new Error('The calculation preview could not be verified.')
    verifyOverridesInReply(checked.data.recalculated, plan, [...source.listings.values()].flatMap(l => l.fields))
    return checked.data
  })

  ipcMain.handle('formCopy:batchPreview', async (event, id: unknown, raw: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const plan = batchPlan(raw, source)
    const generation = ++source.generation
    delete source.preview
    delete source.batchPreview
    const rawResult = await engine<unknown>({ cmd: 'form_batch_preview', path: source.canonical,
      source_sha256: plan.source_sha256, changes: plan.changes,
      include_images: true, preview_field_id: plan.preview_field_id,
      preserve_input_precision: plan.preserve_input_precision,
      ...(plan.overrides ? { overrides: plan.overrides } : {}),
      ...(plan.reset_overrides ? { reset_overrides: plan.reset_overrides } : {}) })
    if (await sourceFor(event, id) !== source || source.generation !== generation)
      throw new Error('The form packet preview changed. Preview the queue again.')
    const result = nativeBatch(rawResult, plan, source)
    source.batchPreview = { plan: { source_sha256: plan.source_sha256, changes: plan.changes,
      preserve_input_precision: plan.preserve_input_precision,
      ...(plan.overrides ? { overrides: plan.overrides } : {}),
      ...(plan.reset_overrides ? { reset_overrides: plan.reset_overrides } : {}) }, result }
    return result
  })

  ipcMain.handle('formCopy:batchSave', async (event, id: unknown, raw: unknown, previewId: unknown) => {
    const source = await sourceFor(event, id)
    if (source.saving) throw new Error('Finish saving the current copy first.')
    const plan = batchPlan(raw, source)
    source.saving = true
    try {
      const pin = source.batchPreview
      if (!pin || previewId !== pin.result.preview_id || !sameBatch(plan, pin.plan))
        throw new Error('Preview this exact field queue before saving.')
      const { dir, name } = path.parse(source.chosen)
      let output: string | null
      try {
        const scripted = hiddenDevTest && process.env.WPT_DEV_FORM_COPY_SAVE
        if (scripted) output = path.resolve(scripted)
        else {
          const options: Electron.SaveDialogOptions = { title: 'Save filled form packet as a new PDF',
            defaultPath: path.join(dir, name + ' - filled.pdf'), filters: pdfFilter }
          const parent = BrowserWindow.fromWebContents(event.sender)
          const chosen = parent ? await dialog.showSaveDialog(parent, options) : await dialog.showSaveDialog(options)
          output = chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
        }
      } catch { throw new Error('The save dialog could not open. Try again.') }
      if (!output) return null // A canceled dialog keeps this exact preview available to retry.
      if (await sourceFor(event, id) !== source || source.batchPreview !== pin)
        throw new Error('Preview this field queue again before saving.')
      output = await destination(output, source)
      const result = await engine<unknown>({ cmd: 'form_batch_apply', path: source.canonical,
        source_sha256: plan.source_sha256, changes: plan.changes,
        preview_id: pin.result.preview_id, output_path: output, include_images: false,
        preserve_input_precision: plan.preserve_input_precision,
        ...(plan.overrides ? { overrides: plan.overrides } : {}),
        ...(plan.reset_overrides ? { reset_overrides: plan.reset_overrides } : {}) })
      const saved: FormCopySaved = { output, outputSha256: nativeBatchApply(result, pin, output) }
      delete source.batchPreview
      return saved
    } catch (error) {
      if (error instanceof Error && /source|saved PDF changed|choose the saved PDF again/i.test(error.message))
        delete source.batchPreview
      throw error
    } finally {
      source.saving = false
    }
  })
}
