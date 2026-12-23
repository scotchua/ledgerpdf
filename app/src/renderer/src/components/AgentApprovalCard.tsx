import { useEffect, useRef, useState } from 'react'
import type { LiveApprovalView } from '../../../shared/live-approval'

export const AGENT_APPROVAL_CARD = 'agent-approval'

/** A new action cannot be decided by a key or click still landing from the last one. */
const SETTLE_MS = 600

/**
 * One agent change waiting for this person.
 *
 * Not a dialog: it takes no focus and blocks nothing, because an agent must not
 * be able to interrupt someone mid-sentence by asking for something. It is
 * announced politely, and the shortcut moves focus here when they are ready.
 *
 * It only shows what main holds and sends back a decision about that one id.
 * Main checks the decision again, so a stale card cannot approve anything.
 */
export function AgentApprovalCard({
  view,
  shortcut,
  pageNumber,
  onDecide,
  onGoToPage
}: {
  view: LiveApprovalView
  /** How to reach the card from the keyboard, as shown to the person. */
  shortcut: string
  /** 1-based position in the binder now on screen, or null when the page is not in it yet. */
  pageNumber: (pageId: string) => number | null
  onDecide: (id: string, decision: 'approve' | 'reject') => Promise<void>
  onGoToPage: (pageId: string) => void
}): React.JSX.Element {
  const item = view.current
  const id = item?.id ?? null
  const heading = useRef<HTMLParagraphElement>(null)
  /** Where focus was before the person came here with the keyboard. */
  const cameFrom = useRef<HTMLElement | null>(null)
  /** They decided the last action from the keyboard, so the next one keeps their place. */
  const decidedByKey = useRef(false)
  /** Names the action it is about, so readiness can never carry over to the next one. */
  const [readyFor, setReadyFor] = useState<string | null>(null)
  const ready = id !== null && readyFor === id
  const [busy, setBusy] = useState(false)

  // Only a different action restarts this. Another agent joining the line must
  // not switch the buttons off under someone who is about to press one.
  useEffect(() => {
    if (!id) return
    const timer = window.setTimeout(() => setReadyFor(id), SETTLE_MS)
    return () => window.clearTimeout(timer)
  }, [id])

  // Keep someone who is working here by keyboard in place when the action under
  // them changes, but never on a button: a held Enter would decide the next
  // action unread.
  useEffect(() => {
    if (!id) return
    const active = document.activeElement
    const lost = !active || active === document.body
    const inside = !lost && Boolean(heading.current?.parentElement?.contains(active))
    if (inside || (lost && decidedByKey.current)) heading.current?.focus({ preventScroll: true })
    decidedByKey.current = false
  }, [id])

  useEffect(() => {
    if (id || view.waiting || !decidedByKey.current) return
    decidedByKey.current = false
    const active = document.activeElement
    if ((!active || active === document.body) && cameFrom.current?.isConnected) {
      cameFrom.current.focus({ preventScroll: true })
    }
  }, [id, view.waiting])

  const decide = async (decision: 'approve' | 'reject', byKey: boolean): Promise<void> => {
    if (!item || !ready || busy) return
    decidedByKey.current = byKey
    setBusy(true)
    try {
      await onDecide(item.id, decision)
    } finally {
      setBusy(false)
    }
  }

  const pages = item?.pages.map((page) => ({ id: page.id, now: pageNumber(page.id) })) ?? []
  const reachable = pages.filter((page) => page.now !== null)

  return (
    <>
      <span className="sr-only" role="status">
        {item ? `Agent change waiting for approval from ${item.agent}. Press ${shortcut} to review it.` : ''}
      </span>
      {item && (
        <section
          className={AGENT_APPROVAL_CARD}
          aria-label="Agent change waiting for approval"
          onFocus={(e) => {
            const from = e.relatedTarget
            if (from instanceof HTMLElement && !e.currentTarget.contains(from)) cameFrom.current = from
          }}
          onKeyDown={(e) => {
            if (e.key !== 'Escape') return
            e.preventDefault()
            e.stopPropagation()
            if (cameFrom.current?.isConnected) cameFrom.current.focus({ preventScroll: true })
            else if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
          }}
          // Clicking here leaves the cursor in whatever field they were typing in.
          onMouseDown={(e) => e.preventDefault()}
        >
          <p className="aa-title" ref={heading} tabIndex={-1} data-agent-approval-heading="">
            Agent change waiting for approval
            {view.waiting > 1 && <span className="aa-count"> · 1 of {view.waiting}</span>}
          </p>
          <p className="aa-agent">{item.agent} wants to:</p>
          <ul className="aa-lines" tabIndex={0} aria-label="What this change would do">
            {item.lines.map((line, i) => <li key={i}>{line}</li>)}
          </ul>
          {reachable.length > 0 && (
            <p className="aa-pages">
              {reachable.slice(0, 6).map((page) => (
                <button key={page.id} className="link" onClick={() => onGoToPage(page.id)}>
                  Go to page {page.now}
                </button>
              ))}
              {reachable.length > 6 && <span>and {reachable.length - 6} more</span>}
            </p>
          )}
          <p className="aa-why">
            Nothing has changed yet. If this binder changes first, the request is refused and the agent has to ask again.
          </p>
          <div className="aa-actions">
            <span className="aa-hint">{shortcut}</span>
            <button
              data-agent-approval="reject"
              aria-disabled={!ready || busy}
              onClick={(e) => void decide('reject', e.detail === 0)}
            >
              Reject
            </button>
            <button
              className="primary"
              data-agent-approval="approve"
              aria-disabled={!ready || busy}
              onClick={(e) => void decide('approve', e.detail === 0)}
            >
              Approve
            </button>
          </div>
        </section>
      )}
    </>
  )
}
