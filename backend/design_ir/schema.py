"""Design IR: validated intermediate representation. Generators consume ONLY this."""
from __future__ import annotations
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field, model_validator


class ImportFidelity(str, Enum):
    STRUCTURED = "structured"    # Figma REST API or plugin export (real layers)
    PARTIAL = "partial"          # e.g. SVG: some structure
    VISUAL_ONLY = "visual_only"  # PNG/PDF: no original layer info


class NodeType(str, Enum):
    PAGE = "page"; SECTION = "section"; CONTAINER = "container"; TEXT = "text"
    IMAGE = "image"; BUTTON = "button"; ICON = "icon"; COMPONENT = "component"; INSTANCE = "instance"


class Box(BaseModel):
    x: float; y: float
    width: float = Field(ge=0); height: float = Field(ge=0)


class Layout(BaseModel):
    mode: Literal["flex", "grid", "absolute", "none"] = "none"
    direction: Literal["row", "column"] = "column"
    gap: float = Field(0, ge=0)
    padding: tuple[float, float, float, float] = (0, 0, 0, 0)  # top,right,bottom,left
    main_align: Literal["start", "center", "end", "space-between"] = "start"
    cross_align: Literal["start", "center", "end", "stretch"] = "start"
    grid_columns: Optional[int] = Field(None, ge=1)
    wrap: bool = False
    padding_unit: Literal["px", "%"] = "px"   # % = relative to the container width (scales with the screen)


class MobileBackdrop(BaseModel):
    """Phones only: a picture that would sit behind stacked text is kept but faded into the section colour
    (asset_ref = artwork that moves from its own column into this container's background)."""
    asset_ref: Optional[str] = None
    fade: str = Field("#000000", pattern=r"^#[0-9a-fA-F]{6}$")
    opacity: float = Field(0.6, ge=0, le=1)


class Fill(BaseModel):
    kind: Literal["solid", "image", "gradient"] = "solid"
    color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
    asset_ref: Optional[str] = None


class Style(BaseModel):
    fills: list[Fill] = []
    border_width: float = Field(0, ge=0)
    border_color: Optional[str] = None
    radius: tuple[float, float, float, float] = (0, 0, 0, 0)
    shadows: list[dict[str, Any]] = []


class TextRun(BaseModel):
    start: int = Field(ge=0); end: int = Field(ge=0)
    color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
    weight: Optional[int] = Field(None, ge=100, le=900)
    size: Optional[float] = Field(None, gt=0)


class Text(BaseModel):
    content: str
    font_family: str
    font_size: float = Field(gt=0)
    font_weight: int = Field(400, ge=100, le=900)
    line_height: Optional[float] = None
    letter_spacing: Optional[float] = None
    color: Optional[str] = None
    align: Literal["left", "center", "right", "justify"] = "left"
    one_line: bool = False    # ticker/marquee row: never wraps, its row is clipped at the screen edge instead
    auto_width: bool = False  # Figma "auto width": one line that grows; don't force a width on it
    align_mobile: Optional[Literal["left", "center", "right", "justify"]] = None
    runs: list[TextRun] = []          # words with their own colour/weight/size
    list_lines: list[bool] = []       # per line: is it a bullet point?
    stroke_color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")  # outlined text
    stroke_width: float = Field(0, ge=0, le=20)
    box_pad: tuple[float, float] = (0, 0)   # space above/below the lines inside a fixed-height Figma text box


class ResponsiveOverride(BaseModel):
    breakpoint: Literal["tablet", "mobile"]
    layout: Optional[Layout] = None
    box: Optional[Box] = None
    inferred: bool  # explicit: was this taken from a real Figma frame or guessed?


class Warning_(BaseModel):
    code: str; message: str


class Place(BaseModel):
    """Exact spot of a layer inside a free-form (no Auto Layout) parent, as % of the parent's width, so the
    desktop layout matches Figma at the design width and scales proportionally on smaller screens."""
    mt: float = 0        # margin-top, % of parent width (negative = overlaps the previous layer, as in Figma)
    ml: float = 0        # margin-left, % of parent width
    w: float = Field(0, ge=0)   # width, % of parent width
    mobile_mt: float = 0  # margin-top on phones, px


class Node(BaseModel):
    id: str
    figma_id: str
    parent_id: Optional[str] = None
    type: NodeType
    name: str = ""
    box: Box
    layout: Layout = Layout()
    style: Style = Style()
    text: Optional[Text] = None
    asset_ref: Optional[str] = None
    component_id: Optional[str] = None
    link_page_id: Optional[str] = Field(None, description="IR id of a PAGE node this element navigates to")
    link_url: Optional[str] = Field(None, pattern=r"^(https?://|#|mailto:)", description="external link")
    responsive: list[ResponsiveOverride] = []
    hide_on: list[Literal["tablet", "mobile"]] = []
    place: Optional[Place] = None
    mobile_backdrop: Optional["MobileBackdrop"] = None
    confidence: float = Field(1.0, ge=0, le=1)
    warnings: list[Warning_] = []
    source: dict[str, Any] = Field(default_factory=dict, description="raw Figma node kept for traceability")

    @model_validator(mode="after")
    def _check(self):
        if self.type == NodeType.TEXT and self.text is None:
            raise ValueError(f"text node {self.id} has no text payload")
        if self.type == NodeType.IMAGE and not (self.asset_ref or any(f.kind == "image" for f in self.style.fills)):
            raise ValueError(f"image node {self.id} has no asset reference")
        if self.type == NodeType.INSTANCE and not self.component_id:
            raise ValueError(f"instance {self.id} has no component_id")
        return self


class Asset(BaseModel):
    id: str; kind: Literal["png", "jpg", "svg"]; storage_key: str
    sha256: Optional[str] = None; width: Optional[int] = None; height: Optional[int] = None


class DesignIR(BaseModel):
    project_id: str
    source_file_key: str
    fidelity: ImportFidelity
    nodes: list[Node]
    assets: list[Asset] = []
    warnings: list[Warning_] = []

    @model_validator(mode="after")
    def _integrity(self):
        ids = [n.id for n in self.nodes]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate node ids")
        idset, assets = set(ids), {a.id for a in self.assets}
        for n in self.nodes:
            if n.parent_id is not None and n.parent_id not in idset:
                raise ValueError(f"node {n.id}: unknown parent {n.parent_id}")
            if n.asset_ref and n.asset_ref not in assets:
                raise ValueError(f"node {n.id}: unknown asset {n.asset_ref}")
            if n.link_page_id is not None:
                tgt = next((m for m in self.nodes if m.id == n.link_page_id), None)
                if tgt is None or tgt.type != NodeType.PAGE:
                    raise ValueError(f"node {n.id}: link_page_id {n.link_page_id} is not a page")
        if self.fidelity == ImportFidelity.VISUAL_ONLY and any(n.type != NodeType.IMAGE and n.parent_id for n in self.nodes):
            raise ValueError("visual_only imports must not claim layer structure")
        return self

    def children(self, parent_id: Optional[str]) -> list[Node]:
        return [n for n in self.nodes if n.parent_id == parent_id]
