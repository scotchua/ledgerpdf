import { documentPropertiesInfoSchema, type DocumentPropertiesChanges, type DocumentPropertiesInfo } from '../shared/document-properties'

/** Read the actual staged PDF in a fresh engine process before its filename becomes public. */
export async function verifyPropertyDraft(read: (command: object) => Promise<unknown>, file: string, sha256: string,
  previous: DocumentPropertiesInfo, changes: DocumentPropertiesChanges): Promise<void> {
  const checked = documentPropertiesInfoSchema.safeParse(await read({cmd:'document_properties_info', path:file}))
  if (!checked.success || checked.data.source_sha256 !== sha256 || checked.data.page_count !== previous.page_count ||
      checked.data.display_doc_title !== previous.display_doc_title || checked.data.title !== (changes.title ?? previous.title) ||
      checked.data.language !== (changes.language ?? previous.language)) throw new Error('DOC_PROPERTIES_VERIFY_FAILED')
}
