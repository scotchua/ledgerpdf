import { useEffect, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
import { checkedRegisterPreview, type ExceptionRegister, type RegisterPreview } from '../../../shared/exception-register'

function literal(value: string): string {
  return Array.from(value, (character) => {
    const code = character.codePointAt(0) ?? 0
    return (code < 32 && code !== 10 && code !== 9) || (code >= 0x7f && code <= 0x9f) ||
      (code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069)
      ? `[U+${code.toString(16).toUpperCase().padStart(4, '0')}]` : character
  }).join('')
}

export function ExceptionRegisterWorkspace({ plan, isCurrent, onClose, onSaved }: {
  plan: ExceptionRegister
  isCurrent: () => boolean
  onClose: () => void
  onSaved: (output: string, warning?: string) => void
}): React.JSX.Element {
  const [preview, setPreview] = useState<RegisterPreview | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const operation = useRef(0)
  const pendingGrant = useRef<string | null>(null)
  const publishing = useRef(false)
  const closeButton = useRef<HTMLButtonElement>(null)
  const followUpCount = plan.exceptions.reduce((count, row) => count + row.followUps.length, 0)

  useEffect(() => {
    const prior = document.activeElement instanceof HTMLElement ? document.activeElement : null
    closeButton.current?.focus()
    return () => {
      operation.current += 1
      if (pendingGrant.current && !publishing.current) {
        void window.wpt.exceptionRegisterDiscard(pendingGrant.current).catch(() => {})
        pendingGrant.current = null
      }
      if (prior?.isConnected) prior.focus()
    }
  }, [])

  useEffect(() => {
    if (!isCurrent()) {
      setPreview(null)
      setMessage('The binder changed. Close and reopen this register to review the current findings.')
    }
  }, [isCurrent])

  const close = (): void => {
    operation.current += 1
    if (pendingGrant.current && !publishing.current) {
      void window.wpt.exceptionRegisterDiscard(pendingGrant.current).catch(() => {})
      pendingGrant.current = null
    }
    onClose()
  }

  const current = (generation: number): boolean => operation.current === generation && isCurrent()

  const previewWorkbook = async (): Promise<void> => {
    if (busy) return
    const generation = ++operation.current
    setBusy(true)
    setPreview(null)
    setMessage('Checking the exact internal register…')
    try {
      if (!current(generation)) throw new Error('The binder changed. Close and reopen this register.')
      const raw = await window.wpt.exceptionRegisterPreview(plan)
      if (!current(generation)) throw new Error('The binder changed. Close and reopen this register.')
      const checked = checkedRegisterPreview(raw, plan)
      setPreview(checked)
      setMessage(`${checked.exceptionCount} open exception${checked.exceptionCount === 1 ? '' : 's'} and ${checked.followUpCount} recorded follow-up${checked.followUpCount === 1 ? '' : 's'} verified for this internal workbook.`)
    } catch (error) {
      if (operation.current === generation) setMessage(plainError(error, 'Could not preview the internal register.'))
    } finally {
      if (operation.current === generation) setBusy(false)
    }
  }

  const saveWorkbook = async (): Promise<void> => {
    if (busy || !preview) return
    const generation = ++operation.current
    setBusy(true)
    setMessage('Preparing the previewed workbook…')
    let grantId: string | null = null
    try {
      if (!current(generation)) throw new Error('The binder changed. Close and reopen this register.')
      const prepared = await window.wpt.exceptionRegisterPrepare(plan, preview.previewId)
      if (!prepared) {
        if (operation.current === generation) setMessage('Save cancelled. The binder is unchanged.')
        return
      }
      grantId = prepared.grantId
      pendingGrant.current = grantId
      // The native save chooser can remain open while a live agent or the
      // preparer edits the binder. Never publish that old projection.
      if (!current(generation)) throw new Error('The binder changed while choosing a file. Preview it again.')
      setMessage('Saving the previewed workbook…')
      publishing.current = true
      const result = await window.wpt.exceptionRegisterPublish(grantId, preview.previewId)
      pendingGrant.current = null
      grantId = null
      publishing.current = false
      // A later binder revision is a subsequent event; this published file
      // remains the exact snapshot explicitly previewed by the preparer.
      onSaved(result.output, result.warning)
    } catch (error) {
      if (operation.current === generation) setMessage(plainError(error, 'The internal workbook was not saved.'))
    } finally {
      publishing.current = false
      if (grantId) {
        pendingGrant.current = null
        try { await window.wpt.exceptionRegisterDiscard(grantId) } catch { /* one-use native grant may already be gone */ }
      }
      if (operation.current === generation) setBusy(false)
    }
  }

  return (
    <div className="exception-register-backdrop" onMouseDown={close}>
      <section className="exception-register-workspace" role="dialog" aria-modal="true" aria-label="Internal exception register"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          event.stopPropagation()
          if (event.key === 'Escape') { event.preventDefault(); close() }
          if (event.key === 'Tab') {
            const controls = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')]
            const first = controls[0]
            const last = controls[controls.length - 1]
            if (event.shiftKey && document.activeElement === first) {
              event.preventDefault()
              last?.focus()
            } else if (!event.shiftKey && document.activeElement === last) {
              event.preventDefault()
              first?.focus()
            }
          }
        }}>
        <header className="exception-register-head">
          <div>
            <h2>Internal exception register</h2>
            <p>Optional local Excel copy for preparer review. It is not attached to the recipient PDF.</p>
          </div>
          <button ref={closeButton} type="button" aria-label="Close internal exception register" onClick={close}>Close</button>
        </header>
        <div className="exception-register-summary">
          <b>{plan.exceptions.length} open exception{plan.exceptions.length === 1 ? '' : 's'}</b>
          <b>{followUpCount} recorded follow-up{followUpCount === 1 ? '' : 's'}</b>
          <span>Every finding remains open. Recorded details and responses appear below exactly as saved.</span>
        </div>
        <div className="exception-register-scroll">
          <h3>Open exceptions</h3>
          <p>Removed rows show their former physical page and saved label. “Blank” is an intentional empty label; “Unavailable” means none was recorded.</p>
          <div className="exception-register-table-scroll">
            <table className="exception-register-table" aria-label="Open exception worksheet preview">
              <thead><tr><th>Exception ID</th><th>Status</th><th>Source location</th><th>Physical page</th><th>Page label state</th><th>Page label</th><th>Recorded finding</th><th>Recorded at (UTC)</th><th>Recorded by</th><th>Actor</th><th>Follow-up count</th></tr></thead>
              <tbody>{plan.exceptions.map((row) => (
                <tr key={row.id}>
                  <th scope="row"><bdi>{literal(row.id)}</bdi></th>
                  <td>Open</td>
                  <td>{row.location === 'current' ? 'Current' : row.location === 'removed' ? 'Removed' : 'Unavailable'}</td>
                  <td>{row.pageNumber ?? ''}</td>
                  <td>{row.pageLabel === null ? 'Unavailable' : row.pageLabel === '' ? 'Blank' : 'Saved'}</td>
                  <td><bdi>{row.pageLabel === null ? '' : literal(row.pageLabel)}</bdi></td>
                  <td><bdi>{literal(row.detail)}</bdi></td>
                  <td>{row.created}</td>
                  <td><bdi>{row.author === null ? '' : literal(row.author)}</bdi></td>
                  <td>{row.actor === 'human' ? 'Human' : 'Agent'}</td>
                  <td>{row.followUps.length}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          <h3>Follow-ups</h3>
          {followUpCount ? (
            <div className="exception-register-table-scroll">
              <table className="exception-register-table" aria-label="Follow-up worksheet preview">
                <thead><tr><th>Exception ID</th><th>Number</th><th>Recorded at (UTC)</th><th>Recorded by</th><th>Actor</th><th>Follow-up</th></tr></thead>
                <tbody>{plan.exceptions.flatMap((row) => row.followUps.map((followUp, index) => (
                  <tr key={`${row.id}:${index}`}>
                    <th scope="row"><bdi>{literal(row.id)}</bdi></th>
                    <td>{index + 1}</td>
                    <td>{followUp.at}</td>
                    <td><bdi>{literal(followUp.by)}</bdi></td>
                    <td>{followUp.actor === 'human' ? 'Human' : 'Agent'}</td>
                    <td><bdi>{literal(followUp.reason)}</bdi></td>
                  </tr>
                )))}</tbody>
              </table>
            </div>
          ) : <p>No recorded follow-ups.</p>}
        </div>
        <footer className="exception-register-actions">
          <p role="status" aria-live="polite">{message || 'Review these internal rows, then verify the workbook before saving.'}</p>
          <button type="button" onClick={() => void previewWorkbook()} disabled={busy || !isCurrent()}>Verify workbook preview</button>
          <button type="button" onClick={() => void saveWorkbook()} disabled={busy || !preview || !isCurrent()}>
            Save previewed workbook…
          </button>
        </footer>
      </section>
    </div>
  )
}
