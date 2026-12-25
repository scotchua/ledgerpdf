import type {
  FormAuthorDraftFillResult,
  FormAuthorKind,
  FormAuthorOptionSpec,
  FormAuthorPlan as WirePlan,
  FormAuthorTabOrderMode,
  FormAuthorWidgetSpec,
  FormCalculationSpec,
  FormDateFormat,
  FormFormatSpec
} from '../../shared/form-author'
import type {
  FormAuthorAdapter,
  FormAuthorFieldDefinition,
  FormAuthorPlan,
  FormAuthorRect
} from './components/FormAuthorWorkspace'

interface SourceState {
  seq: number
  page: number | null
  preview: { id: string; page: number } | null
}

function serializeField(field: FormAuthorFieldDefinition): WirePlan['fields'][number] {
  const out: WirePlan['fields'][number] = {
    kind: field.kind,
    name: field.name,
    page_number: field.page_index + 1,
    rect: [...field.rect] as FormAuthorRect
  }
  if (field.description !== undefined && field.description !== '') out.description = field.description
  if (field.required) out.required = true
  if (field.read_only) out.read_only = true
  if (field.default_value !== undefined) out.default_value = field.default_value
  if (field.options !== undefined) {
    out.options = field.options.map((opt) => ({
      value: opt.value,
      label: opt.label,
      ...(opt.rect ? { rect: [...opt.rect] as FormAuthorRect } : {}),
      ...(opt.page_number !== undefined ? { page_number: opt.page_number } : {}),
      ...(opt.tab_index !== undefined ? { tab_index: opt.tab_index } : {})
    }))
  }
  if (field.date_format !== undefined) out.date_format = field.date_format
  if (field.format !== undefined && field.format.kind !== 'none') out.format = field.format
  if (field.calculation !== undefined) out.calculation = field.calculation
  if (field.allow_override === false) out.allow_override = false
  if (field.tab_index !== undefined) out.tab_index = field.tab_index
  if (field.widgets !== undefined) {
    out.widgets = field.widgets.map((w) => ({
      page_number: w.page_number,
      rect: [...w.rect] as FormAuthorRect,
      ...(w.tab_index !== undefined ? { tab_index: w.tab_index } : {})
    }))
  }
  return out
}

export type {
  FormAuthorDraftFillResult,
  FormAuthorKind,
  FormAuthorOptionSpec,
  FormAuthorTabOrderMode,
  FormAuthorWidgetSpec,
  FormCalculationSpec,
  FormDateFormat,
  FormFormatSpec
}

/**
 * Adapts window.wpt.formAuthor* (one-based pages, source_sha256, opaque handles)
 * to the workspace contract (zero-based pages, source_token).
 */
export function createFormAuthorAdapter(): FormAuthorAdapter {
  const sources = new Map<string, SourceState>()

  const toWire = (plan: FormAuthorPlan, pageNumber: number): WirePlan => ({
    source_sha256: plan.source_token,
    preview_page_number: pageNumber,
    fields: plan.fields.map(serializeField),
    ...(plan.tab_order_mode ? { tab_order_mode: plan.tab_order_mode } : {})
  })

  return {
    async chooseSource() {
      const picked = await window.wpt.formAuthorChoose()
      if (!picked) return null
      return { sourceId: picked.sourceId, name: picked.name }
    },
    async openOriginal(request) {
      const opened = await window.wpt.formAuthorOpenOriginal(request)
      return { sourceId: opened.sourceId, name: opened.name, pageIndex: opened.pageIndex }
    },
    async inspectPage(sourceId, pageIndex) {
      let state = sources.get(sourceId)
      if (!state) { state = { seq: 0, page: null, preview: null }; sources.set(sourceId, state) }
      // Monotonic sequence prevents an out-of-order page response from clobbering the active page number.
      const seq = ++state.seq
      const info = await window.wpt.formAuthorInspect(sourceId, pageIndex + 1)
      const live = sources.get(sourceId)
      if (live === state && state.seq === seq) {
        state.page = info.page_number
      }
      return {
        source_token: info.source_sha256,
        page_index: info.page_number - 1,
        page_count: info.page_count,
        png: info.raster.png,
        width_pt: info.display_size[0],
        height_pt: info.display_size[1]
      }
    },
    async preview(sourceId, plan) {
      const state = sources.get(sourceId)
      const pageNumber = state?.page ?? 1
      const result = await window.wpt.formAuthorPreview(sourceId, toWire(plan, pageNumber))
      // Bind preview id only if the source grant has not been closed/reselected across the await.
      const live = sources.get(sourceId)
      if (live && live === state) live.preview = { id: result.preview_id, page: result.preview_page_number }
      const fields: FormAuthorFieldDefinition[] = result.fields.map(field => ({
        name: field.name,
        kind: field.kind,
        page_index: field.page_number - 1,
        rect: [...field.rect] as FormAuthorRect,
        ...(field.description !== undefined ? { description: field.description } : {}),
        ...(field.required !== undefined ? { required: field.required } : {}),
        ...(field.read_only !== undefined ? { read_only: field.read_only } : {}),
        ...(field.default_value !== undefined ? { default_value: field.default_value } : {}),
        ...(field.options !== undefined ? { options: field.options } : {}),
        ...(field.date_format !== undefined ? { date_format: field.date_format } : {}),
        ...(field.format !== undefined ? { format: field.format } : {}),
        ...(field.calculation !== undefined ? { calculation: field.calculation } : {}),
        ...(field.allow_override !== undefined ? { allow_override: field.allow_override } : {}),
        ...(field.tab_index !== undefined ? { tab_index: field.tab_index } : {}),
        ...(field.widgets !== undefined ? { widgets: field.widgets } : {})
      }))
      return {
        preview_id: result.preview_id,
        source_token: result.source_sha256,
        fields,
        preview_page_index: result.preview_page_number - 1,
        raster: result.raster
      }
    },
    async draftFill(sourceId, plan, draftValues, overrides, resetOverrides) {
      const state = sources.get(sourceId)
      const pageNumber = state?.page ?? 1
      return window.wpt.formAuthorDraftFill(sourceId, {
        ...toWire(plan, pageNumber),
        draft_values: draftValues,
        ...(overrides && Object.keys(overrides).length ? { overrides } : {}),
        ...(resetOverrides && resetOverrides.length ? { reset_overrides: resetOverrides } : {})
      })
    },
    async save(sourceId, plan, previewId) {
      const state = sources.get(sourceId)
      const bound = state?.preview?.id === previewId ? state.preview.page : null
      const pageNumber = bound ?? state?.page ?? 1
      const saved = await window.wpt.formAuthorApply(sourceId, toWire(plan, pageNumber), previewId)
      return saved ? { output: saved.outputName } : null
    },
    discardPreview(sourceId, previewId) {
      const state = sources.get(sourceId)
      if (state?.preview?.id === previewId) state.preview = null
    },
    async closeSource(sourceId) {
      sources.delete(sourceId)
      await window.wpt.formAuthorClose(sourceId)
    }
  }
}
