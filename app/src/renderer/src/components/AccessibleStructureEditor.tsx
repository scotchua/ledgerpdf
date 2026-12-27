import { useEffect, useRef, type RefObject } from 'react'
import {
  STRUCTURE_HELP,
  STRUCTURE_LIMITS,
  addHeadingDraft,
  addTableDraft,
  parsePageNumber,
  parseTablePaste,
  removeStructureDraft,
  updateHeadingDraft,
  updateTableDraft,
  type StructureContext,
  type StructureDrafts,
  type StructureIssue
} from '../accessible-structure'

const ID_PREFIX = 'preflight-structure'

/** "p. 3 (A-1)" when the binder labels that page differently from its position. */
function pageNote(raw: string, context: StructureContext): string | null {
  const page = parsePageNumber(raw)
  if (page === null || page > context.pageCount) return null
  const label = context.pageLabels?.[page - 1]
  return label && label !== String(page) ? `Binder page ${page}, labelled ${label}` : `Binder page ${page}`
}

/**
 * Labelled fields for describing real headings and simple tables on specific
 * binder pages. Fully controlled: the preflight owns the drafts, so they live
 * only as long as that dialog does.
 */
export function AccessibleStructureEditor({
  drafts,
  issues,
  context,
  stale,
  onChange,
  onConfirm,
  summaryVisible,
  summaryRef
}: {
  drafts: StructureDrafts
  issues: readonly StructureIssue[]
  context: StructureContext
  stale: boolean
  onChange: (next: StructureDrafts) => void
  onConfirm: () => void
  /** Shown after a send attempt was stopped, and focused so it is announced. */
  summaryVisible: boolean
  summaryRef: RefObject<HTMLDivElement | null>
}): React.JSX.Element {
  const addHeading = useRef<HTMLButtonElement>(null)
  const addTable = useRef<HTMLButtonElement>(null)
  const focusAfter = useRef<string | null>(null)
  useEffect(() => {
    const id = focusAfter.current
    if (!id) return
    focusAfter.current = null
    document.getElementById(id)?.focus()
  })

  const issuesFor = (id: string): StructureIssue[] => issues.filter((issue) => issue.id === id)
  const general = issues.filter((issue) => issue.id === null)
  const fieldId = (id: string, field: string): string => `${ID_PREFIX}-${id}-${field}`
  const pageHelpId = `${ID_PREFIX}-page-help`

  const problems = (id: string): React.JSX.Element | null => {
    const list = issuesFor(id)
    return list.length ? (
      <ul id={fieldId(id, 'issues')} className="preflight-structure-issues">
        {list.map((issue, position) => <li key={position}>{issue.message}</li>)}
      </ul>
    ) : null
  }
  const describedBy = (id: string, ...extra: string[]): string | undefined =>
    [...extra, ...(issuesFor(id).length ? [fieldId(id, 'issues')] : [])].join(' ') || undefined

  return (
    <section className="preflight-structure" aria-labelledby={`${ID_PREFIX}-title`}>
      <h4 id={`${ID_PREFIX}-title`}>Headings and tables (optional)</h4>
      <ul className="preflight-structure-help">
        {STRUCTURE_HELP.map((line) => <li key={line}>{line}</li>)}
      </ul>
      <p id={pageHelpId} className="preflight-structure-hint">
        This binder has {context.pageCount} page{context.pageCount === 1 ? '' : 's'}. Entries are kept only until
        this window closes.
      </p>

      {summaryVisible && issues.length > 0 && (
        <div ref={summaryRef} className="preflight-structure-summary" role="alert" tabIndex={-1}>
          <p><strong>The copy was not created. Fix these first, or clear the entries to send without them.</strong></p>
          <ul>{issues.map((issue, position) => <li key={position}>{issue.label}: {issue.message}</li>)}</ul>
        </div>
      )}

      {stale && (
        <div className="preflight-structure-stale">
          {general.map((issue, position) => <p key={position}>{issue.message}</p>)}
          <button type="button" onClick={onConfirm}>Confirm page numbers for the current order</button>
        </div>
      )}
      {!stale && general.length > 0 && (
        <ul className="preflight-structure-issues">
          {general.map((issue, position) => <li key={position}>{issue.message}</li>)}
        </ul>
      )}

      <div className="preflight-structure-group" role="group" aria-label="Headings">
        <h5>Headings</h5>
        {drafts.headings.map((draft, at) => {
          const note = pageNote(draft.page, context)
          return (
            <fieldset key={draft.id} className="preflight-structure-entry">
              <legend>Heading {at + 1}</legend>
              <div className="preflight-structure-fields">
                <label>
                  Page number
                  <input
                    id={fieldId(draft.id, 'page')}
                    type="text"
                    inputMode="numeric"
                    autoComplete="off"
                    size={6}
                    value={draft.page}
                    aria-describedby={describedBy(draft.id, pageHelpId)}
                    aria-invalid={issuesFor(draft.id).length > 0 || undefined}
                    onChange={(event) => onChange(updateHeadingDraft(drafts, draft.id, { page: event.target.value }))}
                  />
                </label>
                <label>
                  Heading level
                  <select
                    id={fieldId(draft.id, 'level')}
                    value={draft.level}
                    onChange={(event) => onChange(updateHeadingDraft(drafts, draft.id, { level: event.target.value }))}
                  >
                    {[1, 2, 3, 4, 5, 6].map((level) => <option key={level} value={String(level)}>Level {level}</option>)}
                  </select>
                </label>
                <label className="preflight-structure-wide">
                  Exact heading text
                  <input
                    id={fieldId(draft.id, 'text')}
                    type="text"
                    autoComplete="off"
                    maxLength={STRUCTURE_LIMITS.textLength}
                    value={draft.text}
                    aria-describedby={describedBy(draft.id)}
                    onChange={(event) => onChange(updateHeadingDraft(drafts, draft.id, { text: event.target.value }))}
                  />
                </label>
              </div>
              {note && draft.text.trim() && (
                <p className="preflight-structure-preview">
                  Preview: level {draft.level} heading <bdi>{draft.text.trim()}</bdi> on {note}.
                </p>
              )}
              {problems(draft.id)}
              <button
                type="button"
                aria-label={`Remove heading ${at + 1}`}
                onClick={() => {
                  focusAfter.current = addHeading.current?.id ?? null
                  onChange(removeStructureDraft(drafts, draft.id))
                }}
              >
                Remove
              </button>
            </fieldset>
          )
        })}
        <button
          type="button"
          id={`${ID_PREFIX}-add-heading`}
          ref={addHeading}
          disabled={drafts.headings.length >= STRUCTURE_LIMITS.headings}
          onClick={() => {
            const added = addHeadingDraft(drafts)
            focusAfter.current = fieldId(added.id, 'page')
            onChange(added.drafts)
          }}
        >
          Add heading
        </button>
      </div>

      <div className="preflight-structure-group" role="group" aria-label="Tables">
        <h5>Tables</h5>
        {drafts.tables.map((draft, at) => {
          const parsed = draft.paste.trim() ? parseTablePaste(draft.paste) : null
          const note = pageNote(draft.page, context)
          return (
            <fieldset key={draft.id} className="preflight-structure-entry">
              <legend>Table {at + 1}</legend>
              <div className="preflight-structure-fields">
                <label>
                  Page number
                  <input
                    id={fieldId(draft.id, 'page')}
                    type="text"
                    inputMode="numeric"
                    autoComplete="off"
                    size={6}
                    value={draft.page}
                    aria-describedby={describedBy(draft.id, pageHelpId)}
                    aria-invalid={issuesFor(draft.id).length > 0 || undefined}
                    onChange={(event) => onChange(updateTableDraft(drafts, draft.id, { page: event.target.value }))}
                  />
                </label>
                <label className="preflight-structure-wide">
                  Table caption (optional, as printed)
                  <input
                    id={fieldId(draft.id, 'caption')}
                    type="text"
                    autoComplete="off"
                    maxLength={STRUCTURE_LIMITS.textLength}
                    value={draft.caption}
                    onChange={(event) => onChange(updateTableDraft(drafts, draft.id, { caption: event.target.value }))}
                  />
                </label>
              </div>
              <label className="preflight-structure-paste">
                Table data, tab-separated (first line is the column labels)
                <textarea
                  id={fieldId(draft.id, 'paste')}
                  rows={6}
                  spellCheck={false}
                  autoComplete="off"
                  wrap="off"
                  value={draft.paste}
                  aria-describedby={describedBy(draft.id)}
                  onChange={(event) => onChange(updateTableDraft(drafts, draft.id, { paste: event.target.value }))}
                />
              </label>
              {parsed?.ok && (
                <div className="preflight-structure-preview">
                  <p>
                    Preview: {parsed.headers.length} column{parsed.headers.length === 1 ? '' : 's'},
                    {' '}{parsed.rows.length} data row{parsed.rows.length === 1 ? '' : 's'}
                    {note ? `, on ${note}` : ''}.
                  </p>
                  <div className="preflight-structure-table" tabIndex={0} role="region"
                    aria-label={`Table ${at + 1} parsed preview`}>
                    <table>
                      {draft.caption.trim() && <caption><bdi>{draft.caption.trim()}</bdi></caption>}
                      <thead>
                        <tr>{parsed.headers.map((cell, column) => <th key={column} scope="col"><bdi>{cell}</bdi></th>)}</tr>
                      </thead>
                      <tbody>
                        {parsed.rows.map((row, line) => (
                          <tr key={line}>{row.map((cell, column) => <td key={column}><bdi>{cell}</bdi></td>)}</tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
              {problems(draft.id)}
              <button
                type="button"
                aria-label={`Remove table ${at + 1}`}
                onClick={() => {
                  focusAfter.current = addTable.current?.id ?? null
                  onChange(removeStructureDraft(drafts, draft.id))
                }}
              >
                Remove
              </button>
            </fieldset>
          )
        })}
        <button
          type="button"
          id={`${ID_PREFIX}-add-table`}
          ref={addTable}
          disabled={drafts.tables.length >= STRUCTURE_LIMITS.tables}
          onClick={() => {
            const added = addTableDraft(drafts)
            focusAfter.current = fieldId(added.id, 'page')
            onChange(added.drafts)
          }}
        >
          Add table
        </button>
      </div>
    </section>
  )
}
