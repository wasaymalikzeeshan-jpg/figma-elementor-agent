"""Draw .fig layers to PNG on the server, in place of Figma's render API (used for icons, vector art,
cropped/rotated pictures, outlined shapes, and the page picture for the accuracy overlay).

Everything comes from the file itself: shapes from the outlines Figma stores with each layer (fillGeometry /
strokeGeometry), text from the stored outline of every letter (so no fonts are needed), pictures from the
file's images folder. An SVG is built and rasterised by resvg.
"""
from __future__ import annotations

import base64
import math
import os
import struct

from .figtree import FigTree, _mat, _mul

MAX_PIXELS = 40_000_000   # one rendered picture (e.g. 1920 x 6897 page at 1x = 13 M)


def _path(blob: bytes) -> str:
    """Figma's path commands (1 moveTo, 2 lineTo, 3 quadTo, 4 cubicTo, 0 close; little-endian floats)."""
    out = []; i = 0; n = len(blob)
    need = {1: 2, 2: 2, 3: 4, 4: 6}
    while i < n:
        c = blob[i]; i += 1
        if c == 0:
            if out and out[-1] != "Z": out.append("Z")   # letter outlines start with a close; a path can't
            continue
        k = need.get(c)
        if k is None or i + 4 * k > n: break
        v = struct.unpack_from("<%df" % k, blob, i); i += 4 * k
        if any(math.isnan(x) or math.isinf(x) for x in v): break
        out.append({1: "M", 2: "L", 3: "Q", 4: "C"}[c] + " ".join(f"{x:.3f}" for x in v))
    return " ".join(out)


def _rgba(c: dict, op: float = 1.0) -> tuple[str, float]:
    r, g, b = (max(0, min(255, round(float(c.get(k, 0)) * 255))) for k in "rgb")
    return f"#{r:02x}{g:02x}{b:02x}", max(0.0, min(1.0, float(c.get("a", 1)) * op))


def _m(t: tuple) -> str:
    a, b, c, d, e, f = t
    return f"matrix({a:.6f} {d:.6f} {b:.6f} {e:.6f} {c:.4f} {f:.4f})"


def _inv(t: tuple) -> tuple:
    a, b, c, d, e, f = t
    det = a * e - b * d or 1e-9
    return (e / det, -b / det, (b * f - e * c) / det, -d / det, a / det, (d * c - a * f) / det)


class FigRenderer:
    def __init__(self, tree: FigTree, blobs: list, images: dict, image_dir: str | None = None):
        self.t = tree; self.blobs = blobs; self.images = images; self.image_dir = image_dir
        self._defs: list[str] = []; self._n = 0

    def _id(self, p: str) -> str:
        self._n += 1
        return f"{p}{self._n}"

    def _blob(self, i) -> bytes:
        try: return bytes((self.blobs[int(i)] or {}).get("bytes") or b"")
        except (IndexError, ValueError, TypeError): return b""

    # ------------------------------------------------------------------ paints
    def _paint(self, p: dict, w: float, h: float) -> tuple[str, float] | None:
        """(fill attribute, opacity) for one paint, in the layer's own pixel space."""
        if p.get("visible", True) is False: return None
        op = float(p.get("opacity", 1)); t = p.get("type") or "SOLID"
        if t == "SOLID":
            col, a = _rgba(p.get("color") or {}, op)
            return col, a
        if t.startswith("GRADIENT"):
            stops = "".join(f'<stop offset="{float(s.get("position", 0)):.4f}" stop-color="{_rgba(s.get("color") or {})[0]}" '
                            f'stop-opacity="{_rgba(s.get("color") or {})[1]:.4f}"/>' for s in p.get("stops") or [])
            g = self._id("g")
            # the paint transform maps the layer's unit square to gradient space; gradient space -> layer pixels:
            inv = _mul((w, 0, 0, 0, h, 0), _inv(_mat(p.get("transform"))))
            if t == "GRADIENT_LINEAR":
                self._defs.append(f'<linearGradient id="{g}" gradientUnits="userSpaceOnUse" x1="0" y1="0.5" x2="1" y2="0.5" '
                                  f'gradientTransform="{_m(inv)}">{stops}</linearGradient>')
            else:   # radial, angular, diamond: radial is the closest SVG has
                self._defs.append(f'<radialGradient id="{g}" gradientUnits="userSpaceOnUse" cx="0.5" cy="0.5" r="0.5" '
                                  f'gradientTransform="{_m(inv)}">{stops}</radialGradient>')
            return f"url(#{g})", op
        if t == "IMAGE":
            ref = ((p.get("image") or {}).get("hash") or b"").hex()
            data = self._href(ref)
            if not data: return None
            iw, ih = float(p.get("originalImageWidth") or 0), float(p.get("originalImageHeight") or 0)
            mode = p.get("imageScaleMode") or "FILL"
            if mode in ("STRETCH", "CROP"):
                # the paint transform maps the layer's unit square into the picture's unit square
                place = _mul((w, 0, 0, 0, h, 0), _inv(_mat(p.get("transform"))))
                img = f'<image width="1" height="1" preserveAspectRatio="none" transform="{_m(place)}" href="{data}"/>'
            elif mode == "TILE" and iw and ih:
                s = float(p.get("scale") or 1); pid = self._id("t")
                self._defs.append(f'<pattern id="{pid}" patternUnits="userSpaceOnUse" width="{iw * s:.3f}" height="{ih * s:.3f}">'
                                  f'<image width="{iw * s:.3f}" height="{ih * s:.3f}" href="{data}"/></pattern>')
                return f"url(#{pid})", op
            else:
                par = "xMidYMid slice" if mode == "FILL" else "xMidYMid meet"
                img = f'<image width="{w:.3f}" height="{h:.3f}" preserveAspectRatio="{par}" href="{data}"/>'
            pid = self._id("p")
            self._defs.append(f'<pattern id="{pid}" patternUnits="userSpaceOnUse" width="{w:.3f}" height="{h:.3f}">{img}</pattern>')
            return f"url(#{pid})", op
        return None

    def _href(self, ref: str) -> str:
        """A picture of the file: its name in the unpacked images folder, or (in memory) a data URI."""
        v = self.images.get(ref)
        if v is None: return ""
        if isinstance(v, str): return os.path.basename(v)   # a file in the images folder (resources_dir): <sha1>.<ext>
        return self._uri(v)

    @staticmethod
    def _uri(data: bytes) -> str:
        kind = "png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "jpeg" if data[:3] == b"\xff\xd8\xff" else \
               "gif" if data[:4] == b"GIF8" else "webp" if data[8:12] == b"WEBP" else "png"
        return f"data:image/{kind};base64," + base64.b64encode(data).decode()

    # ------------------------------------------------------------------ layers
    def _shape(self, n: dict, absm: tuple) -> str:
        w, h = float((n.get("size") or {}).get("x", 0)), float((n.get("size") or {}).get("y", 0))
        out = []
        if n.get("type") == "TEXT":
            out.append(self._text(n, w, h))
        else:
            for geo, paints in ((n.get("fillGeometry"), n.get("fillPaints")), (n.get("strokeGeometry"), n.get("strokePaints"))):
                if not geo or not paints: continue
                d = " ".join(p for p in (_path(self._blob(g.get("commandsBlob"))) for g in geo) if p)
                if not d: continue
                rule = "evenodd" if any(g.get("windingRule") in ("ODD", "EVENODD") for g in geo) else "nonzero"
                for p in paints:
                    if (pa := self._paint(p, w, h)) is None: continue
                    out.append(f'<path d="{d}" fill="{pa[0]}" fill-opacity="{pa[1]:.4f}" fill-rule="{rule}"/>')
        return "".join(out)

    def _text(self, n: dict, w: float, h: float) -> str:
        """Each letter is drawn from the outline Figma stored with the text: exact fonts, no font files needed."""
        dt = n.get("derivedTextData") or {}
        glyphs = dt.get("glyphs") or []
        if not glyphs: return ""
        td = n.get("textData") or {}
        ids = td.get("characterStyleIDs") or []
        table = {o.get("styleID"): o for o in td.get("styleOverrideTable") or []}
        by_style: dict[int, list[str]] = {}
        for g in glyphs:
            d = _path(self._blob(g.get("commandsBlob")))
            if not d: continue
            s = float(g.get("fontSize") or n.get("fontSize") or 12)
            pos = g.get("position") or {}
            ci = int(g.get("firstCharacter", 0))
            sid = ids[ci] if ci < len(ids) else 0
            sw_em = f' stroke-width="{float(n.get("strokeWeight") or 0) / s:.5f}"' if n.get("strokePaints") else ""   # px -> em
            by_style.setdefault(sid, []).append(
                f'<path transform="matrix({s:.4f} 0 0 {-s:.4f} {float(pos.get("x", 0)):.3f} {float(pos.get("y", 0)):.3f})"{sw_em} d="{d}"/>')
        out = []
        sw = float(n.get("strokeWeight") or 0)
        stroke = next((p for p in n.get("strokePaints") or [] if p.get("visible", True) is not False), None) if sw > 0 else None
        st = ""
        if stroke is not None and (sp := self._paint(stroke, w, h)) is not None:
            # outlined letters: the stroke follows each letter's outline (width given in px, letters drawn in em units)
            st = f' stroke="{sp[0]}" stroke-opacity="{sp[1]:.4f}" stroke-linejoin="round"'
        for sid, paths in by_style.items():
            paints = (table.get(sid) or {}).get("fillPaints") or n.get("fillPaints") or []
            p = next((p for p in paints if p.get("visible", True) is not False), None)
            pa = self._paint(p, w, h) if p is not None else None
            if pa is None and not st: continue
            fill = f'fill="{pa[0]}" fill-opacity="{pa[1]:.4f}"' if pa else 'fill="none"'
            out.append(f'<g {fill}{st}>{"".join(paths)}</g>')
        return "".join(out)

    def _filter(self, n: dict) -> str:
        parts = []
        for e in n.get("effects") or []:
            if e.get("visible", True) is False: continue
            t = e.get("type"); r = float(e.get("radius", 0))
            if t == "DROP_SHADOW":
                col, a = _rgba(e.get("color") or {})
                off = e.get("offset") or {}
                parts.append(f'<feDropShadow dx="{float(off.get("x", 0)):.2f}" dy="{float(off.get("y", 0)):.2f}" '
                             f'stdDeviation="{r / 2:.2f}" flood-color="{col}" flood-opacity="{a:.3f}"/>')
            elif t == "FOREGROUND_BLUR" and r > 0:
                parts.append(f'<feGaussianBlur stdDeviation="{r / 2:.2f}"/>')
        if not parts: return ""
        fid = self._id("f")
        self._defs.append(f'<filter id="{fid}" x="-50%" y="-50%" width="200%" height="200%" color-interpolation-filters="sRGB">'
                          + "".join(parts) + "</filter>")
        return f' filter="url(#{fid})"'

    def _layer(self, rid: str, skip_text: bool = False) -> str:
        info = self.t.geometry(rid)
        if info is None: return ""
        n, absm = info["node"], info["abs"]
        if n.get("visible", True) is False: return ""
        if skip_text and n.get("type") == "TEXT": return ""
        op = float(n.get("opacity", 1))
        if op <= 0.001: return ""
        body = self._shape(n, absm)
        kids = [k for k in self.t.children_ids(rid)]
        inner = []; clip_next = None
        for k in kids:
            kn = (self.t.geometry(k) or {}).get("node") or {}
            if kn.get("mask"):   # a mask layer clips the layers above it in the same parent
                cid = self._id("m"); km = self.t.geometry(k)["abs"]
                self._defs.append(f'<clipPath id="{cid}"><g transform="{_m(km)}">{self._mask_shape(kn)}</g></clipPath>')
                clip_next = cid; continue
            s = self._layer(k, skip_text)
            if s: inner.append(f'<g clip-path="url(#{clip_next})">{s}</g>' if clip_next else s)
        kids_svg = "".join(inner)
        if kids_svg and n.get("type") in ("FRAME", "INSTANCE", "SYMBOL") and not n.get("frameMaskDisabled") and not n.get("resizeToFit"):
            w, h = float((n.get("size") or {}).get("x", 0)), float((n.get("size") or {}).get("y", 0))
            cid = self._id("c")
            rad = float(n.get("cornerRadius") or 0)
            self._defs.append(f'<clipPath id="{cid}"><rect transform="{_m(absm)}" width="{w:.3f}" height="{h:.3f}" rx="{rad:.2f}"/></clipPath>')
            kids_svg = f'<g clip-path="url(#{cid})">{kids_svg}</g>'
        own = f'<g transform="{_m(absm)}">{body}</g>' if body else ""
        if not own and not kids_svg: return ""
        flt = self._filter(n)
        return f'<g opacity="{op:.4f}"{flt}>{own}{kids_svg}</g>'

    def _mask_shape(self, n: dict) -> str:
        geo = n.get("fillGeometry") or []
        d = " ".join(p for p in (_path(self._blob(g.get("commandsBlob"))) for g in geo) if p)
        if d: return f'<path d="{d}"/>'
        w, h = float((n.get("size") or {}).get("x", 0)), float((n.get("size") or {}).get("y", 0))
        return f'<rect width="{w:.3f}" height="{h:.3f}"/>'

    # ------------------------------------------------------------------ entry
    def svg(self, rid: str, skip_text: bool = False) -> tuple[str, float, float] | None:
        info = self.t.geometry(rid)
        if info is None: return None
        n, absm = info["node"], info["abs"]
        w, h = float((n.get("size") or {}).get("x", 0)), float((n.get("size") or {}).get("y", 0))
        xs = [absm[0] * x + absm[1] * y + absm[2] for x, y in ((0, 0), (w, 0), (0, h), (w, h))]
        ys = [absm[3] * x + absm[4] * y + absm[5] for x, y in ((0, 0), (w, 0), (0, h), (w, h))]
        x0, y0, bw, bh = min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
        if bw < 0.5 or bh < 0.5: return None
        self._defs = []
        body = self._layer(rid, skip_text)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{bw:.3f}" height="{bh:.3f}" viewBox="{x0:.3f} {y0:.3f} {bw:.3f} {bh:.3f}">'
               f'<defs>{"".join(self._defs)}</defs>{body}</svg>')
        return svg, bw, bh

    def png(self, rid: str, scale: float = 2.0) -> bytes | None:
        import resvg_py
        made = self.svg(rid)
        if made is None: return None
        svg, bw, bh = made
        scale = min(scale, math.sqrt(MAX_PIXELS / max(1.0, bw * bh)))
        out = resvg_py.svg_to_bytes(svg_string=svg, width=max(1, round(bw * scale)), height=max(1, round(bh * scale)),
                                    skip_system_fonts=True, resources_dir=self.image_dir)
        return bytes(out)

