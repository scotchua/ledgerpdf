import { randomUUID } from 'node:crypto'
import { realpath } from 'node:fs/promises'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import type { EditCopyEdit, EditCopyPreview, EditCopySaved, EditCopyTargets } from '../shared/edit-copy'

interface SourceSelection {
  id: string
  chosen: string
  canonical: string
  previewId?: string
  previewGeneration: number
}

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>
  defaultDir: () => Promise<string | undefined>
  hiddenDevTest: boolean
}

function revision(hash: unknown): string {
  if (typeof hash !== 'string' || !/^[0-9a-f]{64}$/.test(hash)) throw new Error('Open the current PDF revision again.')
  return hash
}

function nonnegative(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) throw new Error('Invalid page or result position.')
  return value
}

function editFields(raw: unknown): EditCopyEdit {
  if (typeof raw !== 'object' || !raw) throw new Error('Select a text run to edit.')
  const { expectedSha256, pageIndex, targetId, replacement } = raw as EditCopyEdit
  if (typeof targetId !== 'string' || !targetId || targetId.length > 256 ||
      typeof replacement !== 'string' || !replacement || Array.from(replacement).length > 160) {
    throw new Error('Choose a text run and enter replacement text.')
  }
  // Keep only the data fields. Paths, operation names and attribution are owned by main.
  return { expectedSha256: revision(expectedSha256), pageIndex: nonnegative(pageIndex), targetId, replacement }
}

/** Separate from binder import and Save As grants. The original binder stays open. */
export function registerEditCopyIpc({ assertTrusted, runEngine, dialog, defaultDir, hiddenDevTest }: Dependencies): void {
  const selections = new WeakMap<WebContents, SourceSelection>()
  const filters = [{ name: 'PDF document', extensions: ['pdf'] }]

  async function pickPdf(title: string, variable: string): Promise<string | null> {
    if (hiddenDevTest && process.env[variable]) return path.resolve(process.env[variable]!)
    const chosen = await dialog.showOpenDialog({ title, defaultPath: await defaultDir(), properties: ['openFile'], filters })
    return chosen.canceled || !chosen.filePaths[0] ? null : path.resolve(chosen.filePaths[0])
  }

  async function newDestination(source: SourceSelection, restoring: boolean): Promise<string | null> {
    const { dir, name } = path.parse(source.chosen)
    const scripted = hiddenDevTest && process.env[restoring ? 'WPT_DEV_EDIT_COPY_RESTORE' : 'WPT_DEV_EDIT_COPY_SAVE']
    if (scripted) return path.resolve(scripted)
    const chosen = await dialog.showSaveDialog({
      title: restoring ? 'Save a new copy of the verified parent PDF' : 'Save edited PDF as a new file',
      defaultPath: path.join(dir, name + (restoring ? ' - restored.pdf' : ' - edited.pdf')), filters
    })
    return chosen.canceled || !chosen.filePath ? null : path.resolve(chosen.filePath)
  }

  async function sourceFor(event: IpcMainInvokeEvent, id: unknown): Promise<SourceSelection> {
    assertTrusted(event)
    const source = selections.get(event.sender)
    if (!source || id !== source.id || await realpath(source.chosen) !== source.canonical) {
      throw new Error('Select the saved PDF again.')
    }
    return source
  }

  async function engine<T>(command: object): Promise<T> {
    const response = await runEngine(command)
    if (!response.ok || !response.result) throw new Error(response.error || 'Could not edit this PDF.')
    return response.result as T
  }

  ipcMain.handle('editCopy:open', async (event) => {
    assertTrusted(event)
    const chosen = await pickPdf('Choose a saved PDF to edit as a copy', 'WPT_DEV_EDIT_COPY_SOURCE')
    if (!chosen) return null
    assertTrusted(event)
    const source = { id: randomUUID(), chosen, canonical: await realpath(chosen), previewGeneration: 0 }
    selections.set(event.sender, source)
    return { sourceId: source.id, name: path.basename(chosen) }
  })

  ipcMain.handle('editCopy:targets', async (event, id: unknown, index: unknown, hash: unknown, offset: unknown) => {
    const source = await sourceFor(event, id)
    return engine<EditCopyTargets>({
      cmd: 'edit_copy_targets', path: source.canonical, pageIndex: nonnegative(index),
      expectedSha256: hash === undefined ? undefined : revision(hash),
      targetOffset: nonnegative(offset ?? 0), includePageImage: !offset
    })
  })

  ipcMain.handle('editCopy:preview', async (event, id: unknown, edit: unknown) => {
    const source = await sourceFor(event, id)
    const generation = ++source.previewGeneration
    delete source.previewId
    const result = await engine<EditCopyPreview>({ cmd: 'edit_copy_preview', path: source.canonical, ...editFields(edit) })
    if (await sourceFor(event, id) !== source || source.previewGeneration !== generation)
      throw new Error('The selected edit changed. Preview it again.')
    source.previewId = result.previewId
    return result
  })

  ipcMain.handle('editCopy:save', async (event, id: unknown, raw: unknown, previewId: unknown) => {
    const source = await sourceFor(event, id)
    const edit = editFields(raw)
    if (!source.previewId || previewId !== source.previewId) throw new Error('Preview the current change before saving.')
    const output = await newDestination(source, false)
    if (!output) return null
    if (await sourceFor(event, id) !== source || source.previewId !== previewId) throw new Error('Preview the current change again.')
    return engine<EditCopySaved>({ cmd: 'edit_copy_apply', ...edit, path: source.canonical, actor: 'user', previewId, output })
  })

  ipcMain.handle('editCopy:restore', async (event, id: unknown, hash: unknown) => {
    const source = await sourceFor(event, id)
    const expectedSha256 = revision(hash)
    const original = await pickPdf('Choose the PDF this copy was edited from', 'WPT_DEV_EDIT_COPY_ORIGINAL')
    if (!original) return null
    const originalPath = await realpath(original)
    const output = await newDestination(source, true)
    if (!output) return null
    if (await sourceFor(event, id) !== source || await realpath(original) !== originalPath) throw new Error('Select the PDFs again.')
    return engine<EditCopySaved>({ cmd: 'edit_copy_restore', path: source.canonical, expectedSha256, originalPath, output })
  })
}
