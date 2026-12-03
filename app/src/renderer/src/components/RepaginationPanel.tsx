import { useEffect, useState } from 'react'
import { bookmarkSection, buildBookmarks, type BookmarkNode, type Session } from '../session'
import { previewRepagination, repaginationPreviewIsStale,
  type RepaginationPreview, type RepaginationTemplate } from '../repagination'

type Choice = { key: string; path: string; page: string }

function choices(nodes: BookmarkNode[], parent: string[] = []): Choice[] {
  return nodes.flatMap((node) => {
    const path = [...parent, node.title]
    return [{ key: node.key, path: path.join(' / '), page: node.page }, ...choices(node.children, path)]
  })
}

export function RepaginationPanel({ session, templates, onCreate, onDelete, onApply }: {
  session: Session
  templates: RepaginationTemplate[]
  onCreate: (name: string, keys: string[]) => { id: string } | { error: string }
  onDelete: (id: string) => void
  onApply: (preview: RepaginationPreview) => string | null
}): React.JSX.Element {
  const [open, setOpen] = useState(false)
  const [selectedKeys, setSelectedKeys] = useState<string[]>([])
  const [name, setName] = useState('')
  const [templateId, setTemplateId] = useState('')
  const [mappings, setMappings] = useState<Record<string, string>>({})
  const [preview, setPreview] = useState<RepaginationPreview | null>(null)
  const [feedback, setFeedback] = useState('')
  const binderIdentity = session.sources.map((source) =>
    `${source.id}:${source.fingerprint?.sha256 ?? source.path}`).join('|')
  useEffect(() => {
    setSelectedKeys([])
    setMappings({})
    setPreview(null)
    setFeedback('')
  }, [binderIdentity])
  const available = choices(buildBookmarks(session, { pageCounts: false }))
  const pageNumber = new Map(session.pages.map((page, index) => [page.id, index + 1]))
  const selectedTemplate = templates.find((template) => template.id === templateId) ?? null
  const stale = preview ? repaginationPreviewIsStale(session, preview) : false
  const setMapping = (sectionId: string, key: string): void => {
    setMappings((current) => {
      const next = { ...current }
      if (key) next[sectionId] = key
      else delete next[sectionId]
      return next
    })
    setPreview(null)
  }
  const moveSelected = (at: number, direction: -1 | 1): void => {
    const to = at + direction
    if (to < 0 || to >= selectedKeys.length) return
    setSelectedKeys((current) => {
      const next = [...current]
      ;[next[at], next[to]] = [next[to], next[at]]
      return next
    })
  }

  return <div className="bm-repagination">
    <button className="bm-repagination-toggle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
      Repaginate from bookmarks…
    </button>
    {open && <div className="bm-repagination-body">
      <p>Choose bookmark sections in their new order. Unfiled pages go to the end in their current order. Preview before applying. Templates are saved on this computer for other binders.</p>
      <div className="bm-repagination-block">
        <strong>Create template</strong>
        <label>Template name <input value={name} maxLength={120} onChange={(event) => setName(event.target.value)}
          onKeyDown={(event) => event.stopPropagation()} placeholder="e.g. Monthly workpapers" /></label>
        <div className="bm-repagination-choices" role="group" aria-label="Bookmark sections">
          {available.map((choice) => <label key={choice.key} title={choice.path}>
            <input type="checkbox" checked={selectedKeys.includes(choice.key)}
              onChange={(event) => setSelectedKeys((current) => event.target.checked
                ? [...current, choice.key] : current.filter((key) => key !== choice.key))} />
            <span>{choice.path}</span><small>p.{pageNumber.get(choice.page) ?? '?'}</small>
          </label>)}
        </div>
        {!!selectedKeys.length && <ol className="bm-repagination-order">
          {selectedKeys.map((key, index) => <li key={key}>
            <span>{available.find((choice) => choice.key === key)?.path ?? '(missing bookmark)'} · {bookmarkSection(session, key).length} page(s)</span>
            <button aria-label={`Move section ${index + 1} up`} disabled={index === 0} onClick={() => moveSelected(index, -1)}>↑</button>
            <button aria-label={`Move section ${index + 1} down`} disabled={index === selectedKeys.length - 1} onClick={() => moveSelected(index, 1)}>↓</button>
          </li>)}
        </ol>}
        <button disabled={!name.trim() || !selectedKeys.length} onClick={() => {
          const result = onCreate(name, selectedKeys)
          if ('error' in result) return setFeedback(result.error)
          setFeedback('Template saved. Select it below to preview the page order.')
          setTemplateId(result.id)
          setName('')
          setSelectedKeys([])
          setMappings({})
          setPreview(null)
        }}>Save template</button>
      </div>

      <div className="bm-repagination-block">
        <strong>Use template</strong>
        <label>Template <select value={templateId} onChange={(event) => {
          setTemplateId(event.target.value); setMappings({}); setPreview(null); setFeedback('')
        }}>
          <option value="">Choose a template</option>
          {templates.map((template) => <option key={template.id} value={template.id}>{template.name}</option>)}
        </select></label>
        {selectedTemplate && <>
          <p>Each section resolves by its full bookmark title path. Choose an explicit bookmark if the path is missing or duplicated.</p>
          {selectedTemplate.sections.map((section) => <label key={section.id}>
            {section.path.join(' / ')}
            <select value={mappings[section.id] ?? ''} onChange={(event) => setMapping(section.id, event.target.value)}>
              <option value="">Match title path</option>
              {available.map((choice) => <option key={choice.key} value={choice.key}>{choice.path} · page {session.pages.findIndex((page) => page.id === choice.page) + 1}</option>)}
            </select>
          </label>)}
          <div className="bm-repagination-actions">
            <button onClick={() => { setPreview(previewRepagination(session, selectedTemplate, mappings)); setFeedback('') }}>Preview page order</button>
            <button onClick={() => { onDelete(selectedTemplate.id); setTemplateId(''); setPreview(null); setFeedback('Template deleted.') }}>Delete template</button>
          </div>
        </>}
      </div>

      {preview && <div className="bm-repagination-block" aria-label="Repagination preview">
        <strong>Preview: {preview.template.name}</strong>
        {stale && <p role="alert">The binder changed after this preview. Preview again before applying.</p>}
        <p>{preview.targetPageIds.length} pages · {preview.unfiledPageIds.length} unfiled go to the end in their current order</p>
        {preview.issues.map((issue, index) => <p key={index} className={issue.severity === 'error' ? 'bm-repagination-error' : ''}
          role={issue.severity === 'error' ? 'alert' : 'status'}>{issue.message}</p>)}
        <div className="bm-repagination-moves" role="table" aria-label="Old and new page positions">
          <div role="row"><strong role="columnheader">Page</strong><strong role="columnheader">Old</strong><strong role="columnheader">New</strong></div>
          {preview.moves.map((move) => <div role="row" key={move.pageId}>
            <span role="cell" title={`${move.matchedSection} · ${move.sourcePage}`}>
              <span className="bm-repagination-section-name">{move.matchedSection}</span>
              <span className="bm-repagination-source-page">{move.sourcePage}</span>
            </span>
            <span role="cell">{move.oldPosition}</span><span role="cell">{move.newPosition}</span>
          </div>)}
        </div>
        <button className="primary" disabled={!preview.ok || stale} onClick={() => {
          const error = onApply(preview)
          if (error) return setFeedback(error)
          setFeedback('Page order applied. Undo is available.')
          setPreview(null)
        }}>Apply page order</button>
      </div>}
      {feedback && <p role="status" className="bm-repagination-feedback">{feedback}</p>}
    </div>}
  </div>
}
