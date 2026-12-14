"""Figma file JSON -> Design IR (+ asset bytes).

Mapping rules (deliberately simple and honest; every approximation adds a warning):
  * Each top-level frame on the chosen Figma page becomes one website page.
  * Auto Layout frames -> flex containers with the real direction/gap/padding/alignment.
  * Frames WITHOUT Auto Layout -> children are grouped into rows by position and stacked
    vertically (warning "layout_approximated"); Elementor has no free positioning.
  * TEXT -> text (>= 24px becomes a heading in the generator).
  * Frames/instances named like "button"/"btn"/"cta" with one text inside -> button.
    Prototype "navigate to" links to another page frame become page links.
  * Image fills -> image widgets (bytes downloaded from Figma).
  * Vectors/shapes/icons -> rasterised to PNG by Figma and used as images.
"""
from __future__ import annotations
import math
import re, statistics
from dataclasses import dataclass, field
from backend.design_ir.schema import DesignIR
from .client import FigmaClient, FigmaError

CONTAINERS = {"FRAME", "GROUP", "COMPONENT", "COMPONENT_SET", "INSTANCE", "SECTION"}
SHAPES = {"VECTOR", "BOOLEAN_OPERATION", "STAR", "REGULAR_POLYGON", "ELLIPSE", "LINE", "RECTANGLE"}
SILENT_SKIP = {"SLICE"}
BUTTON_NAME = re.compile(r"(button|btn|\bcta\b)", re.I)
JUSTIFY = {"MIN": "start", "CENTER": "center", "MAX": "end", "SPACE_BETWEEN": "space-between"}
ALIGN = {"MIN": "start", "CENTER": "center", "MAX": "end", "BASELINE": "start", "STRETCH": "stretch"}
TEXT_ALIGN = {"LEFT": "left", "CENTER": "center", "RIGHT": "right", "JUSTIFIED": "justify"}


def _safe(s: str) -> str: return re.sub(r"[^A-Za-z0-9_-]", "-", str(s))[:60]
def _visible(n: dict) -> bool:
    # Figma sends absoluteRenderBounds = null for layers that draw nothing (empty, fully clipped); content of a
    # slider card that lies outside the frame is kept (_unclip), because the slider scrolls it into view
    if n.get("visible", True) is False: return False
    return n.get("_unclip") or not ("absoluteRenderBounds" in n and n["absoluteRenderBounds"] is None)


def _unclip(n: dict):
    n["_unclip"] = True
    for k in n.get("children") or []: _unclip(k)


def _hex(c: dict | None, opacity: float = 1.0) -> str | None:
    if not isinstance(c, dict): return None
    try:
        r, g, b = (max(0, min(255, round(float(c.get(k, 0)) * 255))) for k in "rgb")
        a = max(0.0, min(1.0, float(c.get("a", 1)) * float(opacity)))
    except (TypeError, ValueError): return None
    out = f"#{r:02X}{g:02X}{b:02X}"
    return out + f"{round(a * 255):02X}" if a < 0.995 else out


def _box(n: dict) -> dict:
    b = n.get("absoluteBoundingBox") or {}
    f = lambda k: float(b.get(k) or 0)
    return {"x": f("x"), "y": f("y"), "width": max(0.0, f("width")), "height": max(0.0, f("height"))}


def _fills(n: dict) -> list[dict]:
    return [f for f in (n.get("fills") or []) if isinstance(f, dict) and f.get("visible", True) is not False]


def _image_ref(n: dict) -> str | None:
    return next((f.get("imageRef") for f in _fills(n) if f.get("type") == "IMAGE" and f.get("imageRef")), None)


def _cropped(n: dict) -> bool:
    """Figma shows only part of the picture (imageTransform crop, e.g. one icon out of a sheet of icons) or turns
    it: the raw picture would look different, so Figma's own render of the layer is used instead."""
    f = next((f for f in _fills(n) if f.get("type") == "IMAGE" and f.get("imageRef")), None)
    if not f: return False
    b = _box(n)
    if b["width"] > 1200 or b["height"] > 1200: return False          # big photos: cover-cropping is close enough
    if abs(float(n.get("rotation") or 0)) > 0.01: return True
    t = f.get("imageTransform")
    if f.get("scaleMode") in ("STRETCH", "CROP") and isinstance(t, list) and len(t) == 2:
        try: a, d = float(t[0][0]), float(t[1][1])
        except (TypeError, ValueError, IndexError): return False
        return a < 0.75 or d < 0.75                                      # a quarter or more of the picture is hidden
    return False


def _radius(n: dict) -> list[float]:
    rr = n.get("rectangleCornerRadii")
    if isinstance(rr, list) and len(rr) == 4: return [float(v or 0) for v in rr]
    r = float(n.get("cornerRadius") or 0); return [r, r, r, r]


SLACK = 1.03   # one-line text gets 3% spare width so a tiny font-metric difference never wraps it


def _one_line(d: dict) -> bool:
    return d.get("type") == "text" and bool((d.get("text") or {}).get("auto_width"))


def _beside(a: dict, b: dict) -> bool:
    """b sits to the right of a on the same line (mostly overlapping vertically), and the pair fits a phone."""
    ov = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
    return (b["x"] >= a["x"] + a["width"] - 1 and ov >= 0.5 * min(a["height"], b["height"])
            and b["x"] + b["width"] - a["x"] <= 340 and a["height"] <= 160 and b["height"] <= 160)


FIELD_WORDS = re.compile(r"\b(e-?mail|phone|mobile|whats ?app|tel|telephone|name|company|website|message|subject|budget|city|"
                         r"country|address|details|comments?|project)\b", re.I)
FIELD_KIND = [(re.compile(r"e-?mail", re.I), "email"), (re.compile(r"phone|mobile|whats ?app|\btel\b|number", re.I), "tel"),
              (re.compile(r"message|details|comment|tell us|describe|project", re.I), "textarea")]
STAT = re.compile(r"([$€£]?)(\d{1,6}(?:\.\d{1,3})?)([%+MKBXx]{0,3})")


def _case(t: str, case) -> str:
    if case == "UPPER": return t.upper()
    if case == "LOWER": return t.lower()
    if case == "TITLE": return re.sub(r"(^|\s)(\w)", lambda m: m.group(1) + m.group(2).upper(), t)
    return t


def _font(name) -> str:
    s = re.sub(r"[^A-Za-z0-9 _-]", "", str(name or "")).strip()[:64]
    return s or "Arial"


@dataclass
class ImportResult:
    ir: DesignIR
    assets: dict[str, bytes]
    warnings: list[dict]
    title: str
    pages: list[str] = field(default_factory=list)
    references: list[bytes | None] = field(default_factory=list)   # Figma's render of each page frame (PNG)


class FigmaImporter:
    def __init__(self, client: FigmaClient, file_key: str, *, max_nodes: int = 3000, max_pages: int = 30, max_renders: int = 200,
                 animate: bool = True):
        self.c, self.key = client, file_key
        self.animate = animate                     # live-site motion: scrolling ticker, count-up numbers, typing headline
        self._tickers: dict[str, int] = {}
        self._faint: list[dict] = []   # big faint decorations, drawn behind their section after the layout is built
        self.max_nodes, self.max_pages, self.max_renders = max_nodes, max_pages, max_renders
        self.nodes: list[dict] = []; self.warnings: list[dict] = []
        self.page_ids: dict[str, str] = {}        # figma frame id -> IR page id
        self.fill_assets: dict[str, str] = {}     # imageRef -> asset id
        self.render_assets: dict[str, str] = {}   # figma node id -> asset id
        self._truncated = False
        self.clip: dict | None = None             # visible area of the page frame being imported

    # ---------------------------------------------------------------- helpers
    def _warn(self, node: str, code: str, msg: str): self.warnings.append({"node": node, "code": code, "message": msg})

    def _add(self, d: dict) -> bool:
        if len(self.nodes) >= self.max_nodes:
            if not self._truncated:
                self._truncated = True
                self._warn("", "too_many_layers", f"Design has more than {self.max_nodes} layers; the rest were skipped.")
            return False
        self.nodes.append(d); return True

    def _link(self, n: dict) -> dict:
        targets = [n.get("transitionNodeID")]
        for it in n.get("interactions") or []:
            for a in (it or {}).get("actions") or []:
                if isinstance(a, dict) and a.get("navigation") in ("NAVIGATE", None): targets.append(a.get("destinationId"))
        for t in targets:
            if t and t in self.page_ids: return {"link_page_id": self.page_ids[t]}
        return {}

    def _texts(self, n: dict) -> list[dict]:
        out = []
        for k in n.get("children") or []:
            if not _visible(k): continue
            if k.get("type") == "TEXT": out.append(k)
            else: out += self._texts(k)
        return out

    def _all_shapes(self, n: dict) -> bool:
        kids = [k for k in n.get("children") or [] if _visible(k)]
        return bool(kids) and all(k.get("type") in SHAPES and not _image_ref(k) or
                                  (k.get("type") in CONTAINERS and self._all_shapes(k)) for k in kids)

    # ---------------------------------------------------------------- choose pages
    def _page_frames(self, node_id: str | None) -> tuple[list[dict], str]:
        if node_id:
            d = self.c.get_node(self.key, node_id); doc = d["document"]
            if doc.get("type") == "CANVAS": frames, title = doc.get("children") or [], doc.get("name") or d["name"]
            elif doc.get("type") in CONTAINERS: frames, title = [doc], doc.get("name") or d["name"]
            else: raise FigmaError("That link points to a single layer. Link to a frame or a page instead.")
        else:
            f = self.c.get_file(self.key)
            canvases = [c for c in (f.get("document") or {}).get("children") or [] if c.get("type") == "CANVAS"]
            canvas = next((c for c in canvases if any(k.get("type") in CONTAINERS for k in c.get("children") or [])), None)
            if not canvas: raise FigmaError("No frames found in this Figma file.")
            others = [c.get("name", "") for c in canvases if c is not canvas]
            if others:
                self._warn("", "other_figma_pages", f"Imported Figma page '{canvas.get('name')}' only. "
                           f"To import another page, copy a link to it. Other pages: {', '.join(others[:8])}")
            frames, title = canvas.get("children") or [], f.get("name") or "Figma import"
        out = []
        for fr in frames:
            if not _visible(fr): continue
            if fr.get("type") == "SECTION": out += [k for k in fr.get("children") or [] if _visible(k) and k.get("type") in CONTAINERS - {"SECTION"}]
            elif fr.get("type") in CONTAINERS: out.append(fr)
        if not out: raise FigmaError("No frames found to import. Put your website screens in frames.")
        if len(out) > self.max_pages:
            self._warn("", "too_many_pages", f"{len(out)} frames found; only the first {self.max_pages} were imported.")
            out = out[:self.max_pages]
        return out, title

    # ---------------------------------------------------------------- layout
    def _rows(self, kids: list[dict]) -> list[list[dict]]:
        rows: list[list[dict]] = []
        for k in sorted(kids, key=lambda n: (_box(n)["y"], _box(n)["x"])):
            b = _box(k)
            if rows:
                last = rows[-1]; top = min(_box(n)["y"] for n in last); bot = max(_box(n)["y"] + _box(n)["height"] for n in last)
                h = max(b["height"], 1.0)
                overlap = min(bot, b["y"] + h) - max(top, b["y"])
                if overlap >= 0.5 * min(h, (bot - top) or 1): last.append(k); continue
            rows.append([k])
        return [sorted(r, key=lambda n: _box(n)["x"]) for r in rows]

    def _bounds(self, ns: list[dict]) -> dict:
        bs = [_box(n) for n in ns]
        x = min(b["x"] for b in bs); y = min(b["y"] for b in bs)
        return {"x": x, "y": y, "width": max(b["x"] + b["width"] for b in bs) - x, "height": max(b["y"] + b["height"] for b in bs) - y}

    def _approx_layout(self, frame_box: dict, rows: list[list[dict]]) -> dict:
        rb = [self._bounds(r) for r in rows]
        gaps = [max(0.0, rb[i + 1]["y"] - (rb[i]["y"] + rb[i]["height"])) for i in range(len(rb) - 1)]
        top = rb[0]["y"] - frame_box["y"] if rb else 0
        bottom = frame_box["y"] + frame_box["height"] - (rb[-1]["y"] + rb[-1]["height"]) if rb else 0
        left = min((b["x"] for b in rb), default=frame_box["x"]) - frame_box["x"]
        right = frame_box["x"] + frame_box["width"] - max((b["x"] + b["width"] for b in rb), default=frame_box["x"])
        cx = frame_box["x"] + frame_box["width"] / 2
        centred = bool(rb) and all(abs(b["x"] + b["width"] / 2 - cx) <= max(8, 0.03 * frame_box["width"]) for b in rb) \
            and any(b["width"] < 0.9 * frame_box["width"] for b in rb)
        clamp = lambda v, hi=400: round(max(0.0, min(hi, v)), 1)
        return {"mode": "flex", "direction": "column", "gap": clamp(statistics.median(gaps) if gaps else 0, 200),
                "padding": [clamp(top), clamp(right), clamp(bottom), clamp(left)],
                "main_align": "start", "cross_align": "center" if centred else "start"}

    def _full_width(self, n: dict) -> bool:
        return bool(self.clip) and _box(n)["width"] >= 0.9 * self.clip["width"]

    def _mobile(self, L: dict, kids: list[dict], full: bool = False) -> list[dict]:
        """Figma designs are usually desktop-only, so phones get an inferred layout (flagged as inferred):
        side padding shrinks to 16px, and rows too wide for a phone stack vertically."""
        p = list(L["padding"]); side = 16 if full else None   # full-width sections always keep 16px from the screen edge
        m = dict(L, padding=[min(p[0], 24), side if full else min(p[1], 16), min(p[2], 24), side if full else min(p[3], 16)], gap=min(L["gap"], 24))
        wide = L["direction"] == "row" and L["mode"] == "flex" and \
            sum(_box(k)["width"] for k in kids) + L["gap"] * max(0, len(kids) - 1) > 420
        if wide: m.update(direction="column", main_align="start", cross_align="stretch" if L["cross_align"] == "stretch" else L["cross_align"])
        if m == L: return []
        return [{"breakpoint": "mobile", "layout": m, "inferred": True}]

    def _auto_layout(self, n: dict) -> dict:
        mode = n.get("layoutMode")
        f = lambda k: max(0.0, float(n.get(k) or 0))
        L = {"mode": "flex", "direction": "row" if mode == "HORIZONTAL" else "column", "gap": f("itemSpacing"),
             "padding": [f("paddingTop"), f("paddingRight"), f("paddingBottom"), f("paddingLeft")],
             "main_align": JUSTIFY.get(n.get("primaryAxisAlignItems"), "start"),
             "cross_align": ALIGN.get(n.get("counterAxisAlignItems"), "start")}
        if mode == "GRID":
            L.update(mode="grid", grid_columns=max(1, int(n.get("gridColumnCount") or 2)))
        if n.get("layoutWrap") == "WRAP" and mode == "HORIZONTAL":
            self._warn(n.get("id", ""), "wrap_layout", "Wrapping Auto Layout is shown as a single row.")
        return L

    # ---------------------------------------------------------------- nodes
    def _style(self, n: dict, extra_fills: list[dict] | None = None) -> dict:
        fills = []
        for f in (extra_fills if extra_fills is not None else _fills(n)):
            t = f.get("type")
            if t == "SOLID":
                c = _hex(f.get("color"), f.get("opacity", 1))
                if c: fills.append({"kind": "solid", "color": c})
            elif t and t.startswith("GRADIENT"):
                stops = sorted(f.get("gradientStops") or [], key=lambda s: float(s.get("position", 0)))
                hp = f.get("gradientHandlePositions") or []
                op = float(f.get("opacity", 1))
                if t == "GRADIENT_LINEAR" and len(stops) >= 2 and len(hp) >= 2:
                    # Elementor (free) draws two-colour linear gradients; Figma's handles are in the layer's 0..1 space
                    b = _box(n)
                    dx = (float(hp[1]["x"]) - float(hp[0]["x"])) * (b["width"] or 1)
                    dy = (float(hp[1]["y"]) - float(hp[0]["y"])) * (b["height"] or 1)
                    a, z = stops[0], stops[-1]
                    ca, cz = _hex(a.get("color"), op), _hex(z.get("color"), op)
                    if ca and cz:
                        fills.append({"kind": "gradient", "color": ca, "color_b": cz,
                                      "angle": round(math.degrees(math.atan2(dx, -dy)) % 360, 2),
                                      "stop": round(max(0.0, min(100.0, float(a.get("position", 0)) * 100)), 2),
                                      "stop_b": round(max(0.0, min(100.0, float(z.get("position", 1)) * 100)), 2)})
                        if len(stops) > 2:
                            self._warn(n.get("id", ""), "gradient_simplified", f"Gradient on '{n.get('name', '')}' keeps its first and last colours.")
                        continue
                c = _hex(stops[0].get("color")) if stops else None
                if c: fills.append({"kind": "solid", "color": c})
                self._warn(n.get("id", ""), "gradient_simplified", f"Gradient on '{n.get('name', '')}' shown as a solid colour.")
            elif t == "IMAGE" and f.get("imageRef"):
                aid = self.fill_assets.setdefault(f["imageRef"], "img-" + _safe(f["imageRef"])[:40])
                fills.append({"kind": "image", "asset_ref": aid})
        return {"fills": fills, "radius": _radius(n)}

    def _split_background(self, n: dict, kids: list[dict]) -> tuple[list[dict] | None, list[dict]]:
        """Frames without Auto Layout often draw their background as a full-size first rectangle."""
        if not kids or n.get("layoutMode") in ("HORIZONTAL", "VERTICAL", "GRID"): return None, kids
        k, fb = kids[0], _box(n)
        if k.get("type") != "RECTANGLE" or k.get("children"): return None, kids
        kb = _box(k)
        if fb["width"] and fb["height"] and kb["width"] * kb["height"] >= 0.95 * fb["width"] * fb["height"]:
            return _fills(k), kids[1:]
        return None, kids

    def _stack(self, kids: list[dict]) -> list[dict]:
        """Frames without Auto Layout often draw a shape or photo and put text/buttons on top of it.
        Elementor can't overlap freely, so the shape becomes a container (its colour or image as the
        background) and the layers on top of it become its children."""
        def area(b): return max(b["width"], 1) * max(b["height"], 1)   # lines are 0px tall but still have a place
        def inside(b, a):
            b = dict(b, width=max(b["width"], 1), height=max(b["height"], 1))
            w = min(b["x"] + b["width"], a["x"] + a["width"]) - max(b["x"], a["x"])
            h = min(b["y"] + b["height"], a["y"] + a["height"]) - max(b["y"], a["y"])
            return (max(0, w) * max(0, h)) / area(b) if area(b) else 0
        kids = list(kids)
        for g in sorted(kids, key=lambda k: -area(_box(k))):
            if not any(k is g for k in kids) or g.get("type") not in CONTAINERS or not g.get("children") or self._all_shapes(g): continue
            inner = [b for b in kids if b is not g and inside(_box(b), _box(g)) >= 0.8 and area(_box(b)) < 0.25 * area(_box(g))]
            if inner:
                ng = dict(g, children=list(g["children"]) + inner)
                kids = [ng if k is g else k for k in kids if not any(k is b for b in inner)]
        for a in sorted(kids, key=lambda k: -area(_box(k))):
            if not any(k is a for k in kids): continue
            plain = not a.get("children") and a.get("type") in SHAPES | {"FRAME", "INSTANCE", "COMPONENT"}
            drawn = a.get("type") in CONTAINERS and self._all_shapes(a)          # e.g. a vector card shape group
            if float(a.get("opacity", 1)) < 0.5 or a.get("blendMode") in ("MULTIPLY", "SCREEN", "OVERLAY"): continue  # faint decoration
            if not (plain or drawn): continue
            ab, ai = _box(a), next(i for i, k in enumerate(kids) if k is a)
            # solid rectangles and photos stay native backgrounds; any other drawn shape is rendered by Figma
            native = a.get("type") in ("RECTANGLE", "FRAME", "INSTANCE", "COMPONENT") and not a.get("children")
            # layers above the shape sit on it; for drawn (transparent-edged) shapes, text below it in the layer list shows through too
            on_top = [b for i, b in enumerate(kids) if (i > ai or (not native and b.get("type") == "TEXT"))
                      and b is not a and inside(_box(b), ab) >= 0.8 and area(_box(b)) < area(ab)]
            if not on_top: continue
            v = {"id": a["id"] + ":stack", "type": "FRAME", "name": a.get("name", ""), "_stack": True,
                 "_render_bg": None if native else a["id"],
                 "absoluteBoundingBox": a.get("absoluteBoundingBox"), "fills": a.get("fills") or [],
                 "cornerRadius": a.get("cornerRadius"), "rectangleCornerRadii": a.get("rectangleCornerRadii"),
                 "transitionNodeID": a.get("transitionNodeID"), "interactions": a.get("interactions"), "children": on_top}
            kids = [v if k is a else k for k in kids if not any(k is b for b in on_top)]
        return kids

    def _slides(self, kids: list[dict]):
        """A card mostly beyond the frame's right edge that matches a visible card beside it (same size, same
        line) is the next slide of a slider (Figma shows only its edge): it is kept whole, hidden parts included."""
        if not self.clip: return
        right = self.clip["x"] + self.clip["width"]
        shown = [k for k in kids if _visible(k) and _box(k)["x"] + _box(k)["width"] <= right + 1 and _box(k)["width"] > 200]
        for k in kids:
            b = _box(k)
            if k.get("visible", True) is False or not (b["x"] < right < b["x"] + b["width"]): continue
            if any(abs(b["width"] - _box(s)["width"]) <= 0.08 * b["width"] and abs(b["height"] - _box(s)["height"]) <= 0.08 * b["height"]
                   and abs(b["y"] - _box(s)["y"]) <= 20 and _box(s)["x"] < b["x"] for s in shown):
                _unclip(k); k["_slide"] = True
                self._warn(k.get("id", ""), "slide_kept", f"'{k.get('name', '')}' continues past the page edge like a slider: "
                                                          "kept, and its row scrolls sideways.")

    def _on_canvas(self, k: dict) -> bool:
        """Layers mostly outside the page frame (e.g. the hidden part of a slider) are left out."""
        if not self.clip or k.get("_unclip"): return True
        b, c = _box(k), self.clip
        w = min(b["x"] + b["width"], c["x"] + c["width"]) - max(b["x"], c["x"])
        if b["width"] > 1 and w < 0.5 * b["width"]:
            self._warn(k.get("id", ""), "off_canvas", f"'{k.get('name', '')}' is mostly outside the page frame and was left out.")
            return False
        return True

    def _z_order(self, kids: list[dict]):
        """Layers that overlap keep Figma's stacking (a glow behind a rocket), not the top-to-bottom order the
        layout uses: each gets its rank in Figma's drawing order as z-index."""
        def overlaps(a, b):
            return a["x"] < b["x"] + b["width"] - 2 and b["x"] < a["x"] + a["width"] - 2 and \
                   a["y"] < b["y"] + b["height"] - 2 and b["y"] < a["y"] + a["height"] - 2
        rank = lambda d: self._paint.get(re.sub(r"(:(stack|row\d*|col|form|styles))+$", "", d.get("figma_id", "")), 10 ** 9)
        bad = any(overlaps(a["box"], b["box"]) and rank(a) > rank(b) for i, a in enumerate(kids) for b in kids[i + 1:])
        if bad:
            for z, d in enumerate(sorted(kids, key=rank), start=1): d["z"] = min(z, 999)

    def _forms(self, start: int):
        """A form drawn in Figma (2+ fields - an optional icon, a short placeholder such as "Email address" and an
        underline or a box - followed by a button) becomes one working form: real inputs in the same look, checked
        in the browser and sent by e-mail through the small WordPress plugin. The drawn layers it replaces go."""
        nodes = self.nodes[start:]
        kids: dict[str, list[dict]] = {}
        for d in nodes: kids.setdefault(d.get("parent_id"), []).append(d)

        def sub(d):
            out = []
            for c in kids.get(d["id"], []): out += [c] + sub(c)
            return out

        def field(d):
            if d["type"] != "container": return None
            b = d["box"]
            if not (24 <= b["height"] <= 140 and b["width"] >= 160): return None
            inner = sub(d); texts = [x for x in inner if x["type"] == "text"]
            if len(texts) != 1 or any(x["type"] in ("button", "embed") for x in inner): return None
            t = texts[0]; label = re.sub(r"\s+", " ", t["text"]["content"]).strip()
            if not label or len(label) > 40 or len(label.split()) > 5: return None
            icon = next((x for x in inner if x["type"] == "image" and x["box"]["width"] <= 48 and x["box"]["height"] <= 48), None)
            line = next((x for x in inner if x["type"] == "container" and x["box"]["height"] <= 3
                         and any(f.get("kind") == "solid" for f in (x.get("style") or {}).get("fills", []))), None)
            st = d.get("style") or {}
            fill = next((f.get("color") for f in st.get("fills", []) if f.get("kind") == "solid"), None)
            if not (line or fill or st.get("border_width")): return None
            return {"node": d, "text": t, "label": label, "icon": icon, "line": line, "fill": fill, "inner": inner}

        def solid(d):
            return next((f.get("color") for f in (d.get("style") or {}).get("fills", []) if f.get("kind") == "solid"), None)

        for c in [d for d in nodes if d["type"] in ("container", "section")]:
            ks = kids.get(c["id"], [])
            for bi, btn in enumerate(ks):
                if btn["type"] != "button" or not btn.get("text"): continue
                fs = []
                for k in reversed(ks[:bi]):
                    f = field(k)
                    if not f: break
                    fs.insert(0, f)
                if len(fs) < 2 or not any(FIELD_WORDS.search(f["label"]) for f in fs): continue
                self._make_form(c, fs, btn, sub)
                return self._forms(start)   # the layer list changed: look again for more forms
        return None

    def _make_form(self, c: dict, fs: list[dict], btn: dict, sub):
        t0 = fs[0]["text"]["text"]; first = fs[0]["node"]
        fields = []
        for f in fs:
            n, t, ic = f["node"], f["text"], f["icon"]
            kind = next((k for rx, k in FIELD_KIND if rx.search(f["label"])), "text")
            req = kind == "email" or "*" in f["label"] or bool(re.search(r"\bname\b", f["label"], re.I))
            fields.append({"label": f["label"][:60], "kind": kind, "required": req,
                           "icon": ic["asset_ref"] if ic and ic.get("asset_ref") else None,
                           "icon_x": round(max(0, ic["box"]["x"] - n["box"]["x"]), 1) if ic else 0, "icon_w": round(ic["box"]["width"], 1) if ic else 0,
                           "text_x": round(max(0, t["box"]["x"] - n["box"]["x"]), 1), "h": round(min(400, max(20, n["box"]["height"])), 1)})
        gaps = [fs[i + 1]["node"]["box"]["y"] - (fs[i]["node"]["box"]["y"] + fs[i]["node"]["box"]["height"]) for i in range(len(fs) - 1)]
        last = fs[-1]["node"]["box"]
        bt = btn["text"]; bst = btn.get("style") or {}
        bg = next((f.get("color") for f in bst.get("fills", []) if f.get("kind") == "solid"), "#000000")
        col = lambda v, dflt: v[:7] if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", v) else dflt
        line = fs[0]["line"]
        lc = next((x.get("color") for x in (line.get("style") or {}).get("fills", []) if x.get("kind") == "solid"), None) if line else None
        st0 = first.get("style") or {}
        embed = {"kind": "form", "fields": fields, "font_family": t0.get("font_family", ""), "font_size": t0.get("font_size", 18),
                 "font_weight": t0.get("font_weight", 400), "color": col(t0.get("color"), "#000000"),
                 "line": col(lc, None), "box": col(fs[0]["fill"], None),
                 "border": col(st0.get("border_color"), None) if st0.get("border_width") else None,
                 "field_radius": min(100, (st0.get("radius") or [0])[0]),
                 "field_gap": round(min(200, max(0, statistics.median(gaps))), 1),
                 "button_gap": round(min(200, max(0, btn["box"]["y"] - (last["y"] + last["height"]))), 1),
                 "button": {"text": bt["content"].strip()[:60], "bg": col(bg, "#000000"), "color": col(bt.get("color"), "#ffffff"),
                            "font_size": min(80, bt.get("font_size", 18)), "font_weight": bt.get("font_weight", 500),
                            "h": round(min(200, max(24, btn["box"]["height"])), 1), "radius": min(200, (bst.get("radius") or [0])[0])}}
        xs = [f["node"]["box"] for f in fs] + [btn["box"]]
        x0 = min(b["x"] for b in xs); x1 = max(b["x"] + b["width"] for b in xs)
        box = {"x": x0, "y": first["box"]["y"], "width": x1 - x0, "height": btn["box"]["y"] + btn["box"]["height"] - first["box"]["y"]}
        place = dict(first.get("place") or {})
        if place:   # same spot as the first field; its width spans fields and button
            W = c["box"]["width"] or 1
            place.update(ml=round((x0 - c["box"]["x"]) / W * 100, 3), w=round(box["width"] / W * 100, 3))
            for k in ("mobile_ml", "mobile_w", "mobile_keep"): place.pop(k, None)
        gone = {f["node"]["id"] for f in fs} | {x["id"] for f in fs for x in f["inner"]} | {btn["id"]} | {x["id"] for x in sub(btn)}
        at = self.nodes.index(first)
        self.nodes[:] = [d for d in self.nodes if d["id"] not in gone]
        node = {"id": first["id"] + "-form", "figma_id": first["figma_id"] + ":form", "parent_id": c["id"], "type": "embed",
                "name": "Form", "box": box, "embed": embed}
        if place: node["place"] = place
        self.nodes.insert(min(at, len(self.nodes)), node)
        self._warn(first["figma_id"], "form_added", f"Form with {len(fields)} fields made working: it sends e-mails once the "
                   "figma-elementor-forms plugin is active in WordPress.")

    def _place_faint(self, start: int):
        """Big faint decorations are drawn by Figma and placed behind the section they sit on, positioned absolutely,
        so they never push the layout around (they were left out before)."""
        faint, self._faint = self._faint, []
        boxes = [d for d in self.nodes[start:] if d["type"] == "container" and not d.get("embed")]
        for k in faint:
            b = _box(k); area = b["width"] * b["height"]

            def over(d):
                c = d["box"]
                w = min(b["x"] + b["width"], c["x"] + c["width"]) - max(b["x"], c["x"])
                h = min(b["y"] + b["height"], c["y"] + c["height"]) - max(b["y"], c["y"])
                return max(0, w) * max(0, h)
            # the smallest container that holds most of it (its section), not a card or row inside
            cands = [d for d in boxes if over(d) >= 0.5 * area and d["box"]["width"] >= 0.6 * b["width"]]
            if not cands or len(self.render_assets) >= self.max_renders:
                self._warn(k["id"], "decorative_skipped", f"Faint decorative layer '{k.get('name', '')}' was left out."); continue
            # prefer a container as wide as the decoration (the section, not a row inside it), then the smallest
            d = min(cands, key=lambda d: (not (d["box"]["x"] <= b["x"] + 2 and d["box"]["x"] + d["box"]["width"] >= b["x"] + b["width"] - 2),
                                          d["box"]["width"] * d["box"]["height"])); c = d["box"]
            bottom = b["y"] + b["height"] / 2 > c["y"] + c["height"] / 2
            y = (c["y"] + c["height"]) - (b["y"] + b["height"]) if bottom else b["y"] - c["y"]
            aid = self.render_assets.setdefault(k["id"], "gfx-" + _safe(k["id"]))
            self._add({"id": "n" + _safe(k["id"]), "figma_id": k["id"], "parent_id": d["id"], "type": "image",
                       "name": k.get("name", "Decoration"), "box": b, "asset_ref": aid,
                       "decor": {"x": round((b["x"] - c["x"]) / c["width"] * 100, 3), "w": round(b["width"] / c["width"] * 100, 3),
                                 "y": round(y, 1), "bottom": bottom}})
            # first child of its section: drawn above the section's background and colour overlay, below its content
            node = self.nodes.pop(); self.nodes.insert(self.nodes.index(d) + 1, node)
            if y < -1 or b["x"] < c["x"] - 1 or b["x"] + b["width"] > c["x"] + c["width"] + 1: d["clip"] = True
            self._warn(k["id"], "decoration_kept", f"Faint layer '{k.get('name', '')}' is drawn behind its section.")

    def _decorative(self, k: dict) -> bool:
        """Faint glows and soft multiply-shadows carry no content and would only break the layout."""
        op = float(k.get("opacity", 1))
        if op < 0.35 or (k.get("blendMode") in ("MULTIPLY", "SCREEN", "OVERLAY") and op <= 0.5):
            b = _box(k)
            if op >= 0.05 and b["width"] >= 300 and b["height"] >= 120 and (k.get("children") or _fills(k)):
                self._faint.append(k)   # big and visible (clouds, light beams): kept, behind the content
                return True
            self._warn(k.get("id", ""), "decorative_skipped", f"Faint decorative layer '{k.get('name', '')}' was left out.")
            return True
        return False

    def _container(self, n: dict, parent: str, ir_type: str = "container", ir_id: str | None = None):
        nid = ir_id or "n" + _safe(n["id"])
        self._slides(n.get("children") or [])
        kids = [k for k in n.get("children") or [] if _visible(k) and self._on_canvas(k) and not self._decorative(k)]
        bg, kids = self._split_background(n, kids)
        if n.get("layoutMode") not in ("HORIZONTAL", "VERTICAL", "GRID"): kids = self._stack(kids)
        style = self._style(n, bg)  # a full-size background rectangle wins over the frame's own fill
        if n.get("_render_bg") and len(self.render_assets) < self.max_renders:
            # drawn shape under the layers (outlined card, icon circle, arrow...): Figma draws it, it becomes the background;
            # its own fill colour would paint the whole box (an outline ring would turn into a solid block)
            aid = self.render_assets.setdefault(n["_render_bg"], "gfx-" + _safe(n["_render_bg"]))
            style["fills"] = [{"kind": "image", "asset_ref": aid}]
        auto = n.get("layoutMode") in ("HORIZONTAL", "VERTICAL", "GRID")
        if auto:
            layout = self._auto_layout(n)
            flow = [k for k in kids if k.get("layoutPositioning") != "ABSOLUTE"]
            if len(flow) != len(kids):
                self._warn(n["id"], "absolute_child", f"Absolutely positioned layers in '{n.get('name', '')}' were placed at the end.")
                flow += [k for k in kids if k.get("layoutPositioning") == "ABSOLUTE"]
            rows = [[k] for k in flow]
        else:
            rows = []
            for r in self._rows(kids):
                if len(r) > 1 and len(self._columns(r)) == 1: rows += [[k] for k in sorted(r, key=lambda k: _box(k)["y"])]
                else: rows.append(r)
            rows = self._merge_column_rows(rows)
            layout = self._approx_layout(_box(n), rows)
            if len(kids) > 1 and not n.get("_virtual"):
                self._warn(n["id"], "layout_approximated",
                           f"'{n.get('name', '')}' has no Auto Layout; layers were stacked by position. Use Auto Layout in Figma for exact results.")
        if not self._add({"id": nid, "figma_id": n["id"], "parent_id": parent, "type": ir_type, "name": n.get("name", ""),
                          "box": _box(n), "layout": layout, "style": style, **self._link(n),
                          "responsive": self._mobile(layout, [k for r in rows for k in r], full=self._full_width(n))}):
            return
        fb = _box(n)
        for i, row in enumerate(rows):
            if len(row) == 1: self._child(row[0], nid)
            else: self._row(row, nid, f"{nid}-row{i}", fb)
        if not auto: self._place(nid, fb, "column")

    def _place(self, cid: str, box: dict, direction: str):
        """Give every direct child its exact Figma offset (margins) and width, as % of this container's width.
        The container itself gets no gap/padding: spacing comes only from the measured offsets."""
        me = next(d for d in reversed(self.nodes) if d["id"] == cid)
        kids = [d for d in self.nodes if d.get("parent_id") == cid]
        W = max(box["width"], 1.0); pct = lambda v: round(v / W * 100, 3)
        if direction == "column":
            prev = box["y"]; pd = None
            # a card-sized group of layers that overlap on purpose (an icon on a card's border...): phones keep the
            # same arrangement, scaled with the screen (the % placement already scales); whole sections don't
            layered = W <= 700 and len(kids) > 1 and any(d["box"]["y"] < p["box"]["y"] + p["box"]["height"] - 4 for p, d in zip(kids, kids[1:]))
            if layered: me["max_w"] = round(W, 1)   # scales down on phones, never up past its Figma size on tablets
            self._z_order(kids)
            # phones: the container's own top padding already spaces the first layer (no padding + margin stacking)
            ptop = next((o["layout"]["padding"][0] for o in me.get("responsive") or [] if o.get("layout")), me["layout"]["padding"][0])
            for i, d in enumerate(kids):
                b = d["box"]; mt = b["y"] - prev; ml = b["x"] - box["x"]
                pmt = min(max(mt, 0), 32) if i else max(0.0, min(max(mt, 0), 32) - ptop)
                d["place"] = {"mt": pct(mt), "ml": pct(ml), "w": pct(b["width"]), "mobile_mt": round(pmt, 1)}
                if layered and d["type"] != "embed":   # the layer and everything inside it keep their % placement
                    d["place"]["mobile_keep"] = True
                    todo = [d["id"]]
                    while todo:
                        pid = todo.pop()
                        for c in self.nodes:
                            if c.get("parent_id") == pid and c.get("place") and c["type"] != "embed":
                                c["place"]["mobile_keep"] = True; todo.append(c["id"])
                elif pd is not None and _beside(pd["box"], b) and d["type"] != "embed":
                    # e.g. an icon with its label next to it: stays side by side on phones when the pair fits
                    p0 = pd["box"]; d["place"].update(mobile_ml=round(b["x"] - p0["x"], 1), mobile_mt=round(b["y"] - p0["y"] - p0["height"], 1))
                prev = b["y"] + b["height"]; pd = d
            bottom = max(0.0, box["y"] + box["height"] - prev)
        else:
            prev = box["x"]; low = box["y"]
            for i, d in enumerate(kids):
                b = d["box"]; ml = b["x"] - prev; mt = b["y"] - box["y"]
                d["place"] = {"mt": pct(mt), "ml": pct(ml), "w": pct(b["width"]), "mobile_mt": 0 if i == 0 else 16}
                prev = b["x"] + b["width"] * (SLACK if _one_line(d) else 1); low = max(low, b["y"] + b["height"])
            bottom = max(0.0, box["y"] + box["height"] - low)
        L = me["layout"]
        # (CSS % padding is measured against the PARENT's width, so the leftover bottom space stays in px)
        L.update(gap=0, padding=[0, 0, round(bottom, 1), 0], padding_unit="px", main_align="start", cross_align="start")
        for o in me.get("responsive") or []:
            ol = o.get("layout")
            if not ol: continue
            ol["padding_unit"] = "px"
            if ol.get("direction") == "column": ol["gap"] = 0   # phones: spacing comes from each child's mobile margin

    def _imagelike(self, k: dict) -> bool:
        if _image_ref(k) and not k.get("children"): return True
        if k.get("type") in SHAPES: return True
        return k.get("type") in CONTAINERS and not k.get("_virtual") and not k.get("_stack") and self._all_shapes(k)

    def _marquee(self, row: list[dict], rid: str, rb: dict, parent: str, start: int) -> bool:
        """A ticker strip (runs past the page edges in Figma) becomes one endlessly scrolling line, like live sites
        do; consecutive strips scroll in opposite directions."""
        made = self.nodes[start:]; by_fig = {d.get("figma_id"): d for d in made}
        items = []
        for k in sorted(row, key=lambda k: _box(k)["x"]):
            b = _box(k)
            if k.get("type") == "TEXT":
                st = k.get("style") or {}
                fill = next((_hex(f.get("color"), f.get("opacity", 1)) for f in _fills(k) if f.get("type") == "SOLID"), None)
                stroke = next((_hex(f.get("color"), f.get("opacity", 1)) for f in k.get("strokes") or [] if f.get("type") == "SOLID"), None)
                items.append({"text": _case(str(k.get("characters") or ""), st.get("textCase")).strip()[:120],
                              "color": (fill or stroke or "#000000")[:7], "stroke": not fill and bool(stroke), "w": b["width"], "h": b["height"]})
            elif (d := by_fig.get(k["id"])) and d.get("asset_ref"):
                items.append({"asset_ref": d["asset_ref"], "w": b["width"], "h": b["height"]})
        texts = [k for k in row if k.get("type") == "TEXT"]
        if not texts or not items: return False
        st = texts[0].get("style") or {}
        boxes = sorted((_box(k) for k in row), key=lambda b: b["x"])
        gaps = [max(0.0, b2["x"] - (b1["x"] + b1["width"])) for b1, b2 in zip(boxes, boxes[1:])]
        gap = sum(gaps) / len(gaps) if gaps else 40.0
        n = self._tickers.get(parent, 0); self._tickers[parent] = n + 1
        total = sum(b["width"] for b in boxes) + gap * len(boxes)
        del self.nodes[start:]
        clip = self.clip or rb
        box = dict(rb, x=clip["x"], width=clip["width"])   # the strip runs across the whole page
        next(d for d in reversed(self.nodes) if d["id"] == rid)["box"] = box
        self._add({"id": rid + ":mq", "figma_id": row[0]["id"] + ":mq", "parent_id": rid, "type": "embed", "name": "Scrolling ticker",
                   "box": box, "embed": {"kind": "marquee", "items": items, "font_family": _font(st.get("fontFamily")),
                                         "font_size": float(st.get("fontSize") or 40), "font_weight": int(st.get("fontWeight") or 700),
                                         "gap": round(gap, 1), "duration": round(min(120.0, max(20.0, total / 56)), 1),
                                         "reverse": n % 2 == 1, "frame_w": (self.clip or rb)["width"],
                                         "line_h": round(min(2.0, max(0.5, rb["height"] / float(st.get("fontSize") or 40))), 3)}})
        self._place(rid, box, "row")
        self._warn(rid, "animation_added", "Ticker strip turned into an endlessly scrolling line (switch animations off to keep it static).")
        return True

    def _menu(self, row: list[dict], rid: str, rb: dict, added: list[dict]):
        """Header menu text ('About Us      Services      Case Study') -> a hamburger menu shown on phones."""
        nav = next((d for d in added if d["type"] == "text" and d.get("parent_id") == rid
                    and len([x for x in re.split(r" {2,}|\t", d["text"]["content"].strip()) if x]) >= 2), None)
        if nav is None: return
        labels = [x.strip() for x in re.split(r" {2,}|\t", nav["text"]["content"].strip()) if x.strip()][:8]
        links = [{"label": l[:60], "href": "/" + (re.sub(r"[^a-z0-9]+", "-", l.lower()).strip("-") or "page") + "/"} for l in labels]
        for d in added:
            c = d["text"]["content"].strip() if d["type"] == "text" else ""
            if c and re.fullmatch(r"\+?[\d\s().\-\u00a0]{7,20}", c):
                links.append({"label": c.replace("\u00a0", " ")[:60], "href": "tel:" + re.sub(r"[^\d+]", "", c)})
        t = nav["text"]
        t["links"] = links[:len(labels)]   # desktop: the menu words themselves become links
        self._add({"id": rid + ":menu", "figma_id": nav["figma_id"] + ":menu", "parent_id": rid, "type": "embed", "name": "Phone menu",
                   "box": {"x": rb["x"] + rb["width"] - 44, "y": rb["y"], "width": 44, "height": 44},
                   "embed": {"kind": "menu", "links": links, "color": (t.get("color") or "#ffffff")[:7],
                             "font_family": t["font_family"], "font_size": 18, "font_weight": max(400, t["font_weight"])}})
        added.append(self.nodes[-1])
        self._warn(rid, "menu_added", f"Phone hamburger menu added with {', '.join(labels)}; its links point to pages with those "
                                      "names (e.g. /about-us/) - create them or change the links in the HTML widget.")

    def _centred_text(self, start: int):
        """A text box placed in the middle of the page (centred heading) keeps the centring on phones/tablets, where
        the box becomes full width and its left-aligned text would otherwise hug the left edge."""
        clip = self.clip
        if not clip: return
        mid, W = clip["x"] + clip["width"] / 2, clip["width"]
        for d in self.nodes[start:]:
            if d["type"] != "text" or d["text"].get("align_mobile") or d["text"]["align"] != "left": continue
            b = d["box"]
            if b["width"] < 0.7 * W and abs(b["x"] + b["width"] / 2 - mid) <= 0.015 * W and b["x"] - clip["x"] > 0.1 * W:
                d["text"]["align_mobile"] = "center"

    def _corner_decor(self, start: int):
        """Decorative pictures sitting at the page's left/right edge on their own (e.g. a blurred social icon in a
        section corner): on phones/tablets they stay small (96px) on their side instead of filling a whole row."""
        clip = self.clip
        if not clip: return
        by = {d["id"]: d for d in self.nodes}
        for d in self.nodes[start:]:
            b = d["box"]; par = by.get(d.get("parent_id") or "")
            if d["type"] != "image" or not par or par["type"] == "page" or not (120 <= b["width"] <= 400): continue
            left = b["x"] - clip["x"] <= 24; right = clip["x"] + clip["width"] - (b["x"] + b["width"]) <= 24
            if not (left or right): continue
            s_ = 96 / b["width"]
            d["responsive"] = [{"breakpoint": "mobile", "inferred": True, "box": dict(b, width=96, height=round(b["height"] * s_, 1))}]
            d["align_mobile"] = "end" if right and not left else "start"

    def _styles(self, fr: dict, start: int, body: str):
        """One hidden HTML block per page with the CSS of the typing headline and of sliders (Elementor's free
        version has no page CSS)."""
        if any(d.get("slider") or d["type"] == "image" or (d["type"] == "text" and d["text"].get("typing")) for d in self.nodes[start:]):
            self._add({"id": body + ":styles", "figma_id": fr["id"] + ":styles", "parent_id": body, "type": "embed",
                       "name": "Page styles", "box": {"x": 0, "y": 0, "width": 0, "height": 0}, "embed": {"kind": "style"}})

    def _typing(self, fr: dict, start: int, body: str):
        """Main headline (big text near the top): its last two words type themselves out on a loop, like the typing
        headlines of live sites. CSS only, so the headline stays an ordinary editable Elementor heading."""
        top = _box(fr)["y"]
        hero = [d for d in self.nodes[start:] if d["type"] == "text" and d["text"]["font_size"] >= 60
                and d["box"]["y"] - top < 1300 and len(d["text"]["content"].split()) >= 6]
        if not hero: return
        d = min(hero, key=lambda d: d["box"]["y"])
        words = d["text"]["content"].rstrip().split()
        phrase = " ".join(words[-2:])
        if not d["text"]["content"].rstrip().endswith(phrase) or len(phrase) > 80: return
        d["text"]["typing"] = phrase
        self._warn(d["id"], "animation_added", f"Typing animation added to \"{phrase}\" in the main headline.")

    def _has_text(self, k: dict) -> bool:
        return k.get("type") == "TEXT" or any(self._has_text(c) for c in k.get("children") or [])

    def _art(self, k: dict) -> bool:
        if k.get("_virtual"): return all(self._imagelike(c) for c in k.get("children") or [])
        return self._imagelike(k) and not self._has_text(k)

    def _section_colour(self, nid: str | None) -> str:
        by = {d["id"]: d for d in self.nodes}
        while nid in by:
            fills = (by[nid].get("style") or {}).get("fills") or []
            solid = [f["color"][:7] for f in fills if f.get("kind") == "solid" and f.get("color")]
            if solid: return solid[0]
            if any(f.get("kind") == "image" for f in fills): return "#000000"
            nid = by[nid].get("parent_id")
        return "#000000"

    def _backdrops(self, row: list[dict], rid: str, parent: str, added: list[dict]):
        """Phones stack columns, so a picture beside or behind the text would end up behind it (or as a tall empty
        block). Keep it, centred and faded into the section colour, like the live sites do (inferred, phones only)."""
        top = [d for d in added if d.get("parent_id") == rid]
        me = next(d for d in reversed(self.nodes) if d["id"] == rid)
        # artwork-only middle column between text columns (e.g. a rocket between service blocks)
        if len(row) >= 3 and len(top) == len(row) and self._has_text(row[0]) and self._has_text(row[-1]) \
                and all(self._art(k) for k in row[1:-1]):
            art_ids = {d["id"] for d in top[1:-1]}
            imgs = [d for d in added if d["type"] == "image" and d.get("asset_ref")
                    and (d["id"] in art_ids or d.get("parent_id") in art_ids)]
            if imgs:
                big = max(imgs, key=lambda d: d["box"]["width"] * d["box"]["height"])
                for d in top[1:-1]: d["hide_on"] = sorted(set(d.get("hide_on") or []) | {"mobile"})
                me["mobile_backdrop"] = {"asset_ref": big["asset_ref"], "fade": self._section_colour(parent), "opacity": 0.6}
                for d in added:
                    if d["type"] == "text": d["text"]["align_mobile"] = "center"
                return
        # side-by-side text columns on a photo background: the photo's subject ends up behind the text on phones
        if sum(1 for k in row if self._has_text(k)) >= 2:
            sec = next((d for d in reversed(self.nodes) if d["id"] == parent), None)
            fills = ((sec or {}).get("style") or {}).get("fills") or []
            idx = next((i for i, f in enumerate(fills) if f.get("kind") == "image" and not str(f.get("asset_ref", "")).startswith("gfx-")), None)
            if sec is not None and idx is not None and not any(f.get("kind") == "solid" for f in fills[idx + 1:]) \
                    and not sec.get("mobile_backdrop"):
                below = [f["color"][:7] for f in fills[:idx] if f.get("kind") == "solid" and f.get("color")]
                sec["mobile_backdrop"] = {"asset_ref": None, "fade": below[-1] if below else "#000000", "opacity": 0.6}

    def _row_kind(self, row: list[dict], rb: dict) -> str | None:
        """Recognise a few common desktop patterns so phones get a sensible layout (all flagged as inferred)."""
        texts = [k for k in row if k.get("type") == "TEXT"]
        if self.clip and texts and (rb["x"] < self.clip["x"] - 1 or rb["x"] + rb["width"] > self.clip["x"] + self.clip["width"] + 1):
            return "ticker"   # runs past the page edges on purpose (clipped by the frame): a marquee / ticker strip
        if len(row) == 2 and self._imagelike(row[0]) and row[1].get("type") == "TEXT" and _beside(_box(row[0]), _box(row[1])):
            return "iconlabel"   # small picture + its label (e.g. a step icon and "STEP 1"): stays side by side on phones
        if len(row) == 2 and row[0].get("type") == "TEXT" and self._imagelike(row[1]):
            a, b = _box(row[0]), _box(row[1])
            ov = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
            if b["width"] <= 48 and b["height"] <= 48 and 0 <= b["x"] - (a["x"] + a["width"]) <= 80 and ov >= 0.5 * min(a["height"], b["height"]):
                return "labelicon"   # a button label and its arrow icon: one centred line on phones
        if self.clip and rb["y"] - self.clip["y"] < 200 and texts and any(self._imagelike(k) for k in row) and len(row) >= 3:
            return "header"
        if len(row) >= 2 and all(self._imagelike(k) or (k.get("_stack") and all(self._imagelike(c) for c in k.get("children") or [])) for k in row):
            return "images"
        if len(row) >= 3 and all(k.get("type") in ("GROUP", "FRAME") and k.get("children") and not k.get("_virtual")
                                 and all(c.get("type") == "TEXT" for c in k["children"]) for k in row):
            return "stats"
        return None

    def _merge_column_rows(self, rows: list[list[dict]]) -> list[list[dict]]:
        """Heading row + text row + list row that all split into the same left/right columns become ONE row of
        columns, so a phone reads the whole left side, then the whole right side (not heading, heading, text, text)."""
        out: list[list[dict]] = []
        for r in rows:
            prev = out[-1] if out else None
            pc = len(self._columns(prev)) if prev else 0
            close = prev and self._bounds(r)["y"] - (self._bounds(prev)["y"] + self._bounds(prev)["height"]) < 80
            if prev and pc > 1 and close and len(self._columns(prev + r)) == pc:
                out[-1] = prev + r   # what directly follows inside the same columns continues those columns
            else: out.append(list(r))
        return out

    def _columns(self, row: list[dict]) -> list[list[dict]]:
        cols: list[list[dict]] = []
        for k in sorted(row, key=lambda n: _box(n)["x"]):
            b = _box(k)
            if cols:
                cb = self._bounds(cols[-1])
                if min(cb["x"] + cb["width"], b["x"] + b["width"]) - max(cb["x"], b["x"]) > 0.3 * min(b["width"] or 1, cb["width"] or 1):
                    cols[-1].append(k); continue
            cols.append([k])
        return cols

    def _row(self, row: list[dict], parent: str, rid: str, frame_box: dict, indent: float = 0):
        cols = self._columns(row)
        slider = any(k.get("_slide") for k in row) and self.clip is not None   # before cards are grouped into columns
        if 1 < len(cols) and any(len(c) > 1 for c in cols):
            # e.g. headline + paragraph + badges on the left, a form on the right: make real columns
            row = [c[0] if len(c) == 1 else {"id": c[0]["id"] + ":col", "type": "FRAME", "name": "Column", "_virtual": True,
                                             "absoluteBoundingBox": self._bounds(c), "fills": [], "children": c} for c in cols]
        rb = self._bounds(row); bs = [_box(k) for k in row]
        if slider:   # the row ends at the page edge; the rest of the cards are reached by scrolling it
            rb = dict(rb, width=self.clip["x"] + self.clip["width"] - rb["x"])
        gaps = [max(0.0, bs[i + 1]["x"] - (bs[i]["x"] + bs[i]["width"])) for i in range(len(bs) - 1)]
        mids = [b["y"] + b["height"] / 2 for b in bs]
        cross = "center" if max(mids) - min(mids) <= 4 else "start"
        spans = rb["width"] >= 0.8 * frame_box["width"] and len(row) >= 2
        centred = abs(rb["x"] + rb["width"] / 2 - (frame_box["x"] + frame_box["width"] / 2)) <= max(8, 0.03 * frame_box["width"])
        if indent:  # row keeps its distance from the left edge; its box includes that space
            spans = centred = False; rb = dict(rb, x=rb["x"] - indent, width=rb["width"] + indent)
        layout = {"mode": "flex", "direction": "row", "gap": round(min(200, statistics.median(gaps) if gaps else 0), 1),
                  "padding": [0, 0, 0, indent], "main_align": "space-between" if spans else "center" if centred else "start",
                  "cross_align": cross}
        kind = self._row_kind(row, rb)
        mobile = self._mobile(layout, row)
        if kind == "header":   # logo + menu + phone: one compact row on phones, menu text hidden
            mobile = [{"breakpoint": "mobile", "inferred": True, "layout": dict(layout, padding=[0, 0, 0, 0], gap=12,
                                                                               main_align="space-between", cross_align="center")}]
        elif kind == "images":  # badges / logos: stay in one (wrapping) row on phones, smaller
            mobile = [{"breakpoint": "mobile", "inferred": True, "layout": dict(layout, padding=[0, 0, 0, 0], gap=12, wrap=True,
                                                                               main_align="center", cross_align="center")}]
        elif kind == "ticker":  # scrolling-ticker look: stays one clipped line on phones (like a marquee)
            mobile = [{"breakpoint": "mobile", "inferred": True, "layout": dict(layout, padding=[0, 0, 0, 0], gap=24, wrap=False,
                                                                               main_align="center", cross_align="center")}]
        elif kind == "iconlabel":
            mobile = [{"breakpoint": "mobile", "inferred": True, "layout": dict(layout, direction="row", wrap=False, gap=0,
                                                                               padding=[0, 0, 0, 0], main_align="start", cross_align="start")}]
        elif kind == "labelicon":
            mobile = [{"breakpoint": "mobile", "inferred": True, "layout": dict(layout, direction="row", wrap=False, gap=0,
                                                                               padding=[0, 0, 0, 0], cross_align="center")}]
        if slider:   # phones/tablets: the cards stay side by side and are swiped through, one at a time
            mobile = [{"breakpoint": "mobile", "inferred": True, "layout": dict(layout, direction="row", wrap=False, gap=16, padding=[0, 0, 0, 0],
                                                                               main_align="start", cross_align="start")}]
        elif kind == "stats" and mobile:  # numbers + captions stacked on phones: centred
            mobile[0]["layout"].update(cross_align="center")
        if not self._add({"id": rid, "figma_id": row[0]["id"] + ":row", "parent_id": parent, "type": "container",
                          "name": "Row", "box": rb, "layout": layout, "responsive": mobile, "slider": slider}):
            return
        start = len(self.nodes)
        for k in row: self._child(k, rid)
        if kind == "ticker" and self.animate and self._marquee(row, rid, rb, parent, start):
            return
        added = self.nodes[start:]
        if kind == "header": self._menu(row, rid, rb, added)
        self._place(rid, rb, "row")
        if kind != "ticker": self._backdrops(row, rid, parent, added)   # a ticker's stars are not artwork columns
        if kind == "iconlabel":
            a, b = (d for d in added if d.get("parent_id") == rid)
            a["place"]["mobile_mt"] = round(a["box"]["y"] - rb["y"], 1)
            b["place"].update(mobile_mt=round(b["box"]["y"] - rb["y"], 1), mobile_ml=round(b["box"]["x"] - a["box"]["x"] - a["box"]["width"], 1))
        if kind == "labelicon":
            a, b = (d for d in added if d.get("parent_id") == rid)
            a["place"]["mobile_mt"] = 0
            b["place"].update(mobile_mt=0, mobile_ml=round(max(8, b["box"]["x"] - a["box"]["x"] - a["box"]["width"]), 1))
        if slider:   # each card nearly fills a phone; the edge of the next one shows there is more to swipe
            for d in added:
                if d.get("parent_id") == rid and d["type"] in ("container", "image"): d["mobile_share"] = 88
        if kind == "images":   # logos / badges: one line on phones, each keeping its share of the row (fits any width)
            total = sum(_box(k)["width"] for k in row)
            room = 100 - 5 * (len(row) - 1)              # ~5% of the row per 12px gap (fits down to 240px)
            for d in added:
                if d.get("parent_id") == rid and d["type"] in ("image", "container") and total:
                    d["mobile_share"] = round(min(100.0, d["box"]["width"] / total * room), 2)
                    if d.get("place"): d["place"]["mobile_mt"] = 0   # one tidy line, centred
        if kind == "ticker":
            for d in added:
                if d["type"] == "text": d["text"]["one_line"] = True
            # phones: each ticker line shows just its first phrase, sized to fit (the rest would be off-screen)
            top = [d for d in added if d.get("parent_id") == rid]
            first = next((i for i, d in enumerate(top) if d["type"] == "text"), None)
            if first is not None:
                for i, d in enumerate(top):
                    if i != first: d["hide_on"] = sorted(set(d.get("hide_on") or []) | {"mobile"})
        if kind == "header":
            menu = any(x["type"] == "embed" for x in added)
            for d in added:
                if d.get("parent_id") != rid: continue
                if d["type"] == "text": d["hide_on"] = ["tablet", "mobile"] if menu else ["mobile"]
                if d["type"] == "image" and d["box"]["width"] <= 60 and menu:
                    d["hide_on"] = ["tablet", "mobile"]   # e.g. the phone icon: the number moves into the menu
                if d["type"] == "image" and d["box"]["width"] > 160:   # logo: at most 160px wide on phones
                    s_ = 160 / d["box"]["width"]
                    d["responsive"] = [{"breakpoint": "mobile", "inferred": True, "box": dict(d["box"], width=160, height=round(d["box"]["height"] * s_, 1))}]
        if kind == "stats":
            blocks = {d["id"] for d in added if d.get("parent_id") == rid}
            for d in added:
                if d["type"] == "text" and d.get("parent_id") in blocks: d["text"]["align_mobile"] = "center"
                if d.get("parent_id") == rid and d["type"] == "container":
                    base = (d.get("responsive") or [{}])[0].get("layout") or d["layout"]
                    d["responsive"] = [{"breakpoint": "mobile", "inferred": True, "layout": dict(base, cross_align="center")}]

    def _text(self, n: dict, parent: str):
        st = n.get("style") or {}
        content = _case(str(n.get("characters") or ""), st.get("textCase"))
        if not content.strip(): return
        color = next((_hex(f.get("color"), f.get("opacity", 1)) for f in _fills(n) if f.get("type") == "SOLID"), None) \
            or next((_hex(f.get("color"), f.get("opacity", 1)) for f in n.get("strokes") or [] if f.get("type") == "SOLID" and f.get("visible", True) is not False), None)
        w = int(round(float(st.get("fontWeight") or 400) / 100.0) * 100)
        lh = st.get("lineHeightPx"); ls = st.get("letterSpacing")
        bh = _box(n)["height"]; pad = (0.0, 0.0)
        if lh and st.get("textAutoResize") not in ("WIDTH_AND_HEIGHT", "HEIGHT") and bh > 0:
            if bh < float(lh): lh = bh                                   # one line in a box shorter than the line height
            else:
                lines = max(1, int(bh // float(lh))); spare = bh - lines * float(lh)
                if spare > 0.5:
                    va = st.get("textAlignVertical", "TOP")
                    pad = (spare / 2, spare / 2) if va == "CENTER" else (spare, 0.0) if va == "BOTTOM" else (0.0, spare)
        text = {"content": content, "font_family": _font(st.get("fontFamily")),
                "font_size": float(st.get("fontSize") or 16) or 16, "font_weight": max(100, min(900, w)),
                "line_height": round(float(lh), 2) if lh else None,
                "letter_spacing": round(float(ls), 2) if ls else None,
                "color": color, "align": TEXT_ALIGN.get(st.get("textAlignHorizontal"), "left"),
                "auto_width": st.get("textAutoResize") == "WIDTH_AND_HEIGHT", "box_pad": [round(pad[0], 1), round(pad[1], 1)]}
        text["runs"] = self._runs(n, len(content))
        m = STAT.fullmatch(content.strip())
        if self.animate and m and text["font_size"] >= 40 and len(text["runs"]) <= 1:
            num = m.group(2)
            text["counter"] = {"prefix": m.group(1), "value": float(num), "suffix": m.group(3),
                               "decimals": len(num.split(".")[1]) if "." in num else 0}
        lt = n.get("lineTypes") or []
        if any(t in ("UNORDERED", "ORDERED") for t in lt):
            text["list_lines"] = [t in ("UNORDERED", "ORDERED") for t in lt]
        if not _fills(n):
            sc = next((_hex(f.get("color"), f.get("opacity", 1)) for f in n.get("strokes") or [] if f.get("type") == "SOLID" and f.get("visible", True) is not False), None)
            if sc: text.update(stroke_color=sc, stroke_width=round(float(n.get("strokeWeight") or 1), 1))
        self._add({"id": "n" + _safe(n["id"]), "figma_id": n["id"], "parent_id": parent, "type": "text",
                   "name": n.get("name", ""), "box": _box(n), "text": text})

    def _runs(self, n: dict, length: int) -> list[dict]:
        """Figma per-character overrides -> ranges with their own colour / weight / size."""
        ov, table = n.get("characterStyleOverrides") or [], n.get("styleOverrideTable") or {}
        runs, i = [], 0
        while i < min(len(ov), length):
            sid = ov[i]; j = i
            while j < min(len(ov), length) and ov[j] == sid: j += 1
            st = table.get(str(sid)) if sid else None
            if st:
                r = {"start": i, "end": j}
                c = next((_hex(f.get("color"), f.get("opacity", 1)) for f in st.get("fills") or [] if f.get("type") == "SOLID"), None)
                if c: r["color"] = c
                if st.get("fontWeight"): r["weight"] = max(100, min(900, int(round(float(st["fontWeight"]) / 100.0) * 100)))
                if st.get("fontSize"): r["size"] = float(st["fontSize"])
                if len(r) > 2: runs.append(r)
            i = j
        return runs

    def _button(self, n: dict, parent: str, t: dict):
        st = t.get("style") or {}
        color = next((_hex(f.get("color"), f.get("opacity", 1)) for f in _fills(t) if f.get("type") == "SOLID"), None)
        kids = [k for k in n.get("children") or [] if _visible(k)]
        bg, _ = self._split_background(n, kids)
        style = self._style(n, bg)
        link = self._link(n) or self._link(t)
        url = (st.get("hyperlink") or {}).get("url") if (st.get("hyperlink") or {}).get("type") == "URL" else None
        if not link and url and re.match(r"^(https?://|mailto:|#)", url): link = {"link_url": url}
        self._add({"id": "n" + _safe(n["id"]), "figma_id": n["id"], "parent_id": parent, "type": "button",
                   "name": n.get("name", ""), "box": _box(n), "style": style, **link,
                   "text": {"content": _case(str(t.get("characters") or n.get("name") or "Button"), st.get("textCase")),
                            "font_family": _font(st.get("fontFamily")), "font_size": float(st.get("fontSize") or 16) or 16,
                            "font_weight": max(100, min(900, int(round(float(st.get("fontWeight") or 400) / 100.0) * 100))),
                            "color": color, "align": "center"}})

    def _image_fill(self, n: dict, parent: str, ref: str):
        aid = self.fill_assets.setdefault(ref, "img-" + _safe(ref)[:40])
        self._add({"id": "n" + _safe(n["id"]), "figma_id": n["id"], "parent_id": parent, "type": "image",
                   "name": n.get("name", ""), "box": _box(n), "asset_ref": aid, "style": {"radius": _radius(n)}})

    def _rendered(self, n: dict, parent: str):
        if len(self.render_assets) >= self.max_renders:
            self._warn(n["id"], "too_many_graphics", f"Graphic '{n.get('name', '')}' skipped (limit {self.max_renders}).")
            return
        aid = self.render_assets.setdefault(n["id"], "gfx-" + _safe(n["id"]))
        self._add({"id": "n" + _safe(n["id"]), "figma_id": n["id"], "parent_id": parent, "type": "image",
                   "name": n.get("name", ""), "box": _box(n), "asset_ref": aid})

    def _child(self, n: dict, parent: str):
        t = n.get("type"); b = _box(n)
        if t == "TEXT": return self._text(n, parent)
        if t in CONTAINERS:
            texts = self._texts(n)
            if BUTTON_NAME.search(n.get("name") or "") and len(texts) == 1 and not any(_image_ref(k) for k in n.get("children") or []):
                return self._button(n, parent, texts[0])
            if n.get("_stack") and not n.get("_render_bg") and len(n["children"]) == 1 and n["children"][0].get("type") == "TEXT" and not _image_ref(n) \
                    and b["height"] <= 120 and b["width"] <= 600 and any(f.get("type") == "SOLID" for f in _fills(n)):
                return self._button(n, parent, n["children"][0])
            if _image_ref(n) and not n.get("children"):
                return self._rendered(n, parent) if _cropped(n) else self._image_fill(n, parent, _image_ref(n))
            if not n.get("_stack") and not n.get("_virtual") and self._all_shapes(n) and b["width"] <= 2400 and b["height"] <= 2400: return self._rendered(n, parent)
            return self._container(n, parent)
        if t == "LINE" and (b["height"] < 1 or b["width"] < 1):
            col = next((_hex(f.get("color"), f.get("opacity", 1)) for f in n.get("strokes") or []
                        if f.get("type") == "SOLID" and f.get("visible", True) is not False), None)
            if col:
                w = max(1.0, float(n.get("strokeWeight") or 1)); horiz = b["height"] < 1
                box = dict(b, y=b["y"] - w / 2, height=w) if horiz else dict(b, x=b["x"] - w / 2, width=w)
                self._add({"id": "n" + _safe(n["id"]), "figma_id": n["id"], "parent_id": parent, "type": "container",
                           "name": n.get("name", "Line"), "box": box, "style": {"fills": [{"kind": "solid", "color": col}]}})
                return
        if t in SHAPES:
            ref = _image_ref(n)
            if ref: return self._rendered(n, parent) if _cropped(n) else self._image_fill(n, parent, ref)
            if b["width"] < 1 and b["height"] < 1: return
            return self._rendered(n, parent)
        if t not in SILENT_SKIP:
            self._warn(n.get("id", ""), "unsupported_layer", f"Layer '{n.get('name', '')}' ({t}) is not supported and was skipped.")

    # ---------------------------------------------------------------- assets
    def _fetch_assets(self) -> tuple[list[dict], dict[str, bytes]]:
        assets: list[dict] = []; data: dict[str, bytes] = {}

        def put(aid: str, key: str, blob: bytes | None):
            kind = "png" if blob and blob.startswith(b"\x89PNG\r\n\x1a\n") else "jpg" if blob and blob.startswith(b"\xff\xd8\xff") else None
            if blob and not kind: self._warn(aid, "image_format", "Image is not PNG/JPG (e.g. GIF/WebP) and was left out.")
            assets.append({"id": aid, "kind": kind or "png", "storage_key": key})
            if kind: data[aid] = blob

        if self.fill_assets:
            urls = self.c.image_fills(self.key)
            for ref, aid in self.fill_assets.items():
                blob = None
                if urls.get(ref):
                    try: blob = self.c.download(urls[ref])
                    except FigmaError as e: self._warn(aid, "image_download_failed", str(e))
                put(aid, f"figma-fill:{ref}", blob)
        if self.render_assets:
            urls = self.c.render_nodes(self.key, list(self.render_assets))
            for fid, aid in self.render_assets.items():
                blob = None
                if urls.get(fid):
                    try: blob = self.c.download(urls[fid])
                    except FigmaError as e: self._warn(aid, "image_download_failed", str(e))
                put(aid, f"figma-render:{fid}", blob)
        return assets, data

    def _references(self, frame_ids: list[str]) -> list[bytes | None]:
        """Figma's own picture of each page, used only for side-by-side comparison (never exported)."""
        try: urls = self.c.render_nodes(self.key, frame_ids, scale=1)
        except FigmaError as e:
            self._warn("", "reference_unavailable", f"Couldn't get Figma's picture of the design for comparison: {e}")
            return [None] * len(frame_ids)
        out = []
        for fid in frame_ids:
            try: out.append(self.c.download(urls[fid]) if urls.get(fid) else None)
            except FigmaError: out.append(None)
        return out

    # ---------------------------------------------------------------- entry
    def run(self, node_id: str | None = None) -> ImportResult:
        frames, title = self._page_frames(node_id)
        self._paint: dict[str, int] = {}   # Figma's drawing order: later = on top

        def order(n):
            self._paint[n.get("id", "")] = len(self._paint)
            for k in n.get("children") or []: order(k)
        for fr in frames: order(fr)
        names: list[str] = []
        for fr in frames: self.page_ids[fr["id"]] = "pg-" + _safe(fr["id"])
        for fr in frames:
            pid = self.page_ids[fr["id"]]; names.append(fr.get("name") or pid)
            self.clip = _box(fr) if fr.get("clipsContent", True) is not False else None
            self._add({"id": pid, "figma_id": fr["id"], "type": "page", "name": fr.get("name") or pid, "box": _box(fr)})
            start = len(self.nodes)
            self._container(fr, pid, ir_type="section", ir_id="body-" + _safe(fr["id"]))
            if self.animate: self._typing(fr, start, "body-" + _safe(fr["id"]))
            self._corner_decor(start)
            self._centred_text(start)
            self._place_faint(start)
            self._forms(start)
            self._styles(fr, start, "body-" + _safe(fr["id"]))
        assets, data = self._fetch_assets()
        refs = self._references([fr["id"] for fr in frames])
        try:
            ir = DesignIR.model_validate({"project_id": self.key, "source_file_key": self.key, "fidelity": "structured",
                                          "nodes": self.nodes, "assets": assets})
        except ValueError as e:
            raise FigmaError(f"The design couldn't be converted: {str(e)[:300]}")
        return ImportResult(ir, data, self.warnings, title, names, refs)


def import_figma(url: str, token: str, client: FigmaClient | None = None) -> ImportResult:
    from .client import parse_figma_url
    key, node = parse_figma_url(url)
    return FigmaImporter(client or FigmaClient(token), key).run(node)
