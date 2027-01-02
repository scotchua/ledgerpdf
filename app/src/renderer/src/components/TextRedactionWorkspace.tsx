import { plainError } from '../../../shared/plain-errors'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import type { NumberEndings, TextRedactionApplyResult, TextRedactionMatch } from '../../../shared/text-redaction'
import { dialogKeyHandler } from '../dialog-focus'
import { RedactionLookOver } from './RedactionLookOver'

const AVAILABLE_PATTERNS = ['ssn', 'ein', 'account', 'email'] as const

function pageList(pages: number[]): string {
  const runs: [number, number][] = []
  for (const page of pages) {
    const last = runs[runs.length - 1]
    if (last && page === last[1] + 1) last[1] = page
    else runs.push([page, page])
  }
  const shown = runs.map(([from, to]) => (from === to ? `${from}` : `${from}${to === from + 1 ? ', ' : '-'}${to}`)).join(', ')
  return `${pages.length === 1 ? 'Page' : 'Pages'} ${shown}`
}

function Warning({ children }: { children: ReactNode }): React.JSX.Element {
  return (
    <div className="preflight-row attention" role="alert">
      <span>!</span>
      <p>{children}</p>
    </div>
  )
}

type Scans = Record<'scanned' | 'notSearched' | 'small' | 'stamps' | 'numbers', number[]> & { endings: NumberEndings[] }

function endingList({ pageNumber, endings, more }: NumberEndings): string {
  return `page ${pageNumber}: ${endings.map((end) => `…${end}`).join(', ')}${more > 0 ? ` and ${more} more` : ''}`
}

function ScanWarnings({ scanned, notSearched, small, stamps, numbers, endings }: Scans): React.JSX.Element {
  return (
    <>
      {notSearched.length > 0 && (
        <Warning>
          Pictures or unusual lettering here could not be searched: <strong>{pageList(notSearched)}</strong>. If a page is only a
          picture, run OCR first and search again. If a picture sits beside typed text, look at it, and use Redact a copy
          to black out anything in it.
        </Warning>
      )}
      {stamps.length > 0 && (
        <Warning>
          Stamps or marks here are pictures and were not searched: <strong>{pageList(stamps)}</strong>. Look at them, and use
          Redact a copy to black out anything in them.
        </Warning>
      )}
      {numbers.length > 0 && (
        <Warning>
          Long numbers here are not listed, because it is not clear what they are:{' '}
          <strong>{pageList(numbers)}</strong>. If one should go, add it to the words to find and search again.
          {endings.length > 0 && <> They end in: {endings.map(endingList).join('; ')}.</>}
        </Warning>
      )}
      {small.length > 0 && (
        <p>Small pictures, such as logos, were not searched: {pageList(small)}. Look at them if they could show words.</p>
      )}
      {scanned.length > 0 && (
        <Warning>
          Read from a scan: <strong>{pageList(scanned)}</strong>. OCR can miss a number, so look at{' '}
          {scanned.length === 1 ? 'this page' : 'these pages'} yourself before you share the copy.
        </Warning>
      )}
    </>
  )
}

function blackedOut(result: TextRedactionApplyResult): number {
  const later = (result.verification.foundInCopy ?? []).reduce((sum, one) => sum + one.count, 0)
  return result.redactedMatchCount - (result.onlyInComments ?? 0) + later
}

export function TextRedactionWorkspace({
  sourcePath,
  sourceName,
  onClose,
  onStatus
}: {
  sourcePath: string
  sourceName: string
  onClose: () => void
  onStatus?: (message: string) => void
}): React.JSX.Element {
  const dialogRef = useRef<HTMLElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [termsInput, setTermsInput] = useState('')
  const [patterns, setPatterns] = useState<string[]>(['ssn'])
  const [sourceSha, setSourceSha] = useState<string | null>(null)
  const [previewId, setPreviewId] = useState<string | null>(null)
  const [matches, setMatches] = useState<TextRedactionMatch[]>([])
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [result, setResult] = useState<TextRedactionApplyResult | null>(null)
  const [scans, setScans] = useState<Scans>({ scanned: [], notSearched: [], small: [], stamps: [], numbers: [], endings: [] })
  const [recheckNotSearched, setRecheckNotSearched] = useState<number[]>([])
  const [offPage, setOffPage] = useState(false)
  const [recheckMatches, setRecheckMatches] = useState<number | null>(null)
  const [looking, setLooking] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    const root = dialogRef.current
    if (!root) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    headingRef.current?.focus({ preventScroll: true })
    const onKey = dialogKeyHandler({
      root: {
        querySelectorAll: (sel) => root.querySelectorAll<HTMLElement>(sel),
        focus: (opts) => root.focus(opts)
      },
      active: () => document.activeElement,
      onEscape: () => closeRef.current()
    })
    document.addEventListener('keydown', onKey, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      if (opener?.isConnected) opener.focus()
    }
  }, [])

  const parsedTerms = useCallback(
    () => termsInput.split(',').map((t) => t.trim()).filter(Boolean),
    [termsInput]
  )

  const handlePreview = useCallback(async () => {
    const terms = parsedTerms()
    if (terms.length === 0 && patterns.length === 0) {
      setError('Enter at least one literal term or choose a pattern.')
      return
    }
    setBusy(true)
    setError(null)
    setResult(null)
    setRecheckMatches(null)
    try {
      const preview = await window.wpt.textRedactPreview({
        path: sourcePath,
        terms,
        patterns
      })
      setSourceSha(preview.source_sha256)
      setPreviewId(preview.preview_id)
      setMatches(preview.matches)
      setScans({
        scanned: preview.scannedPages ?? [],
        notSearched: preview.pagesNotSearched ?? [],
        small: preview.smallPicturesNotSearched ?? [],
        stamps: preview.stampsNotSearched ?? [],
        numbers: preview.numbersToCheck ?? [],
        endings: preview.numberEndings ?? []
      })
      setOffPage(Object.entries(preview.nonStreamHits).some(([kind, hits]) => kind !== 'attachmentsNotChecked' && hits.length > 0))
      setSelectedIds(preview.matches.map((m) => m.matchId))
    } catch (err) {
      setError(plainError(err, 'This PDF could not be searched.'))
    } finally {
      setBusy(false)
    }
  }, [sourcePath, parsedTerms, patterns])

  const toggleMatch = (id: string): void => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const handleSave = useCallback(async () => {
    if (!sourceSha || !previewId) return
    setBusy(true)
    setError(null)
    try {
      const terms = parsedTerms()
      // Re-preview if user narrowed the checkbox selection so preview_id matches exactly.
      let applyPreviewId = previewId
      if (selectedIds.length !== matches.length) {
        const narrowed = await window.wpt.textRedactPreview({
          path: sourcePath,
          expected_sha256: sourceSha,
          terms,
          patterns,
          approved_match_ids: selectedIds
        })
        applyPreviewId = narrowed.preview_id
      }
      setSaving(true)
      const saved = await window.wpt.textRedactSave({
        path: sourcePath,
        expected_sha256: sourceSha,
        preview_id: applyPreviewId,
        terms,
        patterns,
        approved_match_ids: selectedIds
      })
      if (saved.cancelled) {
        onStatus?.('Redaction cancelled. Original file unchanged.')
        return
      }
      setResult(saved.result)
      onStatus?.(
        `Saved redacted copy: ${blackedOut(saved.result)} ${blackedOut(saved.result) === 1 ? 'match' : 'matches'} blacked out. Look it over before you share it.${
          saved.result.verification.verified ? '' : ' Some of it could not be checked. See the report.'}`
      )
    } catch (err) {
      setError(plainError(err, 'The redacted copy could not be saved.'))
    } finally {
      setSaving(false)
      setBusy(false)
    }
  }, [sourcePath, sourceSha, previewId, selectedIds, matches.length, parsedTerms, patterns, onStatus])

  const handleRecheck = useCallback(async () => {
    if (!result?.output_path) return
    setBusy(true)
    setError(null)
    try {
      const check = await window.wpt.textRedactSearch({
        path: result.output_path,
        terms: parsedTerms(),
        patterns
      })
      setRecheckMatches(check.matchCount)
      setRecheckNotSearched(check.pagesNotSearched ?? [])
    } catch (err) {
      setError(plainError(err, 'The saved copy could not be checked.'))
    } finally {
      setBusy(false)
    }
  }, [result, parsedTerms, patterns])

  const found = result?.verification.foundInCopy ?? []
  // A scan nobody has read is read while the copy is made, and what turns up is blacked out.
  const canSave = selectedIds.length > 0 || (matches.length === 0 && scans.notSearched.length > 0)

  return (
    <div className="preflight-backdrop" onMouseDown={onClose}>
      <section
        ref={dialogRef}
        className="preflight"
        role="dialog"
        aria-modal="true"
        aria-label="Vector Text Redaction"
        tabIndex={-1}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="preflight-head">
          <div className={`preflight-signal${error || (result && !result.verification.verified) ? ' needs-attention' : ''}`}>
            {error || (result && !result.verification.verified) ? '!' : '✓'}
          </div>
          <div>
            <h2 ref={headingRef} tabIndex={-1}>Redact text in a copy</h2>
            <p>
              Source: <strong>{sourceName}</strong>
              {sourceSha ? ` · SHA-256 ${sourceSha.slice(0, 12)}…` : ''}
            </p>
          </div>
        </header>

        <div className="preflight-body">
          <div className="preflight-fact">
            Removes the text you find from a separate copy. The original is not changed. Every page of the copy is a
            new picture with the words blacked out, so nothing hidden in the PDF comes along. OCR then makes the copy
            searchable.
          </div>

          {!result && (
            <section aria-label="Redaction search criteria">
              <h3>Search Criteria</h3>
              <label style={{ display: 'block', marginBottom: '6px' }}>
                Words to remove, separated by commas{' '}
                <input
                  type="text"
                  aria-label="Literal terms"
                  value={termsInput}
                  onChange={(e) => setTermsInput(e.target.value)}
                  placeholder="e.g. 123-45-6789"
                />
              </label>
              <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap', marginBottom: '8px' }}>
                {AVAILABLE_PATTERNS.map((pat) => (
                  <label key={pat}>
                    <input
                      type="checkbox"
                      checked={patterns.includes(pat)}
                      onChange={(e) =>
                        setPatterns((prev) =>
                          e.target.checked ? [...prev, pat] : prev.filter((p) => p !== pat)
                        )
                      }
                    />{' '}
                    {pat.toUpperCase()}
                  </label>
                ))}
              </div>
              <button type="button" onClick={() => void handlePreview()} disabled={busy}>
                {busy ? 'Searching…' : 'Search & preview'}
              </button>
            </section>
          )}

          {busy && (
            <p role="status">
              {saving ? 'Saving the copy and reading every page. A long file can take several minutes.' : 'Working…'}
            </p>
          )}
          {error && (
            <div className="preflight-row attention" role="alert">
              <span>!</span><p>{error}</p>
            </div>
          )}

          {previewId && !result && (
            <section aria-label="Previewed redaction matches">
              <h3>Matches ({matches.length}) · Preview <code>{previewId.slice(0, 12)}…</code></h3>
              {offPage && matches.length === 0 && (
                <Warning>
                  The same text is in this PDF’s title, bookmarks, tags, attached files or hidden comment details, not on a page. Use Redact a
                  copy, which leaves all of those out.
                </Warning>
              )}
              <ScanWarnings scanned={scans.scanned} notSearched={scans.notSearched} small={scans.small} stamps={scans.stamps} numbers={scans.numbers} endings={scans.endings} />
              {matches.length === 0 ? (
                <p>
                  No match was found.
                  {scans.notSearched.length > 0 &&
                    ' Pages that are only pictures are read while a copy is made, and matches there are blacked out then. Running OCR first lets you choose them here.'}
                </p>
              ) : (
                <ul>
                  {matches.map((m) => (
                    <li key={m.matchId}>
                      <label>
                        <input
                          type="checkbox"
                          checked={selectedIds.includes(m.matchId)}
                          onChange={() => toggleMatch(m.matchId)}
                        />{' '}
                        Page {m.pageNumber} · <code>{m.maskedText}</code> ({m.matcher})
                      </label>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          {result && looking && <RedactionLookOver result={result} />}

          {result && !looking && (
            <section aria-label="Redaction verification report" role="status">
              <h3>Redacted copy saved</h3>
              <p>
                Output: <code>{result.output_path}</code>
              </p>
              <p>
                {blackedOut(result) === 1 ? 'One match was' : `${blackedOut(result)} matches were`} blacked out.
                {!!result.onlyInComments && (
                  result.onlyInComments === 1
                    ? ' One more was only in a comment. Comments are not in the copy.'
                    : ` ${result.onlyInComments} more were only in comments. Comments are not in the copy.`
                )}
                {!result.verification.verified
                  ? ' Some of the copy could not be checked. See below.'
                  : result.verification.notSearchable?.length
                    ? ' OCR could not read some pages again to check them. See below.'
                    : ' Every page was read again, and the search found nothing more.'}
              </p>
              <p>
                <strong>The search can miss a number,</strong> such as an account number with no label or one that OCR
                misread. Look over the pages before you share the copy.
              </p>
              {found.length > 0 && (
                <p>
                  This includes {found.reduce((sum, one) => sum + one.count, 0)} that only turned up when the copy was
                  read: {pageList(found.map((one) => one.pageNumber))}. Look there to see that nothing else was covered.
                </p>
              )}
              <p>
                Every page is a new picture. Links, bookmarks, form boxes, comments and attached files are not in the copy.
                You can search it, but the words were read by OCR, so some may be wrong.
              </p>
              {!!result.verification.notSearchable?.length && (
                <Warning>
                  OCR did not read {pageList(result.verification.notSearchable)} of the copy, so a search will not find
                  the words there, and the last check for anything left did not cover{' '}
                  {result.verification.notSearchable.length === 1 ? 'it' : 'them'}.
                </Warning>
              )}
              {!!result.verification.noWords?.length && (
                <p>
                  OCR found no words on {pageList(result.verification.noWords)} of the copy, so a search finds nothing
                  there. That is normal for a blank page.
                </p>
              )}
              {!!result.verification.wordsLeftOut?.length && (
                <Warning>
                  Some words on {pageList(result.verification.wordsLeftOut)} of the copy can be seen but not searched.
                </Warning>
              )}
              {!!result.verification.pictureMoreFound?.length && (
                <Warning>
                  More matching text was found on {pageList(result.verification.pictureMoreFound)} of the copy. Do not
                  share it yet. Use Redact a copy to black out the rest.
                </Warning>
              )}
              {!!result.verification.pictureNotRead?.length && (
                <Warning>
                  {pageList(result.verification.pictureNotRead)} could not be fully read. Look over the whole page for
                  anything left before you share the copy.
                </Warning>
              )}
              {!!result.verification.stampsNotChecked?.length && (
                <Warning>
                  Stamps or marks here hold a picture or other matching text:{' '}
                  <strong>{pageList(result.verification.stampsNotChecked)}</strong>. Look at them before you share the
                  copy.
                </Warning>
              )}
              <ScanWarnings
                scanned={result.scannedPages ?? []}
                notSearched={result.verification.pagesNotSearched ?? []}
                small={result.smallPicturesNotSearched ?? []}
                stamps={[]}
                numbers={result.numbersToCheck ?? []}
                endings={result.numberEndings ?? []}
              />
              {!!result.commentsRemoved && (
                <Warning>
                  {result.commentsRemoved === 1 ? 'One comment or mark' : `${result.commentsRemoved} comments or marks`} in
                  this PDF, including any you did not choose, {result.commentsRemoved === 1 ? 'is' : 'are'} not in the copy
                  as comments.
                </Warning>
              )}
              {!!result.attachmentsRemoved && (
                <p>
                  {result.attachmentsRemoved === 1 ? 'The file' : `The ${result.attachmentsRemoved} files`} attached to
                  this PDF {result.attachmentsRemoved === 1 ? 'was' : 'were'} left out of the copy.
                </p>
              )}
              {recheckMatches !== null && (
                <p>
                  Matches found when the saved copy was searched again: <strong>{recheckMatches}</strong>
                  {recheckNotSearched.length > 0 &&
                    `. This counts searchable text only. Pictures were not searched: ${pageList(recheckNotSearched)}.`}
                </p>
              )}
            </section>
          )}
        </div>

        <footer className="preflight-actions">
          <button type="button" onClick={onClose}>{result ? 'Close' : 'Cancel'}</button>
          {result ? (
            <>
              <button type="button" onClick={() => setLooking((on) => !on)} disabled={busy}>
                {looking ? 'Back to the report' : 'Look over the pages'}
              </button>
              {!looking && (
                <button type="button" className="primary" onClick={() => void handleRecheck()} disabled={busy}>
                  Re-check saved copy
                </button>
              )}
            </>
          ) : (
            <button
              type="button"
              className="primary"
              onClick={() => void handleSave()}
              disabled={busy || !previewId || !canSave}
            >
              Save redacted copy…
            </button>
          )}
        </footer>
      </section>
    </div>
  )
}
