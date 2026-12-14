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
    EMBED = "embed"   # small self-contained HTML block made by the converter (phone menu, scrolling ticker)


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


HEX6 = r"^#[0-9a-fA-F]{6}$"


class Counter(BaseModel):
    """A statistic that counts up from 0 (Elementor's free Counter widget), e.g. $125M+ -> prefix $, 125, suffix M+."""
    prefix: str = Field("", max_length=4)
    value: float = Field(ge=0, le=1e12)
    suffix: str = Field("", max_length=4)
    decimals: int = Field(0, ge=0, le=3)


class EmbedLink(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    href: str = Field(max_length=200)


class MarqueeItem(BaseModel):
    text: Optional[str] = Field(None, max_length=120)
    asset_ref: Optional[str] = None
    color: str = Field("#000000", pattern=HEX6)
    stroke: bool = False        # outlined letters (Figma stroke, no fill)
    w: float = Field(0, ge=0); h: float = Field(0, ge=0)


class FormField(BaseModel):
    """One input of a form drawn in Figma (an icon, a placeholder text and an underline or a box)."""
    label: str = Field(min_length=1, max_length=60)
    kind: Literal["text", "email", "tel", "textarea"] = "text"
    required: bool = False
    icon: Optional[str] = None          # asset_ref of the icon drawn in the field
    icon_x: float = Field(0, ge=0, le=400); icon_w: float = Field(0, ge=0, le=80)
    text_x: float = Field(0, ge=0, le=400)   # where the placeholder text starts inside the field
    h: float = Field(48, ge=20, le=400)      # field height


class FormButton(BaseModel):
    text: str = Field(min_length=1, max_length=60)
    bg: str = Field("#000000", pattern=HEX6)
    color: str = Field("#ffffff", pattern=HEX6)
    font_size: float = Field(18, gt=0, le=80)
    font_weight: int = Field(500, ge=100, le=900)
    h: float = Field(48, ge=24, le=200)
    radius: float = Field(0, ge=0, le=200)


class Embed(BaseModel):
    """menu: hamburger menu for phones. marquee: endless scrolling ticker line. style: shared CSS (typing effect).
    form: a working form (validation, sending through the WordPress plugin, success / error messages)."""
    kind: Literal["menu", "marquee", "style", "form"]
    fields: list[FormField] = Field([], max_length=12)
    button: Optional[FormButton] = None
    line: Optional[str] = Field(None, pattern=HEX6)        # underline under each field
    box: Optional[str] = Field(None, pattern=HEX6)         # field background (boxed fields)
    border: Optional[str] = Field(None, pattern=HEX6)      # field border (boxed fields)
    field_radius: float = Field(0, ge=0, le=100)
    field_gap: float = Field(16, ge=0, le=200)              # space between fields
    button_gap: float = Field(16, ge=0, le=200)             # space above the button
    links: list[EmbedLink] = []
    color: str = Field("#ffffff", pattern=HEX6)
    panel: str = Field("#111111", pattern=HEX6)
    font_family: str = Field("", max_length=60)
    font_size: float = Field(20, gt=0, le=400)
    font_weight: int = Field(500, ge=100, le=900)
    items: list[MarqueeItem] = []
    gap: float = Field(40, ge=0, le=400)
    duration: float = Field(40, ge=5, le=300)   # seconds per loop
    reverse: bool = False
    frame_w: float = Field(1920, gt=0)
    line_h: float = Field(1.0, ge=0.5, le=2)   # line height as a multiple of the font size (Figma row height)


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
    # gradient (two colours, linear): color -> color_b, CSS angle (0 = towards the top), stop positions in %
    color_b: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
    angle: float = Field(180, ge=-360, le=720)
    stop: float = Field(0, ge=0, le=100)
    stop_b: float = Field(100, ge=0, le=100)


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
    counter: Optional[Counter] = None   # statistic that counts up (animations on)
    typing: Optional[str] = Field(None, max_length=80)   # end of the text that types itself out, looping
    links: list["EmbedLink"] = []   # desktop menu text: each label becomes a link (same text, same place)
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


class Decor(BaseModel):
    """A faint full-size decoration (clouds, glows, light beams) drawn behind a section's content at its Figma
    spot: x and w as % of the section's width, y in px from the section's top (or bottom, for layers in its lower half)."""
    x: float
    w: float = Field(gt=0, le=400)
    y: float
    bottom: bool = False


class Place(BaseModel):
    """Exact spot of a layer inside a free-form (no Auto Layout) parent, as % of the parent's width, so the
    desktop layout matches Figma at the design width and scales proportionally on smaller screens."""
    mt: float = 0        # margin-top, % of parent width (negative = overlaps the previous layer, as in Figma)
    ml: float = 0        # margin-left, % of parent width
    w: float = Field(0, ge=0)   # width, % of parent width
    mobile_mt: float = 0  # margin-top on phones, px
    mobile_ml: Optional[float] = None   # phones: px to the right of the column's left, for a layer kept beside the previous one
    mobile_keep: bool = False   # phones/tablets keep this % placement: a card-sized group of overlapping layers scales as a whole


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
    decor: Optional[Decor] = None      # drawn behind the parent's content, positioned absolutely
    z: Optional[int] = Field(None, ge=1, le=999)   # stacking among overlapping siblings (Figma's layer order)
    clip: bool = False                 # container cuts off what sticks out (a decoration running past its edge)
    max_w: Optional[float] = None   # phones/tablets: never wider than this (px) - a card-sized group of overlapping layers
    embed: Optional[Embed] = None
    mobile_share: Optional[float] = Field(None, gt=0, le=100)   # phones/tablets: % of its row's width (logo rows)
    slider: bool = False   # a row of cards that continues past the page edge: scrolls sideways (desktop)
    align_mobile: Optional[Literal["start", "end"]] = None   # phones/tablets: side of the screen it keeps (corner decorations)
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

