import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { BinderPage } from '../session'

interface Props {
  pages: BinderPage[]
  count: number
  selectedIds: () => string[]
  move: (ids: string[], beforeIndex: number) => void
}

export function MovePagesTo({ pages, count, selectedIds, move }: Props): React.JSX.Element {
  const dialog = useRef<HTMLDialogElement>(null)
  const [snapshot, setSnapshot] = useState<{ order: string[]; selected: string[] } | null>(null)
  const [position, setPosition] = useState('')
  const [error, setError] = useState('')
  const last = snapshot ? snapshot.order.length - snapshot.selected.length + 1 : 1

  function open(): void {
    const selected = selectedIds()
    if (!selected.length) return
    const order = pages.map(page => page.id)
    setSnapshot({ order, selected })
    setPosition(String(order.indexOf(selected[0]) + 1))
    setError('')
    dialog.current?.showModal()
  }
  function submit(event: React.FormEvent): void {
    event.preventDefault()
    if (!snapshot) return
    const selected = selectedIds()
    if (snapshot.order.length !== pages.length || snapshot.order.some((id, i) => id !== pages[i].id) ||
        selected.length !== snapshot.selected.length || snapshot.selected.some((id, i) => id !== selected[i])) {
      setError('The page order or selection changed. Close this dialog and choose the pages again.')
      return
    }
    const ordinal = Number(position)
    if (!Number.isInteger(ordinal) || ordinal < 1 || ordinal > last) return
    const moving = new Set(selected)
    const remaining = pages.filter(page => !moving.has(page.id))
    const following = remaining[ordinal - 1]
    const before = following ? pages.indexOf(following) : pages.length
    move(selected, before)
    dialog.current?.close()
  }
  return <>
    <button type="button" className="page-move-trigger" disabled={!count || count >= pages.length} onClick={open}
      title="Move selected pages to a physical position">Move to…</button>
    {createPortal(<dialog ref={dialog} className="page-move-dialog" aria-labelledby="page-move-title"
      onKeyDown={event => event.stopPropagation()} onClose={() => setSnapshot(null)}>
      <form onSubmit={submit}>
        <h2 id="page-move-title">Move selected pages</h2>
        <label>New starting position
          <input type="number" min={1} max={last} required step={1} inputMode="numeric"
            value={position} onChange={event => setPosition(event.target.value)} />
        </label>
        <p>Choose 1–{last}. The selected pages keep their current order.</p>
        {error && <p role="alert">{error}</p>}
        <div className="page-move-actions">
          <button type="button" onClick={() => setPosition(String(last))}>Use last position</button>
          <button type="button" onClick={() => dialog.current?.close()}>Cancel</button>
          <button type="submit" className="primary" disabled={!!error}>Move pages</button>
        </div>
      </form>
    </dialog>, document.body)}
  </>
}
