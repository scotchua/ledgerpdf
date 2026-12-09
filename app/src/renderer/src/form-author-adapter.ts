import type { FormAuthorPlan as WirePlan } from '../../shared/form-author'
import type {
  FormAuthorAdapter, FormAuthorFieldDefinition, FormAuthorPlan, FormAuthorRect
} from './components/FormAuthorWorkspace'

/**
 * Adapts window.wpt.formAuthor* (one-based pages, source_sha256, opaque handles)
 * to the workspace contract (zero-based pages, source_token).
 */
export function createFormAuthorAdapter(): FormAuthorAdapter {
  /** One-based page last read for each source: the page shown, hence the preview page. */
  const activePage = new Map<string, number>()
  /** One-based preview page each preview was made for, so apply forwards the same plan. */
  const previewPage = new Map<string, number>()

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
      const pageNumber = pageIndex + 1
      const info = await window.wpt.formAuthorInspect(sourceId, pageNumber)
      activePage.set(sourceId, info.page_number)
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
      const pageNumber = activePage.get(sourceId) ?? 1
      const result = await window.wpt.formAuthorPreview(sourceId, toWire(plan, pageNumber))
      previewPage.set(result.preview_id, result.preview_page_number)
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
      const pageNumber = previewPage.get(previewId) ?? activePage.get(sourceId) ?? 1
      const saved = await window.wpt.formAuthorApply(sourceId, toWire(plan, pageNumber), previewId)
      return saved ? { output: saved.outputName } : null
    },
    async closeSource(sourceId) {
      activePage.delete(sourceId)
      await window.wpt.formAuthorClose(sourceId)
    }
  }
}
