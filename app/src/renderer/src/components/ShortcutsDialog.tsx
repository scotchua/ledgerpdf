import { useEffect, useMemo, useRef } from 'react'
import { dialogKeyHandler, focusReturnTarget } from '../dialog-focus'
import { desktopShortcutGroups } from '../keyboard-shortcuts'

export const SHORTCUTS_TRIGGER_ATTRIBUTE = 'data-shortcuts-trigger'

/**
 * Keyboard shortcuts reference dialog.
 *
 * Keeps focus trapped while open, dismisses on Escape or backdrop click, and
 * returns focus to the control that opened it.
 */
export function ShortcutsDialog({
  isMac,
  onClose
}: {
  isMac: boolean
  onClose: () => void
}): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  const groups = useMemo(() => desktopShortcutGroups(isMac), [isMac])

  useEffect(() => {
    const root = dialog.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    heading.current?.focus({ preventScroll: true })
    const onKey = dialogKeyHandler({
      root: {
        querySelectorAll: (selector) => root.querySelectorAll<HTMLElement>(selector),
        focus: (focusOptions) => root.focus(focusOptions)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      const active = document.activeElement
      if (active && active !== document.body && active.isConnected && !root.contains(active)) return
      focusReturnTarget(
        opener,
        document.querySelectorAll<HTMLElement>(`[${SHORTCUTS_TRIGGER_ATTRIBUTE}]`),
        (element) => element === document.body
      )?.focus()
    }
  }, [])

  return (
    <div className="locate-original-backdrop" onMouseDown={onClose}>
      <section
        ref={dialog}
        className="locate-original shortcuts-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="shortcuts-dialog-title"
        tabIndex={-1}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <h2 id="shortcuts-dialog-title" ref={heading} tabIndex={-1}>
          Keyboard shortcuts
        </h2>
        <p className="lo-why">
          Press <strong>?</strong> or <strong>{isMac ? '⌘/' : 'Ctrl+/'}</strong> anytime outside a text field to open
          this reference. Right-click any page thumbnail for quick page actions.
        </p>
        <div className="shortcuts-grid">
          {groups.map((group) => (
            <section key={group.title} className="shortcuts-group" aria-label={group.title}>
              <h3>{group.title}</h3>
              <dl className="shortcuts-list">
                {group.items.map((entry) => (
                  <div key={entry.action} className="shortcuts-row">
                    <dt>
                      <kbd>{entry.keys}</kbd>
                    </dt>
                    <dd>{entry.action}</dd>
                  </div>
                ))}
              </dl>
            </section>
          ))}
        </div>
        <div className="lo-foot">
          <button type="button" className="primary" onClick={onClose}>
            Done
          </button>
        </div>
      </section>
    </div>
  )
}
