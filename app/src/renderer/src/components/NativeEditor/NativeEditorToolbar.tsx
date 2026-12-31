import { MOD, SHIFT } from '../../key-labels'
import React from 'react'
import type {
  NativeEditorToolMode,
  NativeEditorViewMode
} from '../../../../shared/native-editor'

export interface NativeEditorToolbarProps {
  tool: NativeEditorToolMode
  onSelectTool: (tool: NativeEditorToolMode) => void
  onPickImage: () => void
  viewMode: NativeEditorViewMode
  onChangeViewMode: (mode: NativeEditorViewMode) => void
  hasPreview: boolean
  canUndo: boolean
  canRedo: boolean
  onUndo: () => void
  onRedo: () => void
  zoom: number
  onZoomChange: (zoom: number) => void
  onFitZoom: () => void
  selectedIds: string[]
  onAlignObjects: (alignment: 'left' | 'center' | 'right' | 'top' | 'middle' | 'bottom') => void
  onDistributeObjects: (axis: 'horizontal' | 'vertical') => void
  onReorderObject: (action: 'bring_forward' | 'send_backward' | 'bring_to_front' | 'send_to_back') => void
  onDuplicateSelected: () => void
  onDeleteSelected: () => void
  hasOperations: boolean
  isPreviewCurrent: boolean
  evidenceAcknowledgment?: { checked: boolean; onChange: (checked: boolean) => void }
  busy: boolean
  previewBusy: boolean
  saveBusy: boolean
  onPreview: () => void
  onCancelPreview?: () => void
  onSaveCopy: () => void
  /** Set when the open document is being edited. Replaces Save Copy. */
  onApplyToDocument?: () => void
  fontFamily: 'Liberation Sans' | 'Bitstream Vera Sans'
  onChangeFontFamily: (f: 'Liberation Sans' | 'Bitstream Vera Sans') => void
  fontSizePt: number
  onChangeFontSizePt: (s: number) => void
  bold: boolean
  onToggleBold: () => void
  italic: boolean
  onToggleItalic: () => void
  underline: boolean
  onToggleUnderline: () => void
  strikethrough: boolean
  onToggleStrikethrough: () => void
  colorHex: string
  onChangeColorHex: (hex: string) => void
  alignment: 'left' | 'center' | 'right' | 'justify'
  onChangeAlignment: (a: 'left' | 'center' | 'right' | 'justify') => void
  listStyle: 'none' | 'bullet' | 'numbered'
  onChangeListStyle: (ls: 'none' | 'bullet' | 'numbered') => void
}

const TOOLS: Array<{ id: NativeEditorToolMode; label: string; title: string }> = [
  { id: 'select', label: 'Select', title: 'Select, move, resize, or multi-select objects' },
  { id: 'paragraph', label: 'Edit Text', title: 'Click any native paragraph to edit and reflow' },
  { id: 'textbox', label: 'Text Box', title: 'Click or drag to insert an editable text box' },
  { id: 'rectangle', label: 'Rect', title: 'Drag or click to insert a vector rectangle' },
  { id: 'circle', label: 'Circle', title: 'Drag or click to insert a circle or ellipse' },
  { id: 'line', label: 'Line', title: 'Drag or click to insert a vector line' }
]

export function NativeEditorToolbar(props: NativeEditorToolbarProps): React.JSX.Element {
  const {
    tool,
    onSelectTool,
    onPickImage,
    viewMode,
    onChangeViewMode,
    hasPreview,
    canUndo,
    canRedo,
    onUndo,
    onRedo,
    zoom,
    onZoomChange,
    onFitZoom,
    selectedIds,
    onAlignObjects,
    onDistributeObjects,
    onReorderObject,
    onDuplicateSelected,
    onDeleteSelected,
    hasOperations,
    isPreviewCurrent,
    evidenceAcknowledgment,
    busy,
    previewBusy,
    saveBusy,
    onPreview,
    onCancelPreview,
    onSaveCopy,
    onApplyToDocument,
    fontFamily,
    onChangeFontFamily,
    fontSizePt,
    onChangeFontSizePt,
    bold,
    onToggleBold,
    italic,
    onToggleItalic,
    underline,
    onToggleUnderline,
    strikethrough,
    onToggleStrikethrough,
    colorHex,
    onChangeColorHex,
    alignment,
    onChangeAlignment,
    listStyle,
    onChangeListStyle
  } = props

  const [fontSizeInput, setFontSizeInput] = React.useState(String(fontSizePt))
  React.useEffect(() => {
    setFontSizeInput(String(fontSizePt))
  }, [fontSizePt])

  return (
    <div className="ne-toolbar" role="toolbar" aria-label="PDF editing tools">
      <div className="ne-toolbar-row">
        <div className="ne-tool-group" role="group" aria-label="Editing tools">
          {TOOLS.map((t) => (
            <button
              key={t.id}
              type="button"
              className={`ne-tool-btn${tool === t.id ? ' active' : ''}`}
              aria-pressed={tool === t.id}
              title={t.title}
              onClick={() => onSelectTool(t.id)}
            >
              {t.label}
            </button>
          ))}
          <button
            type="button"
            className={`ne-tool-btn${tool === 'image' ? ' active' : ''}`}
            aria-pressed={tool === 'image'}
            title="Choose a PNG or JPEG image to place on the page"
            onClick={onPickImage}
          >
            Image…
          </button>
        </div>

        <div className="ne-tool-group" role="group" aria-label="Undo and redo">
          <button type="button" className="ne-tool-btn" disabled={!canUndo || busy} onClick={onUndo} title={`Undo (${MOD}Z)`}>
            Undo
          </button>
          <button type="button" className="ne-tool-btn" disabled={!canRedo || busy} onClick={onRedo} title={`Redo (${MOD}${SHIFT}Z)`}>
            Redo
          </button>
        </div>

        <div className="ne-tool-group" role="group" aria-label="Zoom controls">
          <button
            type="button"
            className="ne-tool-btn"
            aria-label="Zoom out"
            onClick={() => onZoomChange(Math.max(0.5, Number((zoom - 0.25).toFixed(2))))}
          >
            −
          </button>
          <span className="ne-zoom-label" aria-live="polite">{Math.round(zoom * 100)}%</span>
          <button
            type="button"
            className="ne-tool-btn"
            aria-label="Zoom in"
            onClick={() => onZoomChange(Math.min(3.0, Number((zoom + 0.25).toFixed(2))))}
          >
            +
          </button>
          <button type="button" className="ne-tool-btn" onClick={onFitZoom}>
            Fit
          </button>
        </div>

        <div className="ne-tool-group" role="group" aria-label="Comparison view">
          {(['edit', 'before', 'after', 'diff'] as NativeEditorViewMode[]).map((mode) => (
            <button
              key={mode}
              type="button"
              className={`ne-tool-btn${viewMode === mode ? ' active' : ''}`}
              aria-pressed={viewMode === mode}
              disabled={mode !== 'edit' && !hasPreview}
              onClick={() => onChangeViewMode(mode)}
            >
              {mode === 'edit' ? 'Edit' : mode === 'before' ? 'Before' : mode === 'after' ? 'After' : 'Diff'}
            </button>
          ))}
        </div>

        {evidenceAcknowledgment && (
          <label className="ne-tool-group">
            <input
              type="checkbox"
              checked={evidenceAcknowledgment.checked}
              disabled={busy}
              onChange={(event) => evidenceAcknowledgment.onChange(event.target.checked)}
            />
            I understand that affected evidence links must be re-verified.
          </label>
        )}

        <div className="ne-tool-group ne-actions-right">
          <button
            type="button"
            className="ne-btn-secondary"
            disabled={!hasOperations || busy}
            onClick={onPreview}
          >
            {previewBusy ? 'Previewing…' : saveBusy ? 'Saving…' : 'Preview Changes'}
          </button>
          {(previewBusy || (hasPreview && !saveBusy)) && onCancelPreview && (
            <button
              type="button"
              className="ne-tool-btn"
              onClick={onCancelPreview}
              title="Cancel active or current preview"
            >
              Cancel Preview
            </button>
          )}
          {onApplyToDocument ? <button
            type="button"
            className="ne-btn-primary"
            disabled={!hasOperations || evidenceAcknowledgment?.checked === false || busy}
            onClick={onApplyToDocument}
            title="Put these changes into the open document. You can undo them there."
          >
            {saveBusy ? 'Applying…' : 'Apply to document'}
          </button> : <button
            type="button"
            className="ne-btn-primary"
            disabled={!hasOperations || !isPreviewCurrent || evidenceAcknowledgment?.checked === false || busy}
            onClick={onSaveCopy}
            title={!isPreviewCurrent && hasOperations ? 'Preview current edits before saving a copy' : 'Save a new edited PDF copy'}
          >
            {saveBusy ? 'Saving…' : 'Save Copy…'}
          </button>}
        </div>
      </div>

      <div className="ne-toolbar-row ne-format-row">
        <div className="ne-tool-group" role="group" aria-label="Typography formatting">
          <select
            aria-label="Font family"
            className="ne-select"
            value={fontFamily}
            onChange={(e) => onChangeFontFamily(e.target.value as 'Liberation Sans' | 'Bitstream Vera Sans')}
          >
            <option value="Liberation Sans">Liberation Sans</option>
            <option value="Bitstream Vera Sans">Bitstream Vera Sans</option>
          </select>
          <input
            aria-label="Font size in points"
            type="number"
            min={6}
            max={144}
            step={1}
            className="ne-num-input"
            value={fontSizeInput}
            onChange={(e) => {
              const raw = e.target.value
              setFontSizeInput(raw)
              const parsed = Number(raw)
              if (Number.isFinite(parsed) && parsed >= 6 && parsed <= 144) {
                onChangeFontSizePt(parsed)
              }
            }}
            onBlur={() => {
              const parsed = Number(fontSizeInput)
              const clamped = Number.isFinite(parsed) ? Math.max(6, Math.min(144, parsed)) : 11
              setFontSizeInput(String(clamped))
              onChangeFontSizePt(clamped)
            }}
          />
          <button type="button" className={`ne-fmt-btn${bold ? ' active' : ''}`} aria-pressed={bold} onClick={onToggleBold} title="Bold">
            <strong>B</strong>
          </button>
          <button type="button" className={`ne-fmt-btn${italic ? ' active' : ''}`} aria-pressed={italic} onClick={onToggleItalic} title="Italic">
            <em>I</em>
          </button>
          <button type="button" className={`ne-fmt-btn${underline ? ' active' : ''}`} aria-pressed={underline} onClick={onToggleUnderline} title="Underline">
            <u>U</u>
          </button>
          <button type="button" className={`ne-fmt-btn${strikethrough ? ' active' : ''}`} aria-pressed={strikethrough} onClick={onToggleStrikethrough} title="Strikethrough">
            <s>S</s>
          </button>
          <input
            aria-label="Text or stroke color"
            type="color"
            className="ne-color-input"
            value={colorHex}
            onChange={(e) => onChangeColorHex(e.target.value)}
          />
          <select
            aria-label="Paragraph alignment"
            className="ne-select"
            value={alignment}
            onChange={(e) => onChangeAlignment(e.target.value as 'left' | 'center' | 'right' | 'justify')}
          >
            <option value="left">Align Left</option>
            <option value="center">Center</option>
            <option value="right">Align Right</option>
            <option value="justify">Justify</option>
          </select>
          <select
            aria-label="List style"
            className="ne-select"
            value={listStyle}
            onChange={(e) => onChangeListStyle(e.target.value as 'none' | 'bullet' | 'numbered')}
          >
            <option value="none">No List</option>
            <option value="bullet">Bulleted</option>
            <option value="numbered">Numbered</option>
          </select>
        </div>

        {selectedIds.length > 0 && (
          <div className="ne-tool-group" role="group" aria-label="Object arrangement">
            {selectedIds.length >= 2 && (
              <>
                <button type="button" className="ne-tool-btn" onClick={() => onAlignObjects('left')}>Align L</button>
                <button type="button" className="ne-tool-btn" onClick={() => onAlignObjects('center')}>Align C</button>
                <button type="button" className="ne-tool-btn" onClick={() => onAlignObjects('top')}>Align T</button>
              </>
            )}
            {selectedIds.length >= 3 && (
              <>
                <button type="button" className="ne-tool-btn" onClick={() => onDistributeObjects('horizontal')}>Dist H</button>
                <button type="button" className="ne-tool-btn" onClick={() => onDistributeObjects('vertical')}>Dist V</button>
              </>
            )}
            <button type="button" className="ne-tool-btn" disabled={busy} onClick={() => onReorderObject('bring_forward')}>Fwd</button>
            <button type="button" className="ne-tool-btn" disabled={busy} onClick={() => onReorderObject('send_backward')}>Back</button>
            <button type="button" className="ne-tool-btn" disabled={busy} onClick={onDuplicateSelected} title={`Duplicate (${MOD}D)`}>Dup</button>
            <button type="button" className="ne-tool-btn ne-danger-btn" disabled={busy} onClick={onDeleteSelected} title="Delete">Del</button>
          </div>
        )}
      </div>
    </div>
  )
}
