import type { FormAuthorPlan as WirePlan } from '../../shared/form-author'
import type {
  FormAuthorAdapter, FormAuthorFieldDefinition, FormAuthorPlan, FormAuthorRect
} from './components/FormAuthorWorkspace'

/** Per open source: the newest inspect request, its page, and at most one preview binding. */
interface SourceState {
  seq: number
  /** One-based page last read and still current: the page shown, hence the preview page. */
  page: number | null
  /** One-based preview page the held preview was made for, so apply forwards the same plan. */
  preview: { id: string; page: number } | null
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
    fields: plan.fields.map(field => ({
      kind: field.kind, name: field.name, page_number: field.page_index + 1,
      rect: [...field.rect] as FormAuthorRect
    }))
  })

  return {
    async chooseSource() {
      const picked = await window.wpt.formAuthorChoose()
      if (!picked) return null
      return { sourceId: picked.sourceId, name: picked.name }
    },
    async inspectPage(sourceId, pageIndex) {
      let state = sources.get(sourceId)
      if (!state) { state = { seq: 0, page: null, preview: null }; sources.set(sourceId, state) }
      const seq = ++state.seq
      const info = await window.wpt.formAuthorInspect(sourceId, pageIndex + 1)
      // Only the newest request on a still-open source may set the active page.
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
      const live = sources.get(sourceId)
      if (live && live === state) live.preview = { id: result.preview_id, page: result.preview_page_number }
      const fields: FormAuthorFieldDefinition[] = result.fields.map(field => ({
        name: field.name, kind: field.kind, page_index: field.page_number - 1,
        rect: [...field.rect] as FormAuthorRect
      }))
      return {
        preview_id: result.preview_id,
        source_token: result.source_sha256,
        fields,
        preview_page_index: result.preview_page_number - 1,
        raster: result.raster
      }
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
