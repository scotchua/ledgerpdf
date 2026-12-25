import { useEffect, useRef, useState } from 'react'

interface Ask { question: string; confirm: string; run: () => void }

export interface DiscardGuard {
  asking: boolean
  /** Runs at once when nothing would be lost; otherwise asks first. */
  guard: (question: string | null, confirm: string, run: () => void) => void
  keep: () => void
  prompt: React.JSX.Element | null | false
}

/**
 * One question, inside the window it belongs to, before unsaved work is thrown away.
 * The question goes away when `busy` starts, so an old answer cannot interrupt a save.
 */
export function useDiscardGuard(busy: boolean): DiscardGuard {
  const [ask, setAsk] = useState<Ask | null>(null)
  const keepButton = useRef<HTMLButtonElement>(null)
  const invoker = useRef<HTMLElement | null>(null)
  useEffect(() => { if (ask) keepButton.current?.focus() }, [ask])
  useEffect(() => { if (busy) setAsk(null) }, [busy])

  const keep = (): void => {
    setAsk(null)
    if (invoker.current?.isConnected) invoker.current.focus()
  }
  const guard = (question: string | null, confirm: string, run: () => void): void => {
    if (!question) { setAsk(null); run(); return }
    if (!ask) invoker.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setAsk({ question, confirm, run })
  }
  const prompt = ask && !busy && <div className="discard-prompt" role="alertdialog" aria-label="Unsaved work" aria-describedby="discard-question"
    onKeyDown={(event) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      keep()
    }}>
    <span id="discard-question">{ask.question}</span>
    <button ref={keepButton} type="button" onClick={keep}>Keep working</button>
    <button type="button" onClick={() => { setAsk(null); ask.run() }}>{ask.confirm}</button>
  </div>
  return { asking: ask !== null, guard, keep, prompt }
}
