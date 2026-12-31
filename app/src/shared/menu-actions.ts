/**
 * Actions dispatched from the native OS application menu bar to the active
 * renderer window. Kept narrow and typed so main only asks the renderer to run
 * commands the user can already trigger from the toolbar or keyboard.
 */
export const APP_MENU_ACTIONS = [
  'open',
  'add-files',
  'save',
  'save-as',
  'save-over',
  'send-out',
  'print',
  'find',
  'undo',
  'redo',
  'rotate-left',
  'rotate-right',
  'crop-pages',
  'review',
  'document-intelligence',
  'document-production',
  'shortcuts'
] as const

export type AppMenuAction = (typeof APP_MENU_ACTIONS)[number]

export function isAppMenuAction(value: unknown): value is AppMenuAction {
  return typeof value === 'string' && (APP_MENU_ACTIONS as readonly string[]).includes(value)
}
