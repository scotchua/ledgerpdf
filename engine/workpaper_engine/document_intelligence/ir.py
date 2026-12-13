"""Versioned, library-agnostic Intermediate Document Model (IR) for LedgerPDF.

Designed for JSON serialization and straightforward porting to Swift/iPad
(`Codable` structs) without coupling downstream modules to pypdf, pdfplumber,
pdfium, or any single PDF parser's object model.

Strict provenance discipline:
- Every extracted or inferred object carries a `SourceRef` recording whether it
  was `extracted` (native PDF), `ocr` (optical recognition estimate), or
  `inferred` (structural/semantic reconstruction), alongside its confidence.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from . import IR_SCHEMA_VERSION


@dataclass(frozen=True)
class BBox:
    """Normalized [0, 1] bounding box on the displayed CropBox (origin top-left)."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) * 0.5

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) * 0.5

    def to_list(self) -> list[float]:
        return [round(self.x0, 5), round(self.y0, 5), round(self.x1, 5), round(self.y1, 5)]

    @classmethod
    def from_list(cls, vals: list[float] | tuple[float, ...]) -> "BBox":
        return cls(float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3]))

    def union(self, other: "BBox") -> "BBox":
        return BBox(
            min(self.x0, other.x0),
            min(self.y0, other.y0),
            max(self.x1, other.x1),
            max(self.y1, other.y1),
        )

    def intersects(self, other: "BBox", pad: float = 0.0) -> bool:
        return (
            self.x1 + pad >= other.x0
            and self.x0 - pad <= other.x1
            and self.y1 + pad >= other.y0
            and self.y0 - pad <= other.y1
        )


@dataclass(frozen=True)
class SourceRef:
    """Auditable link back to an exact physical page and visual region."""

    file_sha256: str
    page_index: int  # 0-based physical index
    page_number: int  # 1-based display number
    box: BBox
    provenance: str = "extracted"  # "extracted" | "ocr" | "inferred"
    confidence: float = 1.0  # 0.0..1.0
    engine: str = "native"

    def to_dict(self) -> dict[str, Any]:
        return {
            "fileSha256": self.file_sha256,
            "pageIndex": self.page_index,
            "pageNumber": self.page_number,
            "box": self.box.to_list(),
            "provenance": self.provenance,
            "confidence": round(self.confidence, 4),
            "engine": self.engine,
        }


@dataclass(frozen=True)
class FontStyle:
    family: str = "Unknown"
    size_pt: float = 10.0
    weight: str = "normal"  # "normal" | "bold" | "light"
    italic: bool = False
    color_hex: str = "#000000"


@dataclass(frozen=True)
class CharSpan:
    text: str
    box: BBox
    font: FontStyle


@dataclass(frozen=True)
class WordSpan:
    word_id: str
    text: str
    box: BBox
    font: FontStyle
    provenance: str = "extracted"  # "extracted" | "ocr"
    confidence: float = 1.0
    engine: str = "native"
    is_invisible_ocr: bool = False
    char_count: int = 0


@dataclass(frozen=True)
class LineSpan:
    line_id: str
    text: str
    box: BBox
    words: tuple[WordSpan, ...]
    font: FontStyle
    provenance: str = "extracted"
    confidence: float = 1.0


@dataclass(frozen=True)
class TextBlock:
    block_id: str
    text: str
    box: BBox
    lines: tuple[LineSpan, ...]
    reading_order: int
    role: str = "paragraph"  # title | heading | subheading | paragraph | header | footer | list_item | footnote | table_cell | caption | sidebar
    column_index: int = 0
    provenance: str = "extracted"
    confidence: float = 1.0


@dataclass(frozen=True)
class ImageElement:
    image_id: str
    box: BBox
    width_px: int
    height_px: int
    color_space: str
    bits_per_component: int
    covers_page_ratio: float


@dataclass(frozen=True)
class VectorElement:
    vector_id: str
    kind: str  # "line" | "rect" | "curve"
    box: BBox
    stroke_color: str = "#000000"
    fill_color: str | None = None
    line_width: float = 1.0


@dataclass(frozen=True)
class FormFieldElement:
    field_id: str
    name: str
    field_type: str  # "text" | "checkbox" | "radio" | "choice" | "signature" | "button" | "unknown"
    value: str
    box: BBox | None
    read_only: bool = False


@dataclass(frozen=True)
class AnnotationElement:
    annot_id: str
    subtype: str
    contents: str
    author: str
    box: BBox | None


@dataclass(frozen=True)
class TableCellIR:
    row: int
    col: int
    row_span: int
    col_span: int
    text: str
    box: BBox
    is_header: bool = False
    data_type: str = "text"  # "text" | "number" | "currency" | "percent" | "date" | "empty"
    provenance: str = "extracted"
    confidence: float = 1.0
    source_ref: SourceRef | None = None


@dataclass(frozen=True)
class TableIR:
    table_id: str
    page_index: int
    box: BBox
    row_count: int
    col_count: int
    cells: tuple[TableCellIR, ...]
    strategy: str = "detected"
    confidence: float = 1.0
    uncertain: bool = False
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PageClassification:
    """Independent per-page classification across all 20 required traits."""

    source_kind: str  # "born_digital" | "scanned" | "hybrid" | "image_only" | "empty"
    has_existing_ocr_layer: bool
    defective_text_layer: bool
    damaged_encoding: bool
    is_rotated: bool
    orientation: str  # "portrait" | "landscape" | "square"
    is_multi_column: bool
    estimated_columns: int
    document_types: tuple[str, ...]  # financial_statement, form, table, receipt, invoice, letter, tax_document, engineering_drawing
    mixed_languages: bool
    detected_scripts: tuple[str, ...]
    handwriting_suspected: bool
    confidence: float
    signals: tuple[str, ...] = ()


@dataclass(frozen=True)
class PageModel:
    page_index: int
    page_number: int
    page_label: str
    width_pt: float
    height_pt: float
    media_box: tuple[float, float, float, float]
    crop_box: tuple[float, float, float, float]
    rotation: int
    user_unit: float
    coordinate_transform: dict[str, Any]
    classification: PageClassification
    blocks: tuple[TextBlock, ...]
    lines: tuple[LineSpan, ...]
    words: tuple[WordSpan, ...]
    chars: tuple[CharSpan, ...]
    images: tuple[ImageElement, ...]
    vectors: tuple[VectorElement, ...]
    tables: tuple[TableIR, ...]
    form_fields: tuple[FormFieldElement, ...]
    annotations: tuple[AnnotationElement, ...]
    headers: tuple[TextBlock, ...]
    footers: tuple[TextBlock, ...]
    reading_order_ids: tuple[str, ...]
    confidence: float
    warnings: tuple[str, ...]
    source_ref: SourceRef


@dataclass(frozen=True)
class DocumentModel:
    schema_version: str
    file_sha256: str
    page_count: int
    document_kind: str  # "born_digital" | "scanned" | "hybrid" | "image_only" | "empty"
    primary_categories: tuple[str, ...]
    pages: tuple[PageModel, ...]
    warnings: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def schema_info() -> dict[str, Any]:
        return {
            "schemaVersion": IR_SCHEMA_VERSION,
            "portableTarget": ["Python", "TypeScript", "Swift/iPadOS"],
            "libraryAgnostic": True,
        }
