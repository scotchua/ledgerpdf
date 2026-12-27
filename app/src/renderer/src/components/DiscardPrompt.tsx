import { useEffect, useLayoutEffect, useRef, useState } from 'react'

interface Ask { question: string; confirm: string; run: () => void }

export interface DiscardGuard {
  asking: boolean
  /** Runs at once when nothing would be lost; otherwise asks first. */
  guard: (question: string | null, confirm: string, run: () => void) => void
  keep: () => void
  prompt: React.JSX.Element | null
}

/**
 * One question, inside the window it belongs to, before unsaved work is thrown away.
 * The question goes away when `busy` starts, so an old answer cannot interrupt a save,
 * and when nothing is unsaved any more. Asked during other work, it shows at once.
 */
export function useDiscardGuard(
  busy: boolean, unsaved: boolean, onUnsavedChange?: (unsaved: boolean) => void
): DiscardGuard {
  const [ask, setAsk] = useState<Ask | null>(null)
  const keepButton = useRef<HTMLButtonElement>(null)
  const invoker = useRef<HTMLElement | null>(null)
  useEffect(() => { if (ask) keepButton.current?.focus() }, [ask])
  useEffect(() => { if (busy) setAsk(null) }, [busy])
  useEffect(() => { if (!unsaved) setAsk(null) }, [unsaved])
  useLayoutEffect(() => { onUnsavedChange?.(unsaved) }, [onUnsavedChange, unsaved])
  useLayoutEffect(() => () => { onUnsavedChange?.(false) }, [onUnsavedChange])

  const keep = (): void => {
    setAsk(null)
    if (invoker.current?.isConnected) invoker.current.focus()
  }
  const guard = (question: string | null, confirm: string, run: () => void): void => {
    if (!question) { setAsk(null); run(); return }
    if (!ask) invoker.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setAsk({ question, confirm, run })
  }
  const prompt = ask && <div className="discard-prompt" role="alertdialog" aria-label="Unsaved work" aria-describedby="discard-question"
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
