import path from 'node:path'
import type { Dialog } from 'electron'

let saveSequenceIndex = 0

function nextScriptedSavePath(): string | null | undefined {
  const raw = process.env.WPT_DEV_DELIVERY_SAVE_SEQUENCE
  if (!raw) return undefined
  const parsed: unknown = JSON.parse(raw)
  if (!Array.isArray(parsed)) return undefined
  if (saveSequenceIndex >= parsed.length) return null
  const entry = parsed[saveSequenceIndex++]
  if (entry === null) return null
  if (typeof entry === 'string' && entry.length > 0) return path.resolve(entry)
  return null
}

export type DialogLike = Partial<Pick<Dialog, 'showOpenDialog' | 'showSaveDialog'>>

/**
 * Resolve a separate destination path through the OS save dialog, or in
 * hiddenDevTest runs through `WPT_DEV_DELIVERY_SAVE_SEQUENCE` (`null` simulates
 * cancelling the save dialog). Refuses overwriting the source file.
 */
export async function pickSeparateSavePath({
  dialog,
  hiddenDevTest,
  sourcePath,
  title,
  defaultName,
  filterName,
  extensions,
  allowOutput
}: {
  dialog?: DialogLike
  hiddenDevTest?: boolean
  sourcePath: string
  title: string
  defaultName: string
  filterName: string
  extensions: string[]
  allowOutput?: (filePath: string) => void
}): Promise<string | null> {
  let target: string | null = null
  if (hiddenDevTest) {
    const scripted = nextScriptedSavePath()
    if (scripted === null) return null
    if (scripted) target = scripted
  }
  if (!target) {
    if (!dialog?.showSaveDialog) throw new Error('No save dialog is available.')
    const picked = await dialog.showSaveDialog({
      title,
      defaultPath: defaultName,
      filters: [{ name: filterName, extensions }]
    })
    if (picked.canceled || !picked.filePath) return null
    target = path.resolve(picked.filePath)
  }
  if (path.resolve(target) === path.resolve(sourcePath)) {
    throw new Error('Choose a separate output file; the original PDF cannot be overwritten.')
  }
  if (allowOutput) allowOutput(target)
  return target
}

/**
 * Resolve an XFDF input file through the OS open dialog, or in hiddenDevTest
 * runs through `WPT_DEV_DELIVERY_XFDF_SOURCE`.
 */
export async function pickXfdfOpenPath({
  dialog,
  hiddenDevTest,
  allowInput
}: {
  dialog?: DialogLike
  hiddenDevTest?: boolean
  allowInput?: (filePath: string) => void
}): Promise<string | null> {
  let target: string | null = null
  if (hiddenDevTest && process.env.WPT_DEV_DELIVERY_XFDF_SOURCE) {
    const raw = process.env.WPT_DEV_DELIVERY_XFDF_SOURCE.trim()
    if (raw) target = path.resolve(raw)
  }
  if (!target) {
    if (!dialog?.showOpenDialog) throw new Error('No open dialog is available.')
    const picked = await dialog.showOpenDialog({
      title: 'Import XFDF annotations',
      properties: ['openFile'],
      filters: [{ name: 'XFDF files', extensions: ['xfdf', 'xml'] }]
    })
    if (picked.canceled || !picked.filePaths.length) return null
    target = path.resolve(picked.filePaths[0])
  }
  if (allowInput) allowInput(target)
  return target
}
