import { useEffect, useRef, useState } from 'react'
import { localCalendarDate } from '../session'
import {
  signoffRoleLabel, signoffStateLabel, type SectionSignoffSummary, type SignoffRole, type SignoffView,
  type SignSectionInput
} from '../section-signoff'

interface Draft {
  key: string
  role: SignoffRole
  initials: string
  date: string
  token: string
  /** Earlier changed sign-offs shown to the person when the draft opened. */
  replaces: string[]
  replaceConfirmed: boolean
}

function signedText(view?: SignoffView): string {
  return view ? `${view.record.initials} · ${view.record.date}` : 'Not signed'
}

/**
 * Preparer and reviewer sign-off per workpaper section, inside the Review
 * center's Coverage tab. Read-only when no `onSign` is supplied.
 *
 * A confirmation names the exact section, role, initials and date. It is bound
 * to the section's pages and evidence as displayed; if they change while the
 * form is open, nothing can be confirmed until the person has looked again.
 */
export function SectionSignoffPanel({
  summary,
  initials,
  onJump,
  onSign
}: {
  summary: SectionSignoffSummary
  initials: string
  onJump: (pageId: string) => void
  /** Returns an error message when the sign-off was refused; the form then stays open. */
  onSign?: (input: SignSectionInput) => string | undefined
}): React.JSX.Element {
  const [draft, setDraft] = useState<Draft | null>(null)
  const [error, setError] = useState('')
  const initialsInput = useRef<HTMLInputElement>(null)
  const draftKey = draft ? `${draft.key}:${draft.role}` : ''
  useEffect(() => {
    if (draftKey) initialsInput.current?.focus()
  }, [draftKey])

  const draftSection = draft ? summary.sections.find((section) => section.key === draft.key) : undefined
  const draftGone = !!draft && !draftSection
  useEffect(() => {
    if (draftGone) { setDraft(null); setError('') }
  }, [draftGone])
  const draftStale = !!draft && !!draftSection && (draftSection.token !== draft.token ||
    JSON.stringify(draftSection.staleOverlap[draft.role]) !== JSON.stringify(draft.replaces))

  const open = (key: string, role: SignoffRole): void => {
    const section = summary.sections.find((candidate) => candidate.key === key)
    if (!section?.token) return
    setError('')
    setDraft({ key, role, initials, date: localCalendarDate(), token: section.token,
      replaces: section.staleOverlap[role], replaceConfirmed: false })
  }
  const close = (): void => { setDraft(null); setError('') }
  const acknowledge = (): void => {
    if (!draft || !draftSection?.token) return
    setError('')
    setDraft({ ...draft, token: draftSection.token, replaces: draftSection.staleOverlap[draft.role], replaceConfirmed: false })
  }
  const ready = !!draft && !!draft.initials.trim() && !!draft.date && !draftStale &&
    (draft.replaces.length === 0 || draft.replaceConfirmed)
  const confirm = (): void => {
    if (!draft || !ready || !onSign) return
    const refused = onSign({
      sectionKey: draft.key, role: draft.role, initials: draft.initials, date: draft.date,
      seenToken: draft.token, ...(draft.replaces.length ? { supersedes: draft.replaces } : {})
    })
    if (refused) return setError(refused)
    close()
  }

  const history = summary.views.filter((view) => view.state !== 'current')
  return (
    <section className="review-section section-signoffs" aria-label="Section sign-offs">
      <h3>Section sign-offs</h3>
      <p className="review-no-note">
        A sign-off belongs to the pages and source evidence that were signed. It is separate from page status,
        marks and footing decisions, and only a person can record one.
      </p>
      {summary.sections.length === 0 && <p className="review-no-note">This binder has no bookmarked sections to sign.</p>}
      {summary.sections.map((section) => (
        <article className="review-item section-signoff" key={section.key}>
          <div className="review-item-head">
            <button className="review-page-link" onClick={() => onJump(section.pageIds[0]!)}>p.{section.firstPageNumber}</button>
            <b><bdi>{section.title}</bdi></b>
          </div>
          <p className="review-no-note">
            Preparer {signedText(section.preparer)} · Reviewer {signedText(section.reviewer)}
            {' '}· {section.pageIds.length} page{section.pageIds.length === 1 ? '' : 's'}
          </p>
          {!section.token && (
            <p className="review-no-note">
              {section.ambiguous
                ? 'Another bookmark covers exactly these pages, so this section cannot be signed.'
                : 'A page here has no recorded source evidence, so this section cannot be signed.'}
            </p>
          )}
          {draft?.key === section.key ? (
            <div
              className="review-filing section-signoff-confirm"
              role="group"
              aria-label={`${signoffRoleLabel(draft.role)} sign-off for ${section.title}`}
              onKeyDown={(event) => {
                if (event.key !== 'Escape') return
                event.preventDefault()
                event.stopPropagation()
                close()
              }}
            >
              <p>
                <b>Sign {section.title} as {draft.role}?</b>
                {' '}This records your initials and date against these {section.pageIds.length} page(s) as they are now.
                It cannot be changed here. Page status, marks and footing decisions are not changed.
              </p>
              <label>
                Your initials (required)
                <input
                  ref={initialsInput}
                  aria-label={`Initials for ${draft.role} sign-off on ${section.title}`}
                  aria-required="true"
                  value={draft.initials}
                  onChange={(event) => setDraft({ ...draft, initials: event.target.value })}
                />
              </label>
              <label>
                Sign-off date (required)
                <input
                  type="date"
                  aria-label={`Date for ${draft.role} sign-off on ${section.title}`}
                  aria-required="true"
                  max={localCalendarDate()}
                  value={draft.date}
                  onChange={(event) => setDraft({ ...draft, date: event.target.value })}
                />
              </label>
              {draft.replaces.length > 0 && (
                <label>
                  <input
                    type="checkbox"
                    checked={draft.replaceConfirmed}
                    onChange={(event) => setDraft({ ...draft, replaceConfirmed: event.target.checked })}
                  />
                  {' '}I reviewed what changed since earlier {draft.role} sign-off {draft.replaces.join(', ')}.
                  {' '}It stays in the record, marked as replaced.
                </label>
              )}
              <div className="review-actions">
                <button type="button" disabled={!ready} onClick={confirm}>
                  Confirm {signoffRoleLabel(draft.role)} sign-off
                </button>
                {draftStale && draftSection?.token && (
                  <button type="button" onClick={acknowledge}>I have reviewed the update</button>
                )}
                <button type="button" onClick={close}>Cancel</button>
              </div>
              {draftStale && (
                <p role="alert">
                  {section.title} changed after you opened this sign-off. Review its pages again, then confirm you have
                  seen the update, or cancel. Nothing was saved.
                </p>
              )}
              {!draftStale && error && <p role="alert">{error}</p>}
            </div>
          ) : onSign && section.token ? (
            <div className="review-actions">
              {!section.preparer && (
                <button type="button" aria-label={`Sign ${section.title} as preparer`}
                  onClick={() => open(section.key, 'preparer')}>Preparer sign-off…</button>
              )}
              {!section.reviewer && (
                <button type="button" aria-label={`Sign ${section.title} as reviewer`}
                  onClick={() => open(section.key, 'reviewer')}>Reviewer sign-off…</button>
              )}
            </div>
          ) : null}
        </article>
      ))}
      {history.length > 0 && (
        <details className="review-resolved">
          <summary>{history.length} earlier sign-off{history.length === 1 ? '' : 's'} not counted as current</summary>
          {history.map((view) => (
            <div className="review-note" key={view.record.id}>
              <p><bdi>{view.record.title}</bdi> · {signoffRoleLabel(view.record.role)} {view.record.initials} · {view.record.date}</p>
              <span>{signoffStateLabel(view.state)}{view.supersededBy ? ` (${view.supersededBy})` : ''} · {view.record.id}</span>
            </div>
          ))}
        </details>
      )}
    </section>
  )
}
