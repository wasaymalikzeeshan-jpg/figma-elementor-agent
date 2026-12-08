"""Design IR -> Elementor-compatible document model (the single source of truth).

Both the preview renderer and the export package consume the output of this module.
Native widgets only; anything uncertain becomes an explicit warning.
"""
from __future__ import annotations
import hashlib, html, re
from dataclasses import dataclass, field
from backend.design_ir.schema import DesignIR, Layout, Node, NodeType
from .profiles import ElementorProfile

ASSET_BASE = "https://f2e-assets.example.invalid/"
JUSTIFY = {"start": "flex-start", "center": "center", "end": "flex-end", "space-between": "space-between"}
ALIGN = {"start": "flex-start", "center": "center", "end": "flex-end", "stretch": "stretch"}


class UnsupportedProfile(Exception): ...


@dataclass
class Page:
    ir_id: str
    slug: str
    title: str
    elements: list[dict] = field(default_factory=list)

    @property
    def path(self) -> str:
        return "/" if self.slug == "index" else f"/{self.slug}/"


def _eid(ir_id: str) -> str:
    return hashlib.sha1(ir_id.encode()).hexdigest()[:7]


def _dim(v: float, unit="px"): return {"unit": unit, "size": round(v, 2), "sizes": []}
def _box4(t, r, b, l): return {"unit": "px", "top": str(t), "right": str(r), "bottom": str(b), "left": str(l), "isLinked": False}
def _html_text(s: str) -> str: return html.escape(s, quote=False).replace("\n", "<br>")


def _span_html(tx, a: int, b: int) -> str:
    """Characters a..b of the text, with Figma's coloured / bold words as <span style=...>."""
    cuts = sorted({a, b} | {x for r in tx.runs for x in (r.start, r.end) if a < x < b})
    out = []
    for i, j in zip(cuts, cuts[1:]):
        chunk = html.escape(tx.content[i:j], quote=False)
        r = next((r for r in tx.runs if r.start <= i and j <= r.end), None)
        if r:
            st = ";".join(x for x in (f"color:{r.color}" if r.color else "", f"font-weight:{r.weight}" if r.weight else "",
                                      f"font-size:{r.size:g}px" if r.size else "") if x)
            chunk = f'<span style="{st}">{chunk}</span>'
        out.append(chunk)
    return "".join(out)


def _rich_html(tx, block: bool) -> str:
    """block=True: text-editor HTML with <p> and bullet lists; False: inline HTML for a heading."""
    lines, pos = [], 0
    for ln in tx.content.split("\n"):
        lines.append((pos, pos + len(ln))); pos += len(ln) + 1
    bullets = list(tx.list_lines) + [False] * (len(lines) - len(tx.list_lines))
    if not block:
        return "<br>".join(("• " if bullets[k] else "") + _span_html(tx, a, b) for k, (a, b) in enumerate(lines))
    out, para, items = [], [], []
    def flush():
        if para: out.append("<p>" + "<br>".join(para) + "</p>"); para.clear()
        if items: out.append("<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"); items.clear()
    for k, (a, b) in enumerate(lines):
        h = _span_html(tx, a, b)
        if bullets[k]:
            if para: flush()
            items.append(h)
        else:
            if items: flush()
            para.append(h)
    flush()
    return "".join(out)


def _slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "page"
    s, i = base, 2
    while s in taken or s == "index":
        s = f"{base}-{i}"; i += 1
    taken.add(s); return s


class ElementorGenerator:
    def __init__(self, profile: ElementorProfile, asset_urls: dict[str, str] | None = None):
        if not profile.flex_containers:
            raise UnsupportedProfile(f"Elementor {profile.version} lacks Flexbox Containers (need >= 3.16)")
        self.p = profile
        self.asset_urls = asset_urls or {}
        self.warnings: list[dict] = []
        self.id_map: dict[str, str] = {}
        self.page_by_ir: dict[str, Page] = {}

    def _by_id(self, ir: DesignIR) -> dict:
        if getattr(self, "_idx_for", None) is not ir: self._idx_for, self._idx = ir, {m.id: m for m in ir.nodes}
        return self._idx

    def _warn(self, node: Node, code: str, msg: str):
        self.warnings.append({"node": node.id, "code": code, "message": msg})

    def generate_pages(self, ir: DesignIR) -> list[Page]:
        roots = [n for n in ir.nodes if n.parent_id is None]
        page_nodes = [n for n in roots if n.type == NodeType.PAGE]
        loose = [n for n in roots if n.type != NodeType.PAGE]
        specs: list[tuple[str, str, list[Node]]] = []
        if loose: specs.append(("__home__", "Home", loose))
        for pn in page_nodes: specs.append((pn.id, pn.name or pn.id, ir.children(pn.id)))
        taken: set[str] = set(); pages: list[Page] = []
        for i, (iid, title, _) in enumerate(specs):
            slug = "index" if i == 0 else _slug(title, taken)
            pg = Page(iid, slug, title); pages.append(pg); self.page_by_ir[iid] = pg
        for pg, (_, _, nodes) in zip(pages, specs):
            pg.elements = [self._node(ir, n) for n in nodes]
        return pages

    def generate(self, ir: DesignIR) -> list[dict]:
        return [self._node(ir, n) for n in ir.nodes if n.parent_id is None]

    def _node(self, ir: DesignIR, n: Node) -> dict:
        eid = _eid(n.id); self.id_map[eid] = n.id; self._current = n
        t = n.type
        if t == NodeType.TEXT: return self._text(n, eid)
        if t == NodeType.BUTTON: return self._button(n, eid)
        if t in (NodeType.IMAGE, NodeType.ICON):
            if t == NodeType.ICON: self._warn(n, "icon_as_image", "Icon mapped to image widget; SVG asset required")
            return self._image(n, eid)
        return self._container(ir, n, eid)

    def _typo(self, tx) -> dict:
        s = {"typography_typography": "custom", "typography_font_family": tx.font_family,
             "typography_font_size": _dim(tx.font_size), "typography_font_weight": str(tx.font_weight), "align": tx.align}
        if tx.line_height: s["typography_line_height"] = _dim(tx.line_height)
        if tx.align == "right": s["align_mobile"] = "left"
        if tx.align_mobile: s["align_mobile"] = tx.align_mobile   # right-aligned desktop text reads better left on phones
        if tx.font_size > 32:  # big display text: smaller on tablet/phone (inferred, Figma has no mobile design)
            mob = max(24, round(tx.font_size * (0.6 if tx.font_size < 60 else 0.4)))
            for bp, f in (("tablet", max(28, round(tx.font_size * 0.75))), ("mobile", mob)):
                s[f"typography_font_size_{bp}"] = _dim(f)
                if tx.line_height: s[f"typography_line_height_{bp}"] = _dim(round(tx.line_height * f / tx.font_size, 1))
        if tx.letter_spacing is not None: s["typography_letter_spacing"] = _dim(tx.letter_spacing)
        return s

    def _text(self, n: Node, eid: str) -> dict:
        tx = n.text; assert tx
        s = self._typo(tx)
        if tx.auto_width: s["_flex_size"] = "none"; s["_flex_size_mobile"] = "shrink"   # one line on desktop; may wrap on phones
        if n.box.width > 0 and not tx.auto_width:  # keep the Figma text width (shrinks on small screens)
            s["_element_width"] = "initial"; s["_element_custom_width"] = _dim(n.box.width)
        if tx.font_size >= 24 and not any(tx.list_lines):
            if tx.color: s["title_color"] = tx.color
            if tx.stroke_color:  # outlined text (Elementor heading "Text Stroke")
                s.update(title_color="#00000000", text_stroke_text_stroke_type="yes",
                         text_stroke_text_stroke=_dim(tx.stroke_width or 1), text_stroke_stroke_color=tx.stroke_color)
            return self._widget(eid, "heading", {"title": _rich_html(tx, False), "header_size": "h2", **s})
        if tx.color: s["text_color"] = tx.color
        return self._widget(eid, "text-editor", {"editor": _rich_html(tx, True), **s})

    def _link(self, n: Node) -> dict | None:
        if n.link_page_id and n.link_page_id in self.page_by_ir:
            return {"url": self.page_by_ir[n.link_page_id].path, "is_external": "", "nofollow": ""}
        if n.link_page_id: self._warn(n, "link_unresolved", f"target page {n.link_page_id} was not generated")
        if n.link_url:
            return {"url": n.link_url, "is_external": "on" if n.link_url.startswith("http") else "", "nofollow": ""}
        return None

    def _button(self, n: Node, eid: str) -> dict:
        label = n.text.content if n.text else n.name
        s: dict = {"text": _html_text(label)}
        if n.text:
            s.update(self._typo(n.text))
            if n.text.color: s["button_text_color"] = n.text.color
        fill = next((f for f in n.style.fills if f.kind == "solid" and f.color), None)
        if fill: s["background_color"] = fill.color
        if any(n.style.radius): s["border_radius"] = _box4(*n.style.radius)
        link = self._link(n)
        if link: s["link"] = link
        return self._widget(eid, "button", s)

    def _image(self, n: Node, eid: str) -> dict:
        url = self.asset_urls.get(n.asset_ref or "", "")
        if not url: self._warn(n, "asset_unresolved", f"no file for asset {n.asset_ref!r}; image left empty")
        st = {"image": {"url": url, "id": ""}, "image_size": "full", "width": _dim(n.box.width)}
        for o in n.responsive:
            if o.box: st[f"width_{o.breakpoint}"] = _dim(o.box.width)
        if n.box.height > 500 and "width_mobile" not in st: st["width_mobile"] = _dim(max(120, round(n.box.width * 0.5)))   # tall illustrations: smaller on phones
        return self._widget(eid, "image", st)

    def _widget(self, eid, wtype, settings) -> dict:
        n = getattr(self, "_current", None)
        if n is not None:
            for bp in n.hide_on: settings[f"hide_{bp}"] = f"hidden-{bp}"
        return {"id": eid, "elType": "widget", "widgetType": wtype, "settings": settings, "elements": []}

    def _layout_settings(self, L: Layout, sfx: str) -> dict:
        s = {"padding" + sfx: _box4(*L.padding),
             "flex_gap" + sfx: {"unit": "px", "column": str(L.gap), "row": str(L.gap), "isLinked": True}}
        if L.mode == "flex":
            s["flex_direction" + sfx] = L.direction
            s["flex_justify_content" + sfx] = JUSTIFY[L.main_align]
            s["flex_align_items" + sfx] = ALIGN[L.cross_align]
            if L.wrap: s["flex_wrap" + sfx] = "wrap"
        elif L.mode == "grid" and self.p.grid_containers:
            s["grid_columns_grid" + sfx] = {"unit": "fr", "size": L.grid_columns or 2, "sizes": []}
        return s

    def _container(self, ir: DesignIR, n: Node, eid: str) -> dict:
        L = n.layout
        s: dict = {"content_width": "full", **self._layout_settings(L, "")}
        if L.mode == "grid":
            if self.p.grid_containers: s["container_type"] = "grid"
            else:
                self._warn(n, "grid_fallback", "Grid containers unavailable; using wrapped flex row")
                s["flex_direction"] = "row"; s["flex_wrap"] = "wrap"
        elif L.mode == "absolute":
            self._warn(n, "absolute_layout", "No Auto Layout; positioned approximately, needs human review")
        for o in n.responsive:
            if o.layout: s.update(self._layout_settings(o.layout, "_" + o.breakpoint))
            if o.box: s["width_" + o.breakpoint] = _dim(o.box.width)
            if o.inferred: self._warn(n, "inferred_responsive", f"{o.breakpoint} layout was inferred, not taken from Figma")
        if n.confidence < 0.7: self._warn(n, "low_confidence", f"confidence={n.confidence}")
        fill = next((f for f in n.style.fills if f.kind == "solid" and f.color), None)
        if fill: s["background_background"] = "classic"; s["background_color"] = fill.color
        img = next((f for f in n.style.fills if f.kind == "image" and f.asset_ref), None)
        if img:
            above = [f for f in n.style.fills[n.style.fills.index(img) + 1:] if f.kind == "solid" and f.color]
            if above:  # a colour layer on top of the photo in Figma = Elementor background overlay
                s.pop("background_color", None)
                s["background_overlay_background"] = "classic"; s["background_overlay_color"] = above[-1].color
            below = [f for f in n.style.fills[:n.style.fills.index(img)] if f.kind == "solid" and f.color]
            if below: s["background_color"] = below[-1].color
            url = self.asset_urls.get(img.asset_ref, "")
            if url:
                s["background_background"] = "classic"
                s["background_image"] = {"url": url, "id": ""}
                fit = "contain" if img.asset_ref.startswith("gfx-") else "cover"   # drawn shapes: never crop
                s["background_size"] = fit; s["background_position"] = "center center"; s["background_repeat"] = "no-repeat"
                s["min_height"] = _dim(n.box.height)
            else: self._warn(n, "asset_unresolved", f"no file for background image {img.asset_ref!r}")
        if any(n.style.radius): s["border_radius"] = _box4(*n.style.radius)
        parent = self._by_id(ir).get(n.parent_id or "")
        if parent is not None and parent.type == NodeType.PAGE: s["overflow"] = "hidden"   # the Figma frame crops its content
        if parent is not None and parent.type != NodeType.PAGE and 0 < n.box.width < 0.95 * parent.box.width:
            s["width"] = _dim(n.box.width)  # e.g. a card or a button-like box: don't stretch it to full width
        for bp in n.hide_on: s[f"hide_{bp}"] = f"hidden-{bp}"
        kids = [self._node(ir, c) for c in ir.children(n.id)]
        return {"id": eid, "elType": "container", "isInner": n.parent_id is not None, "settings": s, "elements": kids}
