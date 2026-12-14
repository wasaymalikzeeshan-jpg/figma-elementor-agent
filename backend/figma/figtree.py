"""Turn a decoded .fig document into the same JSON the Figma REST API returns for /v1/files, so the
existing importer converts an uploaded .fig exactly as it converts a Figma link.

What the REST API gives for free is rebuilt here:
- the tree (the .fig keeps a flat list with parent references and sort keys),
- absolute boxes (the .fig keeps each layer's transform relative to its parent),
- component copies (INSTANCE): their layers are copied from the component, then the copy's own changes
  (symbolOverrides) and Figma's computed sizes/positions for this copy (derivedSymbolData) are applied,
- groups (stored as frames marked resizeToFit), paints, strokes, effects, auto layout, text styles.
"""
from __future__ import annotations

import math
import re

WEIGHTS = [("thin", 100), ("hairline", 100), ("extralight", 200), ("ultralight", 200), ("light", 300),
           ("medium", 500), ("semibold", 600), ("demibold", 600), ("extrabold", 800), ("ultrabold", 800),
           ("bold", 700), ("black", 900), ("heavy", 900)]
MAX_DEPTH = 60   # component copies nested inside component copies
SKIP = {"guidPath", "guid", "parentIndex", "overrideKey", "phase", "symbolData"}
DERIVED = {"size", "transform", "fillGeometry", "strokeGeometry", "derivedTextData", "visible"}


def gid(g: dict | None) -> str:
    return f"{g.get('sessionID', 0)}:{g.get('localID', 0)}" if isinstance(g, dict) else ""


def _hex(h) -> str:
    return h.hex() if isinstance(h, (bytes, bytearray)) else ""


def _weight(style: str) -> int:
    s = re.sub(r"[\s_-]", "", (style or "").lower())
    for k, w in WEIGHTS:
        if k in s: return w
    return 400


def _mat(t: dict | None) -> tuple:
    t = t or {}
    return (float(t.get("m00", 1)), float(t.get("m01", 0)), float(t.get("m02", 0)),
            float(t.get("m10", 0)), float(t.get("m11", 1)), float(t.get("m12", 0)))


def _mul(a: tuple, b: tuple) -> tuple:
    """a then b in Figma's 2x3 affine form: result = a * b."""
    a00, a01, a02, a10, a11, a12 = a; b00, b01, b02, b10, b11, b12 = b
    return (a00 * b00 + a01 * b10, a00 * b01 + a01 * b11, a00 * b02 + a01 * b12 + a02,
            a10 * b00 + a11 * b10, a10 * b01 + a11 * b11, a10 * b02 + a11 * b12 + a12)


def _color(c: dict | None) -> dict:
    c = c or {}
    return {"r": float(c.get("r", 0)), "g": float(c.get("g", 0)), "b": float(c.get("b", 0)), "a": float(c.get("a", 1))}


def _paint(p: dict) -> dict | None:
    t = p.get("type") or "SOLID"
    out = {"type": t, "visible": p.get("visible", True) is not False, "opacity": float(p.get("opacity", 1)),
           "blendMode": p.get("blendMode") or "NORMAL"}
    if t == "SOLID":
        out["color"] = _color(p.get("color"))
    elif t.startswith("GRADIENT"):
        out["gradientStops"] = [{"color": _color(s.get("color")), "position": float(s.get("position", 0))} for s in p.get("stops") or []]
        # handles: Figma's paint transform maps the layer's unit square to gradient space; invert it
        a, b, c, d, e, f = _mat(p.get("transform"))
        det = a * e - b * d or 1e-9
        inv = lambda x, y: ((e * (x - c) - b * (y - f)) / det, (-d * (x - c) + a * (y - f)) / det)
        out["gradientHandlePositions"] = [dict(zip("xy", inv(*pt))) for pt in ((0, 0.5), (1, 0.5), (0, 1))]
    elif t == "IMAGE":
        ref = _hex((p.get("image") or {}).get("hash"))
        if not ref: return None
        out["imageRef"] = ref
        mode = p.get("imageScaleMode") or "FILL"
        out["scaleMode"] = {"CROP": "STRETCH", "STRETCH": "STRETCH"}.get(mode, mode)
        a, b, c, d, e, f = _mat(p.get("transform"))
        out["imageTransform"] = [[a, b, c], [d, e, f]]
        if p.get("rotation"): out["rotation"] = float(p["rotation"])
    else:
        return None   # video, pattern, emoji fills: not used by the converter
    return out


def _paints(ps) -> list[dict]:
    return [x for x in (_paint(p) for p in ps or [] if isinstance(p, dict)) if x]


def _effects(es) -> list[dict]:
    out = []
    for e in es or []:
        t = {"FOREGROUND_BLUR": "LAYER_BLUR"}.get(e.get("type"), e.get("type"))
        x = {"type": t, "visible": e.get("visible", True) is not False, "radius": float(e.get("radius", 0))}
        if t in ("DROP_SHADOW", "INNER_SHADOW"):
            x.update(color=_color(e.get("color")), offset={"x": float((e.get("offset") or {}).get("x", 0)),
                                                           "y": float((e.get("offset") or {}).get("y", 0))},
                     spread=float(e.get("spread", 0)), blendMode=e.get("blendMode") or "NORMAL")
        out.append(x)
    return out


def _line_px(lh: dict | None, size: float, font_lh: float | None = None) -> float | None:
    if not isinstance(lh, dict): return None
    v, u = float(lh.get("value", 0)), lh.get("units")
    if u == "PIXELS": return v
    # PERCENT is "% of the font's own line height" (100% = Figma's "Auto"), measured by Figma when it laid out the text
    if u == "PERCENT": return v / 100 * size * (font_lh or 1.0) if v else None
    if u == "RAW": return v * size if v else None
    return None


def _spacing(ls: dict | None, size: float) -> float:
    if not isinstance(ls, dict): return 0.0
    v = float(ls.get("value", 0))
    return v / 100 * size if ls.get("units") == "PERCENT" else v


CASE = {"UPPER": "UPPER", "LOWER": "LOWER", "TITLE": "TITLE", "SMALL_CAPS": "SMALL_CAPS", "SMALL_CAPS_FORCED": "SMALL_CAPS_FORCED"}


def _style(n: dict) -> dict:
    fn = n.get("fontName") or {}
    size = float(n.get("fontSize", 12))
    st = {"fontFamily": fn.get("family", ""), "fontPostScriptName": fn.get("postscript", ""), "fontStyle": fn.get("style", ""),
          "fontWeight": _weight(fn.get("style", "")), "italic": "italic" in (fn.get("style", "").lower()),
          "fontSize": size, "letterSpacing": _spacing(n.get("letterSpacing"), size),
          "textAlignHorizontal": n.get("textAlignHorizontal") or "LEFT", "textAlignVertical": n.get("textAlignVertical") or "TOP",
          }
    if n.get("textAutoResize") in ("WIDTH_AND_HEIGHT", "HEIGHT", "TRUNCATE"): st["textAutoResize"] = n["textAutoResize"]
    fm = ((n.get("derivedTextData") or {}).get("fontMetaData") or [{}])
    flh = next((float(f["fontLineHeight"]) for f in fm if isinstance(f, dict) and f.get("fontLineHeight")), None)
    lh = _line_px(n.get("lineHeight"), size, flh)
    if lh: st["lineHeightPx"] = lh; st["lineHeightUnit"] = "PIXELS"
    if n.get("textCase") in CASE: st["textCase"] = CASE[n["textCase"]]
    if n.get("textDecoration") in ("UNDERLINE", "STRIKETHROUGH"): st["textDecoration"] = n["textDecoration"]
    h = n.get("hyperlink")
    if isinstance(h, dict) and h.get("url"): st["hyperlink"] = {"type": "URL", "url": h["url"]}
    return st


def _run_style(o: dict, base: dict) -> dict:
    """One entry of the text's styleOverrideTable, as the REST API writes it (only what differs)."""
    s = {}
    size = float(o.get("fontSize", base.get("fontSize", 12)))
    if "fontName" in o:
        fn = o["fontName"] or {}
        s.update(fontFamily=fn.get("family", ""), fontWeight=_weight(fn.get("style", "")), fontStyle=fn.get("style", ""),
                 italic="italic" in fn.get("style", "").lower())
    if "fontSize" in o: s["fontSize"] = size
    if "lineHeight" in o and (lh := _line_px(o["lineHeight"], size)): s["lineHeightPx"] = lh
    if "letterSpacing" in o: s["letterSpacing"] = _spacing(o["letterSpacing"], size)
    if "textCase" in o and o["textCase"] in CASE: s["textCase"] = CASE[o["textCase"]]
    if "textDecoration" in o: s["textDecoration"] = o["textDecoration"]
    if "fillPaints" in o: s["fills"] = _paints(o["fillPaints"])
    h = o.get("hyperlink")
    if isinstance(h, dict) and h.get("url"): s["hyperlink"] = {"type": "URL", "url": h["url"]}
    return s


LIST = {"ORDERED_LIST": "ORDERED", "UNORDERED_LIST": "UNORDERED"}
ALIGN = {"MIN": "MIN", "CENTER": "CENTER", "MAX": "MAX", "SPACE_EVENLY": "SPACE_BETWEEN", "SPACE_BETWEEN": "SPACE_BETWEEN",
         "BASELINE": "BASELINE", "STRETCH": "MIN"}


class FigTree:
    def __init__(self, message: dict):
        self.blobs = message.get("blobs") or []
        self._raw: dict[str, dict] = {}   # REST id -> the .fig layer (after copy changes) + its absolute transform
        live = [n for n in message.get("nodeChanges") or [] if n.get("phase") != "REMOVED" and n.get("guid")]
        self.by = {gid(n["guid"]): n for n in live}
        self.kids: dict[str, list[dict]] = {}
        for n in live:
            p = gid((n.get("parentIndex") or {}).get("guid"))
            if p: self.kids.setdefault(p, []).append(n)
        for v in self.kids.values(): v.sort(key=lambda n: (n.get("parentIndex") or {}).get("position", ""))
        # shared styles (colours, effects): a layer may point at one by id, or by key for library styles
        self.styles = {}
        for n in live:
            if n.get("styleType"):
                self.styles[gid(n["guid"])] = n
                if n.get("key"): self.styles["key:" + str(n["key"])] = n

    # ------------------------------------------------------------ public
    def document(self) -> dict:
        root = self.by.get("0:0") or next(iter(self.by.values()))
        pages = [self._node(c, (1, 0, 0, 0, 1, 0), [], None, 0) for c in self.kids.get(gid(root["guid"]), [])
                 if c.get("type") == "CANVAS" and not c.get("internalOnly") and c.get("name") != "Internal Only Canvas"]
        return {"id": "0:0", "name": "Document", "type": "DOCUMENT", "children": [p for p in pages if p]}

    def geometry(self, nid: str) -> dict | None:
        """The raw .fig layer behind a REST id (for drawing it locally)."""
        return self._raw.get(nid)

    def children_ids(self, nid: str) -> list[str]:
        return (self._raw.get(nid) or {}).get("kids", [])

    # ------------------------------------------------------------ build
    def _node(self, n: dict, parent_abs: tuple, path: list, inst: "dict | None", depth: int, rid: str | None = None) -> dict | None:
        if depth > MAX_DEPTH: return None
        if inst is not None:   # inside a component copy: apply the copy's changes for this layer
            n = self._apply(n, inst, path)
        n = self._styled(n)
        t = n.get("type")
        rid = rid or gid(n["guid"])
        local = _mat(n.get("transform"))
        absm = _mul(parent_abs, local) if t not in ("CANVAS", "DOCUMENT") else (1, 0, 0, 0, 1, 0)
        w, h = float((n.get("size") or {}).get("x", 0)), float((n.get("size") or {}).get("y", 0))
        out: dict = {"id": rid, "name": n.get("name", ""), "type": self._type(n), "visible": n.get("visible", True) is not False}
        if t not in ("CANVAS", "DOCUMENT"):
            xs = [absm[0] * x + absm[1] * y + absm[2] for x, y in ((0, 0), (w, 0), (0, h), (w, h))]
            ys = [absm[3] * x + absm[4] * y + absm[5] for x, y in ((0, 0), (w, 0), (0, h), (w, h))]
            bb = {"x": min(xs), "y": min(ys), "width": max(xs) - min(xs), "height": max(ys) - min(ys)}
            out["absoluteBoundingBox"] = bb
            out["absoluteRenderBounds"] = dict(bb)
            rot = math.atan2(local[3], local[0]) if (abs(local[3]) > 1e-6 or local[0] < 0) else 0
            if rot: out["rotation"] = rot
            out["relativeTransform"] = [[local[0], local[1], local[2]], [local[3], local[4], local[5]]]
            out["size"] = {"x": w, "y": h}
            self._common(n, out)
        else:
            out["backgroundColor"] = _color((n.get("backgroundColor") or {}))
        self._raw[rid] = {"node": n, "abs": absm}
        kids_src: list[dict] = []; sub_inst = inst; sub_path = path
        if t == "INSTANCE":
            sym = self.by.get(gid((n.get("symbolData") or {}).get("symbolID")))
            if n.get("overriddenSymbolID"): sym = self.by.get(gid(n["overriddenSymbolID"])) or sym
            if sym is not None:
                kids_src = self.kids.get(gid(sym["guid"]), [])
                own = {"overrides": (n.get("symbolData") or {}).get("symbolOverrides") or [],
                       "derived": n.get("derivedSymbolData") or [], "outer": inst, "base": path}
                sub_inst = own; sub_path = []
                out["componentId"] = gid(sym["guid"])
        else:
            kids_src = self.kids.get(gid(n["guid"]), [])
        kids = []
        for c in kids_src:
            key = gid(c.get("overrideKey") or c["guid"])
            cp = sub_path + [key] if sub_inst is not None else sub_path
            # layers inside a component copy get Figma's ids: "I<copy id>;<the layer's override key>"
            cid = f"I{rid};{key}" if t == "INSTANCE" else (f"{rid.rsplit(';', 1)[0]};{key}" if rid.startswith("I") else None)
            k = self._node(c, absm, cp, sub_inst, depth + 1, cid)
            if k is not None: kids.append(k)
        self._raw[rid]["kids"] = [k["id"] for k in kids]
        if t == "BOOLEAN_OPERATION": self._raw[rid]["kids"] = []   # its own outline already is the combined shape
        if kids or t in ("FRAME", "GROUP", "INSTANCE", "SYMBOL", "CANVAS", "BOOLEAN_OPERATION", "SECTION"): out["children"] = kids
        return out

    def _apply(self, n: dict, inst: dict, path: list) -> dict:
        """The copy's own changes for the layer at `path` (override keys from the innermost copy down), then the
        changes of every copy around it; the outermost copy's changes are applied last, so they win."""
        n = dict(n); rel = list(path)
        while inst is not None:
            for src, keep in ((inst["overrides"], None), (inst["derived"], DERIVED)):
                for o in src:
                    if [gid(g) for g in (o.get("guidPath") or {}).get("guids") or []] == rel:
                        n.update({k: v for k, v in o.items() if k not in SKIP and (keep is None or k in keep)})
            rel = inst["base"] + rel; inst = inst["outer"]
        return n

    def _style_node(self, ref) -> dict | None:
        if not isinstance(ref, dict): return None
        g = ref.get("guid")
        if isinstance(g, dict) and g.get("sessionID") != 0xFFFFFFFF:   # all-ones = detached from the style
            if (st := self.styles.get(gid(g))) is not None: return st
        a = ref.get("assetRef")
        if isinstance(a, dict) and a.get("key"): return self.styles.get("key:" + str(a["key"]))
        return None

    def _styled(self, n: dict) -> dict:
        """Colours and effects that come from a shared style take the style's current values."""
        changes = {}
        if (st := self._style_node(n.get("styleIdForFill"))) is not None and st.get("fillPaints") is not None:
            changes["fillPaints"] = st["fillPaints"]
        if (st := self._style_node(n.get("styleIdForStrokeFill"))) is not None and st.get("fillPaints") is not None:
            changes["strokePaints"] = st["fillPaints"]
        if (st := self._style_node(n.get("styleIdForEffect"))) is not None and st.get("effects") is not None:
            changes["effects"] = st["effects"]
        return {**n, **changes} if changes else n

    def _type(self, n: dict) -> str:
        t = n.get("type") or "FRAME"
        if t == "FRAME" and n.get("resizeToFit") and not n.get("stackMode") in ("HORIZONTAL", "VERTICAL"): return "GROUP"
        return {"ROUNDED_RECTANGLE": "RECTANGLE", "SYMBOL": "COMPONENT", "BOOLEAN_OPERATION": "BOOLEAN_OPERATION",
                "STAR": "STAR", "BRUSH": "VECTOR"}.get(t, t)

    def _common(self, n: dict, out: dict):
        t = n.get("type")
        out["opacity"] = float(n.get("opacity", 1))
        out["blendMode"] = n.get("blendMode") or "PASS_THROUGH"
        out["fills"] = _paints(n.get("fillPaints"))
        out["strokes"] = _paints(n.get("strokePaints"))
        out["strokeWeight"] = float(n.get("strokeWeight", 0)) if out["strokes"] else 0.0
        out["strokeAlign"] = n.get("strokeAlign") or "INSIDE"
        if n.get("dashPattern"): out["strokeDashes"] = [float(x) for x in n["dashPattern"]]
        if n.get("effects"): out["effects"] = _effects(n["effects"])
        else: out["effects"] = []
        if n.get("cornerRadius"): out["cornerRadius"] = float(n["cornerRadius"])
        radii = [n.get(k) for k in ("rectangleTopLeftCornerRadius", "rectangleTopRightCornerRadius",
                                     "rectangleBottomRightCornerRadius", "rectangleBottomLeftCornerRadius")]
        if any(r is not None for r in radii) and len({float(r or 0) for r in radii}) > 1:
            out["rectangleCornerRadii"] = [float(r or 0) for r in radii]
        if t in ("FRAME", "INSTANCE", "SYMBOL"):
            out["clipsContent"] = not n.get("frameMaskDisabled", False) and not (t == "FRAME" and n.get("resizeToFit"))
            mode = n.get("stackMode")
            if mode in ("HORIZONTAL", "VERTICAL"):
                out["layoutMode"] = mode
                out["itemSpacing"] = float(n.get("stackSpacing", 0))
                ph = float(n.get("stackHorizontalPadding", n.get("stackPadding", 0)))
                pv = float(n.get("stackVerticalPadding", n.get("stackPadding", 0)))
                out.update(paddingLeft=ph, paddingTop=pv, paddingRight=float(n.get("stackPaddingRight", ph)),
                           paddingBottom=float(n.get("stackPaddingBottom", pv)))
                out["primaryAxisAlignItems"] = ALIGN.get(n.get("stackPrimaryAlignItems"), "MIN")
                out["counterAxisAlignItems"] = ALIGN.get(n.get("stackCounterAlignItems"), "MIN")
                out["layoutWrap"] = "WRAP" if n.get("stackWrap") == "WRAP" else "NO_WRAP"
            else:
                out["layoutMode"] = "NONE"
        if n.get("stackPositioning") == "ABSOLUTE": out["layoutPositioning"] = "ABSOLUTE"
        if n.get("stackChildPrimaryGrow"): out["layoutGrow"] = float(n["stackChildPrimaryGrow"])
        if n.get("stackChildAlignSelf") == "STRETCH": out["layoutAlign"] = "STRETCH"
        ints = []
        for it in n.get("prototypeInteractions") or []:
            acts = []
            for a in it.get("actions") or []:
                dest = gid(a.get("transitionNodeID"))
                if dest: acts.append({"type": "NODE", "destinationId": dest, "navigation": a.get("navigationType") or "NAVIGATE"})
                elif a.get("connectionURL"): acts.append({"type": "URL", "url": a["connectionURL"]})
            if acts: ints.append({"trigger": {"type": (it.get("event") or {}).get("interactionType") or "ON_CLICK"}, "actions": acts})
        if ints: out["interactions"] = ints
        if t == "TEXT":
            td = n.get("textData") or {}
            out["characters"] = td.get("characters", "")
            out["style"] = _style(n)
            ids = td.get("characterStyleIDs") or []
            if ids and any(ids):
                out["characterStyleOverrides"] = list(ids)
                out["styleOverrideTable"] = {str(o.get("styleID")): _run_style(o, out["style"])
                                             for o in td.get("styleOverrideTable") or [] if o.get("styleID")}
            lines = td.get("lines") or []
            if lines:
                out["lineTypes"] = [LIST.get(ln.get("lineType"), "NONE") for ln in lines]
                out["lineIndentations"] = [int(ln.get("indentationLevel", 0)) for ln in lines]
