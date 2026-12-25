import { randomUUID } from 'node:crypto'
import { realpathSync } from 'node:fs'
import path from 'node:path'
import { BrowserWindow, ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { cleanupEditCopyStage, createEditCopyStage, publishEditCopyStage } from '../mcp/edit-copy-file'
import { newPropertyDestination, propertyFileRevision, samePropertyRevision, type PropertyFileRevision } from '../mcp/document-properties-file'
import { verifyPropertyDraft } from '../mcp/document-properties-verification'
import { documentPropertiesApplySchema, documentPropertiesChangesSchema, documentPropertiesErrorCode, documentPropertiesInfoSchema,
  documentPropertiesPreviewSchema, expectedPropertyChanges, type DocumentPropertiesChanges, type DocumentPropertiesInfo,
  type DocumentPropertiesPreview, type DocumentPropertiesSaved, type DocumentPropertiesSelection } from '../shared/document-properties'
import {
  parseOpenDocumentOriginalRequest,
  reverifyOpenDocumentOriginal,
  verifyOpenDocumentOriginal
} from './open-document-original'

interface Source {
  id: string
  path: string
  revision: PropertyFileRevision
  info: DocumentPropertiesInfo
  preview?: { changes: DocumentPropertiesChanges; result: DocumentPropertiesPreview }
  generation: number
  saving: boolean
}
interface WindowState { generation: number; source?: Source }
interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  hiddenDevTest: boolean
  authorizeOriginal?: (path: string) => string
  isActiveWorkingCopy: (canonical: string) => boolean
}
const stale = () => new Error('DOC_PROPERTIES_SOURCE_CHANGED')
const previewChanged = () => new Error('DOC_PROPERTIES_PREVIEW_CHANGED')
const invalid = () => new Error('DOC_PROPERTIES_VERIFY_FAILED')
const filters = [{ name: 'PDF document', extensions: ['pdf'] }]

export function registerDocumentPropertiesIpc({ assertTrusted, runEngine, dialog, hiddenDevTest, authorizeOriginal, isActiveWorkingCopy }: Dependencies): void {
  const windows = new WeakMap<WebContents, WindowState>()
  function trusted(event: IpcMainInvokeEvent): void {
    assertTrusted(event)
    if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame || event.sender.isDestroyed()) throw stale()
  }
  function stateFor(sender: WebContents): WindowState {
    const known = windows.get(sender)
    if (known) return known
    const state: WindowState = { generation: 0 }
    const revoke = () => { state.generation++; delete state.source }
    sender.on('did-start-navigation', details => { if (details.isMainFrame && !details.isSameDocument) revoke() })
    sender.on('did-navigate', revoke)
    sender.on('render-process-gone', revoke)
    sender.once('destroyed', revoke)
    windows.set(sender, state)
    return state
  }
  async function engine(request: object) {
    try {
      const reply = await runEngine(request)
      if (!reply.ok) throw new Error(documentPropertiesErrorCode(reply.error))
      return reply.result
    } catch (error) { throw new Error(documentPropertiesErrorCode(error)) }
  }
  function current(event: IpcMainInvokeEvent, id: unknown): Source {
    trusted(event)
    const source = windows.get(event.sender)?.source
    if (!source || source.id !== id || isActiveWorkingCopy(source.revision.canonical) ||
        !samePropertyRevision(source.revision, propertyFileRevision(source.path))) throw stale()
    return source
  }
  ipcMain.handle('properties:choose', async event => {
    trusted(event)
    const state = stateFor(event.sender)
    if (state.source?.saving) throw previewChanged()
    const generation = ++state.generation
    function checkChoice(): void { trusted(event); if (state.generation !== generation) throw stale() }
    if (hiddenDevTest && state.source && process.env.WPT_DEV_PROPERTIES_CANCEL_RECHOOSE === '1') return null
    let chosen = hiddenDevTest && process.env.WPT_DEV_PROPERTIES_SOURCE
    if (!chosen) {
      const parent = BrowserWindow.fromWebContents(event.sender)
      const options: Electron.OpenDialogOptions = { title: 'Choose a PDF to edit its properties', properties: ['openFile'], filters }
      const pick = await (parent ? dialog.showOpenDialog(parent, options) : dialog.showOpenDialog(options))
      checkChoice()
      if (pick.canceled || !pick.filePaths[0]) return null
      chosen = pick.filePaths[0]
    }
    chosen = path.resolve(chosen)
    const revision = propertyFileRevision(chosen)
    if (isActiveWorkingCopy(revision.canonical)) throw stale()
    const checked = documentPropertiesInfoSchema.safeParse(await engine({cmd: 'document_properties_info', path: revision.canonical}))
    checkChoice()
    if (!checked.success || checked.data.source_sha256 !== revision.sha256) throw invalid()
    if (!samePropertyRevision(revision, propertyFileRevision(chosen)) || isActiveWorkingCopy(revision.canonical)) throw stale()
    const source: Source = { id: randomUUID(), path: chosen, revision, info: checked.data, generation: 0, saving: false }
    state.source = source
    return { sourceId: source.id, name: path.basename(chosen), info: checked.data }
  })
  ipcMain.handle('properties:openOriginal', async (event, raw: unknown): Promise<DocumentPropertiesSelection> => {
    trusted(event)
    const state = stateFor(event.sender)
    if (state.source?.saving) throw previewChanged()
    const request = parseOpenDocumentOriginalRequest(raw)
    const generation = ++state.generation
    function checkChoice(): void { trusted(event); if (state.generation !== generation || state.source?.saving) throw stale() }
    const verified = await verifyOpenDocumentOriginal(request, { authorizeOriginal, isActiveWorkingCopy })
    checkChoice()
    const revision = propertyFileRevision(verified.chosen)
    if (
      isActiveWorkingCopy(revision.canonical) ||
      realpathSync.native(revision.canonical) !== verified.canonical ||
      revision.dev !== verified.dev ||
      revision.ino !== verified.ino ||
      revision.sha256 !== verified.sha256
    ) throw stale()
    const checked = documentPropertiesInfoSchema.safeParse(await engine({ cmd: 'document_properties_info', path: revision.canonical }))
    checkChoice()
    if (!checked.success || checked.data.source_sha256 !== revision.sha256 || checked.data.page_count !== verified.pageCount) throw invalid()
    if (!samePropertyRevision(revision, propertyFileRevision(verified.chosen)) || isActiveWorkingCopy(revision.canonical)) throw stale()
    await reverifyOpenDocumentOriginal(verified, { authorizeOriginal, isActiveWorkingCopy })
    checkChoice()
    const source: Source = { id: randomUUID(), path: verified.chosen, revision, info: checked.data, generation: 0, saving: false }
    state.source = source
    return { sourceId: source.id, name: path.basename(verified.chosen), info: checked.data }
  })
  ipcMain.handle('properties:close', (event, id: unknown) => {
    trusted(event)
    const state = windows.get(event.sender)
    if (state?.source && state.source.id === id) { state.generation++; delete state.source }
  })
  ipcMain.handle('properties:invalidate', (event, id: unknown) => {
    trusted(event)
    const source = windows.get(event.sender)?.source
    if (source && source.id === id) { source.generation++; delete source.preview }
  })
  ipcMain.handle('properties:preview', async (event, id: unknown, raw: unknown) => {
    const source = current(event, id)
    const changes = documentPropertiesChangesSchema.safeParse(raw)
    const generation = ++source.generation
    delete source.preview
    if (source.saving || !changes.success) throw new Error('DOC_PROPERTIES_INVALID_VALUE')
    const fields = expectedPropertyChanges(source.info, changes.data)
    if (!fields.length) throw new Error('DOC_PROPERTIES_NO_CHANGE')
    const checked = documentPropertiesPreviewSchema.safeParse(await engine({cmd: 'document_properties_preview',
      path: source.revision.canonical, source_sha256: source.revision.sha256, changes: changes.data}))
    current(event, id)
    if (source.generation !== generation) throw previewChanged()
    if (!checked.success || checked.data.source_sha256 !== source.revision.sha256 ||
        checked.data.display_doc_title !== source.info.display_doc_title || checked.data.page_count !== source.info.page_count ||
        checked.data.changed_fields.join() !== fields.join()) throw invalid()
    source.preview = { changes: changes.data, result: checked.data }
    return checked.data
  })
  ipcMain.handle('properties:save', async (event, id: unknown, raw: unknown, token: unknown): Promise<DocumentPropertiesSaved | null> => {
    const source = current(event, id)
    const pin = source.preview
    const changes = documentPropertiesChangesSchema.safeParse(raw)
    if (!pin || source.saving || !changes.success || token !== pin.result.preview_sha256 ||
        pin.changes.title !== changes.data.title || pin.changes.language !== changes.data.language) throw previewChanged()
    const recheck = (): void => { current(event, id); if (source.preview !== pin) throw previewChanged() }
    source.saving = true
    try {
      if (hiddenDevTest) {
        const delay = Number(process.env.WPT_DEV_PROPERTIES_SAVE_DELAY_MS)
        if (Number.isSafeInteger(delay) && delay > 0 && delay <= 1500) {
          await new Promise<void>(resolve => setTimeout(resolve, delay))
          recheck()
        }
      }
      let chosen = hiddenDevTest && process.env.WPT_DEV_PROPERTIES_OUTPUT
      if (!chosen) {
        const parent = BrowserWindow.fromWebContents(event.sender)
        const parsed = path.parse(source.path)
        const options = { title: 'Save PDF with corrected properties', filters,
          defaultPath: path.join(parsed.dir, parsed.name + ' - corrected.pdf') }
        const pick = await (parent ? dialog.showSaveDialog(parent, options) : dialog.showSaveDialog(options))
        recheck()
        if (pick.canceled || !pick.filePath) return null
        chosen = pick.filePath
      }
      const destination = newPropertyDestination(chosen)
      recheck()
      const stage = createEditCopyStage(destination)
      let saved: DocumentPropertiesSaved | undefined
      try {
        const checked = documentPropertiesApplySchema.safeParse(await engine({cmd: 'document_properties_apply',
          path: source.revision.canonical, source_sha256: source.revision.sha256, changes: pin.changes,
          preview_sha256: pin.result.preview_sha256, output: stage.file}))
        if (!checked.success || checked.data.source_sha256 !== source.revision.sha256 ||
            checked.data.page_count !== source.info.page_count || checked.data.changed_fields.join() !== pin.result.changed_fields.join())
          throw invalid()
        const outputSha = checked.data.output_sha256
        recheck()
        await verifyPropertyDraft(engine, stage.file, outputSha, source.info, pin.changes)
        publishEditCopyStage(stage, destination, outputSha, () => {
          recheck()
          if (newPropertyDestination(chosen) !== destination) throw new Error('DOC_PROPERTIES_WRITE_FAILED')
        })
        delete source.preview
        saved = { name: path.basename(destination), sha256: outputSha }
        return saved
      } finally {
        const cleaned = cleanupEditCopyStage(stage)
        if (!cleaned && saved) saved.cleanupIncomplete = true
      }
    } catch (error) { throw new Error(documentPropertiesErrorCode(error)) }
    finally { source.saving = false }
  })
}
