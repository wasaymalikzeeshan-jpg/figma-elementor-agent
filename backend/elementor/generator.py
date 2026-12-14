"""Design IR -> Elementor-compatible document model (the single source of truth).

Both the preview renderer and the export package consume the output of this module.
Native widgets only; anything uncertain becomes an explicit warning.
"""
from __future__ import annotations
import base64, copy, hashlib, html, re
from dataclasses import dataclass, field
from backend.design_ir.schema import DesignIR, Layout, Node, NodeType
from . import embeds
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
def _spaces(s: str) -> str:
    """Figma keeps repeated spaces (e.g. 'About Us      Services'); HTML would collapse them into one.
    Spaces at the end of a line are dropped (invisible in Figma, but they would push words onto a new line)."""
    s = re.sub(r" +(?=\n)", "", s)
    return re.sub(r" {2,}", lambda m: " " + "\u00a0" * (len(m.group(0)) - 1), s)


def _small_lh(tx, size: float) -> float:
    """Line spacing on tablet/phone. Figma's line height is kept in proportion, but capped: a one-line heading
    with very tall line spacing (e.g. 90px on 50px text) would leave big gaps once it wraps on a phone."""
    ratio = tx.line_height / tx.font_size
    return round(min(ratio, 1.25 if size >= 24 else 1.6) * size, 1)


def _nbsp_text(h: str) -> str:
    """Spaces in the text (not inside tags) become non-breaking spaces."""
    return re.sub(r"(>|^)([^<]*)", lambda m: m.group(1) + m.group(2).replace(" ", "\u00a0"), h)


def _html_text(s: str) -> str: return _spaces(html.escape(s.rstrip(" "), quote=False)).replace("\n", "<br>")


def _gradient(prefix: str, f) -> dict:
    """Elementor's two-colour linear gradient controls (background or background_overlay)."""
    return {f"{prefix}_background": "gradient", f"{prefix}_color": f.color, f"{prefix}_color_b": f.color_b,
            f"{prefix}_color_stop": {"unit": "%", "size": f.stop, "sizes": []},
            f"{prefix}_color_b_stop": {"unit": "%", "size": f.stop_b, "sizes": []},
            f"{prefix}_gradient_type": "linear", f"{prefix}_gradient_angle": {"unit": "deg", "size": f.angle, "sizes": []}}


def _tablet_from_phone(s: dict):
    """Tablets use the stacked phone layout: a free-form desktop design shrunk to tablet width leaves columns too
    narrow for the text. Every phone layout setting also applies to tablets unless a tablet value exists; font
    sizes keep their own (larger) tablet values."""
    for k in [k for k in s if k.endswith("_mobile")]:
        if k.startswith(("typography_", "_f2e")): continue
        if k == "hide_mobile": s.setdefault("hide_tablet", "hidden-tablet"); continue
        s.setdefault(k[:-len("_mobile")] + "_tablet", copy.deepcopy(s[k]))


def _link_ranges(tx) -> list[tuple[int, int, str]]:
    """Where each menu label sits in the text (in order), with its link."""
    out, pos = [], 0
    for l in getattr(tx, "links", None) or []:
        i = tx.content.find(l.label, pos)
        if i < 0: continue
        out.append((i, i + len(l.label), embeds.safe_href(l.href))); pos = i + len(l.label)
    return out


def _span_html(tx, a: int, b: int) -> str:
    """Characters a..b of the text, with Figma's coloured / bold words as <span style=...> and menu words as links."""
    links = _link_ranges(tx)
    cuts = sorted({a, b} | {x for r in tx.runs for x in (r.start, r.end) if a < x < b}
                  | {x for (i, j, _) in links for x in (i, j) if a < x < b})
    out = []
    for i, j in zip(cuts, cuts[1:]):
        chunk = _spaces(html.escape(tx.content[i:j], quote=False))
        r = next((r for r in tx.runs if r.start <= i and j <= r.end), None)
        if r:
            # a word in another size keeps its ratio to the paragraph (em), so it shrinks with it on phones
            em = round(r.size / tx.font_size, 3) if r.size and tx.font_size else None
            st = ";".join(x for x in (f"color:{r.color}" if r.color else "", f"font-weight:{r.weight}" if r.weight else "",
                                      (f"font-size:{em:g}em" if em and abs(em - 1) > 0.001 else "") if r.size else "") if x)
            chunk = f'<span style="{st}">{chunk}</span>'
        ln = next((h for (x, y, h) in links if x <= i and j <= y), None)
        if ln: chunk = f'<a href="{html.escape(ln, quote=True)}" style="color:inherit;text-decoration:none">{chunk}</a>'
        out.append(chunk)
    return "".join(out)


_P_STYLE = "margin:0"
_UL_STYLE = "margin:0;padding-left:1.5em"


def _rich_html(tx, block: bool) -> str:
    """block=True: text-editor HTML with <p> and bullet lists; False: inline HTML for a heading."""
    lines, pos = [], 0
    for ln in tx.content.split("\n"):   # a line ends at its last visible character (Figma ignores trailing spaces)
        lines.append((pos, pos + len(ln.rstrip(" \u00a0")))); pos += len(ln) + 1
    bullets = list(tx.list_lines) + [False] * (len(lines) - len(tx.list_lines))
    if not block:
        return "<br>".join(("• " if bullets[k] else "") + _span_html(tx, a, b) for k, (a, b) in enumerate(lines))
    out, para, items = [], [], []
    def flush():
        # spacing inline: browsers/themes add paragraph margins that Figma does not have (positions come from placement)
        if para: out.append(f'<p style="{_P_STYLE}">' + "<br>".join(para) + "</p>"); para.clear()
        if items: out.append(f'<ul style="{_UL_STYLE}">' + "".join(f'<li style="{_P_STYLE}">{x}</li>' for x in items) + "</ul>"); items.clear()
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
    def __init__(self, profile: ElementorProfile, asset_urls: dict[str, str] | None = None,
                 asset_data: dict[str, bytes] | None = None):
        if not profile.flex_containers:
            raise UnsupportedProfile(f"Elementor {profile.version} lacks Flexbox Containers (need >= 3.16)")
        self.p = profile
        self.asset_urls = asset_urls or {}
        self.asset_data = asset_data or {}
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
            self._frame_w = max((n.box.width for n in nodes if n.box), default=0)
            pg.elements = [self._node(ir, n) for n in nodes]
        return pages

    def generate(self, ir: DesignIR) -> list[dict]:
        self._frame_w = max((n.box.width for n in ir.nodes if n.parent_id is None and n.box), default=0)
        return [self._node(ir, n) for n in ir.nodes if n.parent_id is None]

    def _node(self, ir: DesignIR, n: Node) -> dict:
        el = self._make(ir, n)
        _tablet_from_phone(el["settings"])
        return el

    def _make(self, ir: DesignIR, n: Node) -> dict:
        eid = _eid(n.id); self.id_map[eid] = n.id; self._current = n; self._ir = ir
        t = n.type
        if t == NodeType.EMBED: return self._embed(n, eid)
        if t == NodeType.TEXT and n.text and n.text.counter: return self._counter(n, eid)
        if t == NodeType.TEXT: return self._text(n, eid)
        if t == NodeType.BUTTON: return self._button(n, eid)
        if t in (NodeType.IMAGE, NodeType.ICON):
            if t == NodeType.ICON: self._warn(n, "icon_as_image", "Icon mapped to image widget; SVG asset required")
            return self._image(n, eid)
        return self._container(ir, n, eid)

    def _embed(self, n: Node, eid: str) -> dict:
        """Converter-made HTML block (free HTML widget). Images inside are embedded (data URI) when small, because
        Elementor's importer only copies images of real image fields into the Media Library."""
        e = n.embed; assert e
        def src(aid: str) -> str:
            data = self.asset_data.get(aid)
            if data and len(data) <= 60_000:
                kind = "png" if data[:4] == b"\x89PNG" else "jpeg"
                return f"data:image/{kind};base64," + base64.b64encode(data).decode()
            return self.asset_urls.get(aid, "")
        s = {"html": embeds.render(e, src, scripts=True), "_f2e_embed": e.model_dump(mode="json"),
             "_f2e_src": {a: self.asset_urls.get(a, "") for a in [it.asset_ref for it in e.items] + [f.icon for f in e.fields] if a}}
        if e.kind == "menu": s.update(hide_desktop="hidden-desktop")   # desktop keeps its normal menu
        if e.kind == "style": s.update(hide_desktop="hidden-desktop", hide_tablet="hidden-tablet", hide_mobile="hidden-mobile")
        w = self._widget(eid, "html", s)
        if e.kind == "menu":   # phones: just the button, at the end of the header row
            w["settings"].update(_element_custom_width_mobile=_dim(44), _element_custom_width_tablet=_dim(44), _flex_size_mobile="none",
                                 _margin_mobile={"unit": "px", "top": "0", "right": "0", "bottom": "0", "left": "0", "isLinked": False})
            w["settings"].setdefault("_element_width", "initial")
        if e.kind == "form":   # full width of its spot; phones: the whole column
            w["settings"].setdefault("_element_width", "initial")
            w["settings"]["_element_custom_width_mobile"] = _dim(100, "%")
            w["settings"].pop("_flex_size_mobile", None)
        if e.kind == "marquee":   # spans the whole row; never squeezed
            w["settings"].update(_element_width="initial", _element_custom_width=_dim(100, "%"), _flex_size="none")
            w["settings"].pop("_element_custom_width_mobile", None)
        return w

    def _card_scale(self, n: Node) -> float:
        by = self._by_id(self._ir); par = by.get(n.parent_id); gp = par and by.get(par.parent_id)
        def drawn(x: Node) -> bool:
            return x.type == NodeType.CONTAINER and any(f.kind == "image" and (f.asset_ref or "").startswith("gfx-") for f in x.style.fills)
        group = [x for x in self._ir.nodes if drawn(x) and (x.parent_id == n.parent_id or (gp and by.get(x.parent_id) and by[x.parent_id].parent_id == gp.id))]
        widest = max([x.box.width for x in group] + [n.box.width])
        return min(1.0, 358 / widest)

    def _counter(self, n: Node, eid: str) -> dict:
        """Statistic -> Elementor's free Counter widget: counts up from 0 over 2 s when scrolled into view."""
        tx = n.text; c = tx.counter; assert tx and c
        typo = self._typo(tx)
        s = {k.replace("typography_", "typography_number_", 1): v for k, v in typo.items() if k.startswith("typography_")}
        center = (tx.align_mobile or tx.align) == "center"
        s.update(starting_number=0, ending_number=round(c.value, c.decimals) if c.decimals else int(c.value), prefix=c.prefix,
                 suffix=c.suffix, duration=2000, thousand_separator="", title="",
                 number_position="center" if center else {"right": "end"}.get(tx.align, "start"))
        if tx.color: s["number_color"] = tx.color[:7]
        return self._widget(eid, "counter", s)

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
                if tx.line_height: s[f"typography_line_height_{bp}"] = _dim(_small_lh(tx, f))
        elif tx.font_size > 18:   # body text: a touch smaller on phones/tablets (25px -> 18px on phones)
            for bp, f in (("tablet", max(16, round(tx.font_size * 0.86))), ("mobile", max(16, round(tx.font_size * 0.72)))):
                s[f"typography_font_size_{bp}"] = _dim(f)
                if tx.line_height: s[f"typography_line_height_{bp}"] = _dim(_small_lh(tx, f))
        if tx.letter_spacing is not None: s["typography_letter_spacing"] = _dim(tx.letter_spacing)
        self._fluid(tx, s)
        return s

    def _fit_one_line(self, n: Node, s: dict):
        """Tablet/phone: size a one-line phrase to fit the screen width (scales with it), because Elementor and most
        themes break long words rather than let text run off-screen. Never larger than the normal tablet/phone size."""
        tx = n.text; ems = n.box.width / max(tx.font_size, 1)          # phrase width in multiples of its font size
        if ems <= 0 or self.p.version < (3, 18, 0): return
        vw = round(80 / ems, 3)                                         # ~80% of the screen width (outlined letters run wide)
        for bp in ("tablet", "mobile"):
            cap = (s.get(f"typography_font_size_{bp}") or {}).get("size") or tx.font_size
            s[f"typography_font_size_{bp}"] = {"unit": "custom", "size": f"clamp(12px, {vw:g}vw, {cap:g}px)", "sizes": []}
            if tx.line_height: s[f"typography_line_height_{bp}"] = _dim(1.2, "em")

    def _fluid(self, tx, s: dict):
        """Desktop layouts are % of the Figma frame width, so on a laptop narrower than the frame everything gets
        narrower. Text shrinks with it (down to a readable floor) so lines that fit in Figma still fit; at the
        frame width and wider it is exactly the Figma size. Tablet/phone keep their own px sizes."""
        W = getattr(self, "_frame_w", 0) or 0
        if W <= 1100 or self.p.version < (3, 18, 0) or tx.font_size < 13: return
        S = tx.font_size; lo = round(max(12.0, S * 0.6), 1)
        s["typography_font_size"] = {"unit": "custom", "size": f"clamp({lo:g}px, {round(S / W * 100, 4):g}vw, {S:g}px)", "sizes": []}
        if tx.line_height: s["typography_line_height"] = _dim(round(tx.line_height / S, 3), "em")
        for bp in ("tablet", "mobile"):
            s.setdefault(f"typography_font_size_{bp}", _dim(S))
            if tx.line_height: s.setdefault(f"typography_line_height_{bp}", _dim(_small_lh(tx, S)))

    def _text(self, n: Node, eid: str) -> dict:
        tx = n.text; assert tx
        s = self._typo(tx)
        if any(tx.box_pad):
            s["_padding"] = {"unit": "px", "top": str(tx.box_pad[0]), "right": "0", "bottom": str(tx.box_pad[1]), "left": "0", "isLinked": False}
            s["_padding_mobile"] = {"unit": "px", "top": "0", "right": "0", "bottom": "0", "left": "0", "isLinked": False}
        if tx.auto_width: s["_flex_size"] = "none"; s["_flex_size_mobile"] = "shrink"   # one line on desktop; may wrap on phones
        if tx.one_line:   # ticker / marquee text: one line on every screen, the row is clipped at the screen edge
            s["_flex_size"] = "none"; s.pop("_flex_size_mobile", None)
            s["_element_width_tablet"] = s["_element_width_mobile"] = "auto"
            self._fit_one_line(n, s)
        if n.box.width > 0 and not tx.auto_width:  # keep the Figma text width (shrinks on small screens)
            s["_element_width"] = "initial"; s["_element_custom_width"] = _dim(n.box.width)
        if tx.font_size >= 24 and not any(tx.list_lines):
            if tx.color: s["title_color"] = tx.color
            if tx.stroke_color:  # outlined text (Elementor heading "Text Stroke")
                s.update(title_color="#00000000", text_stroke_text_stroke_type="yes",
                         text_stroke_text_stroke=_dim(tx.stroke_width or 1), text_stroke_stroke_color=tx.stroke_color)
            title = _rich_html(tx, False)
            if tx.typing and "\n" not in tx.content and tx.content.rstrip().endswith(tx.typing):
                i = len(tx.content.rstrip()) - len(tx.typing)   # the phrase types itself out (CSS in the page's style block)
                title = (_span_html(tx, 0, i) + f'<span class="f2e-type" style="--n:{len(tx.typing)}">'
                         + _span_html(tx, i, len(tx.content.rstrip())) + "</span>")
            if tx.one_line: title = _nbsp_text(title)   # Elementor caps widget width; this way it cannot break, it runs off-screen
            return self._widget(eid, "heading", {"title": title, "header_size": "h2", **s})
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
            for bp, cap in (("tablet", 18), ("mobile", 16)):   # compact button labels on tablets/phones
                cur = (s.get(f"typography_font_size_{bp}") or {}).get("size") or n.text.font_size
                if isinstance(cur, (int, float)) and cur > cap:
                    s[f"typography_font_size_{bp}"] = _dim(cap); s.pop(f"typography_line_height_{bp}", None)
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

    def _is_page_body(self, n: Node) -> bool:
        """The page's own outer container (keeps 16px sides on phones)."""
        up = self._by_id(self._ir).get(n.parent_id) if n.parent_id else None
        return up is None or up.type == NodeType.PAGE

    def _place(self, s: dict, n: Node, container: bool):
        """Exact Figma offset/width (as % of the parent width); on phones small px margins and full width."""
        p = n.place
        if p is None: return
        par = self._by_id(self._ir).get(n.parent_id) if getattr(self, "_ir", None) else None
        if not container and par is not None and par.layout.direction == "row":
            # side by side: keep the exact Figma width (Elementor would let an over-full row squeeze it);
            # phones may still shrink/wrap them, except ticker text which stays one line
            s.setdefault("_flex_size", "none")
            one_line_row = any(o.breakpoint == "mobile" and o.layout and o.layout.direction == "row" and not o.layout.wrap
                               for o in par.responsive)   # e.g. a ticker: nothing in it may shrink on phones
            if not one_line_row: s.setdefault("_flex_size_mobile", "shrink")
        mk = "margin" if container else "_margin"
        s[mk] = {"unit": "%", "top": str(p.mt), "right": "0", "bottom": "0", "left": str(p.ml), "isLinked": False}
        s[mk + "_mobile"] = {"unit": "px", "top": str(p.mobile_mt), "right": "0", "bottom": "0",
                             "left": f"{p.mobile_ml or 0:g}", "isLinked": False}
        auto = n.text is not None and n.text.auto_width and n.type != NodeType.BUTTON
        if auto and p.w > 0:   # one-line text: its Figma width + 3% so it never wraps on desktop
            s["_element_width"] = "initial"; s["_element_custom_width"] = _dim(round(p.w * 1.03, 3), "%")
            if not n.text.one_line: s["_element_custom_width_mobile"] = _dim(100, "%")
        if container:
            s["width"] = _dim(p.w, "%"); s.setdefault("width_mobile", _dim(100, "%"))
            if par is not None and par.slider: s["_flex_size"] = "none"; s["_flex_size_mobile"] = "none"   # slides keep their width (swiped through)
        elif not auto and p.w > 0:
            s["_element_width"] = "initial"; s["_element_custom_width"] = _dim(p.w, "%")
            if n.type == NodeType.IMAGE: s["_element_custom_width_mobile"] = _dim(n.box.width)
            else: s["_element_custom_width_mobile"] = _dim(100, "%")
        if n.text is not None and n.text.one_line: s.pop("_element_custom_width_mobile", None)   # sized by its one line
        if p.mobile_keep:   # part of an overlapping card-sized group: same % placement on phones, scales with the screen
            s[mk + "_mobile"] = dict(s[mk], isLinked=False)
            if container: s["width_mobile"] = _dim(p.w, "%")
            else:
                s["_element_width"] = "initial"; s["_element_custom_width"] = s.get("_element_custom_width") or _dim(p.w, "%")
                s["_element_custom_width_mobile"] = _dim(round(p.w * (1.03 if auto else 1), 3), "%")
        elif container and par is not None and par.type == NodeType.SECTION and n.box.width >= 0.9 * par.box.width and n.style.fills \
                and self._is_page_body(par):
            # a full-width section with a background: runs to the screen edges on phones (the page keeps 16px sides)
            s[mk + "_mobile"].update(left="-16", right="-16")
            s["width_mobile"] = {"unit": "custom", "size": "calc(100% + 32px)", "sizes": []}
        elif p.mobile_ml is not None:   # kept beside the previous layer on phones: its own Figma width, not full width
            if container: s["width_mobile"] = _dim(n.box.width)
            else: s["_element_custom_width_mobile"] = _dim(round(n.box.width * (1.03 if auto else 1), 1))

    def _widget(self, eid, wtype, settings) -> dict:
        n = getattr(self, "_current", None)
        if n is not None:
            for bp in n.hide_on: settings[f"hide_{bp}"] = f"hidden-{bp}"
            self._place(settings, n, False)
            if wtype == "image":   # Figma "Fill": the image takes the frame's exact size and is cropped, never stretched
                settings["height"] = _dim(n.box.height); settings["object-fit"] = "cover"
                # tablets/phones: natural proportions (a blank value would inherit the desktop height and squeeze it)
                auto = {"unit": "custom", "size": "auto", "sizes": []}
                settings["height_tablet"] = dict(auto); settings["height_mobile"] = dict(auto)
                settings["_css_classes"] = "f2e-img"   # no text line box around small pictures (page styles block)
            if n.align_mobile: settings["_flex_align_self_mobile"] = {"start": "flex-start", "end": "flex-end"}[n.align_mobile]
            if wtype == "image" and n.place is not None:
                settings["width"] = _dim(100, "%")   # image fills its (exactly sized) widget box
                W = getattr(self, "_frame_w", 0) or 0
                if W > 1100 and self.p.version >= (3, 18, 0) and not n.decor:
                    # its width is a % of the page, so its height scales the same way (Figma proportions on laptops)
                    settings["height"] = {"unit": "custom", "size": f"{round(n.box.height / W * 100, 4):g}vw", "sizes": []}
                for o in n.responsive:
                    if o.box: settings["_element_custom_width_" + o.breakpoint] = _dim(o.box.width)
            if n.mobile_share: settings["_element_custom_width_mobile"] = _dim(n.mobile_share, "%")
            if n.z: settings["_z_index"] = n.z   # Figma's stacking among overlapping layers
            if n.text and n.place is not None and n.place.mobile_keep and self.p.version >= (3, 18, 0):
                # text inside a card-sized group that scales with the screen (step icon + "STEP 1" + card): the text
                # scales with it, so it stays centred on its icon and inside its card (never under 12px)
                by = self._by_id(self._ir); g = by.get(n.parent_id)
                while g is not None and not g.max_w: g = by.get(g.parent_id)
                if g is not None:
                    r = round(n.text.font_size / g.max_w, 5)
                    for bp in ("tablet", "mobile"):
                        settings[f"typography_font_size_{bp}"] = {"unit": "custom", "sizes": [],
                                                                  "size": f"clamp(12px, calc(min(100vw - 32px, {g.max_w:g}px) * {r:g}), {n.text.font_size:g}px)"}
                        if n.text.line_height: settings[f"typography_line_height_{bp}"] = _dim(round(n.text.line_height / n.text.font_size, 3), "em")
            if wtype == "image" and n.decor:   # faint decoration behind the section's content, at its Figma spot
                d = n.decor
                for k in [k for k in settings if k.startswith(("height", "_element_custom_width_", "_margin"))]: del settings[k]
                settings.update({"_position": "absolute", "_offset_orientation_h": "start", "_offset_x": _dim(d.x, "%"),
                                 "_offset_orientation_v": "end" if d.bottom else "start", ("_offset_y_end" if d.bottom else "_offset_y"): _dim(d.y),
                                 "_element_width": "initial", "_element_custom_width": _dim(d.w, "%"), "width": _dim(100, "%"),
                                 "_z_index": 0, "_css_classes": "f2e-img f2e-decor"})
            if wtype == "button" and n.place is not None:   # Figma button box: full widget width, height via padding
                fs = n.text.font_size if n.text else 16
                v = max(0.0, round((n.box.height - fs * 1.2) / 2, 1))
                settings["align"] = "justify"
                settings["text_padding"] = {"unit": "px", "top": str(v), "right": "0", "bottom": str(v), "left": "0", "isLinked": False}
        return {"id": eid, "elType": "widget", "widgetType": wtype, "settings": settings, "elements": []}

    def _layout_settings(self, L: Layout, sfx: str) -> dict:
        pad = _box4(*L.padding); pad["unit"] = L.padding_unit
        s = {"padding" + sfx: pad,
             "flex_gap" + sfx: {"unit": "px", "column": str(L.gap), "row": str(L.gap), "isLinked": True}}
        if L.mode == "flex":
            s["flex_direction" + sfx] = L.direction
            s["flex_justify_content" + sfx] = JUSTIFY[L.main_align]
            s["flex_align_items" + sfx] = ALIGN[L.cross_align]
            s["flex_wrap" + sfx] = "wrap" if L.wrap else "nowrap"   # explicit: Elementor wraps rows on phones by default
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
        if L.mode == "flex": s.setdefault("flex_wrap_mobile", s.get("flex_wrap", "nowrap"))
        if n.mobile_share: s["width_mobile"] = _dim(n.mobile_share, "%")
        if n.max_w: s["width_mobile"] = {"unit": "custom", "size": f"min(100%, {n.max_w:g}px)", "sizes": []}
        if n.place is not None and n.place.mobile_keep and L.padding is not None:
            # part of a card-sized group that scales with the screen: its inner spacing scales too (as % of the
            # parent's width, like its margins), or the scaled text would no longer fit (phones/tablets)
            P = max(1.0, (self._by_id(ir).get(n.parent_id) or n).box.width)
            pad = {k: f"{round(v / P * 100, 3):g}" for k, v in zip(("top", "right", "bottom", "left"), L.padding)}
            for bp in ("mobile", "tablet"): s[f"padding_{bp}"] = {"unit": "%", **pad, "isLinked": False}
        if n.z: s["z_index"] = n.z   # Figma's stacking among overlapping layers
        if any(m.decor and m.parent_id == n.id for m in ir.nodes):
            s["z_index"] = 0   # own layer; its decoration (first child) sits above its background/overlay, below its content
            if n.clip: s["overflow"] = "hidden"
        if n.slider:   # the cards past the page edge are reached by scrolling the row (swipe / trackpad), card by card
            s["overflow"] = "auto"; s["css_classes"] = "f2e-slider"
        if n.confidence < 0.7: self._warn(n, "low_confidence", f"confidence={n.confidence}")
        fill = next((f for f in n.style.fills if f.kind == "solid" and f.color), None)
        if fill: s["background_background"] = "classic"; s["background_color"] = fill.color
        img = next((f for f in n.style.fills if f.kind == "image" and f.asset_ref), None)
        grad = next((f for f in n.style.fills if f.kind == "gradient" and f.color and f.color_b), None)
        if grad and not img:   # Figma linear gradient = Elementor gradient background (two colours)
            s.update(_gradient("background", grad))
        if img:
            above = [f for f in n.style.fills[n.style.fills.index(img) + 1:] if f.kind in ("solid", "gradient") and f.color]
            if above:  # a colour layer on top of the photo in Figma = Elementor background overlay
                s.pop("background_color", None)
                top = above[-1]
                if top.kind == "gradient" and top.color_b: s.update(_gradient("background_overlay", top))
                else: s["background_overlay_background"] = "classic"; s["background_overlay_color"] = top.color
                # the colour's own transparency is the overlay's strength; Elementor would otherwise halve it (50% default)
                s["background_overlay_opacity"] = {"unit": "px", "size": 1, "sizes": []}
            below = [f for f in n.style.fills[:n.style.fills.index(img)] if f.kind == "solid" and f.color]
            if below: s["background_color"] = below[-1].color
            url = self.asset_urls.get(img.asset_ref, "")
            if url:
                s["background_background"] = "classic"
                s["background_image"] = {"url": url, "id": ""}
                fit = "contain" if img.asset_ref.startswith("gfx-") else "cover"   # drawn shapes: never crop
                s["background_size"] = fit; s["background_position"] = "center center"; s["background_repeat"] = "no-repeat"
                s["min_height"] = _dim(n.box.height)
                W = getattr(self, "_frame_w", 0) or 0
                if fit == "contain" and n.place is not None and W > 1100 and self.p.version >= (3, 18, 0):
                    # a drawn shape placed as % of the page width: its height scales the same way, so on a laptop the
                    # shape keeps its Figma proportions (a fixed height left icon circles floating above their cards)
                    s["min_height"] = {"unit": "custom", "size": f"{round(n.box.height / W * 100, 4):g}vw", "sizes": []}
                if fit == "cover" and ir.children(n.id):   # phones/tablets: a photo section is as tall as its stacked content
                    s["min_height_mobile"] = _dim(0)
            else: self._warn(n, "asset_unresolved", f"no file for background image {img.asset_ref!r}")
        if (mb := n.mobile_backdrop):   # phones: picture kept behind the stacked text, faded into the section colour
            s["background_background"] = "classic"
            if mb.asset_ref and (url := self.asset_urls.get(mb.asset_ref, "")):
                if "background_image" not in s:
                    # Elementor's importer only copies the main (desktop) image into the Media Library, so the
                    # artwork goes there, drawn at zero size on desktop/tablet and shown (contain) on phones
                    s.update(background_image={"url": url, "id": ""}, background_size="initial",
                             background_bg_width={"unit": "px", "size": 0, "sizes": []}, background_position="center center",
                             background_repeat="no-repeat", background_size_mobile="contain")
                else:
                    s.update(background_image_mobile={"url": url, "id": ""}, background_size_mobile="contain",
                             background_position_mobile="center center", background_repeat_mobile="no-repeat")
            if "background_overlay_color" not in s:
                s.update(background_overlay_background="classic", background_overlay_color=mb.fade,
                         background_overlay_opacity={"unit": "px", "size": 0, "sizes": []})
                s["background_overlay_opacity_mobile"] = {"unit": "px", "size": mb.opacity, "sizes": []}
        if any(n.style.radius): s["border_radius"] = _box4(*n.style.radius)
        if fill and not ir.children(n.id): s["min_height"] = _dim(n.box.height)   # e.g. a divider line or colour block
        parent = self._by_id(ir).get(n.parent_id or "")
        if parent is not None and parent.type == NodeType.PAGE: s["overflow"] = "hidden"   # the Figma frame crops its content
        if parent is not None and parent.type != NodeType.PAGE and 0 < n.box.width < 0.95 * parent.box.width:
            s["width"] = _dim(n.box.width)  # e.g. a card or a button-like box: don't stretch it to full width
        for bp in n.hide_on: s[f"hide_{bp}"] = f"hidden-{bp}"
        if n.place is not None: s.pop("width", None); self._place(s, n, True)
        img = next((f for f in n.style.fills if f.kind == "image" and f.asset_ref), None)
        if img and img.asset_ref.startswith("gfx-") and s.get("background_image") and n.place is not None and n.place.mobile_keep:
            # outline keeps its shape: height follows the group's width (screen minus the 16px sides, capped at its Figma width)
            ratio = round(n.place.w / 100 * n.box.height / max(n.box.width, 1), 4)
            g = next((m.max_w for m in ir.nodes if m.id == n.parent_id), None) or 9999
            s["min_height_mobile"] = {"unit": "custom", "size": f"calc(min(100vw - 32px, {g:g}px) * {ratio:g})", "sizes": []}
        elif img and img.asset_ref.startswith("gfx-") and s.get("background_image"):
            # drawn card shape: keeps its proportions on phones so the text stays inside it; cards of the same row
            # (e.g. steps 1-4) shrink by the same factor so they all look the same size
            s["width_mobile"] = _dim(round(n.box.width * self._card_scale(n), 1))
        kids = [self._node(ir, c) for c in ir.children(n.id)]
        return {"id": eid, "elType": "container", "isInner": n.parent_id is not None, "settings": s, "elements": kids}
