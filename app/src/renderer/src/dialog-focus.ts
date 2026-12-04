/**
 * Keyboard focus helpers for a modal dialog that stays inside the page.
 *
 * Nothing here knows a control's position. The tab stops are read from the live
 * document each time a key is pressed, so a control that appears, disappears or
 * becomes disabled is accounted for without a list to keep in step.
 */

const TAB_STOP_SELECTOR =
  'a[href], button, input:not([type="hidden"]), select, textarea, summary, [tabindex]'

/** The small part of an element these helpers rely on. */
export interface FocusableLike {
  tabIndex: number
  matches(selector: string): boolean
  closest(selector: string): unknown
  getClientRects(): ArrayLike<unknown>
  checkVisibility?: (options?: { checkVisibilityCSS?: boolean }) => boolean
}

function shown(element: FocusableLike): boolean {
  return typeof element.checkVisibility === 'function'
    ? element.checkVisibility({ checkVisibilityCSS: true })
    : element.getClientRects().length > 0
}

/** Reachable by Tab right now: enabled, rendered, not inert and not taken out of the tab order. */
export function isTabStop(element: FocusableLike): boolean {
  return element.tabIndex >= 0 &&
    !element.matches(':disabled') &&
    !element.closest('[inert], [hidden]') &&
    shown(element)
}

/** Every Tab stop inside `root`, in document order. */
export function tabStopsWithin<T extends FocusableLike>(
  root: { querySelectorAll(selector: string): ArrayLike<T> }
): T[] {
  return Array.from(root.querySelectorAll(TAB_STOP_SELECTOR)).filter(isTabStop)
}

/**
 * Where focus must be moved by hand to keep Tab inside the dialog, or null when
 * the browser's own next step already stays inside it.
 *
 * Focus on anything that is not a Tab stop (the dialog itself, its heading, the
 * page body after a control was removed) enters at the matching end.
 */
export function tabDestination<T>(stops: readonly T[], active: unknown, backwards: boolean): T | null {
  if (!stops.length) return null
  const at = stops.indexOf(active as T)
  if (at < 0) return backwards ? stops[stops.length - 1] : stops[0]
  if (backwards && at === 0) return stops[stops.length - 1]
  if (!backwards && at === stops.length - 1) return stops[0]
  return null
}

type Focusable = FocusableLike & { focus(options?: { preventScroll?: boolean }): void }

export interface DialogKey {
  key: string
  shiftKey: boolean
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
  isComposing: boolean
  preventDefault(): void
  stopPropagation(): void
}

/**
 * The keydown handler for a modal dialog, meant to run in the capture phase.
 *
 * Escape dismisses. Tab is kept on the dialog's live Tab stops in both
 * directions. Every key is stopped from travelling on, so shortcuts and typing
 * cannot act on the page behind, but only Escape and Tab have their default
 * action replaced: typing, arrows, Enter, Space and clipboard keys still work in
 * the fields and buttons, and the scrollable preview still scrolls.
 */
export function dialogKeyHandler(options: {
  root: { querySelectorAll(selector: string): ArrayLike<Focusable>; focus(options?: { preventScroll?: boolean }): void }
  active: () => unknown
  onEscape: () => void
}): (event: DialogKey) => void {
  return (event) => {
    if (event.isComposing) return
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      options.onEscape()
      return
    }
    if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey && !event.altKey) {
      const stops = tabStopsWithin(options.root)
      if (!stops.length) {
        event.preventDefault()
        options.root.focus({ preventScroll: true })
      } else {
        const next = tabDestination(stops, options.active(), event.shiftKey)
        if (next) {
          event.preventDefault()
          next.focus()
        }
      }
    }
    event.stopPropagation()
  }
}

/**
 * The control that should get focus back when a dialog closes: the one that was
 * focused when it opened if it can still take focus, otherwise the first visible
 * enabled fallback. The opener is often gone (a menu item that unmounted when it
 * was chosen) or hidden (a toolbar folded away in the compact layout), and
 * the fallbacks name the visible affordance for the layout in use.
 */
export function focusReturnTarget<T extends FocusableLike & { isConnected: boolean }>(
  opener: T | null,
  fallbacks: Iterable<T>,
  isBody: (element: T) => boolean = () => false
): T | null {
  const usable = (element: T | null): element is T =>
    !!element && element.isConnected && !isBody(element) && !element.matches(':disabled') &&
    !element.closest('[inert]') && shown(element)
  if (usable(opener)) return opener
  for (const candidate of fallbacks) if (usable(candidate)) return candidate
  return null
}
