import React, { useEffect, useState } from 'react'
import type {
  NativeEditorAccessibilityReport,
  NativeEditorEvidenceImpact,
  NativeEditorFontCapability,
  NativeEditorImage,
  NativeEditorPageModel,
  NativeEditorParagraph,
  NativeEditorTextBox,
  NativeEditorVector
} from '../../../../shared/native-editor'

export interface NativeEditorInspectorProps {
  pageModel: NativeEditorPageModel | null
  selectedId: string | null
  selectedCount: number
  busy: boolean
  selectedParagraph: NativeEditorParagraph | null
  selectedTextBox: NativeEditorTextBox | null
  selectedImage: NativeEditorImage | null
  selectedVector: NativeEditorVector | null
  paragraphDraft: string
  paragraphAlignment?: 'left' | 'center' | 'right' | 'justify'
  onChangeParagraphDraft: (text: string) => void
  allowExpand: boolean
  onToggleAllowExpand: (val: boolean) => void
  approvedSub: string
  onChangeApprovedSub: (val: string) => void
  onCommitParagraphEdit: (paragraphId?: string) => void
  onSplitParagraph: (charOffset: number) => void
  onUpdateTextBoxDraft: (objectId: string, patch: Record<string, unknown>) => void
  onTransformImage: (objectId: string, patch: Record<string, unknown>) => void
  onValidationError: (msg: string) => void
  accessibility: NativeEditorAccessibilityReport | null
  evidenceImpact: NativeEditorEvidenceImpact | null
  retainedHistoryNotice: string
  overflowWarning: string | null
}

export function NativeEditorInspector(props: NativeEditorInspectorProps): React.JSX.Element {
  const {
    pageModel,
    selectedCount,
    busy,
    selectedParagraph,
    selectedTextBox,
    selectedImage,
    selectedVector,
    paragraphDraft,
    paragraphAlignment,
    onChangeParagraphDraft,
    allowExpand,
    onToggleAllowExpand,
    approvedSub,
    onChangeApprovedSub,
    onCommitParagraphEdit,
    onSplitParagraph,
    onUpdateTextBoxDraft,
    onTransformImage,
    onValidationError,
    accessibility,
    evidenceImpact,
    retainedHistoryNotice,
    overflowWarning
  } = props

  const [tab, setTab] = useState<'object' | 'fonts' | 'accessibility'>('object')
  const [tbDraft, setTbDraft] = useState('')
  const [altDraft, setAltDraft] = useState('')
  const [cropStrs, setCropStrs] = useState<[string, string, string, string]>(['0', '0', '1', '1'])

  useEffect(() => {
    setTbDraft(selectedTextBox?.text ?? '')
  }, [selectedTextBox?.id, selectedTextBox?.text])

  useEffect(() => {
    setAltDraft(selectedImage?.altText ?? '')
    setCropStrs(['0', '0', '1', '1'])
  }, [selectedImage?.id, selectedImage?.altText])

  const fonts: NativeEditorFontCapability[] = pageModel?.fontCapabilities ?? []
  const effectiveParagraphAlignment = paragraphAlignment ?? selectedParagraph?.alignment ?? 'left'
  const selectedParagraphEditableText = selectedParagraph
    ? (selectedParagraph.flowText ?? selectedParagraph.text.replace(/\n+/g, ' '))
    : ''
  const hasParagraphChanges = Boolean(
    selectedParagraph &&
      (paragraphDraft !== selectedParagraphEditableText || effectiveParagraphAlignment !== selectedParagraph.alignment)
  )

  return (
    <aside className="ne-inspector" aria-label="Object and document inspector">
      <div className="ne-inspector-tabs" role="tablist" aria-label="Inspector sections">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'object'}
          className={`ne-tab-btn${tab === 'object' ? ' active' : ''}`}
          onClick={() => setTab('object')}
        >
          Properties
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'fonts'}
          className={`ne-tab-btn${tab === 'fonts' ? ' active' : ''}`}
          onClick={() => setTab('fonts')}
        >
          Fonts ({fonts.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'accessibility'}
          className={`ne-tab-btn${tab === 'accessibility' ? ' active' : ''}`}
          onClick={() => setTab('accessibility')}
        >
          Accessibility
        </button>
      </div>

      <div className="ne-inspector-body">
        {tab === 'object' && (
          <>
            {selectedCount > 1 && (
              <div className="ne-info-box">
                {selectedCount} objects selected. Use toolbar Align or Distribute, or click a single paragraph to edit its text.
              </div>
            )}

            {!selectedParagraph && !selectedTextBox && !selectedImage && !selectedVector && selectedCount <= 1 && (
              <div className="ne-empty-hint">
                Select a paragraph, text box, image, or vector object on the page to inspect and edit its properties.
              </div>
            )}

            {selectedParagraph && (
              <section className="ne-prop-section" aria-label="Paragraph properties">
                <h4>Paragraph ({selectedParagraph.alignment})</h4>
                <div className="ne-meta-grid">
                  <span>Font</span><span>{selectedParagraph.fontBase} ({selectedParagraph.fontSizePt} pt)</span>
                  <span>Leading</span><span>{selectedParagraph.leadingPt} pt</span>
                  <span>Lines</span><span>{selectedParagraph.lineCount}</span>
                  <span>MCIDs</span><span>{selectedParagraph.mcids.length ? selectedParagraph.mcids.join(', ') : 'Untagged'}</span>
                </div>

                {!selectedParagraph.editable && (
                  <div id="ne-para-refusal" className="ne-warning-box" role="alert">
                    {selectedParagraph.refusalReason || 'This paragraph cannot be edited safely.'}
                  </div>
                )}

                <label className="ne-field-label" htmlFor="ne-para-textarea">Paragraph text</label>
                <textarea
                  id="ne-para-textarea"
                  className="ne-textarea"
                  rows={5}
                  value={selectedParagraph.editable ? paragraphDraft : selectedParagraph.text}
                  readOnly={!selectedParagraph.editable}
                  aria-describedby={selectedParagraph.editable ? undefined : 'ne-para-refusal'}
                  onChange={selectedParagraph.editable ? (e) => onChangeParagraphDraft(e.target.value) : undefined}
                />

                <label className="ne-checkbox-row">
                  <input
                    type="checkbox"
                    checked={allowExpand}
                    disabled={!selectedParagraph.editable}
                    onChange={(e) => onToggleAllowExpand(e.target.checked)}
                  />
                  <span>Allow expanding into clear space if lines wrap</span>
                </label>

                <label className="ne-field-label" htmlFor="ne-sub-font">Approved font substitution (if glyph missing)</label>
                <select
                  id="ne-sub-font"
                  className="ne-select ne-full-w"
                  value={approvedSub}
                  disabled={!selectedParagraph.editable}
                  onChange={(e) => onChangeApprovedSub(e.target.value)}
                >
                  <option value="">Original font / verified subset extension only</option>
                  <option value="Liberation Sans">Approve Liberation Sans substitution</option>
                  <option value="Bitstream Vera Sans">Approve Bitstream Vera Sans substitution</option>
                </select>

                {overflowWarning && (
                  <div className="ne-warning-box" role="alert">
                    {overflowWarning}
                  </div>
                )}

                <div className="ne-btn-row">
                  <button
                    type="button"
                    className="ne-btn-primary"
                    disabled={!selectedParagraph.editable || busy || !hasParagraphChanges}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => onCommitParagraphEdit(selectedParagraph.id)}
                  >
                    Queue Reflow Edit
                  </button>
                  <button
                    type="button"
                    className="ne-btn-secondary"
                    disabled={!selectedParagraph.editable || busy || paragraphDraft.length < 4}
                    onClick={() => onSplitParagraph(Math.floor(paragraphDraft.length / 2))}
                  >
                    Split Paragraph
                  </button>
                </div>
              </section>
            )}

            {selectedTextBox && (
              <section className="ne-prop-section" aria-label="Text box properties">
                <h4>Editable Text Box</h4>
                <div className="ne-meta-grid">
                  <span>Position</span><span>{selectedTextBox.bbox.map((v) => Math.round(v)).join(', ')} pt</span>
                  <span>Rotation</span><span>{selectedTextBox.rotationDeg}°</span>
                </div>
                <label className="ne-field-label" htmlFor="ne-tb-text">Content</label>
                <textarea
                  key={selectedTextBox.id}
                  id="ne-tb-text"
                  className="ne-textarea"
                  rows={4}
                  value={tbDraft}
                  onChange={(e) => setTbDraft(e.target.value)}
                  onBlur={(e) => {
                    if (e.currentTarget.value !== selectedTextBox.text) {
                      onUpdateTextBoxDraft(selectedTextBox.id, { text: e.currentTarget.value })
                    }
                  }}
                />
                <div className="ne-btn-row">
                  <button
                    type="button"
                    className="ne-btn-primary"
                    disabled={busy}
                    onMouseDown={(e) => e.preventDefault()}
                    onClick={() => onUpdateTextBoxDraft(selectedTextBox.id, { text: tbDraft })}
                  >
                    Apply Text
                  </button>
                  <button
                    type="button"
                    className="ne-btn-secondary"
                    disabled={busy}
                    onClick={() => onUpdateTextBoxDraft(selectedTextBox.id, { rotationDeg: (selectedTextBox.rotationDeg + 15) % 360 })}
                  >
                    Rotate +15°
                  </button>
                </div>
              </section>
            )}

            {selectedImage && (
              <section className="ne-prop-section" aria-label="Image properties">
                <h4>Image ({selectedImage.pixelWidth} × {selectedImage.pixelHeight}px)</h4>
                <div className="ne-meta-grid">
                  <span>Color Space</span><span>{selectedImage.colorSpace}</span>
                  <span>Transparency</span><span>{selectedImage.hasAlpha ? 'Alpha SMask' : 'Opaque'}</span>
                  <span>Shared Uses</span><span>{selectedImage.sharedCount}</span>
                </div>
                <div className="ne-btn-row">
                  <button
                    type="button"
                    className="ne-btn-secondary"
                    onClick={() => onTransformImage(selectedImage.id, { rotationDeg: 90 })}
                  >
                    Rotate 90°
                  </button>
                  <button
                    type="button"
                    className="ne-btn-secondary"
                    onClick={() => onTransformImage(selectedImage.id, { flipH: true })}
                  >
                    Flip H
                  </button>
                  <button
                    type="button"
                    className="ne-btn-secondary"
                    onClick={() => onTransformImage(selectedImage.id, { flipV: true })}
                  >
                    Flip V
                  </button>
                </div>
                <label className="ne-field-label">Normalized crop box (0..1: Left, Top, Right, Bottom)</label>
                <div className="ne-crop-grid">
                  {(['Left', 'Top', 'Right', 'Bottom'] as const).map((lbl, idx) => (
                    <input
                      key={lbl}
                      aria-label={`Crop ${lbl}`}
                      type="number"
                      min={0}
                      max={1}
                      step={0.05}
                      className="ne-num-input"
                      value={cropStrs[idx]}
                      onChange={(e) => {
                        const next = [...cropStrs] as [string, string, string, string]
                        next[idx] = e.target.value
                        setCropStrs(next)
                      }}
                    />
                  ))}
                </div>
                <button
                  type="button"
                  className="ne-btn-secondary"
                  disabled={busy}
                  onClick={() => {
                    const nums = cropStrs.map((s) => (s.trim() === '' ? Number.NaN : Number(s))) as [number, number, number, number]
                    if (
                      nums.some((n) => !Number.isFinite(n) || n < 0 || n > 1) ||
                      nums[0] >= nums[2] ||
                      nums[1] >= nums[3]
                    ) {
                      onValidationError('Crop box must have finite values in [0, 1] with Left < Right and Top < Bottom.')
                      return
                    }
                    onTransformImage(selectedImage.id, { crop: nums })
                  }}
                >
                  Apply Crop
                </button>
                <label className="ne-field-label" htmlFor="ne-img-alt">Alternative text (required for tagged PDFs)</label>
                <div className="ne-btn-row">
                  <input
                    id="ne-img-alt"
                    type="text"
                    className="ne-text-input ne-full-w"
                    placeholder={selectedImage.altText || 'Describe image for screen readers'}
                    value={altDraft}
                    onChange={(e) => setAltDraft(e.target.value)}
                  />
                  <button
                    type="button"
                    className="ne-btn-secondary"
                    disabled={busy || (accessibility?.tagged && !altDraft.trim())}
                    onClick={() => onTransformImage(selectedImage.id, { altText: altDraft.trim() })}
                  >
                    Apply Alt Text
                  </button>
                </div>
              </section>
            )}

            {selectedVector && (
              <section className="ne-prop-section" aria-label="Vector properties">
                <h4>Vector ({selectedVector.shapeHint})</h4>
                <div className="ne-meta-grid">
                  <span>Bounds</span><span>{selectedVector.bbox.map((v) => Math.round(v)).join(', ')} pt</span>
                  <span>Line Width</span><span>{selectedVector.lineWidth} pt</span>
                  <span>Opacity</span><span>{Math.round(selectedVector.alpha * 100)}%</span>
                </div>
              </section>
            )}

            {evidenceImpact && evidenceImpact.hasBinderSession && (
              <div className={`ne-info-box${evidenceImpact.invalidatedLinks.length ? ' ne-warning-box' : ''}`}>
                <strong>Workpaper Evidence Check:</strong>{' '}
                {evidenceImpact.invalidatedLinks.length > 0
                  ? `${evidenceImpact.invalidatedLinks.length} linked source figure(s) overlap this edit and will require re-verification.`
                  : `${evidenceImpact.pageLinkedCount} linked operand(s) on this page preserved cleanly; waivers remain intact.`}
              </div>
            )}

            <div className="ne-disclosure-note">{retainedHistoryNotice}</div>
          </>
        )}

        {tab === 'fonts' && (
          <section className="ne-prop-section" aria-label="Page font inventory">
            <h4>Embedded & Standard Fonts</h4>
            {fonts.map((f) => (
              <div key={f.resourceName} className="ne-font-card">
                <div className="ne-font-head">
                  <strong>{f.baseFont}</strong>
                  <span className={`ne-badge ne-badge-${f.capability}`}>{f.capability}</span>
                </div>
                <div className="ne-font-meta">
                  {f.subtype} · License: {f.licenseStatus} · Glyphs: {f.glyphCount}
                  {f.referenceMatch ? ' · Verified reference matched' : ''}
                </div>
                {f.notes.length > 0 && <div className="ne-font-notes">{f.notes.join(' ')}</div>}
              </div>
            ))}
          </section>
        )}

        {tab === 'accessibility' && (
          <section className="ne-prop-section" aria-label="Tagged PDF structure">
            <h4>Structure & Reading Order</h4>
            {!accessibility?.tagged ? (
              <div className="ne-empty-hint">This PDF is untagged (/StructTreeRoot absent).</div>
            ) : (
              <>
                <div className={`ne-info-box${accessibility.validation.valid ? '' : ' ne-warning-box'}`}>
                  Consistency: {accessibility.validation.valid ? 'Consistent' : 'Issues detected'}
                  {' · '}PDF/UA Claimed: No (structural check only)
                </div>
                {accessibility.validation.issues.map((iss, i) => (
                  <div key={i} className="ne-warning-box">{iss}</div>
                ))}
                <ol className="ne-reading-order">
                  {(accessibility.validation.readingOrder ?? []).map((node) => (
                    <li key={node.nodeId}>
                      <span className="ne-role-pill">{node.role}</span>{' '}
                      <span>{node.altText ? `[Alt: ${node.altText}] ` : ''}{node.text.slice(0, 72)}</span>
                    </li>
                  ))}
                </ol>
              </>
            )}
          </section>
        )}
      </div>
    </aside>
  )
}
