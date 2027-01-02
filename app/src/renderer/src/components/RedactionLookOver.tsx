import { useEffect, useMemo, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
import type { TextRedactionApplyResult } from '../../../shared/text-redaction'
import { forgetDoc, renderInto } from '../pdf'

/** Why a page is worth a look, most pressing first. */
function reasons(result: TextRedactionApplyResult): Map<number, string[]> {
  const check = result.verification
  const why = new Map<number, string[]>()
  const add = (pages: number[] | undefined, text: string): void => {
    for (const page of pages ?? []) why.set(page, [...(why.get(page) ?? []), text])
  }
  add(check.pictureMoreFound, 'More matching text was found here.')
  add(check.foundInCopy?.map((one) => one.pageNumber), 'More was found and blacked out while the copy was read.')
  add(check.pictureNotRead, 'This page could not be fully read.')
  add(check.stampsNotChecked, 'A stamp or mark here holds a picture or other matching text.')
  add(check.pagesNotSearched, 'A picture or unusual lettering here was not searched.')
  add(result.numbersToCheck, 'A long number here was not listed.')
  add(check.notSearchable, 'OCR did not read this page.')
  add(result.scannedPages, 'This page was read from a scan.')
  add(result.smallPicturesNotSearched, 'A small picture here was not searched.')
  return why
}

/** The saved copy, page by page, for anyone who wants to look. Nothing waits for it. */
export function RedactionLookOver({ result }: { result: TextRedactionApplyResult }): React.JSX.Element {
  const why = useMemo(() => reasons(result), [result])
  const first = useMemo(() => [...why.keys()], [why])
  const [page, setPage] = useState(first[0] ?? 1)
  const [error, setError] = useState<string | null>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const total = result.rasterizedPages
  const sourceId = `redacted-copy:${result.output_sha256}`

  useEffect(() => () => forgetDoc(sourceId), [sourceId])

  useEffect(() => {
    let live = true
    const canvas = canvasRef.current
    if (!canvas) return
    setError(null)
    const boxW = Math.max(200, (boxRef.current?.clientWidth ?? 620) - 2)
    renderInto(canvas, sourceId, result.output_path, page - 1, 0, { mode: 'fitWidth', boxW }).catch((err) => {
      if (live) setError(plainError(err, 'This page could not be shown.'))
    })
    boxRef.current?.scrollTo?.({ top: 0 })
    return () => { live = false }
  }, [page, result.output_path, sourceId])

  return (
    <section aria-label="Pages of the redacted copy">
      <h3>Look over the pages</h3>
      <p>This is the saved copy. Looking is up to you: the copy is already finished.</p>
      {first.length > 0 && (
        <div className="redaction-look-first">
          <span>Look here first:</span>
          {first.map((one) => (
            <button key={one} type="button" aria-label={`Show page ${one}`} aria-pressed={one === page} onClick={() => setPage(one)}>
              {one}
            </button>
          ))}
        </div>
      )}
      <div className="redaction-look-bar">
        <button type="button" onClick={() => setPage((p) => Math.max(1, p - 1))} disabled={page <= 1}>Previous page</button>
        <span role="status">Page {page} of {total}</span>
        <button type="button" onClick={() => setPage((p) => Math.min(total, p + 1))} disabled={page >= total}>Next page</button>
      </div>
      {why.has(page) && <p>{why.get(page)?.join(' ')}</p>}
      {error && <div className="preflight-row attention" role="alert"><span>!</span><p>{error}</p></div>}
      <div ref={boxRef} className="redaction-look-page">
        <canvas ref={canvasRef} role="img" aria-label={`Page ${page} of the redacted copy`} />
      </div>
    </section>
  )
}
