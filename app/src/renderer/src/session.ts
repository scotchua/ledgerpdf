/**
 * The binder session model — pure, serializable, no DOM or PDF dependencies
 * (so it can be verified headlessly: see app/scripts/verify-model.ts).
 *
 * Load-bearing design from the canonical spec: the session is JSON + untouched
 * source files. A PDF exists only at export. Every page carries a permanent id;
 * bookmarks (and later marks/tapes/links) reference page ids, so visible page
 * numbers are computed only at export and page moves carry everything along.
 */

/**
 * 2 — added agent attribution: provenance on annotations plus the journal.
 *
 * Bumped rather than added quietly. A build that predates attribution would
 * open a v2 session, ignore the journal, and drop it on the next save —
 * silently destroying an audit trail. The version guard makes such a build
 * refuse to open the file instead, which is the right failure for a record.
 */
import { handoffSchema, type CompilationHandoff } from './handoff'
import { footingExceptionCoverSnapshot, footingExceptionsSchema, migrateLegacyFootingExceptions, recordFootingException, type FootingException } from './footing-exceptions'
import { z } from 'zod'
import type { BookmarkIndexPlan, IndexBookmark } from '../../shared/bookmark-index'
import type { RecipientPreviewBinder } from '../../shared/recipient-page-preview-desktop'
import {
  checkGraphicState, graphicDimensions, usedGraphicAssets, type GraphicAsset, type GraphicStamp
} from '../../shared/graphic-stamps'
import {
  cropError, cropFromMargins, evidenceFrame, isPageCrop, isWholePage, pageRectToEvidence, pageToTurned,
  sameCrop, turnedToPage, turnRect, visiblePart, whollyVisible, type CropMargins, type PageCrop
} from '../../shared/page-crop'
import { centerOnPage, noteLayout } from './mark-layout'
import {
  hasSectionSignoffs, sectionSignoffsSchema, SECTION_SIGNOFF_SESSION_VERSION, type SectionSignoff
} from './section-signoff-record'

// v8 preserves figure destinations and independent footing exceptions.
// v9 adds graphic artwork; v10 protects the saved calculator register;
// v12 preserves exact connector endpoint identities across saved copies;
// v13 records an independently linked printed stated-total occurrence;
// v14 records a reviewer's Resolve/Waive decision (or an agent proposal) on a
// footing finding. An older reader must refuse it rather than drop the decision.
// v15 records human preparer and reviewer sign-offs on workpaper sections.
// v16 records a cropped page. Marks on it are stored in the cropped page's
// space, so an older reader would draw every one of them in the wrong place.
export const SESSION_FORMAT_VERSION = 16
const CROP_SESSION_VERSION = 16
const DISPOSITION_SESSION_VERSION = 14
const STATED_SOURCE_SESSION_VERSION = 13
const PAIRED_CONNECTOR_SESSION_VERSION = 12
const MEMORY_SESSION_VERSION = 10
const DETACHED_FINDING_SESSION_VERSION = 11
const GRAPHIC_SESSION_VERSION = 9
const TEXT_SESSION_VERSION = 8

// ------------------------------------------------------------------- types

/**
 * How a viewer frames a bookmark's page (PDF destination type + operands).
 * The page itself is not part of it: it is resolved from the page id at export.
 * `null` operands leave that axis unchanged (XYZ, FitH, FitV and the B variants).
 */
export type OutlineViewMode = 'XYZ' | 'Fit' | 'FitB' | 'FitH' | 'FitV' | 'FitBH' | 'FitBV' | 'FitR'
export interface OutlineView {
  mode: OutlineViewMode
  args: Array<number | null>
}

const OUTLINE_VIEW_ARGS: Record<OutlineViewMode, number> = {
  Fit: 0, FitB: 0, FitH: 1, FitV: 1, FitBH: 1, FitBV: 1, XYZ: 3, FitR: 4
}

/** The same rules the engine applies; anything else falls back to a page-level Fit. */
function normalizeOutlineView(raw: unknown): OutlineView | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const { mode, args } = raw as { mode?: unknown; args?: unknown }
  if (typeof mode !== 'string' || !Object.prototype.hasOwnProperty.call(OUTLINE_VIEW_ARGS, mode)) {
    return undefined
  }
  if (!Array.isArray(args) || args.length !== OUTLINE_VIEW_ARGS[mode as OutlineViewMode]) return undefined
  if (args.some((a) => a !== null && (typeof a !== 'number' || !Number.isFinite(a)))) return undefined
  const n = args as Array<number | null>
  if (mode === 'FitR' && (n.some((a) => a === null) || n[0]! >= n[2]! || n[1]! >= n[3]!)) return undefined
  const zoom = n[2]
  if (mode === 'XYZ' && zoom !== null && zoom !== undefined && zoom < 0) return undefined
  return { mode: mode as OutlineViewMode, args: [...n] }
}

export interface OutlineNode {
  title: string
  /** 0-based page index within the source document, or null if unresolved. */
  destPage: number | null
  /** Native view on that page. Absent means a whole-page Fit. */
  dest?: OutlineView
  children: OutlineNode[]
}

/**
 * What kind of file a source is. An image becomes one Letter page at export —
 * the engine's images.py owns that — but it renders differently in the app, so
 * the distinction has to survive save/reopen.
 */
export type SourceKind = 'pdf' | 'image' | 'sheet' | 'document'

export interface SourceFingerprint {
  sha256: string
  size: number
  mtime_ns: number
}

export interface SourceDoc {
  id: string
  path: string
  name: string
  nPages: number
  kind: SourceKind
  /** Identity of the exact bytes reviewed; verified again before export. */
  fingerprint?: SourceFingerprint
  /**
   * The SHA-256 of every file this one replaced, oldest first, when the open
   * document was edited. Recovery uses it to find the version it started from.
   */
  editedFrom?: string[]
  /** The source's own bookmark tree, to nest under its file-level bookmark. */
  outline: OutlineNode[]
}

export interface BinderPage {
  id: string
  /** Exact native logical label from the imported PDF, anchored to this page ID. */
  sourceLabel?: string
  /** Original input bytes and ordinal, retained when an editable PDF becomes its own source. */
  evidenceOrigin?: {
    fingerprint: string
    sourceIndex: number
    /**
     * The part of that original page this page's file shows, when a crop was
     * saved into it. Fractions of the original, turned as the file shows it.
     */
    kept?: PageCrop
  }
  source: string
  /** 0-based index in the source document. Never changes. */
  index: number
  /** User's rotation DELTA in degrees on top of the page's own /Rotate. */
  rotate: number
  /**
   * The kept rectangle, as fractions of the page as its source displays it,
   * before the user's `rotate`. Absent means the whole page. See page-crop.ts.
   */
  crop?: PageCrop
  /**
   * Displayed size in points WITH the page's own /Rotate already applied, but
   * not the user's delta or crop. Recorded at import so the continuous scroller can lay
   * out 62 page slots without rendering them first — windowed rendering needs
   * to know how tall a page is before it decides not to draw it.
   */
  w?: number
  h?: number
}

/** Displayed size of a binder page, including the user's rotation delta and crop. */
export function pageSize(p: BinderPage): { w: number; h: number } {
  const w = (p.w ?? 612) * (p.crop ? p.crop[2] - p.crop[0] : 1)
  const h = (p.h ?? 792) * (p.crop ? p.crop[3] - p.crop[1] : 1)
  const quarter = (((p.rotate % 360) + 360) % 360) % 180 !== 0
  return quarter ? { w: h, h: w } : { w, h }
}

/**
 * A bookmark the user created (as opposed to one imported from a source PDF's
 * own outline). Anchored to a page id, so it moves with its page.
 */
/**
 * Who made a change. Absent means a person: everything written before
 * attribution shipped was, and saying so implicitly keeps files small.
 */
export type Actor = 'human' | 'agent'

/**
 * Attribution carried by anything an agent creates.
 *
 * A workpaper is evidence. "The AI changed something and I cannot tell what"
 * is the first thing that fails a file review, so every artifact an agent
 * produces names itself and names the run it belongs to.
 */
export interface Provenance {
  by?: Actor
  /** Groups one agent session's work, so it can be reviewed or undone as a batch. */
  run?: string
}

/**
 * Exact bytes written by an agent export.
 *
 * This is evidence, not permission supplied by the caller. `binder_export`
 * may replace an existing file only when its canonical path and current
 * SHA-256 both match one of these records in this binder's journal.
 */
export interface JournalArtifact {
  kind: 'binder_export'
  path: string
  sha256: string
}

/**
 * One recorded action. The journal answers "what did the AI do to this file",
 * in order, in the reviewer's language.
 *
 * Deliberately records AGENT actions only. Journaling every human keystroke
 * would turn an engagement record into an input log without answering the
 * question anyone actually asks of it.
 */
export interface JournalEntry {
  id: string
  /** ISO timestamp. */
  at: string
  by: Actor
  run?: string
  /** Machine-readable, e.g. 'place_mark'. */
  action: string
  /** Human-readable, e.g. 'Ticked 84,200.00 on pg_7'. */
  what: string
  /**
   * Set when reverting the run cannot undo this. Reordering, rotation and
   * deletion change the binder itself rather than adding something removable,
   * so revert reports them instead of pretending.
   */
  structural?: boolean
  /**
   * How to reverse a structural change, when that can be done without a
   * snapshot. An order change is reversed only if the page order is still
   * exactly what the change left; a rotation is reversed by the opposite turn;
   * a crop only while each page still has the crop the change left.
   */
  undo?: StructuralUndo
  /** On a `revert_run` entry: the run it reverted. See `retiredEntryIds`. */
  reverted?: string
  /** On a `revert_run` entry: the ids of the structural entries it reversed. */
  reversed?: string[]
  /** Present for a file-producing action whose exact bytes matter later. */
  artifact?: JournalArtifact
}

export type StructuralUndo =
  | { kind: 'order'; before: string[]; after: string[] }
  | { kind: 'rotate'; pageIds: string[]; degrees: number }
  | { kind: 'crop'; pages: Array<{ id: string; before: PageCrop | null; after: PageCrop | null }> }

export interface UserBookmark extends Provenance {
  id: string
  page: string
  title: string
  /** Nesting level in the exported outline. 0 = top level. */
  depth: number
  /** A top-level divider wrapping following document bookmarks until the next divider. */
  section?: boolean
}

/** The review-mark palette. Colors and glyphs are defined by the engine. */
/**
 * 'note' is a review comment, not a verdict. A tick means agreed and a cross
 * means it does not — an agent flagging something to look at had neither, and
 * hanging the question off a tick puts an "agreed" glyph on the very thing it
 * is questioning.
 */
export type MarkKind = 'tick' | 'cross' | 'text' | 'note' | 'conn' | 'date' | 'graphic'

const MARK_KINDS: readonly MarkKind[] = ['tick', 'cross', 'text', 'note', 'conn', 'date', 'graphic']

/**
 * Mark glyphs and colours. These mirror engine appearance.MARK_COLORS: they are
 * annotation CONTENT — they must look the same on screen and in the exported
 * PDF — not UI theme, which is why they live in the model beside the shape
 * colours rather than in a component.
 */
export const MARK_GLYPH: Record<MarkKind, string> = {
  tick: '✓',
  cross: '✕',
  text: '',
  // A universal symbol, per the project's glyph rule — this one needs no word.
  note: '✎',
  // Drawn as a ring around its label, so the glyph is the label itself.
  conn: '',
  // Drawn from the stored calendar date, not from a symbolic glyph.
  date: '',
  graphic: ''
}

export const MARK_COLOR: Record<MarkKind, string> = {
  tick: 'rgb(33,140,33)',
  cross: 'rgb(184,38,38)',
  text: 'rgb(26,84,153)',
  // Amber: asks for attention without asserting a fault the way the cross does.
  // Must match engine appearance.MARK_COLORS['note'] — annotation content, not
  // UI theme.
  note: 'rgb(199,130,26)',
  // Violet, deliberately outside the green/red/blue the judgment marks use. A
  // connector asserts NOTHING about the figure — it says "this is the same
  // number as that one over there" — so it must not read as an agreed or a
  // disagreed. Must match engine appearance.MARK_COLORS['conn'].
  conn: 'rgb(112,58,148)',
  // Same content family as lettered stamps: factual blue, not a judgment.
  date: 'rgb(26,84,153)',
  graphic: 'currentColor'
}

/** Calendar date as seen on the machine where the mark was placed. */
export function localCalendarDate(now = new Date()): string {
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

export function formatCalendarDate(value: unknown): string {
  if (typeof value !== 'string') return ''
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!match) return ''
  const [, yearText, monthText, dayText] = match
  const year = Number(yearText)
  const month = Number(monthText)
  const day = Number(dayText)
  const check = new Date(Date.UTC(year, month - 1, day))
  if (
    check.getUTCFullYear() !== year ||
    check.getUTCMonth() !== month - 1 ||
    check.getUTCDate() !== day
  ) {
    return ''
  }
  return `${month}/${day}/${year}`
}

export function dateMarkText(mark: Pick<Mark, 'date'>): string {
  return formatCalendarDate(mark.date) || '?'
}

// Mirrored by appearance.py text_mark_size and checked in verify:model.
export const TEXT_MARK_FONT_RATIO = 0.5
export const TEXT_MARK_PAD = 4
export const TEXT_MARK_CHAR_RATIO = 0.556

export function textMarkSize(text: string, size: number): { width: number; height: number } {
  const font = size * TEXT_MARK_FONT_RATIO
  return {
    width: Math.max(text.length, 1) * font * TEXT_MARK_CHAR_RATIO + 2 * TEXT_MARK_PAD,
    height: font + 2 * TEXT_MARK_PAD
  }
}

const XML_ESCAPE: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&apos;'
}

/**
 * A CSS cursor drawn as the mark itself, so an armed stamp is visible at the
 * point of aim rather than only in the toolbar.
 *
 * Point-placed marks only. A rectangle or an ellipse is DRAGGED OUT, so its
 * cursor should be a crosshair showing the corner you are starting from — a
 * glyph there would sit where nothing is about to appear.
 *
 * The hotspot is the image centre because a mark is centred on the click.
 * 32×32 is deliberate: macOS silently ignores larger cursors.
 */
export function markCursor(kind: MarkKind, text = ''): string {
  const glyph =
    (kind === 'date'
      ? formatCalendarDate(localCalendarDate())
      : kind === 'text' || kind === 'conn'
        ? text
        : MARK_GLYPH[kind]) || '?'
  const safe = glyph.replace(/[&<>"']/g, (c) => XML_ESCAPE[c])
  // Shrink lettered stamps so longer ones ("A/R", initials) still fit the box.
  // A connector's ring is fixed, so its label shrinks harder to stay inside it.
  const size =
    kind === 'text' || kind === 'date'
      ? Math.max(9, Math.min(20, 34 / Math.max(1, glyph.length)))
      : kind === 'conn'
        ? Math.max(8, Math.min(15, 26 / Math.max(1, glyph.length)))
        : 23
  // The connector's ring, drawn under the label. Showing the NEXT label at the
  // point of aim is the whole reason auto-advance is usable — otherwise you
  // find out which number you placed after you have placed it.
  const ring =
    kind === 'conn'
      ? `<circle cx="16" cy="16" r="10" fill="#ffffff" fill-opacity="0.85" ` +
        `stroke="${MARK_COLOR.conn}" stroke-width="1.8" />`
      : ''
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">` +
    ring +
    `<text x="16" y="16" text-anchor="middle" dominant-baseline="central" ` +
    `font-family="-apple-system,Segoe UI,sans-serif" font-weight="700" font-size="${size}" ` +
    // A white halo keeps the glyph readable over dark scans as well as white
    // paper; paint-order draws the stroke behind the fill. The connector paints
    // its own ring instead — a halo would eat the ring it sits inside.
    (kind === 'conn'
      ? `fill="${MARK_COLOR[kind]}">`
      : `paint-order="stroke" stroke="#ffffff" stroke-width="3" fill="${MARK_COLOR[kind]}">`) +
    `${safe}</text></svg>`
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}") 16 16, crosshair`
}

/**
 * Drawn annotations — dragged, not stamped. A mark is placed at a point and has
 * a fixed size; these take their geometry from two corners.
 */
export type ShapeKind = 'rect' | 'ellipse' | 'line' | 'arrow' | 'highlight' | 'textbox'

/** Must match engine shapes.SHAPE_COLORS — these are content, not UI theme. */
export const SHAPE_COLORS: Record<string, string> = {
  red: 'rgb(184,38,38)',
  green: 'rgb(33,140,33)',
  blue: 'rgb(26,84,153)',
  black: 'rgb(31,31,36)',
  orange: 'rgb(217,115,26)',
  grey: 'rgb(122,121,116)'
}
export const SHAPE_COLOR_NAMES = ['red', 'green', 'blue', 'black', 'orange', 'grey'] as const
export type ShapeColor = (typeof SHAPE_COLOR_NAMES)[number]

export const SHAPE_WIDTH_DEFAULT = 1.5
export const SHAPE_WIDTH_MIN = 0.5
export const SHAPE_WIDTH_MAX = 8

/** Highlighter appearance, mirrored from engine shapes.py for the preview. */
export const HIGHLIGHT_FILL = 'rgba(255,235,59,0.4)'

export interface Shape extends Provenance {
  id: string
  page: string
  kind: ShapeKind
  /** The two dragged corners, normalized to the page as displayed. */
  nx: number
  ny: number
  nx2: number
  ny2: number
  color: ShapeColor
  /** Stroke width in points. */
  width: number
  /** For kind 'textbox'. */
  text?: string
  author?: string
  note?: string
  created?: string
}

/**
 * A page status: "Reviewed", "Open item", "N/A" — a small legend the firm
 * defines, applied a page at a time.
 *
 * Applying one does three things at once, each independently switchable:
 * stamps the page with initials and a timestamp, draws a colored page border,
 * and colors that page's bookmark. Together they turn a 62-page binder into a
 * coverage map you can read from the rail and the bookmark tree.
 */
export interface StatusDef {
  id: string
  label: string
  color: ShapeColor
}

export interface PageStatus {
  /** StatusDef id. */
  status: string
  /** The finding already represents this automatic Open stamp in the queue. */
  footingExceptionId?: string
  /** Who set it, and when — the same review record marks and tapes carry. */
  by?: string
  at?: string
  /**
   * Set when an AGENT set the status. A "Reviewed / CB" stamp the person never
   * applied is a signature on work they did not do — the exported stamp and
   * its Acrobat author read "CB (AI)" when this is present, exactly like an
   * agent-placed mark.
   */
  agent?: boolean
  run?: string
}

/** Which parts of a status get drawn. Mirrors PDFlyer's Set Status dialog. */
export interface StatusParts {
  stamp: boolean
  border: boolean
  bookmark: boolean
  /** Which corner the stamp sits in, so it can dodge page content. */
  corner: 'tl' | 'tr' | 'bl' | 'br'
  borderWidth: number
}

export const DEFAULT_STATUS_PARTS: StatusParts = {
  stamp: true,
  border: true,
  bookmark: true,
  corner: 'tr',
  borderWidth: 4
}

/**
 * Binder page numbering.
 *
 * Numbers follow BINDER ORDER, so they are computed at export from each page's
 * final position — never stored per page. Store them and the first reorder
 * leaves a binder numbered 1, 2, 5, 3, 4, which is worse than no numbers at
 * all because it looks authoritative.
 */
export type NumberStyle = 'number' | 'pageOfTotal' | 'bates'

export interface Numbering {
  enabled: boolean
  style: NumberStyle
  /** Bates prefix, e.g. "WP-". */
  prefix: string
  /** Number given to the first page. */
  start: number
  /** Zero-padding for Bates, e.g. 6 -> WP-000014. */
  digits: number
  corner: 'tl' | 'tr' | 'bl' | 'br'
  /** Point size of the printed number. */
  size: number
}

export const DEFAULT_NUMBERING: Numbering = {
  enabled: false,
  style: 'number',
  prefix: 'WP-',
  start: 1,
  digits: 4,
  corner: 'br',
  size: 9
}

/** What gets printed on page `index` (0-based) of a binder of `total`. */
export function formatPageNumber(index: number, total: number, cfg: Numbering): string {
  const n = cfg.start + index
  if (cfg.style === 'bates') {
    return `${cfg.prefix}${String(Math.max(0, n)).padStart(Math.max(1, cfg.digits), '0')}`
  }
  if (cfg.style === 'pageOfTotal') {
    return `Page ${n} of ${cfg.start + total - 1}`
  }
  return String(n)
}

export function numbering(session: Session): Numbering {
  return { ...DEFAULT_NUMBERING, ...(session.numbering ?? {}) }
}

/** Logical label shown by PDF viewers for this final binder position. */
export function formatBinderPageLabel(session: Session, index: number): string {
  const config = numbering(session)
  if (config.enabled) return formatPageNumber(index, session.pages.length, config)
  return session.pages[index]?.sourceLabel ?? String(index + 1)
}

/** Where the number sits, normalized to the page as displayed. */
export function numberAnchor(corner: Numbering['corner']): { nx: number; ny: number } {
  const inset = 0.055
  return {
    nx: corner === 'tl' || corner === 'bl' ? inset : 1 - inset,
    ny: corner === 'tl' || corner === 'tr' ? inset : 1 - inset
  }
}

export const DEFAULT_STATUS_DEFS: StatusDef[] = [
  { id: 'reviewed', label: 'Reviewed', color: 'green' },
  { id: 'open', label: 'Open item', color: 'red' },
  { id: 'na', label: 'N/A', color: 'grey' }
]

/** What the toolbar can arm: a mark to stamp, a tape, or a shape to drag out. */
export type ToolKind = MarkKind | 'tape' | ShapeKind

/** Tools that are drawn by dragging rather than placed with one click. */
export const DRAG_TOOLS: readonly ShapeKind[] = [
  'rect',
  'ellipse',
  'line',
  'arrow',
  'highlight',
  'textbox'
]

export function isShapeKind(k: ToolKind): k is ShapeKind {
  return (DRAG_TOOLS as readonly string[]).includes(k)
}

/**
 * A review mark placed on a page. Coordinates are normalized against the page
 * as DISPLAYED (CropBox-relative, rotation applied), with nx left→right and
 * ny top→bottom — exactly what a click on the rendered canvas gives, and
 * exactly what the engine's geometry module consumes.
 */
export interface Mark extends Provenance {
  assetId?: string
  meaning?: string
  id: string
  page: string
  kind: MarkKind
  nx: number
  ny: number
  /** Displayed size in points. */
  size: number
  /** For kind 'text' — the letters, e.g. "F", "T", or reviewer initials. */
  text?: string
  /** For kind 'date' — local calendar date at placement, YYYY-MM-DD. */
  date?: string
  author?: string
  note?: string
  /**
   * Page this mark's note refers to. The PRINTED page number is rendered from
   * it at export time, never stored — a stored number is right when it is
   * written and wrong after the next reorder. Paired with a `Link` for the
   * clickable half; this is the half that survives being printed.
   */
  refTarget?: string
  /** Reciprocal stable mark ID for a confirmed new connector pair. */
  peerMarkId?: string
  /** ISO timestamp — part of the review record. */
  created?: string
}

/**
 * A cross-reference from a spot on one page to another page.
 *
 * BOTH ENDS ARE PAGE IDS, never positions. That is the whole point: a tie
 * reference used to be written as prose — "ties to p.4" — with the position
 * resolved at tie time, so reordering the binder left it pointing confidently
 * at the wrong page. A link is the same kind of object a bookmark is, and
 * survives reorder for the same reason.
 *
 * The engine turns these into real PDF `/Link` annotations (binder.py step 4),
 * so they are clickable in Acrobat, Edge, Chrome and Preview — and the printed
 * page number that goes with them is resolved at EXPORT, via `Mark.refTarget`,
 * so paper and screen agree with the binder as it actually shipped.
 */
export interface Link extends Provenance {
  id: string
  /** Page carrying the clickable region. */
  page: string
  /** Page it jumps to. */
  target: string
  /** Clickable rect in visual coords: [nx0, ny0, nx1, ny1]. */
  rect: [number, number, number, number]
  /** New connector links derive both endpoints from current mark positions. */
  connectorFromMarkId?: string
  connectorToMarkId?: string
  /** What the reference is about — for the journal and the inventory. */
  label?: string
  created?: string
}

export const MARK_SIZE_DEFAULT = 24
export const MARK_SIZE_MIN = 10
export const MARK_SIZE_MAX = 72

/**
 * Custom stamps are short by design — they sit on a workpaper next to a number,
 * not in a margin note. Anything longer belongs in the mark's note.
 */
export const STAMP_MAX_LEN = 8

/**
 * A calculator tape: the numbers a preparer added up, kept next to the total
 * they support.
 *
 * The whole point is the audit trail. A total on a workpaper with no tape is an
 * assertion; a total with its addends is evidence. So the entries are stored
 * structurally — not as the rendered text — and travel into the exported PDF as
 * /WPT_Data, which is the seam a future tie-out layer reads.
 */
/** What an adding machine actually records per line: a figure and the key. */
export type TapeOp = '+' | '-' | '×' | '÷'

export const TAPE_OPS: readonly TapeOp[] = ['+', '-', '×', '÷']

const fraction = z.number().min(0).max(1)
const tapeSourceSchema = z.object({
  page: z.string().min(1),
  rect: z.tuple([fraction, fraction, fraction, fraction]).refine(([l, t, r, b]) => l < r && t < b),
  text: z.string().min(1),
  context: z.string().optional(),
  sourceIndex: z.number().int().nonnegative(),
  fingerprint: z.string().regex(/^[a-f0-9]{64}$/)
})
export type TapeSource = z.infer<typeof tapeSourceSchema>

/**
 * A tape source's rectangle on the original page, so copies of one page with
 * different crops can be compared. Unchanged for a page that was never cropped.
 */
export function evidenceRect(pages: readonly BinderPage[], source: TapeSource): number[] {
  const page = pages.find((candidate) => candidate.id === source.page)
  return page && (page.crop || page.evidenceOrigin?.kept) ? pageRectToEvidence(source.rect, page) : source.rect
}

/** Search rounds rotated bounds to five decimals. Keep distinct printed rows separate. */
export function samePrintedOccurrence(
  first: TapeSource | undefined, second: TapeSource, pages: readonly BinderPage[]
): boolean {
  if (!first || first.sourceIndex !== second.sourceIndex || first.fingerprint !== second.fingerprint) return false
  return sameEvidenceRect({ ...first, rect: evidenceRect(pages, first) }, { ...second, rect: evidenceRect(pages, second) })
}

type EvidenceBox = { page: string; text: string; rect: number[] }

/** The comparison itself, for two boxes already on the original page. */
export function sameEvidenceRect(first: EvidenceBox, second: EvidenceBox): boolean {
  const matches = (box: number[], tolerance: number) =>
    box.every((edge, i) => Math.abs(edge - second.rect[i]) < tolerance)
  // Within one binder page, direct source identity stays strict even if a
  // second text object happens to occupy the same visual rectangle.
  if (first.page === second.page) return matches(first.rect, 0.00001)
  if (first.text !== second.text) return false
  // The same original source page can be imported as another binder page at
  // any quarter-turn, including no turn. Five-decimal bounds on each copy can
  // differ slightly beyond 1e-5 after transforms and independent rounding.
  // 2e-5 is about 0.012 pt on Letter paper, far below a separate printed row.
  const [x0, y0, x1, y1] = first.rect
  return matches(first.rect, 0.00002) ||
    matches([1 - y1, x0, 1 - y0, x1], 0.00002) ||
    matches([1 - x1, 1 - y1, 1 - x0, 1 - y0], 0.00002) ||
    matches([y0, 1 - x1, y1, 1 - x0], 0.00002)
}

export function tapeSourceIdentity(session: Session, page: BinderPage):
{ fingerprint: string | undefined; sourceIndex: number; kept?: PageCrop } {
  // Set when a binder was reopened, or when its file was edited while open.
  if (page.evidenceOrigin) return page.evidenceOrigin
  if (page.source === BINDER_SOURCE_ID) {
    // A linked binder page without recorded origin cannot substantiate an old
    // source jump. Keep its source text, but omit the clickable destination.
    return { fingerprint: undefined, sourceIndex: page.index }
  }
  return {
    fingerprint: session.sources.find((src) => src.id === page.source)?.fingerprint?.sha256,
    sourceIndex: page.index
  }
}

/**
 * Put an edited version of one source file behind the pages that use it.
 *
 * Pages, marks, tapes and bookmarks stay as they are. A page whose content did
 * not change keeps the identity its linked figures were checked against. A page
 * in `changed` (0-based source pages) takes the new file's identity, so figures
 * linked on it are flagged until someone links them again.
 *
 * Throws when the new file is not the same set of pages.
 */
export function replaceSourceFile(
  session: Session, sourceId: string, probe: ProbeWire, changed: readonly number[]
): Session {
  const source = session.sources.find((candidate) => candidate.id === sourceId)
  const before = source?.fingerprint?.sha256
  const after = probe.fingerprint?.sha256
  if (!source || source.kind !== 'pdf' || !before || !after || before === after || probe.n_pages !== source.nPages) {
    throw new Error('The edited version does not match the open document.')
  }
  const touched = new Set(changed)
  return {
    ...session,
    sources: session.sources.map((entry) => entry.id !== sourceId ? entry : {
      ...entry, path: probe.path, fingerprint: probe.fingerprint!, editedFrom: [...(entry.editedFrom ?? []), before]
    }),
    pages: session.pages.map((page) => {
      if (page.source !== sourceId) return page
      const { evidenceOrigin: _old, ...rest } = page
      if (touched.has(page.index)) return { ...rest, evidenceOrigin: { fingerprint: after, sourceIndex: page.index } }
      const { fingerprint, sourceIndex, kept } = tapeSourceIdentity(session, page)
      return fingerprint
        ? { ...rest, evidenceOrigin: { fingerprint, sourceIndex, ...(kept ? { kept } : {}) } } : page
    })
  }
}

export interface DocumentFileReplacement {
  from: { path: string; sha256: string }
  probe: ProbeWire
  changed: readonly number[]
}

/**
 * Put new versions of one or more source files into `session` as a single step.
 *
 * By default (Edit PDF), every file's old version must still be in the document
 * or nothing changes. With `skipStale` true (OCR across several PDFs), files that
 * are stale or do not fit are skipped and the others are put in together; if none
 * is left, nothing changes.
 */
export function replaceDocumentFiles(
  session: Session,
  files: readonly DocumentFileReplacement[],
  options: { skipStale?: boolean } = {}
): { session: Session; applied: string[]; skipped: string[] } | { error: string } {
  const stale = 'The document changed while this was being prepared, so nothing was changed. Try again.'
  if (!files.length) return { error: stale }
  let next = session
  const applied: string[] = []
  const skipped: string[] = []
  for (const file of files) {
    const using = next.sources.filter((source) =>
      source.path === file.from.path && source.fingerprint?.sha256 === file.from.sha256)
    if (!using.length) {
      if (!options.skipStale) return { error: stale }
      skipped.push(file.probe.path)
      continue
    }
    try {
      next = using.reduce((so, source) => replaceSourceFile(so, source.id, file.probe, file.changed), next)
    } catch (error) {
      if (options.skipStale) {
        skipped.push(file.probe.path)
        continue
      }
      return { error: error instanceof Error && error.message ? error.message : stale }
    }
    applied.push(file.probe.path)
  }
  if (!applied.length) return { error: stale }
  return { session: next, applied, skipped }
}

/** Point every source that reads `from` at an identical file somewhere else. */
export function repointSourceFile(session: Session, from: string, sha256: string, to: string): Session {
  const reads = (source: SourceDoc): boolean => source.path === from && source.fingerprint?.sha256 === sha256
  return session.sources.some(reads)
    ? { ...session, sources: session.sources.map((source) => reads(source) ? { ...source, path: to } : source) }
    : session
}

/** Whether any of these sessions has a source that reads `file`. */
export function sessionsReadFile(file: string, ...sessions: readonly Session[]): boolean {
  return sessions.some((entry) => entry.sources.some((source) => source.path === file))
}

/** The SHA-256 of every file this document was made from, before or after it was saved and reopened. */
export function originalHashes(...sessions: Session[]): string[] {
  return [...new Set(sessions.flatMap((session) => [
    ...(Array.isArray(session.originals) ? session.originals : []),
    ...session.sources.flatMap((source) => [...(source.editedFrom ?? []), ...(source.fingerprint ? [source.fingerprint.sha256] : [])])
  ]))].filter(isSha256)
}

const isSha256 = (hash: unknown): hash is string => typeof hash === 'string' && /^[0-9a-f]{64}$/.test(hash)

/** Where those files were. A copy LedgerPDF made for itself is not one of them. */
export function originalPaths(...sessions: Session[]): string[] {
  return [...new Set(sessions.flatMap((session) => [
    ...(Array.isArray(session.originalPaths) ? session.originalPaths : []), ...session.sources.map((source) => source.path)
  ]))].filter(isOriginalPath)
}

const isOriginalPath = (file: unknown): file is string => typeof file === 'string' && file.length > 0 && file.length <= 4096 &&
  !/\.wpt-working\.pdf$/i.test(file)

/** What a saved file or an autosave has to remember about the files it was made from. */
export type Lineage = Pick<Session, 'originals' | 'originalPaths'>
export function lineage(...sessions: Session[]): Lineage {
  const originals = originalHashes(...sessions)
  const paths = originalPaths(...sessions)
  return { ...(originals.length ? { originals } : {}), ...(paths.length ? { originalPaths: paths } : {}) }
}

/** The pages (0-based) of one original file that are still in the document, edited or not. */
export function originalPagesKept(session: Session, sha256: string): number[] {
  const own = new Set(session.sources.filter((source) =>
    source.fingerprint?.sha256 === sha256 || source.editedFrom?.includes(sha256)).map((source) => source.id))
  return [...new Set(session.pages.filter((page) => own.has(page.source)).map((page) => page.index))].sort((a, b) => a - b)
}

export function tapeSourceAvailable(session: Session, source: TapeSource): boolean {
  if (!tapeSourceSchema.safeParse(source).success) return false
  const page = session.pages.find((candidate) => candidate.id === source.page)
  if (!page) return false
  const identity = tapeSourceIdentity(session, page)
  return !!identity.fingerprint && identity.fingerprint === source.fingerprint &&
    identity.sourceIndex === source.sourceIndex
}

/** One whole printed figure, with the exact sign/currency layouts the picker accepts. */
export function printedFigureCents(text: string): number | null {
  if (typeof text !== 'string') return null
  let magnitude = text
  let negative = false
  if (magnitude.startsWith('(') && magnitude.endsWith(')')) {
    magnitude = magnitude.slice(1, -1)
    negative = true
  } else if (/^[-−]/.test(magnitude)) {
    magnitude = magnitude.slice(1)
    negative = true
  } else if (magnitude.endsWith('-')) {
    magnitude = magnitude.slice(0, -1)
    negative = true
  } else if (/^[£€$][-−]/.test(magnitude)) {
    magnitude = magnitude.slice(0, 1) + magnitude.slice(2)
    negative = true
  }
  const match = /^[£€$]?((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+))(?:\.([0-9]{1,2}))?$/.exec(magnitude)
  // JavaScript's $ also matches before one final newline; a printed source
  // must match the entire extracted token, as Python fullmatch does.
  if (!match || match[0] !== magnitude) return null
  const whole = match[1].replace(/,/g, '').replace(/^0+/, '') || '0'
  // A safe cent value has at most 14 whole-dollar digits. Avoid turning an
  // arbitrarily long extracted token into a huge BigInt first.
  if (whole.length > 14) return null
  const cents = BigInt(whole) * 100n + BigInt((match[2] ?? '').padEnd(2, '0') || '0')
  if (cents > BigInt(Number.MAX_SAFE_INTEGER)) return null
  const amount = Number(cents)
  // Tape entries store a decimal value, so retain the picker's historical
  // requirement that converting cents to that value replays the same cents.
  if (Math.round(amount / 100 * 100) !== amount) return null
  return negative ? -amount : amount
}

/**
 * An amount a person or agent states for a printed figure. A figure printed as
 * "( 123.45 )" or "123.45 -" is read like its compact layout; every other shape
 * (a leading space, a gap inside the digits, a spaced leading minus) keeps the
 * exact picker grammar of printedFigureCents.
 */
export function statedPrintedFigureCents(text: string): number | null {
  if (typeof text !== 'string') return null
  const parenthesized = /^\([ \t]{0,4}([^\s()]+)[ \t]{0,4}\)$/.exec(text)
  if (parenthesized) return printedFigureCents(`(${parenthesized[1]})`)
  const trailing = /^([^\s()-]+)[ \t]{1,4}-$/.exec(text)
  if (trailing) return printedFigureCents(`${trailing[1]}-`)
  return printedFigureCents(text)
}

/** A saved stated total must use the same printed token and an unambiguous sign. */
export function statedSourceCents(source: TapeSource): number | null {
  if (!tapeSourceSchema.safeParse(source).success) return null
  const cents = printedFigureCents(source.text)
  return cents !== null && !Object.is(cents, -0) ? cents : null
}

function statedSourceError(session: Session, tape: Tape): string | undefined {
  const source = tape?.footing?.statedSource
  if (!source) return undefined
  if (!Array.isArray(tape.entries)) return 'The stated-total tape lines are damaged.'
  if (!tapeSourceSchema.safeParse(source).success ||
      statedSourceCents(source) !== tape.footing?.expectedCents) {
    return 'The stated-total source is damaged or does not equal the recorded signed total.'
  }
  if (tape.entries.some((entry) => entry && samePrintedOccurrence(entry.source, source, session.pages))) {
    return 'The stated total reuses a printed addend occurrence.'
  }
  return undefined
}

export interface TapeEntry {
  value: number
  op: TapeOp
  /** An immutable record of an agent-appended row. Absent on human and legacy rows. */
  addedBy?: 'agent'
  /** Optional per-line label — the "Note" column. */
  note?: string
  source?: TapeSource
}

export interface Tape extends Provenance {
  id: string
  page: string
  /** Center of the tape card, normalized against the page as displayed. */
  nx: number
  ny: number
  /** The lines, in the order they were keyed. */
  entries: TapeEntry[]
  footing?: { expectedCents: number; toleranceCents: number; requestId?: string; requestDigest?: string; statedSource?: TapeSource }
  /** Section number shown in the line labels ("2 - 1"). */
  section?: number
  /** Optional caption above the numbers, e.g. "Repairs & maintenance". */
  title?: string
  /**
   * Courier point size. Every other dimension — character advance, line
   * height, padding — follows from it, so one number scales the whole card and
   * the preview cannot end up a different shape from the export. Absent means
   * the default; a tape made before tapes could be resized stays exactly as it
   * was drawn.
   */
  size?: number
  author?: string
  created?: string
}

/**
 * Longest caption a tape will hold. The card is sized to its widest line, so
 * an uncapped title would let one caption drag the card across the figures it
 * is meant to sit beside.
 *
 * Enforcing it is not the whole job. It used to be a bare `maxLength`, which
 * stops accepting keystrokes and says nothing — a longer caption was silently
 * shortened and the preparer had no way to know the binder disagreed with what
 * they typed. TapeLayer now says when the cap is reached. If this number
 * changes, that notice reads from the same constant and follows it.
 */
export const TAPE_TITLE_MAX_LEN = 28
/** Mirrors engine appearance.TAPE_FONT_SIZE / TAPE_SIZE_MIN / TAPE_SIZE_MAX. */
export const TAPE_SIZE_DEFAULT = 9
export const TAPE_SIZE_MIN = 6
export const TAPE_SIZE_MAX = 18
export const TAPE_SIZE_STEP = 1

export interface Session {
  formatVersion: number
  sources: SourceDoc[]
  /** Final binder order. */
  pages: BinderPage[]
  /**
   * SHA-256 of every file this binder was made from. A saved binder reads its
   * pages from itself, so this is all that says a file beside it is an original.
   */
  originals?: string[]
  /** Where those files were, so that one another program has changed since is still recognized. */
  originalPaths?: string[]
  /** Monotonic id counter — keeps ids unique and stable across save/reopen. */
  seq: number
  /** User-renamed bookmarks, keyed by BookmarkNode.key. Absent = use the
   *  imported/derived title. */
  titles?: Record<string, string>
  /** Bookmarks the user added. Merged into the imported outline by page order. */
  bookmarks?: UserBookmark[]
  /**
   * Re-targeted bookmarks, keyed by BookmarkNode.key — the page-level twin of
   * `titles`. Only imported bookmarks need this: a user bookmark owns its page
   * outright, so re-assigning one just moves it.
   */
  bookmarkPages?: Record<string, string>
  /** Review marks (ticks, crosses, lettered stamps), anchored to page ids. */
  marks?: Mark[]
  graphicAssets?: Record<string, GraphicAsset>
  graphicStamps?: GraphicStamp[]
  /** Cross-page references, anchored to page ids at both ends. */
  links?: Link[]
  /** Reviewer initials, stamped as the author of new marks. */
  reviewer?: string
  /**
   * Reusable custom text stamps the user defined ("TB", "PY", "A/R", ...).
   * Every firm has its own tick-mark legend; the fixed palette can't cover it,
   * so the legend travels with the binder.
   */
  stamps?: string[]
  /**
   * What each tickmark MEANS in this binder — the legend a reader needs and a
   * peer reviewer asks for. Travels with the session, so a binder carries its
   * own key rather than depending on the firm's palette being installed
   * wherever it is opened next.
   */
  legend?: Legend
  /** Calculator tapes, anchored to page ids exactly as marks are. */
  tapes?: Tape[]
  /** Binder-wide 10-key register in exact safe cents. Absent means empty; zero is stored. */
  calculatorMemoryCents?: number
  footingExceptions?: FootingException[]
  /**
   * Human preparer and reviewer sign-offs on workpaper sections, oldest first.
   * Bound to page IDs and evidence identity, never to a bookmark key or title.
   * Independent of page status, marks, footing decisions and open findings.
   * Records are immutable; a changed section is shown as changed, never moved.
   */
  sectionSignoffs?: SectionSignoff[]
  /** Drawn annotations — rectangles, ellipses, lines, arrows, highlights, notes. */
  shapes?: Shape[]
  /** The firm's status legend. Absent = the built-in three. */
  statusDefs?: StatusDef[]
  /** Page id -> status. */
  statuses?: Record<string, PageStatus>
  /** Which parts of a status are drawn. */
  statusParts?: StatusParts
  /** Binder page numbering, applied at export. */
  numbering?: Numbering
  /**
   * What agents have done to this binder, oldest first. Part of the record —
   * it travels with the session and is never pruned automatically.
   */
  journal?: JournalEntry[]
  handoff?: CompilationHandoff
  /**
   * The run currently being recorded into. Set while an agent is working; new
   * artifacts are stamped with it. Absent means a person is at the keyboard.
   */
  activeRun?: string
  /**
   * The cover memo, if one was generated.
   *
   * `pages` is the binder's page order at the moment it was written. A printed
   * summary is a SNAPSHOT — reorder the binder afterwards and its page
   * references are wrong — so this is what lets the app say so rather than let
   * a reviewer follow a reference to the wrong page.
   */
  cover?: { path: string; narrative?: string; pages: string; filingDecisions?: string; footingExceptions?: string }
}

export interface BookmarkNode {
  /** Set when the target page carries a status and bookmark styling is on. */
  color?: ShapeColor
  bold?: boolean
  /**
   * Stable identity for user renames. Derived from where the bookmark comes
   * from, NOT from its position in the binder:
   *   `f:<sourceId>`             the file-level bookmark
   *   `o:<sourceId>:<0.1.2>`     a node in that source's imported outline
   * Reordering, rotating, or deleting pages never changes it, so a rename
   * sticks. The engine ignores this field on export.
   */
  key: string
  title: string
  page: string
  /** Native view carried from the imported destination. Absent means /Fit. */
  dest?: OutlineView
  children: BookmarkNode[]
}

export interface ExportSpec {
  bookmark_index_preview_id?: string
  graphicAssets?: Record<string, GraphicAsset>
  sources: Record<string, string>
  /** The editable session, stored inside the binder. Absent on a flattened copy. */
  session?: Session
  source_fingerprints?: Record<string, SourceFingerprint>
  pages: Array<{ id: string; source: string; index: number; rotate: number; crop?: PageCrop; label?: string }>
  bookmarks: BookmarkNode[]
  /** Engine-side annotation specs — review marks, tapes and shapes. */
  annotations: Array<Record<string, unknown>>
  /**
   * Internal links, a separate array because the engine builds them in its own
   * pass (binder.py step 4) against the final page order.
   */
  links?: Array<{ page: string; target_page: string; rect_n: number[]; target_point_n?: [number, number] }>
  /**
   * Burn our marks into the page content instead of writing them as
   * annotations. For a binder that leaves the building: nothing to drag off,
   * nothing a viewer can silently reposition. Omitted when false so an
   * ordinary export's spec is unchanged.
   */
  flatten?: boolean
  /** Attach PDF/UA-1 structural tagging in the engine (conformance pending independent veraPDF validation). */
  accessible?: boolean
  accessible_meta?: {
    title?: string
    lang?: string
    headings?: Array<Record<string, unknown>>
    tables?: Array<Record<string, unknown>>
    reading_order?: string[]
  }
  /**
   * Final engine-side destination assertion. MCP exports set one while holding
   * the path lease so a non-cooperating editor cannot change/create the file
   * during materialization and still be overwritten at commit.
   */
  output_guard?: { must_not_exist: true } | { sha256: string }
  output: string
}

/** Shape returned by the engine's `probe` command (snake_case wire format). */
export interface ProbeWire {
  path: string
  n_pages: number
  /** Absent for PDFs; "image" when the engine wrapped a picture into a page. */
  kind?: string
  pages: Array<{ index: number; rotate: number; mediabox: number[]; cropbox: number[] | null; source_label?: string }>
  /** Optional metadata issues do not stop page import. */
  warnings?: string[]
  outline: Array<{ title: string; dest_page: number | null; dest?: OutlineView; children: unknown[] }>
  image?: { pixels: number[]; lossless: boolean; reason: string }
  /**
   * Present when the source was a spreadsheet. `warnings` is how the engine
   * reports that it had to GUESS or gave up on something — a CSV whose encoding
   * had to be inferred, a sheet cut off at the row cap.
   *
   * The engine has always returned this and nothing ever read it: the field was
   * not declared here, so the one channel for "your spreadsheet did not import
   * exactly as written" ended at the process boundary. A warning nobody can see
   * is the same as no warning.
   */
  sheet?: {
    sheets: Array<{ name: string; rows: number; columns: number }>
    warnings: string[]
  }
  fingerprint?: SourceFingerprint
}

// --------------------------------------------------------------- construction

export function newSession(): Session {
  return { formatVersion: TEXT_SESSION_VERSION, sources: [], pages: [], seq: 0 }
}

/** Repair old counters using every live or historically retained generated ID. */
function sequenceHighWater(session: Partial<Session>): number {
  let maximum = Number.isSafeInteger(session.seq) && (session.seq ?? -1) >= 0 ? session.seq! : 0
  const see = (value: unknown): void => {
    if (typeof value !== 'string') return
    const match = /^(?:src|pg|mk|tp|sh|ln|bm|je|fx|run|so)_(\d+)$/.exec(value)
    if (!match) return
    const number = Number(match[1])
    if (Number.isSafeInteger(number)) maximum = Math.max(maximum, number)
  }
  for (const list of [session.sources, session.pages, session.marks, session.tapes,
    session.shapes, session.links, session.bookmarks, session.journal]) {
    if (!Array.isArray(list)) continue
    for (const item of list) {
      if (!item || typeof item !== 'object') continue
      see(item.id)
      if ('run' in item) see(item.run)
    }
  }
  for (const finding of session.footingExceptions ?? []) {
    see(finding.id)
    see(finding.page)
    see(finding.markId)
    see(finding.tapeId)
    see(finding.run)
    for (const followUp of finding.followUps ?? []) see(followUp.run)
    see(finding.disposition?.run)
    for (const proposal of finding.proposals ?? []) see(proposal.run)
  }
  if (Array.isArray(session.sectionSignoffs)) {
    for (const signoff of session.sectionSignoffs) {
      if (signoff && typeof signoff === 'object') see(signoff.id)
    }
  }
  see(session.activeRun)
  return maximum
}

/**
 * Scrub control characters out of text that came from a PDF.
 *
 * Real tax-software output is messy: a 62-page master file produced by one
 * package ended EVERY bookmark title with a NUL (U+0000) — presumably a
 * null-terminated string that got written verbatim. Invisible, but it defeats
 * any `$`-anchored matching, corrupts trimming, and has no business being
 * written back out into a binder. Legitimate typography (en-dashes, accents)
 * is preserved.
 */
export function sanitizeTitle(raw: string): string {
  return raw.replace(/[\u0000-\u001f\u007f-\u009f]/g, '').trim()
}

function normalizeOutline(nodes: ProbeWire['outline']): OutlineNode[] {
  return (nodes ?? []).map((n) => {
    const destPage = typeof n.dest_page === 'number' ? n.dest_page : null
    const dest = destPage === null ? undefined : normalizeOutlineView(n.dest)
    return {
      title: sanitizeTitle(String(n.title ?? '')) || 'Untitled',
      destPage,
      ...(dest ? { dest } : {}),
      children: normalizeOutline((n.children ?? []) as ProbeWire['outline'])
    }
  })
}

export function baseName(p: string): string {
  const parts = p.split(/[\\/]/)
  return parts[parts.length - 1] || p
}

/**
 * Append every page of a probed PDF to the end of the binder.
 * Importing the same file twice is allowed and yields a distinct source.
 */
export function addSource(session: Session, probe: ProbeWire): Session {
  let seq = sequenceHighWater(session)
  if (seq + probe.n_pages + 1 > Number.MAX_SAFE_INTEGER) {
    throw new Error('The binder has no remaining safe IDs for imported pages.')
  }
  const sourceId = `src_${++seq}`
  const source: SourceDoc = {
    id: sourceId,
    path: probe.path,
    name: baseName(probe.path),
    nPages: probe.n_pages,
    kind:
      probe.kind === 'image'
        ? 'image'
        : probe.kind === 'sheet'
          ? 'sheet'
          : probe.kind === 'document'
            ? 'document'
            : 'pdf',
    ...(probe.fingerprint ? { fingerprint: probe.fingerprint } : {}),
    outline: normalizeOutline(probe.outline)
  }
  const newPages: BinderPage[] = probe.pages.map((p) => {
    // CropBox is what viewers show; fall back to MediaBox when absent.
    const box = p.cropbox ?? p.mediabox
    const cw = Math.abs(box[2] - box[0])
    const ch = Math.abs(box[3] - box[1])
    const quarter = (((p.rotate % 360) + 360) % 360) % 180 !== 0
    return {
      id: `pg_${++seq}`,
      ...(p.source_label !== undefined ? { sourceLabel: p.source_label } : {}),
      source: sourceId,
      index: p.index,
      rotate: 0,
      w: quarter ? ch : cw,
      h: quarter ? cw : ch
    }
  })
  return {
    ...session,
    seq,
    sources: [...session.sources, source],
    pages: [...session.pages, ...newPages]
  }
}

/** The single source id a reopened binder uses. */
export const BINDER_SOURCE_ID = 'binder'

/** Stands in for the source of a page another program put into a saved binder. */
const FOREIGN_SOURCE_ID = 'not-from-this-binder'

/**
 * Line a saved session up with a file whose pages another program replaced.
 *
 * `pageIds` names, for each page of the file, the saved page it still is, or
 * null. A page that cannot be told gets a new id, so nothing placed on the old
 * sheet appears on it, and the known pages keep their own marks. A file with
 * more or fewer pages is left for rebindToBinder to refuse.
 */
export function keepKnownPages(
  session: Session,
  pageIds?: ReadonlyArray<string | null>
): { session: Session; replaced: number } {
  if (!pageIds || pageIds.length !== session.pages.length) return { session, replaced: 0 }
  const saved = new Map(session.pages.map((page) => [page.id, page]))
  const known = new Set(pageIds)
  const kept = deletePages(session, session.pages.filter((page) => !known.has(page.id)).map((page) => page.id))
  let seq = sequenceHighWater(session)
  const pages = pageIds.map((id, index): BinderPage => (id === null ? undefined : saved.get(id)) ??
    { id: `pg_${++seq}`, source: FOREIGN_SOURCE_ID, index, rotate: 0, w: 612, h: 792 })
  return { session: { ...kept, seq, pages }, replaced: pages.filter((page) => page.source === FOREIGN_SOURCE_ID).length }
}

export function replacedPagesMessage(replaced: number): string {
  return `another program replaced ${replaced === 1 ? 'a page' : `${replaced} pages`} in this binder. ` +
    'Marks and tapes on the old pages are not shown. The file still has them until you Save, so use Save As to keep both.'
}

/**
 * Re-point a session recovered from a binder at the binder's own pages.
 *
 * This is what makes the file self-contained. The session that was embedded
 * still lists the original PDFs it was assembled from, but those are now
 * *provenance* — a record of where each page came from — not something the app
 * needs on disk to open the file. Moving a binder to another machine, or
 * archiving the originals, must not stop it opening.
 *
 * The mapping is direct because export wrote the pages in binder order: binder
 * page N is `session.pages[N]`. Page ids are preserved, so every mark, tape,
 * shape and status stays attached to the page it was placed on.
 *
 * Rotation resets to zero: the user's rotation was applied to the page when the
 * binder was written, so the page in the file is already the right way up.
 * Carrying the old delta forward would rotate it a second time.
 *
 * A crop stays removable: the working copy shows those pages whole again
 * (`uncroppedPages`, 0-based), so the crop is only turned with its page. A page
 * that could not be made whole keeps the crop for good; `evidenceOrigin.kept`
 * remembers which part of the original is left, so a printed figure is still
 * recognized as itself.
 *
 * Bookmarks come from the binder's own outline (`probe.outline`), which export
 * wrote with the final titles already in place. The rename and re-target
 * overrides are therefore dropped: they are keyed to source documents that this
 * session no longer has, and re-applying them would rename things twice.
 */
export function rebindToBinder(
  session: Session,
  probe: ProbeWire,
  workingPath: string,
  binderName: string,
  changedEvidencePageIds: string[] = [],
  uncroppedPages: readonly number[] = []
): { session: Session; error?: string } {
  if (probe.n_pages !== session.pages.length) {
    return {
      session,
      error:
        `this binder has ${probe.n_pages} pages but its saved session describes ` +
        `${session.pages.length} — it was changed by another program`
    }
  }

  const source: SourceDoc = {
    id: BINDER_SOURCE_ID,
    path: workingPath,
    name: binderName,
    nPages: probe.n_pages,
    kind: 'pdf',
    ...(probe.fingerprint ? { fingerprint: probe.fingerprint } : {}),
    outline: normalizeOutline(probe.outline)
  }
  const changed = new Set(changedEvidencePageIds)
  const whole = new Set(uncroppedPages)

  const pages: BinderPage[] = session.pages.map((page, index) => {
    const geometry = probe.pages[index]
    const box = geometry.cropbox ?? geometry.mediabox
    const cw = Math.abs(box[2] - box[0])
    const ch = Math.abs(box[3] - box[1])
    const quarter = (((geometry.rotate % 360) + 360) % 360) % 180 !== 0
    const { fingerprint, sourceIndex } = changed.has(page.id)
      ? { fingerprint: probe.fingerprint?.sha256, sourceIndex: index }
      : tapeSourceIdentity(session, page)
    const { crop: _crop, ...uncropped } = page
    const crop = page.crop && whole.has(index) ? turnRect(page.crop, page.rotate) : undefined
    const kept = changed.has(page.id) ? undefined : evidenceFrame(crop ? uncropped : page)
    return {
      id: page.id,
      ...(page.sourceLabel !== undefined ? { sourceLabel: page.sourceLabel } : {}),
      ...(fingerprint ? { evidenceOrigin: { fingerprint, sourceIndex, ...(kept ? { kept } : {}) } } : {}),
      source: BINDER_SOURCE_ID,
      index,
      rotate: 0,
      ...(crop ? { crop } : {}),
      w: quarter ? ch : cw,
      h: quarter ? cw : ch
    }
  })

  const { titles: _titles, bookmarkPages: _pages, bookmarks: _bookmarks, ...rest } = session
  return { session: { ...rest, ...lineage(session), sources: [source], pages } }
}

export type AutosaveRecovery =
  /** `notRestored` says in plain words what could not come back with the rest. */
  | { session: Session; savedAt?: string; notRestored?: string }
  | { error: string; savedAt?: string }

function sortedRecordEntries(value: Record<string, string> | undefined): Array<[string, string]> {
  return Object.entries(value ?? {}).sort(([left], [right]) => left.localeCompare(right))
}

/**
 * Whether re-pointing `candidate` at the saved binder preserves page identity.
 *
 * A binder autosave is the session only; the PDF bytes are still the last
 * saved binder. Review artifacts are safe to recover when the page structure
 * is unchanged. A reorder is not: it keeps the same page count, so blindly
 * calling rebindToBinder would attach page ids (and their marks) to different
 * physical pages. Rotation, imported/deleted pages and bookmark overrides have
 * the same problem or would be silently dropped by rebindToBinder.
 */
function sameRecoveryStructure(candidate: Session, baseline: Session): boolean {
  if (candidate.pages.length !== baseline.pages.length) return false
  if (
    candidate.pages.some((page, index) => {
      const other = baseline.pages[index]
      return (
        !other ||
        page.id !== other.id ||
        page.source !== other.source ||
        page.index !== other.index ||
        (page.rotate ?? 0) !== (other.rotate ?? 0) ||
        JSON.stringify(page.crop) !== JSON.stringify(other.crop)
      )
    })
  ) {
    return false
  }

  if (
    JSON.stringify(sortedRecordEntries(candidate.titles)) !==
    JSON.stringify(sortedRecordEntries(baseline.titles))
  ) {
    return false
  }
  if (
    JSON.stringify(sortedRecordEntries(candidate.bookmarkPages)) !==
    JSON.stringify(sortedRecordEntries(baseline.bookmarkPages))
  ) {
    return false
  }

  const bookmarks = (session: Session): UserBookmark[] =>
    [...(session.bookmarks ?? [])].sort((left, right) => left.id.localeCompare(right.id))
  return JSON.stringify(bookmarks(candidate)) === JSON.stringify(bookmarks(baseline))
}

/**
 * Unsaved bookmark edits, put onto the outline the saved binder now carries.
 *
 * That outline was written from `embedded`, so the two trees have the same
 * shape and each bookmark is found by its place in it. A rename or a new
 * target is an override on that place. A bookmark that was deleted, or that
 * comes back at another level or in another order, cannot be said that way and
 * is reported instead.
 */
function carryBookmarkEdits(kept: Session, embedded: Session, rebound: Session, pages: BinderPage[]):
{ outline: Pick<Session, 'titles' | 'bookmarkPages' | 'bookmarks'>; incomplete: boolean } {
  type Place = { title: string; page: string; at: string }
  const places = (nodes: BookmarkNode[], prefix = ''): Array<[string, Place]> => nodes.flatMap((node, index) => [
    [node.key, { title: node.title, page: node.page, at: `${prefix}${index}` }] as [string, Place],
    ...places(node.children, `${prefix}${index}.`)
  ])
  const before = places(buildBookmarks(embedded))
  const after = new Map(places(buildBookmarks(kept)))
  const written = new Set(places(buildBookmarks(rebound)).map(([key]) => key))
  const old = new Map((embedded.bookmarks ?? []).map((bookmark) => [bookmark.id, bookmark]))
  const fresh = (kept.bookmarks ?? []).filter((bookmark) => !old.has(bookmark.id))
  const live = new Set(kept.pages.map((page) => page.id))
  const titles: Record<string, string> = {}
  const bookmarkPages: Record<string, string> = {}
  let incomplete = (kept.bookmarks ?? []).some((bookmark) => {
    const saved = old.get(bookmark.id)
    return !!saved && (saved.depth !== bookmark.depth || !!saved.section !== !!bookmark.section)
  })
  for (const [key, was] of before) {
    const now = after.get(key)
    if (!now) {
      // Only an added bookmark can be deleted on its own. Others go with their page.
      if (key.startsWith(USER_BOOKMARK_PREFIX) && live.has(was.page)) incomplete = true
      continue
    }
    if (now.title === was.title && now.page === was.page) continue
    const place = `o:${BINDER_SOURCE_ID}:${was.at}`
    if (!written.has(place)) {
      // A document's own bookmark follows its first page when pages move. That is not an edit.
      if (now.title !== was.title || key.startsWith(USER_BOOKMARK_PREFIX) ||
        kept.bookmarkPages?.[key] !== embedded.bookmarkPages?.[key]) incomplete = true
      continue
    }
    if (now.title !== was.title) titles[place] = now.title
    if (now.page !== was.page) bookmarkPages[place] = now.page
  }
  const outline = {
    ...(Object.keys(titles).length ? { titles } : {}),
    ...(Object.keys(bookmarkPages).length ? { bookmarkPages } : {}),
    ...(fresh.length ? { bookmarks: fresh } : {})
  }
  // Bookmarks follow page order and sections gather the ones after them, so a
  // moved page or a new target can also move other bookmarks. The written
  // outline keeps its own order and levels, so compare the two whole trees.
  const place = new Map(before.map(([key, was]) => [key, `o:${BINDER_SOURCE_ID}:${was.at}`]))
  const { titles: _titles, bookmarkPages: _pages, bookmarks: _bookmarks, ...rest } = kept
  const rows = (nodes: BookmarkNode[], at: (key: string) => string, parent = ''): Array<[string, string]> =>
    nodes.flatMap((node) => [[at(node.key), parent] as [string, string], ...rows(node.children, at, at(node.key))])
  const wanted = rows(buildBookmarks(kept), (key) => place.get(key) ?? key)
  const carried = rows(buildBookmarks({ ...rest, ...outline, sources: rebound.sources, pages }), (key) => key)
  // A bookmark the saved outline never held was dealt with above.
  const shared = (list: Array<[string, string]>, other: Array<[string, string]>): string => {
    const keys = new Set(other.map(([key]) => key))
    return JSON.stringify(list.filter(([key]) => keys.has(key)))
  }
  if (shared(wanted, carried) !== shared(carried, wanted)) incomplete = true
  // Nor may one come back that is gone from the kept outline, or go missing from it.
  const known = new Set([...place.values(), ...fresh.map((bookmark) => `${USER_BOOKMARK_PREFIX}${bookmark.id}`)])
  const held = (list: Array<[string, string]>): string =>
    list.map(([key]) => key).filter((key) => known.has(key) && (written.has(key) || !key.startsWith('o:'))).sort().join('\n')
  if (held(wanted) !== held(carried)) incomplete = true
  return { outline, incomplete }
}

/** Whether two records of a source name the same file contents. */
function sameSourceFile(a: SourceDoc, b: SourceDoc): boolean {
  // A name and a page count prove nothing: every client has a Cash.pdf.
  return !!a.fingerprint && a.fingerprint.sha256 === b.fingerprint?.sha256
}

/**
 * Whether an autosave from before binder digests were recorded was made from
 * this saved binder: every source the two share holds the same file.
 */
function sameRecoverySources(candidate: Session, embedded: Session, rebound: Session): boolean {
  const reopened = candidate.sources.find((source) => source.id === BINDER_SOURCE_ID)
  const shares = (baseline: Session): boolean => {
    const pairs = candidate.sources.flatMap((source) => {
      const own = baseline.sources.find((other) => other.id === source.id)
      return own ? [sameSourceFile(source, own)] : []
    })
    return pairs.length > 0 && pairs.every(Boolean)
  }
  return shares(embedded) || (!!reopened && shares(rebound))
}

/**
 * Recover an autosave whose pages were turned, moved, cropped or removed.
 *
 * Every page is matched to the saved binder by its own id, source and index,
 * never by position, so a mark can only return to the page it was placed on.
 * The autosave describes either the binder as it was opened (`rebound`) or the
 * sources it was first saved from (`embedded`); the binder source's fingerprint
 * tells the two apart. Pages added since the last save live in other files that
 * recovery has no permission to read, so they are named rather than restored.
 *
 * `own` are sources whose private edited version is still there. Their pages
 * keep reading it, beside the pages that come from the saved binder.
 */
function rebaseRecovery(candidate: Session, embedded: Session, rebound: Session,
  uncroppedPages: readonly number[], own: ReadonlySet<string> = new Set()):
{ session: Session; notRestored?: string } | { error: string } {
  const unsafe = { error: 'its pages cannot be matched to the saved binder' }
  const binderSource = (session: Session): SourceDoc | undefined =>
    session.sources.find((source) => source.id === BINDER_SOURCE_ID && !(session === candidate && own.has(source.id)))
  const now = binderSource(candidate)
  const saved = binderSource(embedded)
  if (now && saved && (!now.fingerprint || !saved.fingerprint)) return unsafe
  const reopened = !!now && (!saved || now.fingerprint?.sha256 !== saved.fingerprint?.sha256)
  const baseline = reopened ? rebound : embedded

  const samePlace = (a: BinderPage, b: BinderPage): boolean => a.source === b.source && a.index === b.index
  const positions = new Map<string, number>()
  for (const page of candidate.pages) {
    if (own.has(page.source)) continue
    const same = baseline.pages.findIndex((other) => other.id === page.id)
    // An id that now names a different sheet means the two files are unrelated.
    if (same >= 0 && !samePlace(baseline.pages[same], page)) return unsafe
    const at = same >= 0 ? same : baseline.pages.findIndex((other) => samePlace(other, page))
    if (at >= 0) positions.set(page.id, at)
  }
  // Every page can be in an edited version, which was already tied to the saved binder by its history.
  if (!positions.size && !candidate.pages.some((page) => own.has(page.source))) return unsafe

  const added = candidate.pages.filter((page) => !positions.has(page.id) && !own.has(page.source)).map((page) => page.id)
  const kept = added.length ? deletePages(candidate, added) : candidate

  const whole = new Set(uncroppedPages)
  // The saved binder is one source with a fixed id. An edited version of an earlier one needs another.
  const ownId = (id: string): string => id === BINDER_SOURCE_ID ? `${BINDER_SOURCE_ID}-edited` : id
  const pages: BinderPage[] = []
  for (const page of kept.pages) {
    if (own.has(page.source)) {
      pages.push({ ...page, source: ownId(page.source) })
      continue
    }
    const at = positions.get(page.id)!
    const before = baseline.pages[at]
    const { crop: savedCrop, ...now } = rebound.pages[at]
    let crop = page.crop
    if (!reopened) {
      if (sameCrop(page.crop, before.crop)) crop = savedCrop
      else if (before.crop && !whole.has(at)) return unsafe // the cut was saved for good
      else crop = page.crop && turnRect(page.crop, before.rotate)
    }
    const turned = (page.rotate ?? 0) - (before.rotate ?? 0)
    pages.push({ ...now, id: page.id, rotate: reopened ? page.rotate : ((turned % 360) + 360) % 360,
      ...(crop ? { crop } : {}) })
  }

  const { titles, bookmarkPages, bookmarks, ...rest } = kept
  const missing: string[] = []
  if (added.length) missing.push(added.length === 1 ? 'one added page' : `${added.length} added pages`)
  let outline: Pick<Session, 'titles' | 'bookmarkPages' | 'bookmarks'> = {
    ...(titles ? { titles } : {}), ...(bookmarkPages ? { bookmarkPages } : {}), ...(bookmarks ? { bookmarks } : {})
  }
  if (!reopened) {
    // The saved binder's own outline already holds every bookmark up to that save.
    const carried = carryBookmarkEdits(kept, embedded, rebound, pages)
    if (carried.incomplete) missing.push('changes to existing bookmarks')
    outline = carried.outline
  }
  return {
    session: { ...rest, ...outline, ...lineage(candidate, embedded, rebound), pages, sources: [...rebound.sources,
      ...kept.sources.filter((source) => own.has(source.id)).map((source) => ({ ...source, id: ownId(source.id) }))] },
    ...(missing.length ? { notRestored: missing.join(' and ') } : {})
  }
}

/**
 * Changes to the document's own file since the last save.
 *
 * They are in private files, not in the saved binder. When every page can come
 * back from those files, the autosave is used exactly as it was (`whole`).
 * When only some can, `own` names their sources and the other pages come from
 * the saved binder. An edit whose file is gone is reported, and its pages go
 * back to the identity the saved ones have.
 */
function recoverFileEdits(candidate: Session, embedded: Session, rebound: Session, available: unknown[]):
{ session: Session; whole: boolean; own?: Set<string>; notRestored?: string } | { error: string } {
  const savedAs = (baseline: Session, source: SourceDoc): SourceDoc | undefined =>
    baseline.sources.find((other) => other.id === source.id)
  const used = new Set(candidate.pages.map((page) => page.source))
  // Undo can also go back past the last save. The saved file was then made from the one the autosave shows.
  const undone = (source: SourceDoc, file: SourceDoc | undefined): boolean =>
    !!source.fingerprint && !!file?.editedFrom?.includes(source.fingerprint.sha256)
  // Or it went back and a different edit was made. Both then come from the same earlier version.
  const tied = (source: SourceDoc, file: SourceDoc | undefined): boolean => !!file && (undone(source, file) ||
    !!source.editedFrom?.some((earlier) => earlier === file.fingerprint?.sha256 || file.editedFrom?.includes(earlier)))
  const edited = new Set(candidate.sources.filter((source) => {
    const files = [embedded, rebound].map((baseline) => savedAs(baseline, source))
    return used.has(source.id) && !files.some((file) => file && sameSourceFile(source, file)) &&
      (source.editedFrom?.length || files.some((file) => undone(source, file)))
  }))
  if (!edited.size) return { session: candidate, whole: false }

  // A file nobody can tie to the saved binder is refused, even one that is still there.
  const related = (source: SourceDoc): boolean =>
    [embedded, rebound].some((baseline) => tied(source, savedAs(baseline, source)))
  const editedIds = new Set([...edited].map((source) => source.id))
  const saved = (page: BinderPage): boolean => [embedded, rebound].some((baseline) =>
    baseline.pages.some((other) => other.id === page.id))
  const others = candidate.pages.filter((page) => !editedIds.has(page.source))
  if ([...edited].every((source) => available.includes(source.path)) && !others.some(saved)) {
    const kept = others.length ? deletePages(candidate, others.map((page) => page.id)) : candidate
    return { session: { ...kept, sources: kept.sources.filter((source) => editedIds.has(source.id)) }, whole: true,
      ...(others.length ? { notRestored: others.length === 1 ? 'one added page' : `${others.length} added pages` } : {}) }
  }

  // A file added since the last save is not in either one, and its pages are dropped by the page matching.
  const restored = new Map<string, { source: SourceDoc; baseline: Session }>()
  const own = new Set<string>()
  for (const source of edited) {
    if (available.includes(source.path) && related(source)) {
      own.add(source.id)
      continue
    }
    const saves = [embedded, rebound].flatMap((baseline) => {
      const file = savedAs(baseline, source)
      return file ? [{ source: file, baseline }] : []
    })
    if (!saves.length) continue
    const from = saves.find((one) => tied(source, one.source))
    if (!from) return { error: 'its pages cannot be matched to the saved binder' }
    restored.set(source.id, from)
  }
  // The pages of an added file are reported as added pages, by the page matching.
  const lost = [...edited].filter((source) => restored.has(source.id))
  return {
    whole: false,
    ...(own.size ? { own } : {}),
    ...(lost.length ? { notRestored: lost.some((source) => [...restored.values()].some((from) => undone(source, from.source)))
      ? 'an Undo or edit to the page text since the last save, so those pages are as they were saved'
      : 'text edits and recognized text since the last save' } : {}),
    session: {
      ...candidate,
      sources: candidate.sources.map((source) => restored.get(source.id)?.source ?? source),
      pages: candidate.pages.map((page) => {
        const from = restored.get(page.source)?.baseline
        if (!from) return page
        const { evidenceOrigin: _edited, ...rest } = page
        const before = from.pages.find((other) => other.id === page.id) ??
          from.pages.find((other) => other.source === page.source && other.index === page.index)
        return { ...rest, ...(before?.evidenceOrigin ? { evidenceOrigin: before.evidenceOrigin } : {}) }
      })
    }
  }
}

/**
 * Validate and safely rebind a newer hidden autosave to the binder being opened.
 *
 * Autosaves made immediately after the first Save still describe the original
 * source files; autosaves made after a reopen already describe the binder as a
 * single source. Accept either known-good structural baseline, then use the
 * same self-contained rebind path as a normal open.
 */
export function recoverBinderAutosave(
  raw: unknown,
  embedded: Session,
  rebound: Session,
  probe: ProbeWire,
  workingPath: string,
  binderName: string,
  changedEvidencePageIds: string[] = [],
  uncroppedPages: readonly number[] = []
): AutosaveRecovery {
  const wrapper = typeof raw === 'object' && raw !== null ? (raw as Record<string, unknown>) : null
  const savedAt = typeof wrapper?.savedAt === 'string' ? wrapper.savedAt : undefined
  if (!wrapper || !('session' in wrapper)) {
    return { error: 'the recovery file is incomplete', ...(savedAt ? { savedAt } : {}) }
  }

  const parsed = parseSession(wrapper.session)
  if ('error' in parsed) {
    return {
      error: `the recovery file cannot be read (${parsed.error})`,
      ...(savedAt ? { savedAt } : {})
    }
  }

  const refuse = (error: string): AutosaveRecovery => ({ error, ...(savedAt ? { savedAt } : {}) })
  const done = (result: { session: Session; notRestored?: string } | { error: string }): AutosaveRecovery =>
    ({ ...result, ...(savedAt ? { savedAt } : {}) })
  if (wrapper.binderMatches === false ||
    (wrapper.binderMatches === undefined && !sameRecoverySources(parsed.session, embedded, rebound))) {
    return refuse('it was made from a different version of this binder')
  }
  if (embedded.pages.some((page) => page.source === FOREIGN_SOURCE_ID)) {
    return refuse('another program replaced pages in the saved binder')
  }

  const edits = recoverFileEdits(parsed.session, embedded, rebound,
    Array.isArray(wrapper.availableEdits) ? wrapper.availableEdits : [])
  if ('error' in edits) return refuse(edits.error)
  if (edits.whole) return done(edits)
  const candidate = edits.session
  const report = (missing?: string): { notRestored?: string } => {
    const parts = [edits.notRestored, missing].filter(Boolean)
    return parts.length ? { notRestored: parts.join(' and ') } : {}
  }

  if (
    edits.own ||
    (!sameRecoveryStructure(candidate, embedded) &&
    !sameRecoveryStructure(candidate, rebound))
  ) {
    const rebased = rebaseRecovery(candidate, embedded, rebound, uncroppedPages, edits.own)
    return done('error' in rebased ? rebased : { session: rebased.session, ...report(rebased.notRestored) })
  }

  // A pre-feature autosave has no sourceLabel field. Labels do not identify
  // page content, so restore any known baseline label by stable page ID.
  const labelsById = new Map(rebound.pages.map((page) => [page.id, page.sourceLabel]))
  const withLabels = { ...candidate, pages: candidate.pages.map((page) =>
    page.sourceLabel !== undefined || labelsById.get(page.id) === undefined
      ? page : { ...page, sourceLabel: labelsById.get(page.id) }
  ) }
  const recovered = rebindToBinder(withLabels, probe, workingPath, binderName, changedEvidencePageIds, uncroppedPages)
  if (recovered.error) {
    return { error: recovered.error, ...(savedAt ? { savedAt } : {}) }
  }
  return done({ session: recovered.session, ...report() })
}

/**
 * Recover the work done in a PDF that was opened but never saved.
 *
 * `fresh` is that PDF as just opened. Pages come back only from it or from the
 * private edited versions main vouches for. A page from any other file is named
 * and left out, because recovery has no permission to read that file.
 */
export function recoverOriginalAutosave(raw: unknown, fresh: Session): AutosaveRecovery {
  const wrapper = typeof raw === 'object' && raw !== null ? (raw as Record<string, unknown>) : null
  const savedAt = typeof wrapper?.savedAt === 'string' ? { savedAt: wrapper.savedAt } : {}
  if (!wrapper || !('session' in wrapper)) return { error: 'the recovery file is incomplete', ...savedAt }
  const parsed = parseSession(wrapper.session)
  if ('error' in parsed) return { error: `the recovery file cannot be read (${parsed.error})`, ...savedAt }
  const original = fresh.sources[0]
  if (wrapper.binderMatches !== true || !original) {
    return { error: 'the PDF changed after that work was done', ...savedAt }
  }
  const available = new Set(Array.isArray(wrapper.availableEdits) ? wrapper.availableEdits : [])
  const was = parsed.session
  const lostEdits = new Set<string>()
  const sources = was.sources.flatMap((source): SourceDoc[] => {
    if (available.has(source.path)) return [source]
    if (sameSourceFile(source, original)) return [{ ...source, path: original.path }]
    if (!original.fingerprint || !source.editedFrom?.includes(original.fingerprint.sha256)) return []
    lostEdits.add(source.id)
    return [{ ...original, id: source.id }]
  })
  const kept = new Set(sources.map((source) => source.id))
  const added = was.pages.filter((page) => !kept.has(page.source)).map((page) => page.id)
  if (added.length === was.pages.length) return { error: 'its pages cannot be read', ...savedAt }
  const rest = added.length ? deletePages(was, added) : was
  const missing = [
    ...(lostEdits.size ? ['text edits and recognized text'] : []),
    ...(added.length ? [added.length === 1 ? 'one added page' : `${added.length} added pages`] : [])
  ]
  return {
    session: {
      ...rest,
      sources,
      pages: rest.pages.map((page) => {
        if (!lostEdits.has(page.source)) return page
        const { evidenceOrigin: _edited, ...own } = page
        return own
      })
    },
    ...savedAt,
    ...(missing.length ? { notRestored: missing.join(' and ') } : {})
  }
}

// ------------------------------------------------------------------ mutations

/**
 * Move `ids` so they sit immediately before the page currently at `beforeIndex`
 * (use pages.length to move to the end). Selected pages keep their relative
 * order — matching how a thumbnail rail should behave.
 */
export function movePages(session: Session, ids: string[], beforeIndex: number): Session {
  const idSet = new Set(ids)
  const moving = session.pages.filter((p) => idSet.has(p.id))
  if (moving.length === 0) return session
  // Count how many moving pages sit before the drop point to correct the index.
  const before = session.pages.slice(0, beforeIndex).filter((p) => idSet.has(p.id)).length
  const rest = session.pages.filter((p) => !idSet.has(p.id))
  const at = Math.max(0, Math.min(beforeIndex - before, rest.length))
  return { ...session, pages: [...rest.slice(0, at), ...moving, ...rest.slice(at)] }
}

/**
 * Apply a page's user rotation delta to a normalized display-space point.
 *
 * The engine reports text positions in the SOURCE page's display space, which
 * accounts for that page's own /Rotate but knows nothing about a rotation the
 * user applied inside the binder. Marks live in the binder's display space. On
 * any page someone straightened after import, the two differ by exactly this
 * delta — so text coordinates must come through here before they can be handed
 * to `addMark`, or the tick lands on the wrong edge of the page.
 */
export function rotateVisual(nx: number, ny: number, deg: number): { nx: number; ny: number } {
  const r = ((deg % 360) + 360) % 360
  if (r === 90) return { nx: 1 - ny, ny: nx }
  if (r === 180) return { nx: 1 - nx, ny: 1 - ny }
  if (r === 270) return { nx: ny, ny: 1 - nx }
  return { nx, ny }
}

/**
 * Rotate pages, carrying their annotations with them.
 *
 * Marks, tapes, shapes and link rects are stored in the binder's display
 * space, and the engine draws them in the page's FINAL displayed orientation.
 * Rotating a page therefore turns the content under every annotation unless
 * the annotations turn with it — a tick placed on a sideways scan that is then
 * straightened would float over a different figure and export there. Box
 * corners are re-sorted to (min, max) afterwards, the convention the resize
 * handles rely on; lines and arrows keep their direction.
 */
export function rotatePages(session: Session, ids: string[], delta: number): Session {
  const idSet = new Set(ids)
  const r = ((delta % 360) + 360) % 360
  const turn = <T extends { page: string; nx: number; ny: number }>(item: T): T =>
    idSet.has(item.page) && r ? { ...item, ...rotateVisual(item.nx, item.ny, r) } : item
  const turnShape = (sh: Shape): Shape => {
    if (!idSet.has(sh.page) || !r) return sh
    const a = rotateVisual(sh.nx, sh.ny, r)
    const b = rotateVisual(sh.nx2, sh.ny2, r)
    if (sh.kind === 'line' || sh.kind === 'arrow') {
      return { ...sh, nx: a.nx, ny: a.ny, nx2: b.nx, ny2: b.ny }
    }
    return {
      ...sh,
      nx: Math.min(a.nx, b.nx),
      ny: Math.min(a.ny, b.ny),
      nx2: Math.max(a.nx, b.nx),
      ny2: Math.max(a.ny, b.ny)
    }
  }
  const turnLink = <T extends Pick<Link, 'page' | 'rect'>>(l: T): T => {
    if (!idSet.has(l.page) || !r) return l
    const a = rotateVisual(l.rect[0], l.rect[1], r)
    const b = rotateVisual(l.rect[2], l.rect[3], r)
    return {
      ...l,
      rect: [Math.min(a.nx, b.nx), Math.min(a.ny, b.ny), Math.max(a.nx, b.nx), Math.max(a.ny, b.ny)]
    }
  }
  return {
    ...session,
    pages: session.pages.map((p) =>
      idSet.has(p.id) ? { ...p, rotate: (((p.rotate + delta) % 360) + 360) % 360 } : p
    ),
    ...(session.marks ? { marks: session.marks.map(turn) } : {}),
    ...(session.tapes ? { tapes: session.tapes.map((t) => ({
      ...turn(t), entries: t.entries.map((e) => e.source ? { ...e, source: turnLink(e.source) } : e),
      ...(t.footing?.statedSource ? { footing: { ...t.footing, statedSource: turnLink(t.footing.statedSource) } } : {})
    })) } : {}),
    ...(session.shapes ? { shapes: session.shapes.map(turnShape) } : {}),
    ...(session.links ? { links: session.links.map(turnLink) } : {})
  }
}

export interface PageCropChange {
  id: string
  /** The kept rectangle, or nothing to show the whole page again. */
  crop?: PageCrop
}

type HiddenKind = 'mark' | 'tape' | 'note' | 'drawing' | 'link' | 'figure'
const HIDDEN_NAMES: Record<HiddenKind, [string, string]> = {
  mark: ['mark', 'marks'],
  tape: ['calculator tape', 'calculator tapes'],
  note: ['text note', 'text notes'],
  drawing: ['drawing', 'drawings'],
  link: ['link', 'links'],
  figure: ['printed figure used on a tape', 'printed figures used on tapes']
}

/**
 * Crop pages, or show them whole again, carrying their annotations with them.
 *
 * Annotations are stored in the space of the page as it is seen, so everything
 * `rotatePages` turns is remapped here too. An item that would end up in the
 * hidden part, even partly, stops the whole change: nothing is dropped, cut or
 * moved without the person knowing. The source file is never touched.
 */
export function cropPages(
  session: Session, changes: readonly PageCropChange[]
): { session: Session } | { error: string } {
  const from = new Map(session.pages.map((page) => [page.id, page]))
  const number = new Map(session.pages.map((page, index) => [page.id, index + 1]))
  const to = new Map<string, BinderPage>()
  for (const { id, crop } of changes) {
    const page = from.get(id)
    if (!page) return { error: 'A page to crop is no longer in the binder. Nothing was changed.' }
    const error = crop && cropError(crop, { w: page.w ?? 612, h: page.h ?? 792 })
    if (error) return { error: `Page ${number.get(id)}: ${error} Nothing was changed.` }
    const { crop: before, ...whole } = page
    const kept = crop && !isWholePage(crop) ? crop : undefined
    if (!sameCrop(before, kept)) to.set(id, kept ? { ...whole, crop: [...kept] } : whole)
  }
  if (!to.size) return { session }

  const hidden = new Map<HiddenKind, number>()
  const hiddenPages = new Set<number>()
  const unit = (value: number): number => Math.min(1, Math.max(0, value))
  const point = (page: string, x: number, y: number): [number, number] => {
    const [tx, ty] = pageToTurned(x, y, from.get(page)!)
    return turnedToPage(tx, ty, to.get(page)!)
  }
  const box = (page: string, rect: readonly number[]): [number, number, number, number] =>
    [...point(page, rect[0], rect[1]), ...point(page, rect[2], rect[3])]
  const inside = (page: string, x: number, y: number): { nx: number; ny: number } => {
    const [nx, ny] = point(page, x, y)
    return { nx: unit(nx), ny: unit(ny) }
  }
  /** Checks the part of an item that shows now; what already ran off the page stays off it. */
  const check = (kind: HiddenKind, page: string, drawn: readonly number[]): void => {
    const shown = visiblePart(drawn)
    if (!shown || whollyVisible(box(page, shown))) return
    hidden.set(kind, (hidden.get(kind) ?? 0) + 1)
    hiddenPages.add(number.get(page)!)
  }
  const around = (page: string, nx: number, ny: number, w: number, h: number): number[] => {
    const size = pageSize(from.get(page)!)
    const halfW = w / (2 * size.w)
    const halfH = h / (2 * size.h)
    return [nx - halfW, ny - halfH, nx + halfW, ny + halfH]
  }

  const cropMark = (mark: Mark): Mark => {
    if (!to.has(mark.page)) return mark
    const asset = mark.kind === 'graphic' && mark.assetId ? session.graphicAssets?.[mark.assetId] : undefined
    const drawn = asset ? graphicDimensions(asset, mark.size)
      : mark.kind === 'text' ? textMarkSize(mark.text ?? '', mark.size)
      : mark.kind === 'date' ? textMarkSize(dateMarkText(mark), mark.size)
      : { width: mark.size, height: mark.size }
    check('mark', mark.page, around(mark.page, mark.nx, mark.ny, drawn.width, drawn.height))
    return { ...mark, ...inside(mark.page, mark.nx, mark.ny) }
  }
  const cropFigure = (source: TapeSource): TapeSource => {
    if (!to.has(source.page)) return source
    check('figure', source.page, source.rect)
    return { ...source, rect: box(source.page, source.rect).map(unit) as TapeSource['rect'] }
  }
  const cropTape = (tape: Tape): Tape => {
    let placed = tape
    if (to.has(tape.page)) {
      // A tape near an edge is drawn moved inward. Keep it where it is seen.
      const size = pageSize(from.get(tape.page)!)
      const card = tapeSize(tape)
      const at = centerOnPage(tape.nx, tape.ny, card.w, card.h, size.w, size.h)
      check('tape', tape.page, around(tape.page, at.nx, at.ny, card.w, card.h))
      placed = { ...tape, ...inside(tape.page, at.nx, at.ny) }
    }
    return {
      ...placed,
      entries: tape.entries.map((entry) => entry.source ? { ...entry, source: cropFigure(entry.source) } : entry),
      ...(tape.footing?.statedSource
        ? { footing: { ...tape.footing, statedSource: cropFigure(tape.footing.statedSource) } } : {})
    }
  }
  const cropShape = (shape: Shape): Shape => {
    if (!to.has(shape.page)) return shape
    const size = pageSize(from.get(shape.page)!)
    let [nx, ny, nx2, ny2] = [shape.nx, shape.ny, shape.nx2, shape.ny2]
    if (shape.kind === 'textbox') {
      // A note that outgrew its box is drawn larger. Keep it as it is seen.
      const drawn = noteLayout(shape.text ?? '', nx, ny, nx2, ny2, size.w, size.h)
      nx = drawn.x0
      ny = drawn.y0
      nx2 = drawn.x1
      ny2 = drawn.y1
      check('note', shape.page, [nx, ny, nx2, ny2])
    } else {
      const stroke = shape.kind === 'highlight' ? 0 : shape.width
      const outer = around(shape.page, (nx + nx2) / 2, (ny + ny2) / 2,
        Math.abs(nx2 - nx) * size.w + stroke, Math.abs(ny2 - ny) * size.h + stroke)
      if (shape.kind === 'arrow') {
        const head = arrowHeadVertices(nx * size.w, ny * size.h, nx2 * size.w, ny2 * size.h, stroke)
        for (const [x, y] of head) {
          outer[0] = Math.min(outer[0], x / size.w)
          outer[1] = Math.min(outer[1], y / size.h)
          outer[2] = Math.max(outer[2], x / size.w)
          outer[3] = Math.max(outer[3], y / size.h)
        }
      }
      check('drawing', shape.page, outer)
    }
    const a = inside(shape.page, nx, ny)
    const b = inside(shape.page, nx2, ny2)
    return { ...shape, ...a, nx2: b.nx, ny2: b.ny }
  }
  const cropLink = (link: Link): Link => {
    if (!to.has(link.page)) return link
    // A connector's area is drawn from its mark, which is checked above.
    if (link.connectorFromMarkId === undefined) check('link', link.page, link.rect)
    return { ...link, rect: box(link.page, link.rect).map(unit) as Link['rect'] }
  }

  const next: Session = {
    ...session,
    pages: session.pages.map((page) => to.get(page.id) ?? page),
    ...(session.marks ? { marks: session.marks.map(cropMark) } : {}),
    ...(session.tapes ? { tapes: session.tapes.map(cropTape) } : {}),
    ...(session.shapes ? { shapes: session.shapes.map(cropShape) } : {}),
    ...(session.links ? { links: session.links.map(cropLink) } : {})
  }
  if (hidden.size) {
    const parts = [...hidden].map(([kind, n]) => `${n} ${HIDDEN_NAMES[kind][n === 1 ? 0 : 1]}`)
    const list = parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0]
    const where = [...hiddenPages].sort((a, b) => a - b)
    return {
      error: `Nothing was cropped. ${list} on page${where.length === 1 ? '' : 's'} ${where.join(', ')} ` +
        'would be cut off or hidden. Crop less, or move or remove what is there first.'
    }
  }
  return { session: next }
}

/** The same margins, in points as each page is seen now, turned into one crop per page. */
export function cropsFromMargins(
  session: Session, ids: readonly string[], margins: CropMargins
): { changes: PageCropChange[] } | { error: string } {
  const edges = [margins.left, margins.top, margins.right, margins.bottom]
  if (edges.some((edge) => typeof edge !== 'number' || !Number.isFinite(edge) || edge < 0)) {
    return { error: 'Each margin must be a number of points, zero or more.' }
  }
  const changes: PageCropChange[] = []
  for (const id of ids) {
    const index = session.pages.findIndex((page) => page.id === id)
    if (index < 0) return { error: 'A page to crop is no longer in the binder.' }
    const page = session.pages[index]
    const size = { w: page.w ?? 612, h: page.h ?? 792 }
    const crop = cropFromMargins(margins, size, page.rotate)
    if (cropError(crop, size)) {
      return { error: `Those margins leave nothing to see on page ${index + 1}. Leave at least one point each way.` }
    }
    changes.push(isWholePage(crop) ? { id } : { id, crop })
  }
  return { changes }
}

/** What a crop is about to change, in the form `revertRun` can reverse. */
export function cropUndo(session: Session, changes: readonly PageCropChange[]): StructuralUndo {
  const now = new Map(session.pages.map((page) => [page.id, page.crop]))
  return { kind: 'crop', pages: changes.map(({ id, crop }) => ({ id, before: now.get(id) ?? null, after: crop ?? null })) }
}

export function deletePages(session: Session, ids: string[]): Session {
  const idSet = new Set(ids)
  const removedPages = new Map(session.pages.flatMap((page, index) => idSet.has(page.id)
    ? [[page.id, { pageNumber: index + 1, label: formatBinderPageLabel(session, index) }] as const]
    : []))
  const detachesFinding = session.footingExceptions?.some((finding) =>
    !finding.removedPage && removedPages.has(finding.page)) ?? false
  const pages = session.pages.filter((p) => !idSet.has(p.id))
  // Drop sources that no longer contribute any page.
  const used = new Set(pages.map((p) => p.source))
  return {
    ...session,
    seq: sequenceHighWater(session),
    ...(detachesFinding ? { formatVersion: DETACHED_FINDING_SESSION_VERSION } : {}),
    pages,
    sources: session.sources.filter((s) => used.has(s.id)),
    // Anything anchored to a deleted page goes with it (undo restores both).
    ...(session.marks ? { marks: session.marks.filter((m) => !idSet.has(m.page)) } : {}),
    // A link dies with EITHER endpoint — a cross-reference to a page that is
    // gone is not a degraded link, it is a wrong one.
    ...(session.links
      ? { links: session.links.filter((l) => !idSet.has(l.page) && !idSet.has(l.target)) }
      : {}),
    ...(session.tapes ? { tapes: session.tapes.filter((t) => !idSet.has(t.page)) } : {}),
    ...(session.footingExceptions ? { footingExceptions: session.footingExceptions.map((finding) =>
      finding.removedPage || !removedPages.has(finding.page) ? finding
        : { ...finding, removedPage: removedPages.get(finding.page)! }
    ) } : {}),
    ...(session.shapes ? { shapes: session.shapes.filter((x) => !idSet.has(x.page)) } : {}),
    ...(session.statuses
      ? {
          statuses: Object.fromEntries(
            Object.entries(session.statuses).filter(([pid]) => !idSet.has(pid))
          )
        }
      : {}),
    ...(session.bookmarks
      ? { bookmarks: session.bookmarks.filter((b) => !idSet.has(b.page)) }
      : {}),
    ...(session.bookmarkPages
      ? {
          bookmarkPages: Object.fromEntries(
            Object.entries(session.bookmarkPages).filter(([, pid]) => !idSet.has(pid))
          )
        }
      : {})
  }
}

// ---------------------------------------------------------------------- marks

/** Place a mark on a page at normalized display coordinates. */
// ------------------------------------------------------------ attribution

/**
 * Open an agent run. Everything created until `endRun` is stamped with it and
 * can be reviewed — or removed — as one batch.
 */
export function beginRun(session: Session): { session: Session; run: string } {
  const seq = session.seq + 1
  const run = `run_${seq}`
  return { session: { ...session, seq, activeRun: run }, run }
}

export function endRun(session: Session): Session {
  const { activeRun: _dropped, ...rest } = session
  return rest
}

/**
 * The session as it should be written to disk.
 *
 * `activeRun` is process state, not record state — it means "an agent is
 * working right now", which is never true of a file sitting on disk. Writing
 * it would put a false claim into a client record, and any reader that did not
 * go through `parseSession` would believe it. Stripped at the one place every
 * writer goes through, rather than trusting each caller to remember.
 */
export function toSaved(session: Session): Session {
  checkGraphicState(session)
  for (const tape of session.tapes ?? []) {
    const error = statedSourceError(session, tape)
    if (error) throw new Error(`${error} The binder was not saved.`)
  }
  const connectorError = validateConnectorSnapshot(session)
  if (connectorError) throw new Error(`${connectorError} The binder was not saved.`)
  const cropDamage = pageCropDamage(session)
  if (cropDamage) throw new Error(`Cannot save: ${cropDamage}. The binder was not saved.`)
  const livePageIds = new Set(session.pages.map((page) => page.id))
  const exceptions = footingExceptionsSchema.safeParse(session.footingExceptions ?? [])
  if (!exceptions.success || exceptions.data.some((item) =>
    item.removedPage ? livePageIds.has(item.page) : !livePageIds.has(item.page))) {
    throw new Error('The footing findings have damaged page identity; the binder was not saved.')
  }
  if (session.pages.length === 0 && exceptions.data.length > 0) {
    throw new Error('Add a page before saving this binder so its open footing findings remain in the record.')
  }
  if (session.calculatorMemoryCents !== undefined &&
      !Number.isSafeInteger(session.calculatorMemoryCents)) {
    throw new Error('The calculator memory is invalid; the binder was not saved.')
  }
  // A sign-off is never dropped or repaired on save. Records whose pages were
  // later removed are valid history; anything malformed stops the save.
  if (session.sectionSignoffs !== undefined && !sectionSignoffsSchema.safeParse(session.sectionSignoffs).success) {
    throw new Error('The section sign-offs are damaged; the binder was not saved.')
  }
  const { sectionSignoffs: signoffList, ...withoutSignoffs } = endRun(session)
  // An empty list is not a record. Leaving it out keeps a binder whose only
  // sign-off was undone readable by earlier builds.
  const ended: Session = hasSectionSignoffs(signoffList)
    ? { ...withoutSignoffs, sectionSignoffs: signoffList }
    : withoutSignoffs
  const saved = ended.calculatorMemoryCents === undefined
    ? { ...ended, seq: sequenceHighWater(ended) }
    : { ...ended, seq: sequenceHighWater(ended), calculatorMemoryCents: ended.calculatorMemoryCents || 0 }
  const graphicAssets = usedGraphicAssets(session, true)
  const hasGraphics = !!Object.keys(graphicAssets).length || !!saved.graphicStamps?.length ||
    !!saved.marks?.some(mark => mark.kind === 'graphic')
  const exactConnectors = usesExactConnectorPairs(saved)
  const hasStatedSource = saved.tapes?.some((tape) => !!tape.footing?.statedSource) ?? false
  const formatVersion = usesPageCrop(saved) ? CROP_SESSION_VERSION
    : hasSectionSignoffs(saved.sectionSignoffs) ? SECTION_SIGNOFF_SESSION_VERSION
    : exceptions.data.some(hasDispositionRecord) ? DISPOSITION_SESSION_VERSION
    : hasStatedSource ? STATED_SOURCE_SESSION_VERSION
    : exactConnectors || saved.formatVersion >= PAIRED_CONNECTOR_SESSION_VERSION
    ? PAIRED_CONNECTOR_SESSION_VERSION
    : exceptions.data.some((item) => item.removedPage)
    ? DETACHED_FINDING_SESSION_VERSION
    : saved.calculatorMemoryCents !== undefined ? MEMORY_SESSION_VERSION
    : hasGraphics ? GRAPHIC_SESSION_VERSION : TEXT_SESSION_VERSION
  if (!hasGraphics) {
    // Keep text-only v8 files byte-compatible with the old model. This also
    // drops empty graphic fields left after deleting the final stamp.
    const { graphicAssets: _assets, graphicStamps: _stamps, ...textOnly } = saved
    return { ...textOnly, formatVersion }
  }
  return { ...saved, graphicAssets, formatVersion }
}

function usesPageCrop(s: Partial<Session>): boolean {
  return Array.isArray(s.pages) && s.pages.some((page) =>
    page?.crop !== undefined || page?.evidenceOrigin?.kept !== undefined)
}

/** Same rule at save and reopen: a damaged crop is refused, never guessed. */
function pageCropDamage(s: Partial<Session>): string | undefined {
  for (const page of s.pages ?? []) {
    if (page?.crop !== undefined && cropError(page.crop, { w: page.w ?? 612, h: page.h ?? 792 })) {
      return `page ${page.id} has an invalid crop`
    }
    if (page?.evidenceOrigin?.kept !== undefined && !isPageCrop(page.evidenceOrigin.kept)) {
      return `page ${page.id} has an invalid record of an earlier crop`
    }
  }
  return undefined
}

function hasDispositionRecord(item: FootingException): boolean {
  return item.disposition !== undefined || (item.proposals?.length ?? 0) > 0
}

function usesExactConnectorPairs(s: Partial<Session>): boolean {
  return (Array.isArray(s.marks) && s.marks.some((mark) => mark?.peerMarkId !== undefined)) ||
    (Array.isArray(s.links) && s.links.some((link) =>
      link?.connectorFromMarkId !== undefined || link?.connectorToMarkId !== undefined))
}

/** Same v12 gate at save and reopen. An orphaned peer ID is valid history. */
function validateConnectorSnapshot(s: Partial<Session>): string | undefined {
  const exact = usesExactConnectorPairs(s)
  if (!exact && (s.formatVersion ?? 0) < PAIRED_CONNECTOR_SESSION_VERSION) return undefined
  if (exact && (s.formatVersion ?? 0) < PAIRED_CONNECTOR_SESSION_VERSION) {
    return 'The saved connector identities require binder format 12.'
  }
  if (!Array.isArray(s.sources) || !Array.isArray(s.pages) ||
      (s.marks !== undefined && !Array.isArray(s.marks)) ||
      (s.links !== undefined && !Array.isArray(s.links))) {
    return 'The saved connector or link inventory is damaged.'
  }
  const pairedMarks = (s.marks ?? []).filter(mark => mark?.peerMarkId !== undefined)
  const ownedLinks = (s.links ?? []).filter(link =>
    link?.connectorFromMarkId !== undefined || link?.connectorToMarkId !== undefined)
  const endpointPages = new Set([...pairedMarks.map(mark => mark.page),
    ...ownedLinks.flatMap(link => [link.page, link.target])])
  const sourceIds = new Set(s.sources.map((source) => source?.id))
  const pageIds = new Set(s.pages.map((page) => page?.id))
  const pairedPages = s.pages.filter(page => endpointPages.has(page?.id))
  const endpointSources = new Set(pairedPages.map(page => page?.source))
  const pairedSources = s.sources.filter(source => endpointSources.has(source?.id))
  if (new Set(pairedSources.map(source => source?.id)).size !== pairedSources.length ||
      pairedSources.some(source => !source || typeof source.id !== 'string' || !source.id))
    return 'The saved connector source identities are damaged.'
  if (new Set(pairedPages.map(page => page?.id)).size !== pairedPages.length ||
      pairedPages.some((page) => !page || typeof page.id !== 'string' || !page.id ||
        typeof page.source !== 'string' || !sourceIds.has(page.source) ||
        !Number.isSafeInteger(page.index) || page.index < 0 ||
        ![0, 90, 180, 270].includes(page.rotate ?? 0) ||
        (page.sourceLabel !== undefined && (typeof page.sourceLabel !== 'string' ||
          page.sourceLabel.length > 2048 || Array.from(page.sourceLabel).length > 1024)))) {
    return 'The saved connector page identities are damaged.'
  }
  const markIds = new Set<string>()
  const protectedMarkIds = new Set(pairedMarks.flatMap(mark => [mark.id, mark.peerMarkId]))
  for (const mark of s.marks ?? []) {
    if (!protectedMarkIds.has(mark?.id) && mark?.peerMarkId === undefined) continue
    if (!mark || typeof mark !== 'object' || typeof mark.id !== 'string' ||
        !mark.id || markIds.has(mark.id)) {
      return 'The saved connector mark identities are damaged.'
    }
    markIds.add(mark.id)
    if (!(MARK_KINDS as readonly string[]).includes(mark.kind) ||
        typeof mark.page !== 'string' || !pageIds.has(mark.page) ||
        !validConnectorPosition(mark) ||
        !Number.isFinite(mark.size) || mark.size < MARK_SIZE_MIN || mark.size > MARK_SIZE_MAX ||
        (mark.kind === 'date' && !formatCalendarDate(mark.date)) ||
        (mark.refTarget !== undefined &&
          (typeof mark.refTarget !== 'string' || !mark.refTarget))) {
      return 'The saved connector mark positions or page identities are damaged.'
    }
    if (mark.peerMarkId === undefined) continue
    if (mark.kind !== 'conn' || typeof mark.peerMarkId !== 'string' ||
        !mark.peerMarkId || mark.peerMarkId === mark.id ||
        typeof mark.text !== 'string' || !VALID_CONNECTOR_LABELS.has(mark.text)) {
      return 'The saved connector positions or page identities are damaged.'
    }
  }
  const linkIds = new Set<string>()
  const protectedLinkIds = new Set(ownedLinks.map(link => link.id))
  for (const link of s.links ?? []) {
    if (!protectedLinkIds.has(link?.id) && link?.connectorFromMarkId === undefined &&
        link?.connectorToMarkId === undefined) continue
    if (!link || typeof link !== 'object' || typeof link.id !== 'string' ||
        !link.id || linkIds.has(link.id)) {
      return 'The saved connector link identities are damaged.'
    }
    linkIds.add(link.id)
    if (typeof link.page !== 'string' || !pageIds.has(link.page) ||
        typeof link.target !== 'string' || !pageIds.has(link.target) ||
        !Array.isArray(link.rect) || link.rect.length !== 4 ||
        link.rect.some((value) => typeof value !== 'number' ||
          !Number.isFinite(value) || value < 0 || value > 1) ||
        link.rect[0] > link.rect[2] || link.rect[1] > link.rect[3]) {
      return 'The saved connector link positions or page identities are damaged.'
    }
    if (link.connectorFromMarkId === undefined && link.connectorToMarkId === undefined) continue
    if (typeof link.connectorFromMarkId !== 'string' || !link.connectorFromMarkId ||
        typeof link.connectorToMarkId !== 'string' || !link.connectorToMarkId ||
        link.connectorFromMarkId === link.connectorToMarkId) {
      return 'The saved connector link positions or page identities are damaged.'
    }
  }
  return undefined
}

function usesGraphicStamps(s: Partial<Session>): boolean {
  return !!Object.keys(s.graphicAssets ?? {}).length || !!s.graphicStamps?.length ||
    (Array.isArray(s.marks) && s.marks.some(mark => mark?.kind === 'graphic'))
}

/** Append to the record. No-op for human actions — see JournalEntry. */
export function record(
  session: Session,
  entry: { action: string; what: string; structural?: boolean; artifact?: JournalArtifact; undo?: StructuralUndo }
): Session {
  if (!session.activeRun) return session
  const seq = session.seq + 1
  const next: JournalEntry = {
    id: `je_${seq}`,
    at: new Date().toISOString(),
    by: 'agent',
    run: session.activeRun,
    action: entry.action,
    what: entry.what,
    ...(entry.structural ? { structural: true } : {}),
    ...(entry.structural && entry.undo ? { undo: entry.undo } : {}),
    ...(entry.artifact ? { artifact: entry.artifact } : {})
  }
  return { ...session, seq, journal: [...(session.journal ?? []), next] }
}

/**
 * Undo an agent run by removing everything it added.
 *
 * Deliberately NOT a snapshot restore. Restoring the binder to its pre-run
 * state would also discard whatever a person did while the agent worked, and
 * would mean storing a copy of the engagement record inside itself. Removing
 * stamped artifacts touches only the agent's own work.
 *
 * Structural changes that carry an `undo` are reversed newest first: a
 * rotation by the opposite turn, a reorder only while the page order is still
 * exactly what the agent left (a person's later reordering wins). Deletion and
 * the rest changed the binder rather than adding something removable, so they
 * survive and are reported instead of being silently left behind.
 *
 * Each structural change gets one chance. A revert settles every one the run had
 * made by then, reversed or skipped, so a page order that later happens to match
 * cannot reopen an old reversal (see `retiredEntryIds`).
 *
 * `structural` in the result lists the changes that were NOT undone. `retired`
 * counts moves and rotations an earlier revert settled without a record that it
 * reversed them; they are left alone, not replayed.
 */
export function revertRun(
  session: Session,
  run: string
): { session: Session; removed: number; reversed: number; retired: number; structural: JournalEntry[] } {
  const removed = revertibleRunItems(session, run)
  const drop = <T extends Provenance>(xs: T[] | undefined): T[] | undefined =>
    xs ? xs.filter((x) => x.run !== run) : xs
  const settled = retiredEntryIds(session)
  const alreadyReversed = reversedEntryIds(session)
  const runStructural = (session.journal ?? []).filter((e) => e.run === run && e.structural)
  const structural: JournalEntry[] = []
  const reversedIds: string[] = []
  let reversed = 0
  let retired = 0
  let pagesNow = session
  for (const entry of [...runStructural].reverse()) {
    const undo = entry.undo
    if (undo && settled.has(entry.id)) {
      if (!alreadyReversed.has(entry.id)) retired++
      continue
    }
    // A saved binder is untrusted input: check the recorded inverse's shape.
    if (undo?.kind === 'rotate' && Array.isArray(undo.pageIds) &&
        Number.isInteger(undo.degrees) && undo.degrees % 90 === 0) {
      const present = new Set(pagesNow.pages.map((p) => p.id))
      const ids = undo.pageIds.filter((id) => present.has(id))
      if (ids.length) {
        pagesNow = rotatePages(pagesNow, ids, -undo.degrees)
        reversed++
        reversedIds.push(entry.id)
        continue
      }
    } else if (undo?.kind === 'order' && Array.isArray(undo.before) && Array.isArray(undo.after) &&
        new Set(undo.before).size === undo.before.length) {
      const current = pagesNow.pages.map((p) => p.id)
      const unchanged = current.length === undo.after.length && current.every((id, i) => id === undo.after[i])
      const byId = new Map(pagesNow.pages.map((p) => [p.id, p]))
      if (unchanged && undo.before.length === current.length && undo.before.every((id) => byId.has(id))) {
        pagesNow = { ...pagesNow, pages: undo.before.map((id) => byId.get(id)!) }
        reversed++
        reversedIds.push(entry.id)
        continue
      }
    } else if (undo?.kind === 'crop' && Array.isArray(undo.pages) && undo.pages.every((page) =>
      page && typeof page.id === 'string' && (page.before === null || isPageCrop(page.before)) &&
      (page.after === null || isPageCrop(page.after)))) {
      // A person's later crop of the same page wins, as a later reorder does.
      const now = new Map(pagesNow.pages.map((page) => [page.id, page]))
      const present = undo.pages.filter((page) => now.has(page.id))
      if (present.length && present.every((page) => sameCrop(now.get(page.id)!.crop, page.after ?? undefined))) {
        const back = cropPages(pagesNow, present.map(({ id, before }) => before ? { id, crop: before } : { id }))
        if ('session' in back) {
          pagesNow = back.session
          reversed++
          reversedIds.push(entry.id)
          continue
        }
      }
    }
    structural.unshift(entry)
  }

  let next: Session = {
    // Built on the reversed state, so turned marks and restored order survive.
    ...pagesNow,
    ...(pagesNow.marks ? { marks: drop(pagesNow.marks)! } : {}),
    ...(pagesNow.links ? { links: drop(pagesNow.links)! } : {}),
    ...(pagesNow.tapes ? { tapes: drop(pagesNow.tapes)! } : {}),
    ...(pagesNow.shapes ? { shapes: drop(pagesNow.shapes)! } : {}),
    ...(pagesNow.bookmarks ? { bookmarks: drop(pagesNow.bookmarks)! } : {})
  }
  // The revert is itself part of the record — including what it could not undo.
  const seq = next.seq + 1
  next = {
    ...next,
    seq,
    journal: [
      ...(next.journal ?? []),
      {
        id: `je_${seq}`,
        at: new Date().toISOString(),
        by: 'human',
        action: 'revert_run',
        reverted: run,
        ...(reversedIds.length ? { reversed: reversedIds } : {}),
        what:
          `Reverted ${run}: removed ${removed} agent item(s)` +
          (reversed ? `; reversed ${reversed} page order, rotation or crop change(s)` : '') +
          (structural.length
            ? `; ${structural.length} structural change(s) could not be undone`
            : '') +
          (retired ? `; ${retired} page order, rotation or crop change(s) left alone after an earlier undo` : '')
      }
    ]
  }
  return { session: next, removed, reversed, retired, structural }
}

/**
 * Structural entries an earlier `revert_run` settled, whether it reversed or
 * skipped them. Read from the journal, so it is saved with the binder, and an app
 * undo of the revert restores eligibility along with the journal.
 *
 * Binders written before `reverted` existed name the run only in the entry's
 * text, and may not say which changes were reversed. Those count too: replaying a
 * reversal that already happened would turn or move pages a second time.
 */
export function retiredEntryIds(session: Session): Set<string> {
  const retired = reversedEntryIds(session)
  const earlier = new Map<string, string[]>()
  for (const entry of session.journal ?? []) {
    if (entry.action === 'revert_run') {
      for (const [run, ids] of earlier) {
        const names = typeof entry.reverted === 'string'
          ? entry.reverted === run
          : typeof entry.what === 'string' && entry.what.startsWith(`Reverted ${run}: `)
        if (names) for (const id of ids) retired.add(id)
      }
    } else if (entry.run && entry.structural) {
      const ids = earlier.get(entry.run)
      if (ids) ids.push(entry.id)
      else earlier.set(entry.run, [entry.id])
    }
  }
  return retired
}

/**
 * Structural entries a `revert_run` recorded as reversed. A saved binder is
 * untrusted: only string ids on `revert_run` entries count.
 */
export function reversedEntryIds(session: Session): Set<string> {
  const spent = new Set<string>()
  for (const entry of session.journal ?? []) {
    if (entry.action !== 'revert_run' || !Array.isArray(entry.reversed)) continue
    for (const id of entry.reversed) if (typeof id === 'string') spent.add(id)
  }
  return spent
}

/**
 * Everything Undo will actually remove from one agent run.
 *
 * Keep the history panel's number and `revertRun` on this one calculation. A
 * link used to be removed by Undo but omitted from the button's count, so the
 * interface promised a smaller operation than it performed.
 */
export function revertibleRunItems(session: Session, run: string): number {
  const mine = <T extends Provenance>(xs: T[] | undefined): number =>
    (xs ?? []).filter((x) => x.run === run).length
  return (
    mine(session.marks) +
    mine(session.tapes) +
    mine(session.shapes) +
    mine(session.links) +
    mine(session.bookmarks)
  )
}

/** What an agent has touched in this binder — the reviewer's summary. */
export function agentWork(session: Session): {
  runs: string[]
  marks: number
  tapes: number
  shapes: number
  links: number
  bookmarks: number
} {
  const byAgent = <T extends Provenance>(xs: T[] | undefined): number =>
    (xs ?? []).filter((x) => x.by === 'agent').length
  return {
    runs: [...new Set((session.journal ?? []).map((e) => e.run).filter(Boolean) as string[])],
    marks: byAgent(session.marks),
    tapes: byAgent(session.tapes),
    shapes: byAgent(session.shapes),
    links: byAgent(session.links),
    bookmarks: byAgent(session.bookmarks)
  }
}

/**
 * AI-created page items named in the status bar: marks, tapes and shapes.
 *
 * Links are the click-through mechanics attached to marks, so including them
 * would make a pair of visible connector marks count four times. Bookmarks are
 * navigation, reported in the history rather than mixed into page annotations.
 */
export function agentCreatedItems(session: Session): number {
  const work = agentWork(session)
  return work.marks + work.tapes + work.shapes
}

/**
 * Attribution to stamp on something being created right now.
 *
 * Empty when no run is active, so a person's work carries no extra fields and
 * a session written by hand is byte-identical to one from before attribution.
 */
export function stamp(session: Session): Provenance {
  return session.activeRun ? { by: 'agent', run: session.activeRun } : {}
}

export function addMark(
  session: Session,
  mark: Omit<Mark, 'id' | 'created' | 'author'> & { author?: string }
): { session: Session; id: string } {
  const seq = session.seq + 1
  const id = `mk_${seq}`
  const placed = new Date()
  const next: Mark = {
    ...mark,
    ...stamp(session),
    id,
    author: mark.author ?? session.reviewer ?? '',
    created: placed.toISOString(),
    ...(mark.kind === 'date' ? { text: undefined, date: localCalendarDate(placed) } : {})
  }
  const updated = { ...session, seq, marks: [...(session.marks ?? []), next] }
  if (mark.kind === 'graphic') checkGraphicState(updated)
  return { session: updated, id }
}

/**
 * Record a cross-page reference. Both ends are page ids, so the link is
 * correct after any reorder — see the note on `Link`.
 */
export function addLink(
  session: Session,
  link: Omit<Link, 'id' | 'created'>
): { session: Session; id: string } {
  const seq = session.seq + 1
  const id = `ln_${seq}`
  const next: Link = { ...link, ...stamp(session), id, created: new Date().toISOString() }
  return { session: { ...session, seq, links: [...(session.links ?? []), next] }, id }
}

export function updateMark(session: Session, id: string, patch: Partial<Mark>): Session {
  const finiteClamp = (value: number | undefined, current: number, min: number, max: number): number =>
    value === undefined || !Number.isFinite(value) ? current : Math.min(max, Math.max(min, value))
  return {
    ...session,
    marks: (session.marks ?? []).map((m) => {
      if (m.id !== id) return m
      // Identity and timestamp fields are evidence, not inspector inputs.
      const {
        id: _id,
        page: _page,
        kind: _kind,
        created: _created,
        date: _date,
        assetId: _assetId,
        meaning: _meaning,
        peerMarkId: _peerMarkId,
        refTarget: _refTarget,
        ...editable
      } = patch
      if (m.kind === 'date' || m.kind === 'graphic') delete editable.text
      return {
        ...m,
        ...editable,
        // keep a mark on its page and inside it
        nx: finiteClamp(patch.nx, m.nx, 0, 1),
        ny: finiteClamp(patch.ny, m.ny, 0, 1),
        size: finiteClamp(patch.size, m.size, MARK_SIZE_MIN, MARK_SIZE_MAX)
      }
    })
  }
}

export function removeMarks(session: Session, ids: string[]): Session {
  const set = new Set(ids)
  return { ...session, marks: (session.marks ?? []).filter((m) => !set.has(m.id)) }
}

export function marksOnPage(session: Session, pageId: string | null): Mark[] {
  if (!pageId) return []
  return (session.marks ?? []).filter((m) => m.page === pageId)
}

/** Marks grouped by page id — one pass, for views that render every page. */
export function marksByPage(session: Session): Map<string, Mark[]> {
  const out = new Map<string, Mark[]>()
  for (const m of session.marks ?? []) {
    const list = out.get(m.page)
    if (list) list.push(m)
    else out.set(m.page, [m])
  }
  return out
}

// -------------------------------------------------------------- page status

export function statusDefs(session: Session): StatusDef[] {
  return session.statusDefs ?? DEFAULT_STATUS_DEFS
}

export function statusParts(session: Session): StatusParts {
  return { ...DEFAULT_STATUS_PARTS, ...(session.statusParts ?? {}) }
}

export function pageStatus(session: Session, pageId: string): PageStatus | null {
  return session.statuses?.[pageId] ?? null
}

export function statusOf(session: Session, pageId: string): StatusDef | null {
  const st = pageStatus(session, pageId)
  if (!st) return null
  return statusDefs(session).find((d) => d.id === st.status) ?? null
}

/** Apply a status to pages. Applying a second one REPLACES the first — a page
 *  is in one state, not several. */
export function setPageStatus(
  session: Session,
  pageIds: string[],
  statusId: string,
  by = '',
  footingExceptionId?: string
): Session {
  const at = new Date().toISOString()
  // The same signal stamp() uses: an open run means an agent is doing this.
  const provenance = session.activeRun ? { agent: true, run: session.activeRun } : {}
  const statuses = { ...(session.statuses ?? {}) }
  for (const id of pageIds) {
    statuses[id] = { status: statusId, ...(by ? { by } : {}), at, ...provenance,
      ...(footingExceptionId ? { footingExceptionId } : {}) }
  }
  return { ...session, statuses }
}

export function clearPageStatus(session: Session, pageIds: string[]): Session {
  const statuses = { ...(session.statuses ?? {}) }
  for (const id of pageIds) delete statuses[id]
  return { ...session, statuses }
}

/** How many pages sit in each status, plus how many have none. */
export function statusCounts(session: Session): { byId: Record<string, number>; unset: number } {
  const byId: Record<string, number> = {}
  for (const d of statusDefs(session)) byId[d.id] = 0
  let unset = 0
  for (const p of session.pages) {
    const st = session.statuses?.[p.id]
    if (st && byId[st.status] !== undefined) byId[st.status]++
    else unset++
  }
  return { byId, unset }
}

/** The stamp's centre for a corner, in normalized display coordinates. */
export function statusStampAnchor(corner: StatusParts['corner']): { nx: number; ny: number } {
  const near = 0.14
  const far = 0.07
  return {
    nx: corner === 'tl' || corner === 'bl' ? near : 1 - near,
    ny: corner === 'tl' || corner === 'tr' ? far : 1 - far
  }
}

// --------------------------------------------------------------------- shapes

export function arrowHeadVertices(x1: number, y1: number, x2: number, y2: number, stroke: number, scale = 1): [number, number][] {
  const length = Math.max(stroke * 4, 6) * scale
  const angle = Math.atan2(y2 - y1, x2 - x1)
  const spread = 24 * Math.PI / 180
  return [angle - spread, angle + spread].map(direction => [
    x2 - length * Math.cos(direction), y2 - length * Math.sin(direction)
  ])
}

const clamp01 = (v: number): number => Math.min(1, Math.max(0, v))

export function addShape(
  session: Session,
  shape: Omit<Shape, 'id' | 'created' | 'author'> & { author?: string }
): { session: Session; id: string } {
  const seq = session.seq + 1
  const id = `sh_${seq}`
  const next: Shape = {
    ...shape,
    // Same stamp as addMark/addLink. This was missing while shapes could only
    // come from the toolbar — invisible then, because a human drew every one.
    // The moment an agent can draw, its shapes would have been recorded as a
    // person's work and revertRun, which filters on `run`, would have left
    // them behind on a binder someone signs.
    ...stamp(session),
    id,
    nx: clamp01(shape.nx),
    ny: clamp01(shape.ny),
    nx2: clamp01(shape.nx2),
    ny2: clamp01(shape.ny2),
    author: shape.author ?? session.reviewer ?? '',
    created: new Date().toISOString()
  }
  return { session: { ...session, seq, shapes: [...(session.shapes ?? []), next] }, id }
}

export function updateShape(session: Session, id: string, patch: Partial<Shape>): Session {
  return {
    ...session,
    shapes: (session.shapes ?? []).map((s) =>
      s.id === id
        ? {
            ...s,
            ...patch,
            nx: patch.nx === undefined ? s.nx : clamp01(patch.nx),
            ny: patch.ny === undefined ? s.ny : clamp01(patch.ny),
            nx2: patch.nx2 === undefined ? s.nx2 : clamp01(patch.nx2),
            ny2: patch.ny2 === undefined ? s.ny2 : clamp01(patch.ny2),
            width:
              patch.width === undefined
                ? s.width
                : Math.min(SHAPE_WIDTH_MAX, Math.max(SHAPE_WIDTH_MIN, patch.width))
          }
        : s
    )
  }
}

/**
 * Slide a shape by a normalized delta, keeping BOTH corners on the page. Moving
 * is clamped as a whole so a shape never silently deforms when dragged into an
 * edge — which is what per-corner clamping would do.
 */
export function moveShape(session: Session, id: string, dx: number, dy: number): Session {
  const s = (session.shapes ?? []).find((x) => x.id === id)
  if (!s) return session
  const clampedDx = Math.min(1 - Math.max(s.nx, s.nx2), Math.max(-Math.min(s.nx, s.nx2), dx))
  const clampedDy = Math.min(1 - Math.max(s.ny, s.ny2), Math.max(-Math.min(s.ny, s.ny2), dy))
  return updateShape(session, id, {
    nx: s.nx + clampedDx,
    ny: s.ny + clampedDy,
    nx2: s.nx2 + clampedDx,
    ny2: s.ny2 + clampedDy
  })
}

/** Which grab handle is being dragged. */
export type ShapeHandle = 'nw' | 'ne' | 'se' | 'sw' | 'a' | 'b'

/**
 * The new corner set after dragging one handle to (nx, ny).
 *
 * Box shapes are rewritten as (min, max), so the stored corners end up
 * normalized however the user originally dragged them out — that is what keeps
 * the handle mapping honest on a shape drawn right-to-left. Lines and arrows
 * keep their direction: the second point is the arrow head.
 */
export function resizeShape(
  s: Shape,
  handle: ShapeHandle,
  nx: number,
  ny: number
): Partial<Shape> {
  if (s.kind === 'line' || s.kind === 'arrow') {
    return handle === 'a' ? { nx, ny } : { nx2: nx, ny2: ny }
  }
  let x0 = Math.min(s.nx, s.nx2)
  let x1 = Math.max(s.nx, s.nx2)
  let y0 = Math.min(s.ny, s.ny2)
  let y1 = Math.max(s.ny, s.ny2)
  if (handle === 'nw' || handle === 'sw') x0 = nx
  else x1 = nx
  if (handle === 'nw' || handle === 'ne') y0 = ny
  else y1 = ny
  return {
    nx: Math.min(x0, x1),
    ny: Math.min(y0, y1),
    nx2: Math.max(x0, x1),
    ny2: Math.max(y0, y1)
  }
}

export function removeShapes(session: Session, ids: string[]): Session {
  const set = new Set(ids)
  return { ...session, shapes: (session.shapes ?? []).filter((s) => !set.has(s.id)) }
}

export function shapesOnPage(session: Session, pageId: string | null): Shape[] {
  if (!pageId) return []
  return (session.shapes ?? []).filter((s) => s.page === pageId)
}

/** Is this drag big enough to be a shape, or was it a stray click? */
export const SHAPE_MIN_DRAG = 0.004

export function isDragMeaningful(nx: number, ny: number, nx2: number, ny2: number): boolean {
  return Math.abs(nx2 - nx) >= SHAPE_MIN_DRAG || Math.abs(ny2 - ny) >= SHAPE_MIN_DRAG
}

// --------------------------------------------------------------- image pages

/**
 * Where an image sits on the page it becomes.
 *
 * MUST match engine images.py (LETTER, MARGIN, `_layout`). Marks are stored in
 * normalized PAGE coordinates, so if the app's preview frames the picture
 * differently from the export, a tick placed on a receipt lands somewhere else
 * in the PDF. `verify:model` compares the two implementations directly rather
 * than trusting them to agree.
 *
 * Lives in the model, not the render layer, because it decides page geometry —
 * and because the render layer can't be imported outside a browser build.
 */
const LETTER: readonly [number, number] = [612, 792]
const IMAGE_MARGIN = 18

export interface ImageLayout {
  /** Page size in points, before any user rotation. */
  pageW: number
  pageH: number
  /** Image rect within the page, measured from the TOP-left. */
  x: number
  y: number
  w: number
  h: number
}

/** Fit to Letter, auto-oriented: a portrait image gets a portrait page. */
export function imageLayout(imgW: number, imgH: number): ImageLayout {
  const [pw, ph] = imgH >= imgW ? LETTER : [LETTER[1], LETTER[0]]
  const scale = Math.min((pw - 2 * IMAGE_MARGIN) / imgW, (ph - 2 * IMAGE_MARGIN) / imgH)
  const w = imgW * scale
  const h = imgH * scale
  // Centred, so measuring y from the top matches the engine measuring from the
  // bottom — no flip is needed here, and none should ever creep in.
  return { pageW: pw, pageH: ph, x: (pw - w) / 2, y: (ph - h) / 2, w, h }
}

// ---------------------------------------------------------------------- tapes

/**
 * Tape geometry. Must match engine appearance.py — the on-screen card and the
 * exported card are the same object at two moments, and a preparer who lines a
 * tape up beside a number expects it to still be there after export.
 */
export const TAPE_FONT_SIZE = 9
export const TAPE_LINE_HEIGHT = 11
export const TAPE_PAD = 6
export const TAPE_CHAR_W = TAPE_FONT_SIZE * 0.6 // Courier advance = 0.6 em

/**
 * A tape's metrics at a given point size — the mirror of engine
 * appearance.tape_metrics. Both sides derive every dimension from the font, so
 * a resized tape cannot be one shape in the preview and another in the PDF.
 */
export function tapeMetrics(size?: number): { charW: number; lineH: number; pad: number } {
  const font = Math.max(TAPE_SIZE_MIN, Math.min(TAPE_SIZE_MAX, size ?? TAPE_FONT_SIZE))
  const k = font / TAPE_FONT_SIZE
  return { charW: font * 0.6, lineH: TAPE_LINE_HEIGHT * k, pad: TAPE_PAD * k }
}

/**
 * Sum in whole cents.
 *
 * Money summed as floats gives 1490.0000000001, and a workpaper total that
 * doesn't foot to the cent is a defect, not a rounding curiosity.
 */
/**
 * The running total after each line — 10-key chain semantics: every operator
 * applies to the total so far, not to a column of independent addends.
 *
 * Arithmetic is carried in INTEGER CENTS and rounded at every step, which is
 * what a physical adding machine does and what makes the tape auditable: each
 * printed line is exact, so the figures shown always foot to the total shown.
 * Carrying full precision and rounding only at the end produces tapes whose
 * printed lines do not add up to their printed total — indefensible in a
 * workpaper.
 */
export function tapeRunning(entries: TapeEntry[]): number[] {
  return tapeRunningCents(entries).map((cents) => cents / 100)
}

/** Integer cent replay shared with read-only aggregations; same 10-key steps. */
export function tapeRunningCents(entries: TapeEntry[]): number[] {
  let cents = 0
  return entries.map((e, i) => {
    const v = e.value
    if (i === 0) {
      // The first line seeds the total. Starting a tape with × or ÷ against an
      // implicit zero would silently zero the whole thing.
      cents = Math.round((e.op === '-' ? -v : v) * 100)
    } else if (e.op === '+') {
      cents = cents + Math.round(v * 100)
    } else if (e.op === '-') {
      cents = cents - Math.round(v * 100)
    } else if (e.op === '×') {
      cents = Math.round(cents * v)
    } else if (e.op === '÷') {
      // Division by zero leaves the total untouched rather than producing
      // Infinity. The UI refuses to commit such a line; a hand-edited or
      // agent-written session must not be able to poison a total.
      if (v !== 0) cents = Math.round(cents / v)
    }
    return cents
  })
}

export function tapeTotal(entries: TapeEntry[]): number {
  const running = tapeRunning(entries)
  return running.length ? running[running.length - 1] : 0
}

/** Accept a bare number as a "+" line — the old shape, and a convenient input. */
export function toTapeEntry(v: TapeEntry | number): TapeEntry {
  if (typeof v === 'number') {
    return v < 0 ? { value: -v, op: '-' } : { value: v, op: '+' }
  }
  const op = (TAPE_OPS as readonly string[]).includes(v.op) ? v.op : '+'
  return { value: v.value, op, ...(v.note ? { note: v.note } : {}), ...(v.source ? { source: v.source } : {}),
    ...(v.addedBy === 'agent' ? { addedBy: 'agent' as const } : {}) }
}

/** "1,200.00" / "-50.00" — adding-machine convention, minus sign not parens. */
export function formatAmount(value: number): string {
  const neg = value < 0 || Object.is(value, -0)
  const abs = Math.abs(value)
  const [whole, frac] = abs.toFixed(2).split('.')
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${neg ? '-' : ''}${grouped}.${frac}`
}

/**
 * A tape line's own figure, as the arithmetic used it. An added or subtracted
 * line prints the cents that went into the total; a × or ÷ figure prints every
 * decimal place keyed, because a rate shown as 0.10 cannot reproduce a result
 * worked out at 0.1049.
 */
export function formatTapeAmount(entry: Pick<TapeEntry, 'value' | 'op'>, first = false): string {
  const { value, op } = entry
  if (first) return formatAmount((op === '-' ? -Math.round(-value * 100) : Math.round(value * 100)) / 100)
  if (op === '+' || op === '-') return formatAmount(Math.round(value * 100) / 100)
  let places = 2
  while (places < 20 && Number(value.toFixed(places)) !== value) places += 1
  if (places === 2) return formatAmount(value)
  const [whole, frac] = Math.abs(value).toFixed(places).split('.')
  return `${value < 0 ? '-' : ''}${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${frac}`
}

/**
 * Parse what the 10-key buffer holds into a number, or null if it isn't one.
 * Accepts what a preparer actually types: "1200", "1200.5", "1,200.50", ".75".
 */
/**
 * A money figure as it appears on a workpaper, in whole CENTS.
 *
 * Comparison is the whole job of a tie-out, so this is deliberately stricter
 * and broader than parseAmount — broader because a real workpaper writes
 * negatives as "(350.67)", which is the accounting convention and which
 * parseAmount reads as nothing at all; stricter because anything it cannot
 * read with certainty returns null rather than a guess. A figure guessed wrong
 * in a tie-out is worse than a figure not read: it agrees confidently.
 *
 * Cents, not floats: 0.1 + 0.2 is a rounding error a reviewer cannot see and
 * cannot forgive on a balance sheet.
 */
export interface MoneyRead {
  cents: number
  /** How it was read, when a reader might not agree — surfaced to the reviewer. */
  as?: string
}

export function parseMoney(raw: string): MoneyRead | null {
  let text = String(raw)
    .replace(/[\u00a0\u2007\u202f\s]/g, '')
    .replace(/[\u2212\u2013\u2014]/g, '-')
  if (!text) return null

  let negative = false
  let note: string | undefined
  // Accounting negatives: (350.67). Also seen as a trailing minus in ledger
  // exports, and as CR in some trial balances — the last is NOT assumed,
  // because whether a credit is negative depends on the schedule.
  if (/^\((.*)\)$/.test(text)) {
    negative = true
    note = 'read as a negative — parentheses'
    text = text.replace(/^\(|\)$/g, '')
  } else if (/-$/.test(text)) {
    negative = true
    note = 'read as a negative — trailing minus'
    text = text.slice(0, -1)
  }

  text = text.replace(/^[$£€]/, '').replace(/[$£€]$/, '')
  if (text.startsWith('-')) {
    negative = true
    text = text.slice(1)
  }
  // Thousands separators only in the grouping positions; a bare "1,2" is not a
  // number anyone wrote on purpose.
  if (text.includes(',')) {
    if (!/^\d{1,3}(,\d{3})*(\.\d+)?$/.test(text)) return null
    text = text.replace(/,/g, '')
  }
  if (!/^(\d+(\.\d*)?|\.\d+)$/.test(text)) return null

  const [whole, frac = ''] = text.split('.')
  if (frac.length > 2) {
    // More precision than money has. Rounding it silently would hide a real
    // difference, so say what was done.
    note = `${note ? `${note}; ` : ''}rounded from ${text} to 2 decimals`
  }
  // Integer arithmetic the whole way. Number('1.005') * 100 is 100.4999…, so
  // rounding the product gives 1.00 where a workpaper says 1.01 — a systematic
  // error at exactly the boundary where money rounds.
  const digits = frac.padEnd(3, '0')
  let cents = Number(whole || '0') * 100 + Number(digits.slice(0, 2))
  if (Number(digits[2]) >= 5) cents += 1
  if (!Number.isFinite(cents)) return null
  return { cents: negative ? -cents : cents, ...(note ? { as: note } : {}) }
}

/** Cents back to the way a workpaper writes it. */
export function formatCents(cents: number): string {
  return `${cents < 0 ? '(' : ''}${formatAmount(Math.abs(cents) / 100)}${cents < 0 ? ')' : ''}`
}

export function parseAmount(raw: string): number | null {
  const cleaned = raw.replace(/,/g, '').trim()
  if (!/^-?(\d+(\.\d*)?|\.\d+)$/.test(cleaned)) return null
  const n = Number(cleaned)
  return Number.isFinite(n) ? n : null
}

/**
 * The tape exactly as it will be drawn — the columnar adding-machine grid:
 *
 *     1 - 0 |          |            |   |
 *     1 - 1 | Fees     |   1,200.00 | + |  1,200.00
 *     1 - 2 | Fees     |     340.00 | + |  1,540.00
 *     1 - 3 | x 35%    |       0.35 | × |    539.00
 *     1 - T | Total    |            | * |    539.00
 *
 * Section-and-line labels make every figure addressable, which is what turns a
 * column of numbers into something a reviewer can point at.
 *
 * The RESULT column is what makes × and ÷ verifiable: an operand alone
 * ("0.35") says nothing without the running value it acted on. The column is
 * omitted entirely on a tape that only adds and subtracts, where the amounts
 * already foot by eye and a second number column is just noise.
 *
 * The engine draws these strings verbatim in Courier, so padding with spaces IS
 * the alignment.
 */
export function tapeEntryLineIndex(tape: Tape, entryIndex: number): number {
  return (tape.title?.trim() ? 2 : 1) + entryIndex
}

export function tapeLines(tape: Tape, opts: { includeVariance?: boolean; includeStatedSource?: boolean } = {}): string[] {
  const section = tape.section ?? 1
  const running = tapeRunning(tape.entries)
  // A chain operator is what makes the running value worth showing.
  const showResult = tape.entries.some((e) => e.op === '×' || e.op === '÷')

  const rows = tape.entries.map((e, i) => ({
    label: `${section} - ${i + 1}`,
    note: e.note?.trim() ?? '',
    amount: formatTapeAmount(e, i === 0),
    op: e.op,
    result: formatAmount(running[i])
  }))
  const total = formatAmount(tapeTotal(tape.entries))
  const varianceCents = tape.footing && Number.isSafeInteger(tape.footing.expectedCents)
    ? Math.round(tapeTotal(tape.entries) * 100) - tape.footing.expectedCents
    : null
  const variance = varianceCents !== null && opts.includeVariance !== false
    ? `${varianceCents < 0 ? '-' : '+'}${formatAmount(Math.abs(varianceCents) / 100)}`
    : null
  const headLabel = `${section} - 0`
  const totalLabel = `${section} - T`
  const varianceLabel = `${section} - V`
  const statedLabel = `${section} - S`
  const stated = !!tape.footing?.statedSource && opts.includeVariance !== false && opts.includeStatedSource !== false

  const labelW = Math.max(headLabel.length, totalLabel.length, varianceLabel.length, statedLabel.length, ...rows.map((r) => r.label.length))
  const noteW = Math.max(8, ...rows.map((r) => r.note.length), 'Variance'.length, stated ? 'Stated total'.length : 0)
  const statedAmount = stated ? formatCents(tape.footing!.expectedCents) : ''
  const amtW = Math.max(total.length, variance?.length ?? 0, statedAmount.length, ...rows.map((r) => r.amount.length), 8)
  const resW = Math.max(total.length, variance?.length ?? 0, statedAmount.length, ...rows.map((r) => r.result.length), 8)

  // The op column is one character wide even when empty, or the header row
  // comes out a character short and the card's right edge looks ragged.
  const line = (label: string, note: string, amount: string, op: string, result: string): string =>
    `${label.padEnd(labelW)} | ${note.padEnd(noteW)} | ${amount.padStart(amtW)} | ${op.padEnd(1)}` +
    (showResult ? ` | ${result.padStart(resW)}` : '')

  const gridW = line(headLabel, '', '', '', '').length
  const title = tape.title?.trim() ?? ''
  return [
    ...(title ? [title.padEnd(gridW)] : []),
    line(headLabel, '', '', '', ''),
    ...rows.map((r) => line(r.label, r.note, r.amount, r.op, r.result)),
    // On a chain tape the total belongs in the Result column, under the running
    // values it continues — not in the operand column.
    showResult
      ? line(totalLabel, 'Total', '', '*', total)
      : line(totalLabel, 'Total', total, '*', ''),
    ...(stated ? [showResult
      ? line(statedLabel, 'Stated total', '', '', formatCents(tape.footing!.expectedCents))
      : line(statedLabel, 'Stated total', formatCents(tape.footing!.expectedCents), '', '')] : []),
    ...(variance === null ? [] : [showResult
      ? line(varianceLabel, 'Variance', '', '', variance)
      : line(varianceLabel, 'Variance', variance, '', '')])
  ]
}

/**
 * Why turning these pages would cut off a calculator tape, or null. A tape stays
 * upright when its page turns, so one that fits a wide page can overhang a
 * narrow one and hide its amounts. One that already overhangs is not blocked:
 * turning may be how it gets fixed.
 */
export function rotationTapeError(session: Session, ids: string[], delta: number): string | null {
  const turned = rotatePages(session, ids, delta)
  const cut = (session.tapes ?? []).find((tape) => ids.includes(tape.page) &&
    !tapeFitError(tape, session.pages.find((page) => page.id === tape.page)) &&
    !!tapeFitError(tape, turned.pages.find((page) => page.id === tape.page)))
  return cut
    ? `The calculator tape on page ${session.pages.findIndex((page) => page.id === cut.page) + 1} would be cut off if the page is turned. ` +
      'Make the tape smaller or split it, then turn the page.'
    : null
}

/** Displayed size of a tape in points — mirrors engine appearance.tape_size. */
export function tapeSize(tape: Tape): { w: number; h: number } {
  const lines = tapeLines(tape)
  const maxChars = Math.max(1, ...lines.map((l) => l.length))
  return {
    w: maxChars * tapeMetrics(tape.size).charW + 2 * tapeMetrics(tape.size).pad,
    h: lines.length * tapeMetrics(tape.size).lineH + 2 * tapeMetrics(tape.size).pad
  }
}

export const TAPE_FIT_ERROR = 'This calculator tape is larger than the page, so amounts would be cut off. Split it into shorter tapes.'

export function tapeFitError(tape: Tape, page: BinderPage | undefined): string | null {
  if (!page) return null
  const size = pageSize(page)
  const card = tapeSize(tape)
  return card.w > size.w || card.h > size.h
    ? TAPE_FIT_ERROR
    : null
}

export function addTape(
  session: Session,
  tape: Omit<Tape, 'id' | 'created' | 'author'> & { author?: string }
): { session: Session; id: string } {
  const seq = session.seq + 1
  const id = `tp_${seq}`
  const next: Tape = {
    ...tape,
    // An agent's tape labels each line too, so a line a person adds later still reads as theirs.
    ...(session.activeRun ? { entries: tape.entries.map((entry) => ({ ...entry, addedBy: 'agent' as const })) } : {}),
    ...stamp(session),
    id,
    author: tape.author ?? session.reviewer ?? '',
    created: new Date().toISOString()
  }
  if (next.footing?.statedSource) {
    const error = statedSourceError(session, next)
    if (error || !tapeSourceAvailable(session, next.footing.statedSource)) throw new Error(error ?? 'The stated-total source is unavailable.')
  }
  return { session: { ...session, seq,
    ...(next.footing?.statedSource ? { formatVersion: STATED_SOURCE_SESSION_VERSION } : {}),
    tapes: [...(session.tapes ?? []), next] }, id }
}

export function updateTape(session: Session, id: string, patch: Partial<Tape>): Session {
  const tape = session.tapes?.find((t) => t.id === id)
  if (tape?.footing && Object.prototype.hasOwnProperty.call(patch, 'footing') && patch.footing !== tape.footing) return session
  if (tape && patch.footing?.statedSource &&
      (statedSourceError(session, { ...tape, ...patch }) || !tapeSourceAvailable(session, patch.footing.statedSource))) return session
  if (tape?.footing?.statedSource && patch.entries?.some((entry) =>
    entry && samePrintedOccurrence(entry.source, tape.footing!.statedSource!, session.pages))) return session
  if (tape?.footing && patch.entries && (tape.entries.length !== patch.entries.length ||
    tape.entries.some((e, i) => e.value !== patch.entries![i].value || e.op !== patch.entries![i].op))) return session
  return {
    ...session,
    ...(patch.footing?.statedSource ? { formatVersion: STATED_SOURCE_SESSION_VERSION } : {}),
    tapes: (session.tapes ?? []).map((t) =>
      t.id === id
        ? {
            ...t,
            ...patch,
            nx: patch.nx === undefined ? t.nx : Math.min(1, Math.max(0, patch.nx)),
            ny: patch.ny === undefined ? t.ny : Math.min(1, Math.max(0, patch.ny))
          }
        : t
    )
  }
}

/** Save the comparison once. The open finding records the figures as checked. */
export function compareTapeToStated(session: Session, tapeId: string, expectedTotal: string, statedSource?: TapeSource):
  { session: Session } | { error: string } {
  const tape = session.tapes?.find((t) => t.id === tapeId)
  if (!tape || !tape.entries.length) return { error: 'Add a tape line before checking the stated total.' }
  if (tape.footing) return { error: 'This comparison is already recorded. Start a new tape to revise it.' }
  const used = new Set<string>()
  for (const entry of tape.entries) {
    if (!entry.source) continue
    if (!tapeSourceAvailable(session, entry.source)) return { error: 'Relink the unavailable source before checking this tape.' }
    const key = JSON.stringify([entry.source.page, entry.source.rect])
    if (used.has(key)) return { error: 'This tape counts the same printed occurrence twice. Select distinct source figures.' }
    used.add(key)
  }
  const expected = parseMoney(expectedTotal)
  const running = tapeRunningCents(tape.entries)
  const sum = running[running.length - 1]
  if (!expected || !Number.isSafeInteger(expected.cents) || !Number.isSafeInteger(sum) ||
    !Number.isSafeInteger(sum - expected.cents)) return { error: 'Enter a stated total within the supported whole-cent range.' }
  if (statedSource) {
    const error = statedSourceError(session, { ...tape, footing: { expectedCents: expected.cents, toleranceCents: 0, statedSource } })
    if (error) return { error }
    if (!tapeSourceAvailable(session, statedSource)) return { error: 'The stated-total source is unavailable. Select the printed figure again.' }
  }
  const footing = { expectedCents: expected.cents, toleranceCents: 0, ...(statedSource ? { statedSource } : {}) }
  const fitError = tapeFitError({ ...tape, footing }, session.pages.find(page => page.id === tape.page))
  if (fitError) return { error: fitError }
  const checked = updateTape(session, tape.id, { footing })
  const linked = statedSource ? { ...checked, formatVersion: STATED_SOURCE_SESSION_VERSION } : checked
  if (sum === expected.cents) return { session: linked }
  const detail = `${tape.title || 'Calculator tape'} — DOES NOT FOOT. The lines add to ${formatCents(sum)}, ` +
    `the page states ${formatCents(expected.cents)}. Difference ${formatCents(sum - expected.cents)}.`
  return recordFootingException(linked, { page: tape.page, tapeId, detail })
}

/** Key one more line onto a tape. */
export function pushTapeEntry(
  session: Session,
  id: string,
  entry: TapeEntry | number
): Session {
  const tape = (session.tapes ?? []).find((t) => t.id === id)
  if (!tape) return session
  return updateTape(session, id, { entries: [...tape.entries, toTapeEntry(entry)] })
}

/** Undo the last keyed line — the ⌫ a preparer reaches for on a mis-key. */
export function popTapeEntry(session: Session, id: string): Session {
  const tape = (session.tapes ?? []).find((t) => t.id === id)
  if (!tape || tape.entries.length === 0) return session
  return updateTape(session, id, { entries: tape.entries.slice(0, -1) })
}

/** Edit one line in place — its figure, its operator, or its note. */
export function updateTapeEntry(
  session: Session,
  id: string,
  index: number,
  patch: Partial<TapeEntry>
): Session {
  const tape = (session.tapes ?? []).find((t) => t.id === id)
  if (!tape || index < 0 || index >= tape.entries.length) return session
  const entries = tape.entries.map((e, i) => {
    if (i !== index) return e
    // Figure edits and notes never rewrite who originally appended the line.
    const { addedBy: _ignored, ...editable } = patch
    const next = { ...e, ...editable }
    if (!('source' in patch) &&
      ((patch.value !== undefined && patch.value !== e.value) || (patch.op !== undefined && patch.op !== e.op))) {
      delete next.source
    }
    return next
  })
  return updateTape(session, id, { entries })
}

/** Remove one line, so a mis-key in the middle doesn't mean retyping the tape. */
export function removeTapeEntry(session: Session, id: string, index: number): Session {
  const tape = (session.tapes ?? []).find((t) => t.id === id)
  if (!tape || index < 0 || index >= tape.entries.length) return session
  return updateTape(session, id, { entries: tape.entries.filter((_, i) => i !== index) })
}

/**
 * One keystroke of the 10-key, as a pure transition. The UI and the on-screen
 * keypad both route through this shape, and it is what lets "5 × 5 =" be
 * verified without a DOM.
 *
 *   + and -  are POSTFIX (adding-machine): commit this figure with that sign.
 *   × and ÷  are INFIX (calculator): set the operator for the NEXT figure,
 *            committing anything already keyed first.
 *
 * Once an operator is armed, the next figure always belongs to it, whichever
 * key ends the figure: 12 ÷ 3 × 2 = is 8, not 12 + 3 times 2. After an armed
 * × or ÷, + goes back to adding and - arms a subtraction.
 *   = / Enter closes the calculation with the pending operator.
 */
export interface TapeKeyState {
  entries: TapeEntry[]
  buffer: string
  op: TapeOp
}

export function tapeKeyPress(state: TapeKeyState, key: string): TapeKeyState {
  const { entries, buffer, op } = state
  const commit = (withOp: TapeOp, nextOp: TapeOp): TapeKeyState => {
    const value = parseAmount(buffer)
    if (value === null) return { entries, buffer: '', op: nextOp }
    if (withOp === '÷' && value === 0) return state // refuse; never poison a total
    const flip = value < 0 && (withOp === '+' || withOp === '-')
    return {
      entries: [
        ...entries,
        {
          value: flip ? Math.abs(value) : value,
          op: flip ? (withOp === '+' ? '-' : '+') : withOp
        }
      ],
      buffer: '',
      op: nextOp
    }
  }

  if (/^[0-9]$/.test(key)) return { ...state, buffer: buffer === '0' ? key : buffer + key }
  if (key === '00' || key === '000') return { ...state, buffer: buffer ? buffer + key : buffer }
  if (key === '.' || key === ',') {
    return { ...state, buffer: buffer.includes('.') ? buffer : (buffer || '0') + '.' }
  }
  if (key === '±') {
    return { ...state, buffer: buffer.startsWith('-') ? buffer.slice(1) : `-${buffer}` }
  }
  const armed = op !== '+'
  if (key === '+') return armed ? commit(op, '+') : commit('+', '+')
  if (key === '-') return armed ? commit(op, '-') : commit('-', '+')
  if (key === '*' || key === '×') return buffer ? commit(op, '×') : { ...state, op: '×' }
  if (key === '/' || key === '÷') return buffer ? commit(op, '÷') : { ...state, op: '÷' }
  if (key === 'Enter' || key === '=') return commit(op, '+')
  if (key === 'C') return { entries, buffer: '', op: '+' }
  if (key === 'CE') return { ...state, buffer: '' }
  if (key === 'Backspace' || key === 'Delete') {
    if (buffer) return { ...state, buffer: buffer.slice(0, -1) }
    return { ...state, entries: entries.slice(0, -1) }
  }
  return state
}

export function removeTapes(session: Session, ids: string[]): Session {
  const set = new Set(ids)
  return { ...session, tapes: (session.tapes ?? []).filter((t) => !set.has(t.id)) }
}

export function tapesOnPage(session: Session, pageId: string | null): Tape[] {
  if (!pageId) return []
  return (session.tapes ?? []).filter((t) => t.page === pageId)
}

// ------------------------------------------------------------ tickmark legend

/**
 * A tickmark is only evidence if a reader knows what it MEANS.
 *
 * A binder full of unexplained letters is the classic peer-review finding: the
 * preparer knew that "GL" meant agreed to the general ledger, and nobody who
 * picks the file up in three years does. Every firm defines its own legend —
 * which is exactly why this is data on the session rather than a fixed table in
 * the code, and why the presets below are a starting point a firm edits, not a
 * standard we are asserting.
 *
 * Keyed by the mark's TOKEN (see `markToken`), so one entry covers every place
 * that mark is used.
 */
export type Legend = Record<string, string>

/**
 * The legend key for a mark. Lettered stamps key on their letters, so `GL` used
 * on forty pages is one legend row; the fixed kinds key on the kind name.
 *
 * Connectors are deliberately absent: `①` does not have a meaning to define,
 * it points at its twin. Giving them legend rows would fill the legend with one
 * row per number and bury the marks that do carry meaning.
 */
export function markToken(mark: Pick<Mark, 'kind' | 'text'>): string | null {
  if (mark.kind === 'conn' || mark.kind === 'date') return null
  if (mark.kind === 'graphic') return `Graphic stamp · ${mark.text}`
  if (mark.kind === 'text') return normalizeStamp(mark.text ?? '') || null
  return mark.kind
}

/** How a token reads in the legend's left column. */
export function tokenGlyph(token: string): string {
  return token === 'tick' || token === 'cross' || token === 'note'
    ? MARK_GLYPH[token as MarkKind]
    : token
}

/**
 * The standard starting set. Names come from the vocabulary already in use on
 * paper — most of these ARE letters in practice, which is why they need no new
 * glyphs and can ship on the lettered-stamp path that is already verified.
 */
export const TICKMARK_PRESETS: ReadonlyArray<{ token: string; meaning: string }> = [
  { token: 'tick', meaning: 'Agrees to supporting documentation' },
  { token: 'cross', meaning: 'Does not agree — see note' },
  { token: 'GL', meaning: 'Agrees to general ledger' },
  { token: 'PY', meaning: 'Agrees to prior year' },
  { token: 'TB', meaning: 'Agrees to trial balance' },
  { token: 'F', meaning: 'Footed' },
  { token: 'CF', meaning: 'Cross-footed' },
  { token: 'RC', meaning: 'Recalculated' },
  { token: 'C', meaning: 'Confirmed' },
  { token: 'CE', meaning: 'Confirmed with exception' },
  { token: 'NR', meaning: 'No reply' },
  { token: 'IM', meaning: 'Immaterial — no adjustment proposed' },
  { token: 'UD', meaning: 'Unreconciled difference' }
]

/** Define or change what a tickmark means. A blank meaning removes the row. */
export function setLegend(session: Session, token: string, meaning: string): Session {
  const key = token.trim()
  if (!key || key.startsWith('Graphic stamp · ')) return session
  const text = sanitizeTitle(meaning).replace(/\s+/g, ' ').slice(0, 120).trim()
  const legend = { ...(session.legend ?? {}) }
  if (!text) delete legend[key]
  else legend[key] = text
  return { ...session, legend }
}

/**
 * The legend for THIS binder: every mark actually placed, in the order a reader
 * meets them, with its meaning if one is defined.
 *
 * Only marks in use. A legend listing a firm's whole palette tells a reader
 * that fourteen tickmarks were available, not what the six in this file mean —
 * and an unused row invites the question of where that mark is.
 */
export function legendEntries(
  session: Session
): Array<{ token: string; glyph: string; meaning: string; count: number; assetId?: string }> {
  const order = session.pages.map((p) => p.id)
  const seen = new Map<string, { token: string; glyph: string; meaning: string; count: number; assetId?: string }>()
  for (const m of [...(session.marks ?? [])].sort(
    (a, b) => order.indexOf(a.page) - order.indexOf(b.page)
  )) {
    const token = markToken(m)
    if (!token) continue
    const graphic = m.kind === 'graphic'
    const identity = graphic ? JSON.stringify([token, m.assetId, m.meaning]) : token
    const row = seen.get(identity)
    if (row) row.count++
    else seen.set(identity, {
      token, glyph: tokenGlyph(token), ...(graphic ? { assetId: m.assetId } : {}),
      meaning: graphic ? m.meaning! : session.legend?.[token] ?? '', count: 1
    })
  }
  return [...seen.values()]
}

/**
 * The legend as the markdown the document typesetter already takes, so a legend
 * page is a normal typeset page — reorderable, bookmarkable, visible in the app
 * — rather than something conjured during export. The export path is the
 * highest-risk code in the project and this feature has no business touching it.
 */
export function legendMarkdown(session: Session): string {
  const rows = legendEntries(session)
  const body = rows.length
    ? rows
        .map(
          (r) =>
            `| ${r.glyph.replace(/\|/g, '')} | ${(r.meaning || '_(not defined)_').replace(/\|/g, '')} | ${r.count} |`
        )
        .join('\n')
    : '| — | _No review marks placed yet._ | 0 |'
  return (
    `# Tickmark Legend\n\n` +
    `| Mark | Meaning | Times used |\n| --- | --- | --- |\n${body}\n\n` +
    `Prepared with LedgerPDF. Marks carry the reviewer's initials and the time ` +
    `they were placed; open the binder in LedgerPDF to see who placed each one.\n`
  )
}

// ---------------------------------------------------------------- connectors

/**
 * The clickable footprint of a mark, in normalized visual coordinates.
 *
 * Approximate on purpose: a mark's size is in POINTS and this rect is a
 * fraction of the page, so an exact footprint would need the page dimensions
 * that neither caller has to hand. Slightly generous is the right error — the
 * thing a reader clicks is the mark they are already looking at.
 */
export function markLinkRect(nx: number, ny: number): [number, number, number, number] {
  return [
    Math.max(0, nx - 0.02),
    Math.max(0, ny - 0.015),
    Math.min(1, nx + 0.02),
    Math.min(1, ny + 0.015)
  ]
}

/**
 * Connectors tie one figure to another — the number circled on the lead sheet
 * and the same number circled on the detail that supports it.
 *
 * The label sequence is 1..n then A..Z. Numbers first because that is what a
 * preparer reaches for; letters are there for a second, parallel run of
 * references on the same page without colliding with the numbers.
 */
export function connectorLabels(): string[] {
  return [
    ...Array.from({ length: 99 }, (_, i) => String(i + 1)),
    ...Array.from({ length: 26 }, (_, i) => String.fromCharCode(65 + i))
  ]
}

function validConnectorPosition(mark: Mark): boolean {
  return Number.isFinite(mark.nx) && Number.isFinite(mark.ny) &&
    mark.nx >= 0 && mark.nx <= 1 && mark.ny >= 0 && mark.ny <= 1
}

interface ConnectorLookup {
  pages: Set<string>
  pageNumbers: Map<string, number>
  marksById: Map<string, Mark[]>
  incoming: Map<string, Mark[]>
  linksByMarkId: Map<string, number[]>
  links: Link[]
}

function connectorLookup(session: Session): ConnectorLookup {
  const marksById = new Map<string, Mark[]>()
  const incoming = new Map<string, Mark[]>()
  for (const mark of session.marks ?? []) {
    const sameId = marksById.get(mark.id)
    if (sameId) sameId.push(mark)
    else marksById.set(mark.id, [mark])
    if (mark.peerMarkId) {
      const claims = incoming.get(mark.peerMarkId)
      if (claims) claims.push(mark)
      else incoming.set(mark.peerMarkId, [mark])
    }
  }
  const links = session.links ?? []
  const linksByMarkId = new Map<string, number[]>()
  links.forEach((link, index) => {
    for (const id of new Set([link.connectorFromMarkId, link.connectorToMarkId])) {
      if (id) {
        const owned = linksByMarkId.get(id)
        if (owned) owned.push(index)
        else linksByMarkId.set(id, [index])
      }
    }
  })
  return {
    pages: new Set(session.pages.map((page) => page.id)),
    pageNumbers: new Map(session.pages.map((page, index) => [page.id, index + 1])),
    marksById,
    incoming,
    linksByMarkId,
    links
  }
}

const VALID_CONNECTOR_LABELS = new Set(connectorLabels())

function resolveConnectorPeerWithLookup(lookup: ConnectorLookup, mark: Mark): Mark | null {
  if (mark.kind !== 'conn' || !mark.peerMarkId || !validConnectorPosition(mark)) return null
  const label = (mark.text ?? '').trim()
  if (!VALID_CONNECTOR_LABELS.has(label)) return null
  const currentGroup = lookup.marksById.get(mark.id) ?? []
  const peerGroup = lookup.marksById.get(mark.peerMarkId) ?? []
  if (currentGroup.length !== 1 || peerGroup.length !== 1) return null
  const current = currentGroup[0]
  const peer = peerGroup[0]
  if (current.kind !== 'conn' || current.page !== mark.page ||
      current.nx !== mark.nx || current.ny !== mark.ny ||
      current.peerMarkId !== mark.peerMarkId || current.text !== mark.text ||
      current.refTarget !== mark.refTarget ||
      peer.kind !== 'conn' || peer.id === mark.id ||
      (peer.text ?? '').trim() !== label || peer.peerMarkId !== mark.id ||
      !validConnectorPosition(peer) ||
      (peer.page === mark.page
        ? mark.refTarget !== undefined || peer.refTarget !== undefined
        : mark.refTarget !== peer.page || peer.refTarget !== mark.page) ||
      (lookup.incoming.get(mark.id) ?? []).length !== 1 ||
      (lookup.incoming.get(peer.id) ?? []).length !== 1 ||
      !lookup.pages.has(mark.page) || !lookup.pages.has(peer.page)) return null
  const ownedIndices = new Set([
    ...(lookup.linksByMarkId.get(mark.id) ?? []),
    ...(lookup.linksByMarkId.get(peer.id) ?? [])
  ])
  if (ownedIndices.size !== 2) return null
  const owned = [...ownedIndices].map((index) => lookup.links[index])
  if (!owned.some((link) => link.connectorFromMarkId === mark.id &&
        link.connectorToMarkId === peer.id && link.page === mark.page && link.target === peer.page) ||
      !owned.some((link) => link.connectorFromMarkId === peer.id &&
        link.connectorToMarkId === mark.id && link.page === peer.page && link.target === mark.page)) {
    return null
  }
  return peer
}

/**
 * Resolve only a saved, reciprocal identity pair. A matching label alone is
 * never enough: after removal or rollback, no endpoint is guessed. A third
 * unpaired mark with the same label does not invalidate the first explicit
 * pair; any competing identity claim does. Legacy page-only references have
 * no peer ID and return null.
 */
export function resolveConnectorPeer(session: Session, mark: Mark): Mark | null {
  return resolveConnectorPeerWithLookup(connectorLookup(session), mark)
}

/** Resolve every exact pair in one indexed pass for reviews and inventories. */
export function resolvedConnectorPeers(session: Session): Map<string, Mark> {
  const lookup = connectorLookup(session)
  const peers = new Map<string, Mark>()
  for (const mark of session.marks ?? []) {
    if (!mark.peerMarkId) continue
    const peer = resolveConnectorPeerWithLookup(lookup, mark)
    if (peer) peers.set(mark.id, peer)
  }
  return peers
}

/**
 * Place one end of a connector, and close the reference if this is the second
 * end of a pair.
 *
 * The pairing rule is deliberately simple and stated rather than inferred: a
 * label ties exactly TWO places together. Placing it a third time leaves an
 * unpaired mark and says so, instead of silently re-pointing an existing
 * reference at somewhere new — a workpaper reference that quietly changes what
 * it points at is worse than one that is obviously incomplete.
 *
 * Pairing writes reciprocal mark IDs. The current positions produce both link
 * footprints and exact destinations at export, so moving either mark never
 * leaves a clickable region or a landing point at its former position.
 */
export function placeConnector(
  session: Session,
  at: { page: string; nx: number; ny: number; size: number; label: string },
  author?: string
): { session: Session; id: string; paired: boolean; sameSide: boolean } {
  const label = at.label.trim()
  if (!connectorLabels().includes(label) ||
      !Number.isFinite(at.nx) || at.nx < 0 || at.nx > 1 ||
      !Number.isFinite(at.ny) || at.ny < 0 || at.ny > 1 ||
      !Number.isFinite(at.size) || at.size < MARK_SIZE_MIN || at.size > MARK_SIZE_MAX) {
    throw new Error('Choose a numbered or lettered connector and a position on the page.')
  }
  const existing = connectorsUsed(session).get(label) ?? []
  const { session: withMark, id } = addMark(session, {
    page: at.page,
    kind: 'conn',
    nx: at.nx,
    ny: at.ny,
    size: at.size,
    text: label,
    ...(author ? { author } : {})
  })
  // Only the FIRST placement is a partner. Two already means the pair is
  // closed; zero means this end is waiting for its twin.
  if (existing.length !== 1) {
    return { session: withMark, id, paired: false, sameSide: existing.length > 1 }
  }
  const twin = existing[0]
  // A surviving end whose old partner was removed or reverted retains its
  // historical identity. A new same-label mark must not silently become that
  // old partner by coincidence.
  if (twin.peerMarkId || twin.refTarget) {
    return { session: withMark, id, paired: false, sameSide: twin.page === at.page }
  }
  let out: Session = {
    ...withMark,
    formatVersion: PAIRED_CONNECTOR_SESSION_VERSION,
    marks: (withMark.marks ?? []).map((m) =>
      m.id === id ? { ...m, peerMarkId: twin.id, ...(twin.page !== at.page ? { refTarget: twin.page } : {}) }
        : m.id === twin.id ? { ...m, peerMarkId: id, ...(twin.page !== at.page ? { refTarget: at.page } : {}) }
          : m
    )
  }
  out = addLink(out, {
    page: at.page,
    target: twin.page,
    rect: markLinkRect(at.nx, at.ny),
    label: `Connector ${label}`,
    connectorFromMarkId: id,
    connectorToMarkId: twin.id
  }).session
  out = addLink(out, {
    page: twin.page,
    target: at.page,
    rect: markLinkRect(twin.nx, twin.ny),
    label: `Connector ${label}`,
    connectorFromMarkId: twin.id,
    connectorToMarkId: id
  }).session
  return { session: out, id, paired: true, sameSide: twin.page === at.page }
}

/**
 * Point size for a connector's label so it stays inside its ring.
 *
 * Duplicated by `conn_font_size` in engine/appearance.py, and `verify:model`
 * compares the two directly — the same watch the image-layout duplication is
 * under. If they drift, a connector that reads "12" on screen exports with its
 * digits crossing the ring, and nothing else would catch it.
 */
/**
 * Ring stroke as a fraction of the connector's size. Mirrors
 * appearance.CONN_STROKE_RATIO — the ring is annotation content, so screen and
 * export must agree, the same rule the tape's card is under.
 */
export const CONN_STROKE_RATIO = 0.075

export function connectorFontSize(size: number, label: string): number {
  const n = Math.max(1, label.trim().length)
  return size * (n <= 1 ? 0.55 : n === 2 ? 0.42 : 0.3)
}

/** Every connector label already placed in this binder. */
export function connectorsUsed(session: Session): Map<string, Mark[]> {
  const used = new Map<string, Mark[]>()
  for (const m of session.marks ?? []) {
    if (m.kind !== 'conn') continue
    const label = (m.text ?? '').trim()
    if (!label) continue
    const marks = used.get(label)
    if (marks) marks.push(m)
    else used.set(label, [m])
  }
  return used
}

/**
 * The next label to hand out, in the chosen series.
 *
 * A label placed ONCE is still waiting for its other end, so it is not skipped
 * — the sequence advances past a label only when its pair is complete. That is
 * what makes "place ①, go to the detail page, place ① again" work without the
 * preparer having to remember which number they were on.
 */
export function nextConnectorLabel(session: Session, series: 'number' | 'letter'): string {
  const used = connectorsUsed(session)
  const pool = connectorLabels().filter((l) =>
    series === 'number' ? /^\d+$/.test(l) : /^[A-Z]$/.test(l)
  )
  const open = pool.find((l) => {
    const marks = used.get(l)
    return marks?.length === 1 && !marks[0].peerMarkId && !marks[0].refTarget
  })
  if (open) return open
  return pool.find((l) => !used.has(l)) ?? pool[pool.length - 1]
}

// -------------------------------------------------------------- custom stamps

/** Clean a stamp the user typed: one line, no control characters, capped. */
export function normalizeStamp(raw: string): string {
  return sanitizeTitle(raw).replace(/\s+/g, ' ').slice(0, STAMP_MAX_LEN).trim()
}

/**
 * Save a custom stamp for reuse. Blank and exact duplicates are no-ops, so the
 * caller can just hand over whatever is in the input box.
 */
export function addStamp(session: Session, raw: string): Session {
  const text = normalizeStamp(raw)
  if (!text) return session
  const stamps = session.stamps ?? []
  if (stamps.includes(text)) return session
  return { ...session, stamps: [...stamps, text] }
}

/** Forget a custom stamp. Marks already placed with it are untouched. */
export function removeStamp(session: Session, text: string): Session {
  const stamps = (session.stamps ?? []).filter((s) => s !== text)
  return { ...session, stamps }
}

// ------------------------------------------------------------------ bookmarks

export interface BookmarkOptions {
  /**
   * Append "(N pages)" to every bookmark — the span from its page up to the
   * next bookmark's page. Replicates the count preparers type by hand.
   */
  pageCounts?: boolean
  /**
   * When a single source supplies the whole binder AND already has its own
   * outline, skip the redundant file-level wrapper. Default true.
   */
  collapseSingleSource?: boolean
}

/**
 * A trailing page count. Deliberately permissive: real workpaper titles come
 * from whatever a human typed in Acrobat years ago, so this tolerates
 * non-breaking / unicode spaces, full-width parentheses, "pgs", and a trailing
 * period.
 */
const SP = '[\\s\\u00a0\\u2000-\\u200b\\u202f\\u205f\\u3000]'
const PAGE_COUNT_SUFFIX = new RegExp(
  `${SP}*[(（]${SP}*\\d+${SP}*(?:pages?|pgs?|p)\\.?${SP}*[)）]${SP}*$`,
  'i'
)

/**
 * Drop a hand-typed "(2 pages)" so a generated count can't double up.
 * Loops, so a title that already picked up two of them collapses back to one.
 */
export function stripPageCount(title: string): string {
  let out = title
  for (let i = 0; i < 8; i++) {
    const next = out.replace(PAGE_COUNT_SUFFIX, '')
    if (next === out) break
    out = next
  }
  return out.replace(new RegExp(`^${SP}+|${SP}+$`, 'g'), '')
}

export const USER_BOOKMARK_PREFIX = 'u:'

/**
 * Rename a bookmark. For an imported/file bookmark, null or '' reverts to the
 * original title. For a user-created one the title is stored directly (and a
 * blank falls back to "Untitled").
 *
 * Renames live on the session, so they persist across save/reopen and survive
 * any amount of page reordering.
 */
export function setBookmarkTitle(
  session: Session,
  key: string,
  title: string | null
): Session {
  const next = title?.trim() ?? ''

  if (key.startsWith(USER_BOOKMARK_PREFIX)) {
    const id = key.slice(USER_BOOKMARK_PREFIX.length)
    return {
      ...session,
      bookmarks: (session.bookmarks ?? []).map((b) =>
        b.id === id ? { ...b, title: next === '' ? 'Untitled' : next } : b
      )
    }
  }

  const titles = { ...(session.titles ?? {}) }
  if (next === '') delete titles[key]
  else titles[key] = next
  return { ...session, titles }
}

/**
 * Point a bookmark at a different page.
 *
 * A bookmark added on the wrong page previously had to be deleted and retyped,
 * and an imported one whose destination was wrong could not be fixed at all.
 * Imported bookmarks are re-targeted through an override rather than by
 * rewriting the source outline, so the original destination is never lost and
 * the change survives save/reopen exactly like a rename.
 */
export function assignBookmarkPage(session: Session, key: string, pageId: string): Session {
  if (!session.pages.some((p) => p.id === pageId)) return session

  if (key.startsWith(USER_BOOKMARK_PREFIX)) {
    const id = key.slice(USER_BOOKMARK_PREFIX.length)
    return {
      ...session,
      bookmarks: (session.bookmarks ?? []).map((b) => (b.id === id ? { ...b, page: pageId } : b))
    }
  }
  return { ...session, bookmarkPages: { ...(session.bookmarkPages ?? {}), [key]: pageId } }
}

/** Drop a re-target, sending an imported bookmark back to where it came from. */
export function clearBookmarkPage(session: Session, key: string): Session {
  if (!session.bookmarkPages?.[key]) return session
  const next = { ...session.bookmarkPages }
  delete next[key]
  return { ...session, bookmarkPages: next }
}

/** Add a bookmark on a page. Returns the session and the new bookmark's key. */
export function addBookmark(
  session: Session,
  pageId: string,
  title = 'New bookmark',
  depth = 0
): { session: Session; key: string } {
  const seq = session.seq + 1
  const id = `bm_${seq}`
  return {
    session: {
      ...session,
      seq,
      bookmarks: [
        ...(session.bookmarks ?? []),
        { id, page: pageId, title, depth, ...stamp(session) }
      ]
    },
    key: `${USER_BOOKMARK_PREFIX}${id}`
  }
}

export function removeBookmark(session: Session, key: string): Session {
  if (!key.startsWith(USER_BOOKMARK_PREFIX)) return session
  const id = key.slice(USER_BOOKMARK_PREFIX.length)
  return { ...session, bookmarks: (session.bookmarks ?? []).filter((b) => b.id !== id) }
}

/** Add a section at a document boundary, preserving the imported outline. */
export function addSectionBookmark(
  session: Session, pageId: string, title: string
): { session: Session; key: string } | { error: string } {
  if (!session.pages.some((page) => page.id === pageId)) return { error: `unknown page id: ${pageId}` }
  if (!title.trim()) return { error: 'A section needs a title.' }
  if (session.bookmarks?.some((b) => b.section && b.page === pageId)) {
    return { error: 'A section already starts on this page; rename its bookmark instead.' }
  }
  const base = buildBookmarks({ ...session, bookmarks: session.bookmarks?.filter((b) => !b.section) })
  if (!base.some((node) => node.page === pageId)) {
    return { error: 'Start a section at an existing top-level document bookmark.' }
  }
  const indexOf = new Map(session.pages.map((page, i) => [page.id, i]))
  const start = indexOf.get(pageId)!
  // Do not split an imported parent from its children or group a backward
  // destination under a section it does not belong to.
  if (base.some((node) => flattenTree([node]).some((entry) =>
    (indexOf.get(entry.page)! < start) !== (indexOf.get(node.page)! < start)))) {
    return { error: 'This boundary would split an existing bookmark tree. Choose a document boundary.' }
  }
  const added = addBookmark(session, pageId, title.trim())
  return { ...added, session: { ...added.session, bookmarks: added.session.bookmarks!.map((b) =>
    `${USER_BOOKMARK_PREFIX}${b.id}` === added.key ? { ...b, section: true } : b) } }
}

/** Indent (+1) or outdent (-1) a user bookmark. Imported ones keep their level. */
export function nudgeBookmarkDepth(session: Session, key: string, delta: number): Session {
  if (!key.startsWith(USER_BOOKMARK_PREFIX)) return session
  const id = key.slice(USER_BOOKMARK_PREFIX.length)
  return {
    ...session,
    bookmarks: (session.bookmarks ?? []).map((b) =>
      b.id === id && !b.section ? { ...b, depth: Math.max(0, Math.min(5, b.depth + delta)) } : b
    )
  }
}

/** File-level bookmarks read as document names, not filenames. */
function stripSourceExt(name: string): string {
  // Keep in step with main/index.ts SOURCE_EXTS. A workbook that kept its
  // ".xlsx" read as the odd one out in a bookmark list where every PDF and
  // image had already lost its extension.
  return name.replace(/\.(pdf|xlsx|xlsm|csv|md|markdown|docx|png|jpe?g|jpe|gif|bmp|tiff?|webp)$/i, '')
}

/**
 * Annotate LEAF bookmarks with the number of binder pages they cover: from the
 * bookmark's own page up to the next bookmark's page (in binder order), or to
 * the end of the binder for the last one.
 *
 * Leaves only, deliberately. In real workpaper files the count is a property of
 * a *document* ("General_Ledger (2 pages)" on page 3, next bookmark on page 5),
 * never of a section heading — and a heading whose first child sits on the same
 * page would otherwise be labelled "(1 page)" while covering a dozen.
 */
/**
 * The pages a bookmark owns: from its own page up to the page before the next
 * bookmark at the same or shallower depth.
 *
 * This is the span the "(N pages)" label already describes, so what a preparer
 * reads is exactly what moves. Children are inside it by construction, which is
 * why moving a section carries its nested bookmarks with it — their pages went
 * along.
 */
/**
 * Has the binder moved since its cover was written?
 *
 * The live inventory is always right because it reads page ids. A PRINTED
 * summary cannot be — it is ink — so the honest thing is to notice and say so
 * rather than let a reviewer follow "p.6" to the wrong page.
 */
export function coverIsStale(session: Session): boolean {
  if (!session.cover) return false
  return session.cover.pages !== session.pages.map((p) => p.id).join(',') ||
    (session.cover.filingDecisions ?? '{}') !== JSON.stringify(session.handoff?.filingDecisions ?? {}) ||
    (session.cover.footingExceptions ?? '[]') !== footingExceptionCoverSnapshot(session)
}

export function bookmarkSection(session: Session, key: string): string[] {
  const flat = flattenTree(buildBookmarks(session, { pageCounts: false }))
  const indexOf = new Map(session.pages.map((p, i) => [p.id, i]))
  const at = flat.findIndex((e) => e.key === key)
  if (at < 0) return []
  const start = indexOf.get(flat[at].page)
  if (start === undefined) return []

  let end = session.pages.length
  for (let i = at + 1; i < flat.length; i++) {
    if (flat[i].depth > flat[at].depth) continue
    const next = indexOf.get(flat[i].page)
    // A re-assigned bookmark can point backwards; only a page AFTER this one
    // can bound the section.
    if (next !== undefined && next > start) {
      end = next
      break
    }
  }
  return session.pages.slice(start, end).map((p) => p.id)
}

/**
 * Drag a bookmark, move its pages.
 *
 * Acrobat's bookmark drag reorders the outline and leaves the pages where they
 * were. In a workpaper a bookmark IS a tab divider, so moving one has to take
 * its section with it — otherwise the outline and the binder disagree, which is
 * worse than not being able to drag at all.
 *
 * `beforeKey` is the bookmark to land in front of; null puts the section last.
 */
export function moveBookmarkSection(
  session: Session,
  key: string,
  beforeKey: string | null
): Session {
  const ids = bookmarkSection(session, key)
  if (!ids.length) return session
  if (beforeKey === key) return session

  const indexOf = new Map(session.pages.map((p, i) => [p.id, i]))
  let target = session.pages.length
  if (beforeKey) {
    const flat = flattenTree(buildBookmarks(session, { pageCounts: false }))
    const dest = flat.find((e) => e.key === beforeKey)
    const at = dest ? indexOf.get(dest.page) : undefined
    if (at === undefined) return session
    // Dropping inside your own section is a no-op, not a scramble.
    if (ids.includes(session.pages[at].id)) return session
    target = at
  }
  return movePages(session, ids, target)
}

function applyPageCounts(
  nodes: BookmarkNode[],
  indexOf: Map<string, number>,
  totalPages: number
): BookmarkNode[] {
  const targets = new Set<number>()
  const collect = (ns: BookmarkNode[]): void => {
    for (const n of ns) {
      const i = indexOf.get(n.page)
      if (i !== undefined) targets.add(i)
      collect(n.children)
    }
  }
  collect(nodes)
  const sorted = [...targets].sort((a, b) => a - b)

  const spanAt = (i: number): number => {
    const next = sorted.find((t) => t > i)
    return (next ?? totalPages) - i
  }

  const walk = (ns: BookmarkNode[]): BookmarkNode[] =>
    ns.map((n) => {
      const base = stripPageCount(n.title)
      const i = indexOf.get(n.page)
      const isLeaf = n.children.length === 0
      if (!isLeaf || i === undefined) {
        return { ...n, title: base, children: walk(n.children) }
      }
      const span = spanAt(i)
      return { ...n, title: `${base} (${span} ${span === 1 ? 'page' : 'pages'})`, children: [] }
    })

  return walk(nodes)
}

/**
 * File-level bookmark per source (in binder order), with that source's own
 * imported outline nested beneath, retargeted to surviving pages.
 *
 * If an imported bookmark's target page was deleted, the bookmark is dropped
 * but its children are hoisted, so a deleted parent page never silently
 * removes navigation to pages that are still present.
 */
export function buildBookmarks(session: Session, opts: BookmarkOptions = {}): BookmarkNode[] {
  const { pageCounts = false, collapseSingleSource = true } = opts
  const firstPageOf = new Map<string, string>()
  for (const p of session.pages) {
    if (!firstPageOf.has(p.source)) firstPageOf.set(p.source, p.id)
  }

  const pageIdFor = (sourceId: string, index: number): string | null =>
    session.pages.find((p) => p.source === sourceId && p.index === index)?.id ?? null

  /** User rename wins over the imported title. */
  const titled = (key: string, fallback: string): string => session.titles?.[key] ?? fallback

  const mapNodes = (
    sourceId: string,
    nodes: OutlineNode[],
    prefix: number[] = []
  ): BookmarkNode[] =>
    nodes.flatMap((n, i) => {
      const path = [...prefix, i]
      const key = `o:${sourceId}:${path.join('.')}`
      const children = mapNodes(sourceId, n.children, path)
      // A re-target wins over the imported destination, provided its page is
      // still in the binder.
      const override = session.bookmarkPages?.[key]
      const native = n.destPage === null ? null : pageIdFor(sourceId, n.destPage)
      const target = override && session.pages.some((p) => p.id === override) ? override : native
      // Target page deleted: drop this bookmark but keep its children (which
      // retain their own keys, so their renames survive too).
      if (!target) return children
      // The imported view belongs to the imported page. A re-target to another
      // page gets a page-level Fit, never coordinates from the old page.
      return [{
        key, title: titled(key, n.title), page: target,
        ...(n.dest && target === native ? { dest: n.dest } : {}),
        children
      }]
    })

  // Order sources by where they first appear in the binder.
  const order = [...firstPageOf.keys()]
  const perSource = order.flatMap((sourceId) => {
    const source = session.sources.find((s) => s.id === sourceId)
    const page = firstPageOf.get(sourceId)
    if (!source || !page) return []
    const children = mapNodes(sourceId, source.outline)
    return [{ source, page, children }]
  })

  let tree: BookmarkNode[]
  if (collapseSingleSource && perSource.length === 1 && perSource[0].children.length > 0) {
    // One source that already carries its own outline: the filename wrapper is
    // a dead level the user has to expand past.
    tree = perSource[0].children
  } else {
    tree = perSource.map(({ source, page, children }) => {
      const key = `f:${source.id}`
      const override = session.bookmarkPages?.[key]
      const target =
        override && session.pages.some((p) => p.id === override) ? override : page
      return { key, title: titled(key, stripSourceExt(source.name)), page: target, children }
    })
  }

  const indexOf = new Map(session.pages.map((p, i) => [p.id, i]))
  tree = mergeUserBookmarks(tree, session, indexOf)
  const sections = (session.bookmarks ?? []).filter((b) => b.section && indexOf.has(b.page))
    .sort((a, b) => indexOf.get(a.page)! - indexOf.get(b.page)!)
  if (sections.length) {
    const dividers: BookmarkNode[] = sections.map((b) => ({
      key: `${USER_BOOKMARK_PREFIX}${b.id}`, title: b.title, page: b.page, children: []
    }))
    const unfiled: BookmarkNode[] = []
    for (const node of tree) {
      const at = indexOf.get(node.page)!
      let owner = -1
      for (let i = 0; i < sections.length && indexOf.get(sections[i].page)! <= at; i++) owner = i
      if (owner < 0) unfiled.push(node)
      else dividers[owner].children.push(node)
    }
    tree = [...unfiled, ...dividers]
  }

  // The agent's imported outline is a snapshot. A reviewer filing decision
  // reparents the input bookmark in the live/exported outline without changing
  // the source PDF or pretending that the agent originally filed it there.
  for (const [index, decision] of Object.entries(session.handoff?.filingDecisions ?? {})) {
    const input = session.handoff?.inputs[Number(index)]
    if (!input) continue
    const source = tree.find((node) => node.title === 'Needs filing')
    const target = tree.find((node) => node.title === decision.section)
    if (!source || !target || source === target) continue
    const ids = new Set(input.pageIds)
    const moving = source.children.filter((node) => ids.has(node.page))
    if (!moving.length) continue
    source.children = source.children.filter((node) => !moving.includes(node))
    target.children = [...target.children, ...moving].sort((a, b) =>
      (indexOf.get(a.page) ?? 0) - (indexOf.get(b.page) ?? 0))
    if (!source.children.length) tree = tree.filter((node) => node !== source)
  }

  // A status colours the bookmark of the page it is on, so the outline reads
  // as a coverage map in any viewer's bookmark panel — not just in this app.
  if (statusParts(session).bookmark && session.statuses) {
    const paint = (ns: BookmarkNode[]): BookmarkNode[] =>
      ns.map((n) => {
        const def = statusOf(session, n.page)
        return {
          ...n,
          ...(def ? { color: def.color, bold: true } : {}),
          children: paint(n.children)
        }
      })
    tree = paint(tree)
  }

  if (!pageCounts) return tree
  return applyPageCounts(tree, indexOf, session.pages.length)
}

interface FlatEntry {
  key: string
  title: string
  page: string
  dest?: OutlineView
  depth: number
}

function flattenTree(nodes: BookmarkNode[], depth = 0): FlatEntry[] {
  return nodes.flatMap((n) => [
    { key: n.key, title: n.title, page: n.page, ...(n.dest ? { dest: n.dest } : {}), depth },
    ...flattenTree(n.children, depth + 1)
  ])
}

/** Rebuild a nested tree from a flat depth sequence (levels can't be skipped). */
function rebuildTree(entries: FlatEntry[]): BookmarkNode[] {
  const root: BookmarkNode[] = []
  const stack: BookmarkNode[][] = [root]
  for (const e of entries) {
    const depth = Math.min(e.depth, stack.length - 1)
    const node: BookmarkNode = {
      key: e.key, title: e.title, page: e.page, ...(e.dest ? { dest: e.dest } : {}), children: []
    }
    stack[depth].push(node)
    stack.length = depth + 1
    stack.push(node.children)
  }
  return root
}

/**
 * Splice user bookmarks into the imported outline by binder page order.
 *
 * The imported entries are deliberately NOT re-sorted: an outline may legally
 * point a parent at a later page than its child, and sorting by page would
 * scramble that nesting. Instead each user bookmark is inserted after the last
 * imported entry that sits on the same page or earlier.
 */
function mergeUserBookmarks(
  tree: BookmarkNode[],
  session: Session,
  indexOf: Map<string, number>
): BookmarkNode[] {
  const users = (session.bookmarks ?? []).filter((b) => !b.section && indexOf.has(b.page))
  if (users.length === 0) return tree

  const entries = flattenTree(tree)
  for (const b of [...users].sort((x, y) => indexOf.get(x.page)! - indexOf.get(y.page)!)) {
    const target = indexOf.get(b.page)!
    let pos = 0
    for (let i = 0; i < entries.length; i++) {
      const at = indexOf.get(entries[i].page)
      if (at !== undefined && at <= target) pos = i + 1
    }
    entries.splice(pos, 0, {
      key: `${USER_BOOKMARK_PREFIX}${b.id}`,
      title: b.title,
      page: b.page,
      depth: b.depth
    })
  }
  return rebuildTree(entries)
}

// --------------------------------------------------------------------- export

export interface ExportOptions extends BookmarkOptions {
  bookmarkIndexPreviewId?: string
  /** Burn marks into page content rather than writing them as annotations. */
  flatten?: boolean
  /** Emit structural PDF/UA tagging on the exported copy (conformance pending veraPDF). */
  accessible?: boolean
  accessibleMeta?: {
    title?: string
    lang?: string
    headings?: Array<Record<string, unknown>>
    tables?: Array<Record<string, unknown>>
    reading_order?: string[]
  }
  /** Include the signed numeric variance on tapes with a footing target. */
  includeVariance?: boolean
  /**
   * Store the editable session inside the binder (issue #3), making the PDF the
   * document rather than a companion to a `.wptsession.json`.
   *
   * Deliberately NOT set for the copy that leaves the firm. That copy is
   * flattened, and the engine refuses to embed a session into a flattened
   * binder — flattened marks are painted into the page and cannot be lifted
   * back out, so an embedded session would promise an edit that cannot happen.
   */
  embedSession?: boolean
}

/**
 * A mark's note with its page reference resolved against the CURRENT order.
 *
 * `refTarget` holds a page id; the number a reader sees is computed at export.
 * Storing the number instead is the bug this exists to prevent — it is right
 * the moment it is written and wrong after the next reorder, while still
 * reading as authoritative on a document someone signs.
 */
function refNoteWithLookup(m: Mark, lookup: ConnectorLookup): string | undefined {
  if (m.kind === 'conn' && m.peerMarkId) {
    const peer = resolveConnectorPeerWithLookup(lookup, m)
    if (!peer || peer.page === m.page) return m.note
    const number = lookup.pageNumbers.get(peer.page)
    return number === undefined ? m.note : `${m.note ? `${m.note} — ` : ''}see p.${number}`
  }
  if (!m.refTarget) return m.note
  const number = lookup.pageNumbers.get(m.refTarget)
  if (number === undefined) return m.note
  return `${m.note ? `${m.note} — ` : ''}see p.${number}`
}

export function refNote(session: Session, m: Mark): string | undefined {
  return refNoteWithLookup(m, connectorLookup(session))
}

function exportPageEntries(session: Session): ExportSpec['pages'] {
  const emitPageLabels = numbering(session).enabled ||
    session.pages.some((page) => page.sourceLabel !== undefined)
  return session.pages.map((p, index) => ({
    id: p.id,
    source: p.source,
    index: p.index,
    rotate: p.rotate,
    ...(p.crop ? { crop: p.crop } : {}),
    ...(emitPageLabels ? { label: formatBinderPageLabel(session, index) } : {})
  }))
}

export function bookmarkIndexPlan(session: Session, options: BookmarkOptions = {}): BookmarkIndexPlan {
  const pages = exportPageEntries(session)
  const used = new Set(pages.map(page => page.source))
  const publicTree = (nodes: BookmarkNode[]): IndexBookmark[] => nodes.map(({ title, page, children }) =>
    ({ title, page, children: publicTree(children) }))
  const source_fingerprints = Object.fromEntries(session.sources
    .filter(source => used.has(source.id) && source.fingerprint)
    .map(source => [source.id, { sha256: source.fingerprint!.sha256 }]))
  return { pages, bookmarks: publicTree(buildBookmarks(session, options)), source_fingerprints }
}

export function toExportSpec(
  session: Session,
  output: string,
  opts: ExportOptions = {}
): ExportSpec {
  const { flatten = false, embedSession = false, includeVariance = true, bookmarkIndexPreviewId, accessible, accessibleMeta, ...bookmarkOpts } = opts
  if (bookmarkIndexPreviewId !== undefined && (!flatten || embedSession || !/^[0-9a-f]{64}$/.test(bookmarkIndexPreviewId)))
    throw Error('A printable index needs a current preview and a flattened recipient copy.')
  checkGraphicState(session)
  const graphicAssets = usedGraphicAssets(session, false)
  const connectorIndex = connectorLookup(session)
  const pageIds = connectorIndex.pages
  const used = new Set(session.pages.map((p) => p.source))
  const sources: Record<string, string> = {}
  const sourceFingerprints: Record<string, SourceFingerprint> = {}
  for (const s of session.sources) {
    if (used.has(s.id)) {
      sources[s.id] = s.path
      if (s.fingerprint) sourceFingerprints[s.id] = s.fingerprint
    }
  }
  return {
    sources,
    ...(Object.keys(graphicAssets).length ? { graphicAssets } : {}),
    ...(Object.keys(sourceFingerprints).length ? { source_fingerprints: sourceFingerprints } : {}),
    pages: exportPageEntries(session),
    ...(bookmarkIndexPreviewId ? { bookmark_index_preview_id: bookmarkIndexPreviewId } : {}),
    ...(accessible ? { accessible: true, ...(accessibleMeta ? { accessible_meta: accessibleMeta } : {}) } : {}),
    bookmarks: buildBookmarks(session, bookmarkOpts),
    // Both ends must still be in the binder: the engine resolves target_page
    // through final_index, so a link to a deleted page would throw rather than
    // degrade. Dropping it here is the difference between a missing
    // cross-reference and a failed export.
    ...(session.links?.length
      ? {
          links: session.links.flatMap((link) => {
            if (!pageIds.has(link.page) || !pageIds.has(link.target)) return []
            if (link.connectorFromMarkId !== undefined ||
                link.connectorToMarkId !== undefined) {
              const sources = connectorIndex.marksById.get(link.connectorFromMarkId ?? '') ?? []
              const source = sources.length === 1 ? sources[0] : undefined
              if (!source || !link.connectorToMarkId) return []
              const peer = resolveConnectorPeerWithLookup(connectorIndex, source)
              if (!peer || peer.id !== link.connectorToMarkId ||
                  source.page !== link.page || peer.page !== link.target) return []
              return [{
                page: source.page,
                target_page: peer.page,
                rect_n: markLinkRect(source.nx, source.ny),
                target_point_n: [peer.nx, peer.ny] as [number, number]
              }]
            }
            // Saved v8–v11 links retain their explicit page-only /Fit target.
            return [{ page: link.page, target_page: link.target, rect_n: link.rect }]
          })
        }
      : {}),
    // Marks and tapes whose page survived; the engine reads these as annotations.
    annotations: [
      ...(session.marks ?? [])
      .filter((m) => pageIds.has(m.page))
      .map((m) => ({
        kind: m.kind,
        page: m.page,
        nx: m.nx,
        ny: m.ny,
        size: m.size,
        ...(m.text ? { text: m.text } : {}),
        ...(m.kind === 'graphic' ? { assetId: m.assetId, meaning: m.meaning } : {}),
        ...(m.kind === 'date'
          ? { date: m.date, date_text: formatCalendarDate(m.date) }
          : {}),
        ...(m.author ? { author: m.author } : {}),
        // The printed reference is rendered HERE, from the target's position in
        // the binder being exported — so it is correct for this artifact rather
        // than for whatever the order was when the tie was made. A target that
        // no longer exists degrades to the note alone, never to a wrong number.
        ...(refNoteWithLookup(m, connectorIndex)
          ? { note: refNoteWithLookup(m, connectorIndex) } : {}),
        ...(m.created ? { created: m.created } : {}),
        // Attribution travels into the PDF: /WPT_Data keeps the raw values and
        // the visible author is qualified, so a reviewer opening the exported
        // binder in any viewer can tell agent work from a person's.
        ...(m.by ? { by: m.by } : {}),
        ...(m.run ? { run: m.run } : {})
      })),
      // Drawn annotations. Two corners, not a point — the engine turns them
      // into stroked paths sized to the drag.
      ...(session.shapes ?? [])
        .filter((x) => session.pages.some((p) => p.id === x.page))
        .map((x) => ({
          kind: x.kind,
          page: x.page,
          nx: x.nx,
          ny: x.ny,
          nx2: x.nx2,
          ny2: x.ny2,
          color: x.color,
          width: x.width,
          ...(x.text ? { text: x.text } : {}),
          ...(x.author ? { author: x.author } : {}),
          ...(x.note ? { note: x.note } : {}),
          ...(x.created ? { created: x.created } : {}),
          ...(x.by ? { by: x.by } : {}),
          ...(x.run ? { run: x.run } : {})
        })),
      // Page numbers, from each page's FINAL position in the binder.
      ...(() => {
        const num = numbering(session)
        if (!num.enabled) return []
        const anchor = numberAnchor(num.corner)
        return session.pages.map((p, i) => ({
          kind: 'pagenumber',
          page: p.id,
          nx: anchor.nx,
          ny: anchor.ny,
          text: formatPageNumber(i, session.pages.length, num),
          size: num.size,
          corner: num.corner
        }))
      })(),
      // Page statuses become a stamp and a border. They are generated at
      // export from the status, not stored as shapes, so changing the legend
      // or the parts re-draws every page rather than leaving stale artwork.
      ...(() => {
        const parts = statusParts(session)
        const anchor = statusStampAnchor(parts.corner)
        return session.pages.flatMap((p) => {
          const st = session.statuses?.[p.id]
          const def = st ? statusDefs(session).find((d) => d.id === st.status) : null
          if (!st || !def) return []
          const out: Array<Record<string, unknown>> = []
          if (parts.stamp) {
            out.push({
              kind: 'statusstamp',
              page: p.id,
              nx: anchor.nx,
              ny: anchor.ny,
              color: def.color,
              text: st.by || session.reviewer || def.label,
              label: def.label,
              ...(st.at ? { at: st.at } : {}),
              ...(st.by ? { author: st.by } : {}),
              // The engine qualifies the drawn initials and the Acrobat author
              // to "CB (AI)" — a status an agent set must never print as the
              // person's own sign-off.
              ...(st.agent ? { by: 'agent' } : {})
            })
          }
          if (parts.border) {
            out.push({
              kind: 'pageborder',
              page: p.id,
              color: def.color,
              width: parts.borderWidth,
              note: def.label
            })
          }
          return out
        })
      })(),
      // Tapes carry BOTH the drawn lines and the structured entries: the lines
      // are what a viewer shows, the entries are what a tie-out layer reads.
      ...(session.tapes ?? [])
        .filter((t) => session.pages.some((p) => p.id === t.page))
        .map((t) => ({
          kind: 'tape',
          page: t.page,
          nx: t.nx,
          ny: t.ny,
          lines: tapeLines(t, { includeVariance, includeStatedSource:
            !!t.footing?.statedSource && tapeSourceAvailable(session, t.footing.statedSource) }),
          tape: {
            // The PDF annotation needs arithmetic, not extraction context or
            // internal source identifiers. The full record stays in the
            // embedded session on an editable save.
            entries: t.entries.map((e) => ({
              value: e.value,
              op: e.op,
              ...(e.note ? { note: e.note } : {})
            })),
            total: tapeTotal(t.entries),
            ...(t.title ? { title: t.title } : {}),
            ...(t.created ? { created: t.created } : {})
          },
          source_links: t.entries.flatMap((e, entry_index) =>
            e.source && tapeSourceAvailable(session, e.source)
              ? [{ entry_index, line_index: tapeEntryLineIndex(t, entry_index), target_page: e.source.page, rect_n: e.source.rect }]
              : []
          ),
          ...(includeVariance && t.footing?.statedSource && tapeSourceAvailable(session, t.footing.statedSource)
            ? { stated_source_link: {
                line_index: tapeEntryLineIndex(t, t.entries.length) + 1,
                target_page: t.footing.statedSource.page,
                rect_n: t.footing.statedSource.rect
              } }
            : {}),
          // Alongside the other annotation kinds, which all carry `size`.
          ...(t.size ? { size: t.size } : {}),
          ...(t.author ? { author: t.author } : {}),
          ...(t.by ? { by: t.by } : {}),
          ...(t.run ? { run: t.run } : {})
        }))
    ],
    ...(flatten ? { flatten: true } : {}),
    // Through toSaved: a file on disk must never claim an agent is working
    // right now (see toSaved's docstring).
    ...(embedSession && !flatten ? { session: toSaved(session) } : {}),
    output
  }
}

/**
 * The recipient copy's spec for a page preview.
 *
 * Built by the real exporter with the real flatten, page-count and variance
 * choices, so the picture is what the written file would contain. It carries no
 * destination and no editable session (which holds private follow-ups), and the
 * reviewed printable-index token only when the person chose to include the index.
 */
export function toRecipientPreviewBinder(
  session: Session,
  opts: Pick<ExportOptions, 'pageCounts' | 'includeVariance' | 'bookmarkIndexPreviewId'> = {}
): RecipientPreviewBinder {
  const { output: _output, session: _session, output_guard: _guard, ...spec } =
    toExportSpec(session, '', { ...opts, flatten: true, embedSession: false })
  return { ...spec, flatten: true }
}

// ---------------------------------------------------------------- validation

/** Accept a session read from disk, or explain why it can't be used. */
export function parseSession(raw: unknown): { session: Session } | { error: string } {
  if (typeof raw !== 'object' || raw === null) return { error: 'not a session file' }
  const s = raw as Partial<Session>
  if (!Number.isInteger(s.formatVersion) || !s.formatVersion || s.formatVersion < 1) {
    return { error: 'missing or invalid formatVersion' }
  }
  if (s.formatVersion > SESSION_FORMAT_VERSION) {
    return {
      error: `session was written by a newer version (format ${s.formatVersion}, this build reads ${SESSION_FORMAT_VERSION})`
    }
  }
  if (!Array.isArray(s.sources) || !Array.isArray(s.pages)) return { error: 'malformed session' }
  const connectorError = validateConnectorSnapshot(s)
  if (connectorError) return { error: connectorError }
  try {
    checkGraphicState(s)
    if (usesGraphicStamps(s) && s.formatVersion < GRAPHIC_SESSION_VERSION) {
      throw new Error('This saved graphic stamp requires binder format 9.')
    }
  } catch (error) {
    return { error: error instanceof Error ? error.message : 'Invalid saved graphic stamps.' }
  }
  const known = new Set(s.sources.map((x) => x.id))
  for (const p of s.pages) {
    if (!known.has(p.source)) return { error: `page ${p.id} references unknown source ${p.source}` }
    // The PDF engine limits labels to 1,024 Unicode code points.
    if (p.sourceLabel !== undefined && (typeof p.sourceLabel !== 'string' ||
      p.sourceLabel.length > 2048 || Array.from(p.sourceLabel).length > 1024)) {
      return { error: `page ${p.id} has an invalid source page label` }
    }
  }
  const cropDamage = pageCropDamage(s)
  if (cropDamage) return { error: cropDamage }
  if (usesPageCrop(s) && s.formatVersion < CROP_SESSION_VERSION) {
    return { error: 'A saved page crop requires binder format 16. No changes were made.' }
  }
  const pageIds = new Set(s.pages.map((p) => p.id))
  const exceptions = s.footingExceptions === undefined ? undefined : footingExceptionsSchema.safeParse(s.footingExceptions)
  if (exceptions && (!exceptions.success || exceptions.data.some((item) =>
    item.removedPage ? pageIds.has(item.page) || s.formatVersion! < DETACHED_FINDING_SESSION_VERSION
      : !pageIds.has(item.page)))) {
    return { error: 'The saved footing exceptions are damaged. No changes were made.' }
  }
  if (exceptions?.success && exceptions.data.some(hasDispositionRecord) &&
      s.formatVersion < DISPOSITION_SESSION_VERSION) {
    return { error: 'A saved footing disposition requires binder format 14. No changes were made.' }
  }
  if (s.pages.length === 0 && exceptions?.success && exceptions.data.length > 0) {
    return { error: 'The saved footing exceptions have no physical page to carry the binder. No changes were made.' }
  }
  // Sign-offs are kept exactly as written, including those whose pages were
  // later removed. Damage fails closed instead of discarding a signature.
  const signoffs = s.sectionSignoffs === undefined ? undefined : sectionSignoffsSchema.safeParse(s.sectionSignoffs)
  if (signoffs && !signoffs.success) {
    return { error: 'The saved section sign-offs are damaged. No changes were made.' }
  }
  const signed = !!signoffs?.success && hasSectionSignoffs(signoffs.data)
  if (signed && s.formatVersion < SECTION_SIGNOFF_SESSION_VERSION) {
    return { error: 'A saved section sign-off requires binder format 15. No changes were made.' }
  }
  if (s.tapes !== undefined && !Array.isArray(s.tapes)) return { error: 'Invalid saved calculator tapes.' }
  if (s.calculatorMemoryCents !== undefined && !Number.isSafeInteger(s.calculatorMemoryCents)) {
    return { error: 'The saved calculator memory is invalid. No changes were made.' }
  }
  if (s.calculatorMemoryCents !== undefined && s.formatVersion < MEMORY_SESSION_VERSION) {
    return { error: 'This saved calculator memory requires binder format 10. No changes were made.' }
  }
  for (const tape of s.tapes ?? []) {
    if (!tape || typeof tape !== 'object') return { error: 'Invalid saved calculator tape.' }
    if (tape.footing && (!Number.isSafeInteger(tape.footing.expectedCents) ||
      !Number.isSafeInteger(tape.footing.toleranceCents) || tape.footing.toleranceCents < 0)) {
      return { error: 'Invalid stated total or tolerance on a saved tape.' }
    }
    if (tape.footing?.statedSource && (s.formatVersion < STATED_SOURCE_SESSION_VERSION ||
      statedSourceError(s as Session, tape))) {
      return { error: 'The saved stated-total source is damaged or requires binder format 13. No changes were made.' }
    }
    for (const entry of Array.isArray(tape.entries) ? tape.entries : []) {
      if (entry?.source !== undefined && (!tapeSourceSchema.safeParse(entry.source).success ||
        !Number.isFinite(entry.value) || !TAPE_OPS.includes(entry.op))) {
        return { error: 'A saved tape line has damaged source evidence.' }
      }
    }
  }
  const handoff = s.handoff === undefined ? undefined : handoffSchema.safeParse(s.handoff)
  if (handoff && !handoff.success) return { error: 'The compilation handoff is damaged or unsupported; it was not discarded.' }
  const seq = sequenceHighWater(s)
  const parsed: Session = {
      formatVersion: usesPageCrop(s) ? CROP_SESSION_VERSION
        : signed ? SECTION_SIGNOFF_SESSION_VERSION
        : exceptions?.success && exceptions.data.some(hasDispositionRecord)
        ? DISPOSITION_SESSION_VERSION
        : s.formatVersion >= STATED_SOURCE_SESSION_VERSION &&
        s.tapes?.some((tape) => !!tape.footing?.statedSource)
        ? STATED_SOURCE_SESSION_VERSION
        : s.formatVersion >= PAIRED_CONNECTOR_SESSION_VERSION
        ? PAIRED_CONNECTOR_SESSION_VERSION
        : exceptions?.success && exceptions.data.some((item) => item.removedPage)
        ? DETACHED_FINDING_SESSION_VERSION
        : s.calculatorMemoryCents !== undefined ? MEMORY_SESSION_VERSION
        : usesGraphicStamps(s) ? GRAPHIC_SESSION_VERSION : TEXT_SESSION_VERSION,
      ...(Array.isArray(s.originals) ? { originals: [...new Set(s.originals.filter(isSha256))] } : {}),
      ...(Array.isArray(s.originalPaths) ? { originalPaths: [...new Set(s.originalPaths.filter(isOriginalPath))] } : {}),
      ...(s.graphicAssets ? { graphicAssets: s.graphicAssets } : {}),
      ...(s.graphicStamps ? { graphicStamps: s.graphicStamps } : {}),
      ...(exceptions?.success ? { footingExceptions: exceptions.data } : {}),
      ...(signed && signoffs?.success ? { sectionSignoffs: signoffs.data } : {}),
      ...(s.calculatorMemoryCents !== undefined
        ? { calculatorMemoryCents: s.calculatorMemoryCents || 0 }
        : {}),
      ...(handoff?.success ? { handoff: handoff.data } : {}),
      // Sessions written before image support have no `kind`; they were all PDFs.
      sources: s.sources.map((x) => ({
        ...x,
        kind:
          x.kind === 'image'
            ? 'image'
            : x.kind === 'sheet'
              ? 'sheet'
              : x.kind === 'document'
                ? 'document'
                : 'pdf'
      })),
      pages: s.pages.map((p) => ({ ...p, rotate: p.rotate ?? 0 })),
      seq,
      ...(s.titles && typeof s.titles === 'object' ? { titles: s.titles } : {}),
      ...(s.bookmarkPages && typeof s.bookmarkPages === 'object'
        ? {
            bookmarkPages: Object.fromEntries(
              Object.entries(s.bookmarkPages).filter(([, pid]) => pageIds.has(pid as string))
            )
          }
        : {}),
      ...(Array.isArray(s.bookmarks)
        ? { bookmarks: s.bookmarks.filter((b) => pageIds.has(b.page)) }
        : {}),
      ...(Array.isArray(s.marks)
        ? {
            marks: s.marks.filter(
              (m) =>
                !!m &&
                typeof m.kind === 'string' &&
                (MARK_KINDS as readonly string[]).includes(m.kind) &&
                pageIds.has(m.page) &&
                (m.kind !== 'date' || !!formatCalendarDate(m.date))
            )
          }
        : {}),
      ...(Array.isArray(s.links)
        ? {
            links: s.links.filter(
              (link) =>
                !!link &&
                typeof link.id === 'string' &&
                typeof link.page === 'string' &&
                typeof link.target === 'string' &&
                pageIds.has(link.page) &&
                pageIds.has(link.target) &&
                Array.isArray(link.rect) &&
                link.rect.length === 4 &&
                link.rect.every((value) => typeof value === 'number' && Number.isFinite(value))
            )
          }
        : {}),
      ...(Array.isArray(s.statusDefs) ? { statusDefs: s.statusDefs } : {}),
      ...(s.statuses && typeof s.statuses === 'object'
        ? {
            statuses: Object.fromEntries(
              Object.entries(s.statuses).filter(([pid]) => pageIds.has(pid))
            )
          }
        : {}),
      ...(s.numbering && typeof s.numbering === 'object'
        ? { numbering: { ...DEFAULT_NUMBERING, ...s.numbering } }
        : {}),
      ...(s.statusParts && typeof s.statusParts === 'object'
        ? { statusParts: { ...DEFAULT_STATUS_PARTS, ...s.statusParts } }
        : {}),
      ...(Array.isArray(s.shapes)
        ? {
            shapes: s.shapes
              .filter((x) => pageIds.has(x.page))
              .map((x) => ({
                ...x,
                color: (SHAPE_COLOR_NAMES as readonly string[]).includes(x.color)
                  ? x.color
                  : 'red',
                width:
                  typeof x.width === 'number' && Number.isFinite(x.width)
                    ? x.width
                    : SHAPE_WIDTH_DEFAULT
              }))
          }
        : {}),
      ...(Array.isArray(s.tapes)
        ? {
            tapes: s.tapes
              .filter((t) => pageIds.has(t.page))
              // A tape whose entries didn't survive the round trip would render
              // a total with nothing behind it — drop the junk, keep the tape.
              .map((t) => ({
                ...t,
                // Sessions written before per-line operators stored bare
                // numbers; a negative one was a subtraction.
                entries: (Array.isArray(t.entries) ? t.entries : [])
                  .filter(
                    (v) =>
                      (typeof v === 'number' && Number.isFinite(v)) ||
                      (v && typeof v === 'object' && Number.isFinite((v as TapeEntry).value))
                  )
                  .map(toTapeEntry)
              }))
          }
        : {}),
      ...(typeof s.reviewer === 'string' ? { reviewer: s.reviewer } : {}),
      ...(s.cover && typeof s.cover === 'object' && typeof s.cover.path === 'string'
        ? { cover: s.cover }
        : {}),
      // The audit trail survives reopen intact. `activeRun` deliberately does
      // NOT: a run belongs to the agent process that opened it, and reviving
      // one would silently stamp a person's later edits as the AI's work.
      ...(Array.isArray(s.journal)
        ? {
            journal: s.journal
              .filter(
                (e): e is JournalEntry =>
                  !!e && typeof e.id === 'string' && typeof e.what === 'string'
              )
              .map((e) => {
                const { artifact, ...entry } = e
                const validArtifact =
                  artifact?.kind === 'binder_export' &&
                  typeof artifact.path === 'string' &&
                  artifact.path.length > 0 &&
                  typeof artifact.sha256 === 'string' &&
                  /^[a-f0-9]{64}$/i.test(artifact.sha256)
                return validArtifact ? { ...entry, artifact } : entry
              })
          }
        : {}),
      ...(Array.isArray(s.stamps)
        ? {
            stamps: [
              ...new Set(
                s.stamps
                  .filter((x): x is string => typeof x === 'string')
                  .map(normalizeStamp)
                  .filter(Boolean)
              )
            ]
          }
        : {}),
      // A legend is a plain string->string map. Anything else in the file is
      // dropped rather than trusted: it is read back into the UI and typeset
      // into a page, so a non-string value here would surface as "[object
      // Object]" on a printed workpaper.
      ...(s.legend && typeof s.legend === 'object' && !Array.isArray(s.legend)
        ? {
            legend: Object.fromEntries(
              Object.entries(s.legend as Record<string, unknown>)
                .filter(([k, v]) => typeof k === 'string' && typeof v === 'string' && !!k.trim())
                .map(([k, v]) => [k.trim(), (v as string).slice(0, 120)])
            )
          }
        : {})
  }
  return { session: s.formatVersion < 8 ? migrateLegacyFootingExceptions(parsed) : parsed }
}

// ------------------------------------------------------------------- helpers

export function sourceOf(session: Session, page: BinderPage): SourceDoc | undefined {
  return session.sources.find((s) => s.id === page.source)
}

/**
 * The binder page holding a given page of a given source, or undefined.
 *
 * This is how a link destination becomes somewhere to go. A /Link in a source
 * PDF points at a page of THAT document, which is not a binder page: the binder
 * reorders, drops and interleaves, so source page 3 may be binder page 11, may
 * appear twice, or may not be here at all. Resolving through the session is what
 * makes a tab reference land on the right sheet.
 *
 * Jumping to the raw index instead would land on whatever now occupies that
 * position — which is worse than refusing to move, because it looks like it
 * worked. The first match wins when a source page was imported twice; there is
 * no better answer, and the alternative (refusing) would break the common case
 * to be pedantic about a rare one.
 */
export function pageForSourceIndex(
  session: Session,
  sourceId: string,
  index: number
): BinderPage | undefined {
  return session.pages.find((p) => p.source === sourceId && p.index === index)
}

/** "TaxForm-A.pdf p.3" — provenance, shown on hover per DESIGN.md. */
export function pageProvenance(session: Session, page: BinderPage): string {
  const src = sourceOf(session, page)
  return `${src?.name ?? page.source} p.${page.index + 1}`
}
