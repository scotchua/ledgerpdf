import { randomUUID } from 'node:crypto'
import { realpathSync, statSync } from 'node:fs'
import path from 'node:path'
import { ipcMain, type Dialog, type IpcMainInvokeEvent, type WebContents } from 'electron'
import { checkedRegisterPreview, parseRegister, type RegisterPreview } from '../shared/exception-register'
import { checkedWorkbook, publishWorkbook } from '../shared/exception-workbook-file'

interface Dependencies {
  assertTrusted: (event: IpcMainInvokeEvent) => void
  runEngine: (command: unknown) => Promise<{ ok: boolean; error?: string; result?: unknown }>
  dialog: Pick<Dialog, 'showSaveDialog'>
  defaultDir: () => Promise<string | undefined>
  hiddenDevTest: boolean
}

interface WorkbookGrant {
  id: string
  selected: string
  parent: string
  dev: number
  ino: number
  expires: number
  workbook: ReturnType<typeof checkedWorkbook>
}

interface PreviewPin {
  key: string
  preview?: RegisterPreview
  preparing?: boolean
  grant?: WorkbookGrant
}

/** Only main owns the destination and prepared bytes. A renderer receives a
 * one-use grant after the native chooser and rechecks its open binder before
 * committing the preview. The publication handler itself never yields. */
export function registerExceptionWorkbookIpc({ assertTrusted, runEngine, dialog, defaultDir, hiddenDevTest }: Dependencies): void {
  const pins = new WeakMap<WebContents, PreviewPin>()

  ipcMain.handle('exceptionRegister:preview', async (event, raw: unknown) => {
    assertTrusted(event)
    const plan = parseRegister(raw)
    const pin: PreviewPin = { key: JSON.stringify(plan) }
    pins.set(event.sender, pin)
    const reply = await runEngine({ cmd: 'exception_register_preview', register: plan })
    if (!reply.ok) throw new Error(reply.error || 'The exception register could not be previewed.')
    if (pins.get(event.sender) !== pin) throw new Error('Preview the current exception register again.')
    pin.preview = checkedRegisterPreview(reply.result, plan)
    return pin.preview
  })

  ipcMain.handle('exceptionRegister:prepare', async (event, raw: unknown, previewId: unknown) => {
    assertTrusted(event)
    const plan = parseRegister(raw)
    const pin = pins.get(event.sender)
    if (!pin?.preview || pin.preview.previewId !== previewId || pin.key !== JSON.stringify(plan))
      throw new Error('Preview the current exception register before saving.')
    if (pin.preparing) throw new Error('The workbook save dialog is already open.')
    delete pin.grant
    pin.preparing = true
    try {
      const reply = await runEngine({ cmd: 'exception_register_workbook', register: plan, previewId })
      if (!reply.ok) throw new Error(reply.error || 'The exception workbook could not be prepared.')
      const workbook = checkedWorkbook(reply.result, plan, pin.preview.previewId)
      if (pins.get(event.sender) !== pin) throw new Error('The exception preview changed.')
      let file = hiddenDevTest ? process.env.WPT_DEV_EXCEPTION_REGISTER_SAVE : undefined
      if (file) {
        const ms = Number(process.env.WPT_DEV_EXCEPTION_REGISTER_SAVE_DELAY_MS)
        if (Number.isFinite(ms) && ms > 0) await new Promise(resolve => setTimeout(resolve, Math.min(2_000, ms)))
      } else {
        const directory = await defaultDir()
        const selection = await dialog.showSaveDialog({
          title: 'Save internal exception register',
          defaultPath: path.join(directory ?? '', 'Internal exception register.xlsx'),
          filters: [{ name: 'Excel workbook', extensions: ['xlsx'] }]
        })
        if (selection.canceled || !selection.filePath) return null
        file = selection.filePath
      }
      if (pins.get(event.sender) !== pin) throw new Error('The exception preview changed while choosing a file.')
      if (!path.isAbsolute(file) || path.extname(file).toLowerCase() !== '.xlsx')
        throw new Error('Choose a new .xlsx workbook name.')
      const parent = realpathSync(path.dirname(file))
      const directory = statSync(parent)
      const id = randomUUID()
      pin.grant = { id, selected: file, parent, dev: directory.dev, ino: directory.ino,
        expires: Date.now() + 5 * 60_000, workbook }
      return { grantId: id }
    } finally { pin.preparing = false }
  })

  ipcMain.handle('exceptionRegister:publish', (event, grantId: unknown, previewId: unknown) => {
    assertTrusted(event)
    const pin = pins.get(event.sender)
    const grant = pin?.grant
    if (!pin || !grant || grant.id !== grantId || pin.preview?.previewId !== previewId)
      throw new Error('Choose the exception workbook destination again.')
    delete pin.grant
    const current = (): void => {
      const parent = realpathSync(path.dirname(grant.selected))
      const dir = statSync(parent)
      if (Date.now() > grant.expires || parent !== grant.parent || dir.dev !== grant.dev || dir.ino !== grant.ino)
        throw new Error('The destination folder changed or the save selection expired. Choose it again.')
    }
    current()
    const output = path.join(grant.parent, path.basename(grant.selected))
    return { output, ...publishWorkbook(output, grant.workbook, current) }
  })

  ipcMain.handle('exceptionRegister:discard', (event, grantId: unknown) => {
    assertTrusted(event)
    const pin = pins.get(event.sender)
    if (pin?.grant?.id === grantId && pin) delete pin.grant
  })
}
