import type { MenuItemConstructorOptions } from 'electron'
import type { AppMenuAction } from '../shared/menu-actions'

export interface AppMenuOptions {
  platform: NodeJS.Platform
  isDev: boolean
  onAction: (action: AppMenuAction) => void
}

/**
 * Build the platform-native application menu bar for macOS and Windows.
 *
 * Windows/Linux support display-only accelerators. On macOS register just
 * the field-aware history commands. Binder keydown prevents their default
 * action while native text editing can still reach the Edit menu.
 *
 * Packaged builds intentionally omit Electron's default `reload` and
 * `forceReload` items so pressing Ctrl/Cmd+R cannot reload the renderer and
 * wipe an unsaved in-memory binder session.
 */
export function buildAppMenuTemplate({
  platform,
  isDev,
  onAction
}: AppMenuOptions): MenuItemConstructorOptions[] {
  const isMac = platform === 'darwin'
  const item = (
    label: string,
    action: AppMenuAction,
    accelerator?: string
  ): MenuItemConstructorOptions => ({
    label,
    ...(isMac
      ? action === 'undo' ? { accelerator: 'Cmd+Z' }
        : action === 'redo' ? { accelerator: 'Shift+Cmd+Z' } : {}
      : accelerator ? { accelerator, registerAccelerator: false } : {}),
    click: () => onAction(action)
  })

  const template: MenuItemConstructorOptions[] = []

  if (isMac) {
    template.push({
      label: 'LedgerPDF',
      submenu: [
        { role: 'about' },
        { type: 'separator' },
        { role: 'services' },
        { type: 'separator' },
        { role: 'hide' },
        { role: 'hideOthers' },
        { role: 'unhide' },
        { type: 'separator' },
        { role: 'quit' }
      ]
    })
  }

  template.push({
    label: 'File',
    submenu: [
      item('Open Binder…', 'open', 'CmdOrCtrl+O'),
      item('Add Files to Binder…', 'add-files', 'CmdOrCtrl+I'),
      { type: 'separator' },
      item('Save', 'save', 'CmdOrCtrl+S'),
      item('Save Binder As…', 'save-as', 'CmdOrCtrl+Shift+S'),
      item('Save Over Original…', 'save-over'),
      item('Save a Copy to Send Out…', 'send-out', 'CmdOrCtrl+E'),
      { type: 'separator' },
      item('Print…', 'print', 'CmdOrCtrl+P'),
      { type: 'separator' },
      isMac ? { role: 'close' } : { role: 'quit' }
    ]
  })

  template.push({
    label: 'Edit',
    submenu: [
      item('Undo', 'undo', 'CmdOrCtrl+Z'),
      item('Redo', 'redo', isMac ? 'Shift+CmdOrCtrl+Z' : 'Ctrl+Y'),
      { type: 'separator' },
      { role: 'cut' },
      { role: 'copy' },
      { role: 'paste' },
      { role: 'selectAll' },
      { type: 'separator' },
      item('Find in Binder…', 'find', 'CmdOrCtrl+F')
    ]
  })

  template.push({
    label: 'Pages',
    submenu: [
      item('Rotate Left 90°', 'rotate-left', '['),
      item('Rotate Right 90°', 'rotate-right', ']'),
      { type: 'separator' },
      item('Crop Page…', 'crop-pages')
    ]
  })

  const viewSubmenu: MenuItemConstructorOptions[] = [
    item('Review Binder', 'review'),
    item('Document Intelligence…', 'document-intelligence'),
    item('Document Production…', 'document-production', 'CmdOrCtrl+Shift+M'),
    { type: 'separator' },
    { role: 'togglefullscreen' }
  ]
  if (isDev) {
    viewSubmenu.push(
      { type: 'separator' },
      { role: 'reload' },
      { role: 'forceReload' },
      { role: 'toggleDevTools' }
    )
  }
  template.push({ label: 'View', submenu: viewSubmenu })

  template.push({
    label: 'Window',
    submenu: isMac
      ? [{ role: 'minimize' }, { role: 'zoom' }, { type: 'separator' }, { role: 'front' }]
      : [{ role: 'minimize' }, { role: 'close' }]
  })

  template.push({
    label: 'Help',
    submenu: [item('Keyboard Shortcuts…', 'shortcuts', 'CmdOrCtrl+/')]
  })

  return template
}
