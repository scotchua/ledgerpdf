"""Versioned internal representation for native PDF content, typography, and objects."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = 1


class NativeEditRefusal(ValueError):
    """Structured refusal raised when a document or operation cannot be performed safely."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


@dataclass(frozen=True)
class Rect:
    """Axis-aligned rectangle in visual points (top-left origin, y downward) and user space."""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return max(0.0, self.right - self.left)

    @property
    def height(self) -> float:
        return max(0.0, self.bottom - self.top)

    @property
    def center(self) -> tuple[float, float]:
        return ((self.left + self.right) / 2.0, (self.top + self.bottom) / 2.0)

    def contains(self, x: float, y: float, tolerance: float = 0.0) -> bool:
        return (
            self.left - tolerance <= x <= self.right + tolerance
            and self.top - tolerance <= y <= self.bottom + tolerance
        )

    def intersects(self, other: Rect, margin: float = 0.0) -> bool:
        return (
            self.left < other.right + margin
            and self.right + margin > other.left
            and self.top < other.bottom + margin
            and self.bottom + margin > other.top
        )

    def union(self, other: Rect) -> Rect:
        return Rect(
            left=min(self.left, other.left),
            top=min(self.top, other.top),
            right=max(self.right, other.right),
            bottom=max(self.bottom, other.bottom),
        )

    def to_list(self) -> list[float]:
        return [round(self.left, 4), round(self.top, 4), round(self.right, 4), round(self.bottom, 4)]

    def to_norm(self, page_w: float, page_h: float) -> list[float]:
        pw = page_w if page_w > 0 else 1.0
        ph = page_h if page_h > 0 else 1.0
        return [
            round(max(0.0, min(1.0, self.left / pw)), 5),
            round(max(0.0, min(1.0, self.top / ph)), 5),
            round(max(0.0, min(1.0, self.right / pw)), 5),
            round(max(0.0, min(1.0, self.bottom / ph)), 5),
        ]


@dataclass
class FontInfo:
    """Resolved PDF font resource metadata and editing capability."""

    resource_name: str
    subtype: str
    base_font: str
    family: str
    is_subset: bool
    subset_tag: str | None
    encoding_name: str | None
    has_tounicode: bool
    embedded_format: str | None  # "truetype" | "cff" | "type1" | "type1c" | "cidfonttype0c" | None
    is_bold: bool = False
    is_italic: bool = False
    ascent: float = 750.0
    descent: float = -220.0
    missing_width: float = 500.0
    is_cid: bool = False
    objgen: tuple[int, int] = (0, 0)
    font_file_objgen: tuple[int, int] | None = None
    license_status: str = "unknown"  # "installable" | "editable" | "preview-print" | "restricted" | "standard" | "unknown"
    capability: str = "inspect-only"  # "exact-preservation" | "verified-subset-extension" | "substitution-required" | "refused" | "inspect-only"
    widths: dict[int, float] = field(default_factory=dict)
    unicode_map: dict[int, str] = field(default_factory=dict)
    code_lengths: tuple[int, ...] = (1,)
    reference_match: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "resourceName": self.resource_name,
            "subtype": self.subtype,
            "baseFont": self.base_font,
            "family": self.family,
            "isSubset": self.is_subset,
            "subsetTag": self.subset_tag,
            "encodingName": self.encoding_name,
            "hasToUnicode": self.has_tounicode,
            "embeddedFormat": self.embedded_format,
            "isBold": self.is_bold,
            "isItalic": self.is_italic,
            "isCid": self.is_cid,
            "licenseStatus": self.license_status,
            "capability": self.capability,
            "referenceMatch": self.reference_match,
            "glyphCount": len(self.unicode_map) or len(self.widths),
            "notes": list(self.notes),
        }


@dataclass
class Glyph:
    """Single reconstructed PDF glyph with exact baseline origin, advance, and visual box."""

    char: str
    code: int
    origin_user: tuple[float, float]
    origin_visual: tuple[float, float]
    advance_visual: float
    bbox_visual: Rect
    bbox_user: tuple[float, float, float, float]
    font_size_pt: float
    char_space: float
    word_space: float
    horiz_scale: float
    text_rise: float


@dataclass
class TextRun:
    """One painted PDF text operator (Tj / TJ / ' / \") with persistent identity and operator span."""

    id: str
    text: str
    font_resource: str
    font_base: str
    font_size_pt: float
    color_rgb: tuple[float, float, float]
    alpha: float
    bbox_visual: Rect
    bbox_user: tuple[float, float, float, float]
    baseline_visual: tuple[float, float]
    baseline_user: tuple[float, float]
    angle_deg: float
    stream_index: int
    op_start: int
    op_end: int
    bt_op_start: int
    et_op_end: int
    form_chain: tuple[tuple[int, str, tuple[int, int]], ...]
    occurrence_path: str
    mcid: int | None
    mcid_tag: str | None
    clipped: bool
    char_space: float
    word_space: float
    horiz_scale: float
    text_rise: float
    glyphs: list[Glyph] = field(default_factory=list)
    editable_object_id: str | None = None
    render_mode: int = 0
    font_capability: str = "exact-preservation"
    oc_hidden: bool = False
    editable: bool = True
    refusal_reason: str | None = None
    color_ops: tuple[tuple[str, tuple[Any, ...]], ...] = ()
    clip_rects_user: tuple[tuple[tuple[float, float], ...], ...] = ()
    nonrect_clip: bool = False

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "text-run",
            "text": self.text,
            "fontResource": self.font_resource,
            "fontBase": self.font_base,
            "fontSizePt": round(self.font_size_pt, 2),
            "colorRgb": [round(c, 4) for c in self.color_rgb],
            "alpha": round(self.alpha, 3),
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "baselineY": round(self.baseline_visual[1], 3),
            "angleDeg": round(self.angle_deg, 2),
            "streamIndex": self.stream_index,
            "inFormXObject": bool(self.form_chain),
            "mcid": self.mcid,
            "mcidTag": self.mcid_tag,
            "clipped": self.clipped,
            "renderMode": self.render_mode,
            "fontCapability": self.font_capability,
            "editable": self.editable,
            "refusalReason": self.refusal_reason,
            "editableObjectId": self.editable_object_id,
        }


@dataclass
class TextLine:
    """Logical line of one or more horizontally aligned text runs."""

    id: str
    text: str
    runs: list[TextRun]
    bbox_visual: Rect
    baseline_y: float
    left_x: float
    right_x: float
    font_size_pt: float
    leading_pt: float | None = None

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "runIds": [r.id for r in self.runs],
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "baselineY": round(self.baseline_y, 3),
            "fontSizePt": round(self.font_size_pt, 2),
            "leadingPt": round(self.leading_pt, 3) if self.leading_pt is not None else None,
        }


@dataclass
class Paragraph:
    """Editable multi-line (or single-line) paragraph inside a detected column."""

    id: str
    text: str
    lines: list[TextLine]
    bbox_visual: Rect
    column_id: str
    column_bbox: Rect
    alignment: str  # "left" | "center" | "right" | "justify"
    leading_pt: float
    font_size_pt: float
    primary_font_resource: str
    primary_font_base: str
    first_line_indent_pt: float
    left_indent_pt: float
    right_indent_pt: float
    color_rgb: tuple[float, float, float]
    alpha: float
    editable: bool
    refusal_reason: str | None = None
    mcids: list[int] = field(default_factory=list)
    editable_object_id: str | None = None
    flow_text: str | None = None
    # Set where taking out the line breaks could run separate texts together. flow_text then keeps them.
    keeps_line_breaks: bool = False
    # Where centered lines have their middle, if known. Otherwise it is taken from the column.
    center_x: float | None = None
    color_ops: tuple[tuple[str, tuple[Any, ...]], ...] = ()
    clip_rects_user: tuple[tuple[tuple[float, float], ...], ...] = ()
    nonrect_clip: bool = False

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "paragraph",
            "text": self.text,
            "flowText": self.flow_text if self.flow_text is not None else self.text.replace("\n", " "),
            "lineCount": len(self.lines),
            "lineIds": [ln.id for ln in self.lines],
            "runIds": [r.id for ln in self.lines for r in ln.runs],
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "columnId": self.column_id,
            "columnBbox": self.column_bbox.to_list(),
            "alignment": self.alignment,
            "leadingPt": round(self.leading_pt, 3),
            "fontSizePt": round(self.font_size_pt, 2),
            "fontResource": self.primary_font_resource,
            "fontBase": self.primary_font_base,
            "firstLineIndentPt": round(self.first_line_indent_pt, 3),
            "leftIndentPt": round(self.left_indent_pt, 3),
            "rightIndentPt": round(self.right_indent_pt, 3),
            "colorRgb": [round(c, 4) for c in self.color_rgb],
            "alpha": round(self.alpha, 3),
            "editable": self.editable,
            "refusalReason": self.refusal_reason,
            "mcids": list(self.mcids),
            "editableObjectId": self.editable_object_id,
        }


@dataclass
class Column:
    """Detected page layout column."""

    id: str
    bbox_visual: Rect
    paragraph_ids: list[str]

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "paragraphIds": list(self.paragraph_ids),
        }


@dataclass
class ImageObject:
    """One painted image XObject occurrence on a page."""

    id: str
    resource_name: str
    xobject_objgen: tuple[int, int]
    pixel_width: int
    pixel_height: int
    color_space: str
    has_alpha: bool
    bbox_visual: Rect
    bbox_user: tuple[float, float, float, float]
    ctm: tuple[float, float, float, float, float, float]
    stream_index: int
    op_start: int
    op_end: int
    q_start: int | None
    q_end: int | None
    form_chain: tuple[tuple[int, str, tuple[int, int]], ...]
    occurrence_path: str
    shared_count: int = 1
    mcid: int | None = None
    alt_text: str | None = None
    editable_object_id: str | None = None
    clipped: bool = False
    alpha: float = 1.0
    clip_rects_user: tuple[tuple[tuple[float, float], ...], ...] = ()
    nonrect_clip: bool = False
    special_effect: bool = False

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "image",
            "resourceName": self.resource_name,
            "pixelWidth": self.pixel_width,
            "pixelHeight": self.pixel_height,
            "colorSpace": self.color_space,
            "hasAlpha": self.has_alpha,
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "streamIndex": self.stream_index,
            "inFormXObject": bool(self.form_chain),
            "sharedCount": self.shared_count,
            "mcid": self.mcid,
            "altText": self.alt_text,
            "editableObjectId": self.editable_object_id,
            "clipped": self.clipped,
        }


@dataclass
class VectorObject:
    """One painted vector path occurrence on a page."""

    id: str
    paint_op: str
    bbox_visual: Rect
    bbox_user: tuple[float, float, float, float]
    stroke_rgb: tuple[float, float, float] | None
    fill_rgb: tuple[float, float, float] | None
    line_width: float
    alpha: float
    stream_index: int
    op_start: int
    op_end: int
    form_chain: tuple[tuple[int, str, tuple[int, int]], ...]
    occurrence_path: str
    mcid: int | None = None
    editable_object_id: str | None = None
    shape_hint: str = "path"

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "vector",
            "paintOp": self.paint_op,
            "shapeHint": self.shape_hint,
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "strokeRgb": [round(c, 4) for c in self.stroke_rgb] if self.stroke_rgb else None,
            "fillRgb": [round(c, 4) for c in self.fill_rgb] if self.fill_rgb else None,
            "lineWidth": round(self.line_width, 3),
            "alpha": round(self.alpha, 3),
            "streamIndex": self.stream_index,
            "inFormXObject": bool(self.form_chain),
            "mcid": self.mcid,
            "editableObjectId": self.editable_object_id,
        }


@dataclass
class TextBoxObject:
    """Editable inserted text box metadata persisted in /WPT_EditObjects."""

    id: str
    page_index: int
    text: str
    bbox_visual: Rect
    font_family: str
    font_size_pt: float
    bold: bool
    italic: bool
    underline: bool
    strikethrough: bool
    color_rgb: tuple[float, float, float]
    alpha: float
    alignment: str
    line_spacing: float
    paragraph_spacing_pt: float
    list_style: str  # "none" | "bullet" | "numbered"
    indent_pt: float
    tab_stops_pt: list[float]
    rotation_deg: float
    mcid: int | None = None
    stream_index: int = 0
    op_start: int = 0
    op_end: int = 0

    def to_public_dict(self, page_w: float, page_h: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "textbox",
            "text": self.text,
            "bbox": self.bbox_visual.to_list(),
            "rectNorm": self.bbox_visual.to_norm(page_w, page_h),
            "fontFamily": self.font_family,
            "fontSizePt": round(self.font_size_pt, 2),
            "bold": self.bold,
            "italic": self.italic,
            "underline": self.underline,
            "strikethrough": self.strikethrough,
            "colorRgb": [round(c, 4) for c in self.color_rgb],
            "alpha": round(self.alpha, 3),
            "alignment": self.alignment,
            "lineSpacing": round(self.line_spacing, 3),
            "paragraphSpacingPt": round(self.paragraph_spacing_pt, 2),
            "listStyle": self.list_style,
            "indentPt": round(self.indent_pt, 2),
            "tabStopsPt": [round(t, 2) for t in self.tab_stops_pt],
            "rotationDeg": round(self.rotation_deg, 2),
            "mcid": self.mcid,
        }


@dataclass
class PageModel:
    """Versioned internal representation of one PDF page."""

    schema_version: int
    page_index: int
    media_box: tuple[float, float, float, float]
    crop_box: tuple[float, float, float, float]
    rotation: int
    user_unit: float
    display_width_pt: float
    display_height_pt: float
    streams_count: int
    tagged: bool
    fonts: dict[str, FontInfo]
    runs: list[TextRun]
    lines: list[TextLine]
    paragraphs: list[Paragraph]
    columns: list[Column]
    images: list[ImageObject]
    vectors: list[VectorObject]
    text_boxes: list[TextBoxObject]
    editable_objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False
    # Shadings and inline images are drawn but not listed in images or vectors.
    unlisted_drawing: bool = False
    # Page-stream paint order and conservative bounds for inline images and shadings.
    unlisted_paints: list[tuple[int, int, Rect]] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        pw, ph = self.display_width_pt, self.display_height_pt
        return {
            "schemaVersion": self.schema_version,
            "pageIndex": self.page_index,
            "mediaBox": [round(v, 3) for v in self.media_box],
            "cropBox": [round(v, 3) for v in self.crop_box],
            "rotation": self.rotation,
            "userUnit": self.user_unit,
            "displayWidthPt": round(pw, 3),
            "displayHeightPt": round(ph, 3),
            "streamsCount": self.streams_count,
            "tagged": self.tagged,
            "truncated": self.truncated,
            "fonts": {k: v.to_public_dict() for k, v in self.fonts.items()},
            "runs": [r.to_public_dict(pw, ph) for r in self.runs],
            "lines": [ln.to_public_dict(pw, ph) for ln in self.lines],
            "paragraphs": [p.to_public_dict(pw, ph) for p in self.paragraphs],
            "columns": [c.to_public_dict(pw, ph) for c in self.columns],
            "images": [im.to_public_dict(pw, ph) for im in self.images],
            "vectors": [vec.to_public_dict(pw, ph) for vec in self.vectors],
            "textBoxes": [tb.to_public_dict(pw, ph) for tb in self.text_boxes],
            "warnings": list(self.warnings),
        }
