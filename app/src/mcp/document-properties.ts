import { randomUUID } from 'node:crypto'
import type { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js'
import { z } from 'zod'
import { documentPropertiesApplySchema, documentPropertiesChangesSchema, documentPropertiesErrorCode,
  documentPropertiesInfoSchema, documentPropertiesPreviewSchema, documentPropertiesSha, expectedPropertyChanges,
  type DocumentPropertiesChanges, type DocumentPropertiesPreview } from '../shared/document-properties'
import { assertLiveEndpointUnchanged, assertNoActiveLiveEndpoint, cleanupEditCopyStage, createEditCopyStage, publishEditCopyStage } from './edit-copy-file'
import { isReservedPropertyFile, newPropertyDestination, propertyFileRevision, samePropertyRevision, type PropertyFileRevision } from './document-properties-file'
import { runEngine } from './engine'
import { verifyPropertyDraft } from './document-properties-verification'

interface Dependencies {
  registerTool: McpServer['registerTool']
  sourcePath: (requested: string) => string
  outputPath: (requested: string, source: string) => string
  live: () => boolean
}
interface Review {
  source: PropertyFileRevision
  changes: DocumentPropertiesChanges
  result: DocumentPropertiesPreview
}
const pdfPath = z.string().min(1).max(4096)
const sha = documentPropertiesSha.describe('Lowercase SHA-256 of the source revision')
const refused = () => new Error('DOC_PROPERTIES_VERIFY_FAILED')
const changed = () => new Error('DOC_PROPERTIES_SOURCE_CHANGED')
const liveError = () => new Error('DOC_PROPERTIES_LIVE_ACTIVE')

export function registerDocumentPropertyTools({registerTool, sourcePath, outputPath, live}: Dependencies): void {
  // A preview is valid only inside the agent process that requested it.
  const reviews = new Map<string, Review>()
  function source(requested: string, expected?: string): PropertyFileRevision {
    if (isReservedPropertyFile(requested)) throw changed()
    const result = propertyFileRevision(sourcePath(requested))
    if (expected && result.sha256 !== expected) throw changed()
    return result
  }
  function current(requested: string, original: PropertyFileRevision): void {
    if (!samePropertyRevision(source(requested), original)) throw changed()
  }
  function destination(requested: string, original: PropertyFileRevision): string {
    if (isReservedPropertyFile(requested)) throw new Error('DOC_PROPERTIES_WRITE_FAILED')
    return newPropertyDestination(outputPath(requested, original.canonical))
  }
  async function native(command: object) {
    const reply = await runEngine(command)
    if (!reply.ok) throw new Error(documentPropertiesErrorCode(reply.error))
    return reply.result
  }
  async function info(original: PropertyFileRevision) {
    const parsed = documentPropertiesInfoSchema.safeParse(await native({cmd:'document_properties_info',path:original.canonical}))
    if (!parsed.success || parsed.data.source_sha256 !== original.sha256) throw refused()
    return parsed.data
  }
  async function result(work: () => Promise<object>) {
    try {
      const data = await work()
      return { content: [{type: 'text' as const, text: JSON.stringify({ok: true, result: data})}] }
    } catch (error) {
      const code = error instanceof Error && error.message === 'DOC_PROPERTIES_LIVE_ACTIVE'
        ? 'DOC_PROPERTIES_LIVE_ACTIVE' : documentPropertiesErrorCode(error)
      return { isError: true, content: [{type: 'text' as const, text: code}] }
    }
  }

  registerTool('inspect_document_properties_for_copy', {
    title: 'Inspect PDF properties for editing a copy',
    description: 'Check whether a standalone PDF supports title and language editing. Returns property presence and the source revision; existing property values remain private.',
    inputSchema: {path: pdfPath},
  }, ({path}) => result(async () => {
    const original = source(path)
    const properties = await info(original)
    current(path, original)
    return {sha256: original.sha256, pageCount: properties.page_count, titlePresent: !!properties.title?.trim(),
      languagePresent: !!properties.language?.trim(), displayDocumentTitle: properties.display_doc_title}
  }))

  registerTool('preview_document_properties_copy', {
    title: 'Preview PDF title and language changes',
    description: 'Preview proposed property changes on a supported plain PDF. Returns changed field names and a process-local review ID. The original file and binder are unchanged.',
    inputSchema: {path: pdfPath, expectedSha256: sha, changes: documentPropertiesChangesSchema},
  }, ({path, expectedSha256, changes}) => result(async () => {
    const original = source(path, expectedSha256)
    const properties = await info(original)
    current(path, original)
    const fields = expectedPropertyChanges(properties, changes)
    if (!fields.length) throw new Error('DOC_PROPERTIES_NO_CHANGE')
    const preview = documentPropertiesPreviewSchema.safeParse(await native({cmd:'document_properties_preview',
      path: original.canonical, source_sha256: original.sha256, changes}))
    current(path, original)
    if (!preview.success || preview.data.source_sha256 !== original.sha256 || preview.data.page_count !== properties.page_count ||
        preview.data.changed_fields.join() !== fields.join() || preview.data.display_doc_title !== properties.display_doc_title) throw refused()
    const id = randomUUID()
    if (reviews.size >= 16) reviews.delete(reviews.keys().next().value!)
    reviews.set(id, {source: original, changes, result: preview.data})
    return {sha256: original.sha256, pageCount: properties.page_count, changedFields: fields, previewId: id,
      displayDocumentTitle: properties.display_doc_title}
  }))

  registerTool('save_document_properties_copy', {
    title: 'Save a reviewed PDF properties copy',
    description: 'Publish a verified copy with the approved title or language at a new .pdf path in an approved folder. Requires the exact source revision and a preview ID from this standalone process.',
    inputSchema: {path: pdfPath, expectedSha256: sha, previewId: z.string().uuid(), outputPath: pdfPath},
  }, ({path, expectedSha256, previewId, outputPath: requestedOutput}) => result(async () => {
    if (live()) throw liveError()
    const pin = reviews.get(previewId)
    if (!pin) throw new Error('DOC_PROPERTIES_PREVIEW_CHANGED')
    const original = source(path, expectedSha256)
    if (!samePropertyRevision(original, pin.source)) throw changed()
    const dest = destination(requestedOutput, original)
    const liveState = await assertNoActiveLiveEndpoint().catch(() => { throw liveError() })
    const initialProperties = await info(original)
    current(path, original)
    if (live()) throw liveError()
    const stage = createEditCopyStage(dest)
    let cleaned = false
    let outputSha = ''
    try {
      const checked = documentPropertiesApplySchema.safeParse(await native({cmd:'document_properties_apply',
        path: original.canonical, source_sha256: original.sha256, changes: pin.changes,
        preview_sha256: pin.result.preview_sha256, output: stage.file}))
      if (!checked.success || checked.data.source_sha256 !== original.sha256 || checked.data.page_count !== pin.result.page_count ||
          checked.data.changed_fields.join() !== pin.result.changed_fields.join()) throw refused()
      outputSha = checked.data.output_sha256
      current(path, original)
      await verifyPropertyDraft(native, stage.file, outputSha, initialProperties, pin.changes)
      publishEditCopyStage(stage, dest, outputSha, () => {
        if (live()) throw liveError()
        current(path, original)
        if (destination(requestedOutput, original) !== dest) throw new Error('DOC_PROPERTIES_WRITE_FAILED')
        try { assertLiveEndpointUnchanged(liveState) } catch { throw liveError() }
      })
      reviews.delete(previewId)
    } finally { cleaned = cleanupEditCopyStage(stage) }
    return {sourceSha256: original.sha256, outputSha256: outputSha, changedFields: pin.result.changed_fields,
      pageCount: pin.result.page_count, ...(!cleaned && {cleanupIncomplete: true})}
  }))
}
