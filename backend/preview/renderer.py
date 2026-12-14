"""Preview renderer: interprets the Elementor-compatible element tree directly.

Consumes the SAME JSON the export package ships, so preview and export cannot drift.
Every value from the document is validated/escaped before it reaches HTML or CSS.
"""
from __future__ import annotations
import html, math, re
from html.parser import HTMLParser

from ..design_ir.schema import Embed
from ..elementor import embeds

BREAKPOINTS = [("", None), ("tablet", 1024), ("mobile", 767)]
_HEX = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
_FONT = re.compile(r"^[A-Za-z0-9 _\-]{1,64}$")
_ID = re.compile(r"^[0-9a-f]{7}$")
_ALIGN = {"left", "center", "right", "justify"}
_JUSTIFY = {"flex-start", "center", "flex-end", "space-between"}
_ALIGN_ITEMS = {"flex-start", "center", "flex-end", "stretch"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SYSTEM_FONTS = {"arial", "helvetica", "verdana", "georgia", "times new roman", "tahoma", "trebuchet ms", "courier new", "sans-serif", "serif"}
_TAGS = {"p", "br", "strong", "b", "em", "i", "u", "span", "ul", "ol", "li", "a"} | _HEADINGS


def _n(v) -> float | None:
    try: f = float(v)
    except (TypeError, ValueError): return None
    return f if math.isfinite(f) and -100000 <= f <= 100000 else None


def _px(d) -> str | None:
    f = _n(d.get("size")) if isinstance(d, dict) else None
    return None if f is None else f"{f:g}px"


_CLAMP = re.compile(r"clamp\(\d{1,3}(\.\d+)?px, (\d{1,2}(\.\d+)?vw|calc\(min\(100vw - \d{1,3}px, \d{1,4}(\.\d+)?px\) \* \d(\.\d{1,6})?\)), \d{1,3}(\.\d+)?px\)")


_CALC = re.compile(r"calc\(min\(100vw - \d{1,3}px, \d{1,4}(\.\d)?px\) \* \d{1,2}(\.\d{1,4})?\)")
_CAP = re.compile(r"min\(100%, \d{1,4}(\.\d)?px\)|calc\(100% \+ \d{1,3}px\)")


def _calc(d) -> str | None:
    """The generator's own phone height rule calc((100vw - Npx) * r); nothing else passes."""
    if isinstance(d, dict) and d.get("unit") == "custom" and _CALC.fullmatch(str(d.get("size", ""))): return str(d["size"])
    return None


def _grad(s: dict, prefix: str) -> str | None:
    """The generator's two-colour linear gradient (background or overlay); only checked colours and numbers pass."""
    if s.get(prefix + "_background") != "gradient": return None
    a, b = str(s.get(prefix + "_color", "")), str(s.get(prefix + "_color_b", ""))
    num = lambda k, dflt: _n((s.get(prefix + k) or {}).get("size")) if isinstance(s.get(prefix + k), dict) else dflt
    ang, sa, sb = num("_gradient_angle", 180), num("_color_stop", 0), num("_color_b_stop", 100)
    if not (_HEX.match(a) and _HEX.match(b)) or None in (ang, sa, sb): return None
    return f"linear-gradient({ang:g}deg,{a} {sa:g}%,{b} {sb:g}%)"


def _vw(d) -> str | None:
    """The generator's own height that scales with the screen, e.g. 4.8958vw; nothing else passes."""
    if isinstance(d, dict) and d.get("unit") == "custom" and re.fullmatch(r"\d{1,2}(\.\d{1,4})?vw", str(d.get("size", ""))): return str(d["size"])
    return None


def _cap(d) -> str | None:
    """The generator's own width cap min(100%, Npx); nothing else passes."""
    if isinstance(d, dict) and d.get("unit") == "custom" and _CAP.fullmatch(str(d.get("size", ""))): return str(d["size"])
    return None


def _fs(d) -> str | None:
    """Font size: px, or the generator's fluid clamp(px, vw, px) custom value (validated, nothing else passes)."""
    if isinstance(d, dict) and d.get("unit") == "custom":
        v = str(d.get("size", "")); return v if _CLAMP.fullmatch(v) else None
    return _px(d)


def _lh(d) -> str | None:
    if isinstance(d, dict) and d.get("unit") == "em":
        f = _n(d.get("size")); return f"{f:g}em" if f is not None and 0 < f < 10 else None
    return _px(d)


def _unit(d) -> str:
    return "%" if isinstance(d, dict) and d.get("unit") == "%" else "px"


def _len(d) -> str | None:
    """{"unit": "px"|"%", "size": n} -> "npx" / "n%"."""
    f = _n(d.get("size")) if isinstance(d, dict) else None
    return None if f is None else f"{f:g}{_unit(d)}"


def _sides(d) -> str | None:
    if not isinstance(d, dict): return None
    vals = [_n(d.get(k, 0)) for k in ("top", "right", "bottom", "left")]
    u = _unit(d)
    return None if None in vals else " ".join(f"{v:g}{u}" for v in vals)


def _safe_href(u: str, internal: dict[str, str]) -> str:
    if u in internal: return internal[u]
    if u.startswith("#") or re.match(r"^(https?://|mailto:)", u): return u
    return ""


def _safe_style(style: str) -> str:
    """Only colour / weight / size declarations with strictly checked values survive."""
    keep = []
    for decl in style.split(";"):
        k, _, v = decl.partition(":"); k, v = k.strip().lower(), v.strip()
        if k == "color" and _HEX.match(v): keep.append(f"color:{v}")
        elif k == "font-weight" and re.fullmatch(r"[1-9]00", v): keep.append(f"font-weight:{v}")
        elif k == "font-size" and re.fullmatch(r"\d{1,3}(\.\d+)?px|\d(\.\d{1,3})?em", v): keep.append(f"font-size:{v}")
    return ";".join(keep)


class _Sanitizer(HTMLParser):
    def __init__(self, internal):
        super().__init__(convert_charrefs=True); self.out: list[str] = []; self.internal = internal; self.open: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in _TAGS: return
        if tag == "span":
            a = dict(attrs); st = _safe_style(a.get("style") or "")
            if a.get("class") == "f2e-type":   # the converter's typing phrase: only a checked letter count passes
                n = re.search(r"--n:(\d{1,3})(;|$)", a.get("style") or "")
                st = ";".join(x for x in (st, f"--n:{n.group(1)}" if n else "") if x)
                self.out.append(f'<span class="f2e-type" style="{st}">'); self.open.append(tag); return
            self.out.append(f'<span style="{st}">' if st else "<span>"); self.open.append(tag); return
        if tag == "a":
            href = _safe_href(dict(attrs).get("href") or "", self.internal)
            self.out.append(f'<a href="{html.escape(href, quote=True)}" rel="noopener noreferrer">' if href else "<a>")
        else: self.out.append(f"<{tag}>")
        if tag != "br": self.open.append(tag)

    def handle_endtag(self, tag):
        if tag in self.open:
            while self.open:
                t = self.open.pop(); self.out.append(f"</{t}>")
                if t == tag: break

    def handle_data(self, data): self.out.append(html.escape(data))

    def result(self) -> str:
        self.close()
        while self.open: self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out)


class PreviewRenderer:
    def __init__(self, internal_links: dict[str, str], asset_base: str):
        self.internal = internal_links
        self.asset_base = asset_base
        self.issues: list[str] = []
        self.css: dict[str, list[str]] = {}

    def _clean_html(self, s) -> str:
        p = _Sanitizer(self.internal); p.feed(s if isinstance(s, str) else ""); return p.result()

    def _backdrop(self, s: dict, sfx: str) -> list[str]:
        """Breakpoint background: its own picture (contain) and/or the faded overlay."""
        img = s.get("background_image" + sfx) if isinstance(s.get("background_image" + sfx), dict) else None
        opd = s.get("background_overlay_opacity" + sfx)
        if not img and not isinstance(opd, dict): return []
        src = self._asset_src(str((img or s.get("background_image") or {}).get("url", ""))) if (img or isinstance(s.get("background_image"), dict)) else None
        ov = str(s.get("background_overlay_color", "")); op = _n(opd.get("size")) if isinstance(opd, dict) else None
        layer = f"linear-gradient({ov}{round(op * 255):02X},{ov}{round(op * 255):02X})" if _HEX.match(ov) and len(ov) == 7 and op is not None and 0 <= op <= 1 else ""
        size = "contain" if s.get("background_size" + sfx) == "contain" else "cover"
        if src: return [f'background-image:{layer + "," if layer else ""}url("{src}")', f"background-size:100% 100%,{size}" if layer else f"background-size:{size}",
                        "background-position:center", "background-repeat:no-repeat"]
        return [f"background-image:{layer}"] if layer else []

    def _asset_src(self, url: str) -> str:
        if url.startswith(self.asset_base):
            name = url[len(self.asset_base):]
            if re.fullmatch(r"[A-Za-z0-9_.\-]+", name): return "assets/" + name
        return ""

    def _hide_desktop(self, cls: str, s: dict):
        """Elementor's 'hide on desktop' (screens wider than the tablet breakpoint)."""
        if s.get("hide_desktop") == "hidden-desktop": self.css.setdefault("desktop", []).append(f".{cls}{{display:none!important}}")

    def _rule(self, bp: str, cls: str, decls: list[str]):
        if decls: self.css.setdefault(bp, []).append(f".{cls}{{{';'.join(decls)}}}")

    def _typo(self, s: dict) -> list[str]:
        d = []
        if s.get("_element_width") == "initial" and (w := _len(s.get("_element_custom_width"))):
            d += [f"width:{w}", "max-width:none" if w.endswith("%") else "max-width:100%"]
        if (v := _sides(s.get("_margin"))): d.append(f"margin:{v}")
        if (v := _sides(s.get("_padding"))): d.append(f"padding:{v}")
        fam = s.get("typography_font_family")
        if isinstance(fam, str) and _FONT.match(fam):
            d.append(f'font-family:"{fam}",sans-serif')
            w = _n(s.get("typography_font_weight"))
            self.fonts.setdefault(fam, set()).add(int(w) if w and 100 <= w <= 900 else 400)
        if (v := _fs(s.get("typography_font_size"))): d.append(f"font-size:{v}")
        w = _n(s.get("typography_font_weight"))
        if w is not None and 100 <= w <= 900: d.append(f"font-weight:{int(w)}")
        if (v := _lh(s.get("typography_line_height"))): d.append(f"line-height:{v}")
        if (v := _px(s.get("typography_letter_spacing"))): d.append(f"letter-spacing:{v}")
        if s.get("align") in _ALIGN: d.append(f"text-align:{s['align']}")
        if s.get("_flex_size") == "none": d.append("flex:0 0 auto")
        if s.get("text_stroke_text_stroke_type") == "yes" and _HEX.match(str(s.get("text_stroke_stroke_color", ""))):
            w = _px(s.get("text_stroke_text_stroke")) or "1px"
            d.append(f"-webkit-text-stroke:{w} {s['text_stroke_stroke_color']}")
        return d

    def _responsive_typo(self, cls: str, s: dict):
        for bp in ("tablet", "mobile"):
            d = ["flex:0 1 auto"] if s.get(f"_flex_size_{bp}") == "shrink" else []
            if s.get(f"_element_width_{bp}") == "auto": d += ["width:auto", "max-width:none", "flex:0 0 auto", "white-space:nowrap"]
            if s.get(f"align_{bp}") in _ALIGN: d.append(f"text-align:{s[f'align_{bp}']}")
            if isinstance(s.get("image"), dict) and (v := _px(s.get(f"width_{bp}"))): d.append(f"width:{v}")
            if isinstance(s.get("image"), dict) and isinstance(s.get(f"height_{bp}"), dict) and s[f"height_{bp}"].get("size") in ("", "auto"):
                d.append("height:auto")
            if (v := _len(s.get(f"_element_custom_width_{bp}"))): d.append(f"width:{v}")
            if (v := _sides(s.get(f"_margin_{bp}"))): d.append(f"margin:{v}")
            if (v := _sides(s.get(f"_padding_{bp}"))): d.append(f"padding:{v}")
            if s.get(f"hide_{bp}") == f"hidden-{bp}": d.append("display:none!important")
            if s.get(f"_flex_align_self_{bp}") in ("flex-start", "flex-end", "center"): d.append(f"align-self:{s[f'_flex_align_self_{bp}']}")
            if (v := _fs(s.get(f"typography_font_size_{bp}"))): d.append(f"font-size:{v}")
            if (v := _lh(s.get(f"typography_line_height_{bp}"))): d.append(f"line-height:{v}")
            self._rule(bp, cls, d)

    def _el(self, e: dict) -> str:
        eid = e.get("id")
        if not isinstance(eid, str) or not _ID.match(eid):
            self.issues.append("element with invalid id skipped"); return ""
        cls, s = f"e-{eid}", e.get("settings") if isinstance(e.get("settings"), dict) else {}
        if e.get("elType") == "container": return self._container(e, cls, s)
        if e.get("elType") == "widget":
            out = self._widget(e, cls, s)
            z = s.get("_z_index")
            if isinstance(z, int) and 1 <= z <= 999 and s.get("_position") != "absolute":
                self._rule("", cls, ["position:relative", f"z-index:{z}"])   # Figma's stacking among overlapping layers
            return out
        self.issues.append(f"{eid}: unknown elType"); return ""

    def _container(self, e, cls, s) -> str:
        self._hide_desktop(cls, s)
        for bp, _ in BREAKPOINTS:
            sfx = f"_{bp}" if bp else ""
            d = []
            if not bp:
                w = _len(s.get("width"))
                d += ["display:grid" if s.get("container_type") == "grid" else "display:flex", "box-sizing:border-box",
                      f"width:{w}" if w else "width:100%", "max-width:none" if w and w.endswith("%") else "max-width:100%",
                      "flex-shrink:0" if w and w.endswith("%") else ""]
                d = [x for x in d if x]
                if s.get("flex_wrap") == "wrap": d.append("flex-wrap:wrap")
                if _HEX.match(str(s.get("background_color", ""))) and s.get("background_background") != "gradient":
                    d.append(f"background-color:{s['background_color']}")
                if (g := _grad(s, "background")): d.append(f"background-image:{g}")
                bg = s.get("background_image") if isinstance(s.get("background_image"), dict) else {}
                hidden = s.get("background_size") == "initial" and isinstance(s.get("background_bg_width"), dict) and _n(s["background_bg_width"].get("size")) == 0
                if bg and not hidden and (src := self._asset_src(str(bg.get("url", "")))):
                    ov = str(s.get("background_overlay_color", ""))
                    op0 = _n((s.get("background_overlay_opacity") or {}).get("size")) if isinstance(s.get("background_overlay_opacity"), dict) else None
                    layer = f"linear-gradient({ov},{ov})," if _HEX.match(ov) and op0 != 0 else ""
                    if (g := _grad(s, "background_overlay")) and op0 != 0: layer = g + ","
                    size = "contain" if s.get("background_size") == "contain" else "cover"
                    d += [f'background-image:{layer}url("{src}")', f"background-size:{size}", "background-position:center", "background-repeat:no-repeat"]
                if (v := _px(s.get("min_height")) or _vw(s.get("min_height"))): d.append(f"min-height:{v}")
                if s.get("overflow") == "hidden": d.append("overflow:hidden")
                if s.get("overflow") == "auto": d.append("overflow-x:auto")
                if isinstance(s.get("z_index"), int) and 0 <= s["z_index"] <= 999: d += ["position:relative", f"z-index:{s['z_index']}"]
                if (v := _sides(s.get("border_radius"))): d.append(f"border-radius:{v}")
            if (v := _sides(s.get("padding" + sfx))): d.append(f"padding:{v}")
            if bp and (v := _px(s.get("min_height" + sfx)) or _calc(s.get("min_height" + sfx))): d.append(f"min-height:{v}")
            g = s.get("flex_gap" + sfx)
            if isinstance(g, dict) and (r := _n(g.get("row"))) is not None and (c := _n(g.get("column"))) is not None:
                d.append(f"gap:{r:g}px {c:g}px")
            if s.get("flex_direction" + sfx) in ("row", "column"): d.append(f"flex-direction:{s['flex_direction' + sfx]}")
            if bp and s.get("flex_wrap" + sfx) == "wrap": d.append("flex-wrap:wrap")
            if bp and (v := _len(s.get("width" + sfx)) or _cap(s.get("width" + sfx))): d.append(f"width:{v}")
            if bp: d += self._backdrop(s, sfx)
            if (v := _sides(s.get("margin" + sfx))): d.append(f"margin:{v}")
            if bp and s.get(f"hide_{bp}") == f"hidden-{bp}": d.append("display:none")
            if s.get("flex_justify_content" + sfx) in _JUSTIFY: d.append(f"justify-content:{s['flex_justify_content' + sfx]}")
            if s.get("flex_align_items" + sfx) in _ALIGN_ITEMS: d.append(f"align-items:{s['flex_align_items' + sfx]}")
            gc = s.get("grid_columns_grid" + sfx)
            if isinstance(gc, dict) and (k := _n(gc.get("size"))) and 1 <= k <= 24:
                d.append(f"grid-template-columns:repeat({int(k)},1fr)")
            self._rule(bp, cls, d)
        kids = "".join(self._el(c) for c in e.get("elements", []) if isinstance(c, dict))
        extra = " f2e-slider" if s.get("css_classes") == "f2e-slider" else ""   # only the converter's own class
        return f'<div class="{cls} e-container{extra}">{kids}</div>'

    def _widget(self, e, cls, s) -> str:
        wt = e.get("widgetType")
        self._hide_desktop(cls, s)
        self._responsive_typo(cls, s)
        if wt == "heading":
            tag = s.get("header_size") if s.get("header_size") in _HEADINGS else "h2"
            d = ["margin:0"] + self._typo(s)
            if _HEX.match(str(s.get("title_color", ""))): d.append(f"color:{s['title_color']}")
            self._rule("", cls, d)
            return f'<{tag} class="{cls}">{self._clean_html(s.get("title"))}</{tag}>'
        if wt == "text-editor":
            d = self._typo(s)
            if _HEX.match(str(s.get("text_color", ""))): d.append(f"color:{s['text_color']}")
            self._rule("", cls, d)
            return f'<div class="{cls} e-text">{self._clean_html(s.get("editor"))}</div>'
        if wt == "button":
            full = s.get("align") == "justify"
            pad = _sides(s.get("text_padding")) or "12px 24px"
            d = ["display:block" if full else "display:inline-block", f"padding:{pad}", "text-decoration:none"] + self._typo(s)
            if full: d.append("text-align:center")
            if _HEX.match(str(s.get("button_text_color", ""))): d.append(f"color:{s['button_text_color']}")
            if _HEX.match(str(s.get("background_color", ""))): d.append(f"background-color:{s['background_color']}")
            if (v := _sides(s.get("border_radius"))): d.append(f"border-radius:{v}")
            self._rule("", cls, d)
            link = s.get("link") if isinstance(s.get("link"), dict) else {}
            href = _safe_href(str(link.get("url", "")), self.internal)
            tag = f'a href="{html.escape(href, quote=True)}"' if href else "span"
            end = "a" if href else "span"
            return f'<{tag} class="{cls} e-button">{self._clean_html(s.get("text"))}</{end}>'
        if wt in ("image", "icon"):
            img = s.get("image") if isinstance(s.get("image"), dict) else {}
            src = self._asset_src(str(img.get("url", "")))
            w = (_len(s.get("_element_custom_width")) if s.get("_element_width") == "initial" else None) or _px(s.get("width")) or "auto"
            mg = _sides(s.get("_margin"))
            if not src:
                self.issues.append(f"{e.get('id')}: image has no resolvable asset")
                self._rule("", cls, [f"width:{w}", "min-height:80px", "border:2px dashed #c00", "max-width:100%"])
                return f'<div class="{cls} e-missing-image" role="img" aria-label="missing image"></div>'
            if s.get("_position") == "absolute":   # the converter's faint decoration behind a section's content
                yk = "_offset_y_end" if s.get("_offset_orientation_v") == "end" else "_offset_y"
                x, y = _n((s.get("_offset_x") or {}).get("size")), _n((s.get(yk) or {}).get("size"))
                if x is not None and y is not None and s.get("_offset_orientation_v") in ("start", "end"):
                    side = "bottom" if s["_offset_orientation_v"] == "end" else "top"
                    self._rule("", cls, ["position:absolute", f"left:{x:g}%", f"{side}:{y:g}px", f"width:{w}", "max-width:none",
                                         "height:auto", "display:block", "z-index:-1", "pointer-events:none"])
                    return f'<img class="{cls} f2e-decor" src="{html.escape(src, quote=True)}" alt="">'
            h = _px(s.get("height")) or _vw(s.get("height"))
            fit = "object-fit:cover" if s.get("object-fit") == "cover" else ""
            self._rule("", cls, [x for x in [f"width:{w}", "max-width:100%", f"height:{h}" if h else "height:auto", fit, "display:block",
                                             "flex:0 0 auto" if s.get("_flex_size") == "none" else ""] if x]
                       + ([f"margin:{mg}"] if mg else []))
            return f'<img class="{cls}" src="{html.escape(src, quote=True)}" alt="">'
        if wt == "html":
            # only the converter's own blocks, rebuilt from their checked description (the raw HTML is not trusted)
            try: emb = Embed.model_validate(s.get("_f2e_embed"))
            except (ValueError, TypeError):
                self.issues.append(f"{e.get('id')}: HTML widget not shown in preview"); return ""
            srcs = s.get("_f2e_src") if isinstance(s.get("_f2e_src"), dict) else {}
            d = ["width:100%", "flex:0 0 auto"] if emb.kind == "marquee" else []
            if emb.kind == "style": d = ["display:none"]
            if emb.kind == "form":   # its Figma width and spot, like any placed widget
                if s.get("_element_width") == "initial" and (w := _len(s.get("_element_custom_width"))):
                    d += [f"width:{w}", "max-width:none" if w.endswith("%") else "max-width:100%"]
                if (v := _sides(s.get("_margin"))): d.append(f"margin:{v}")
                d.append("flex:0 0 auto")
            self._rule("", cls, d)
            return f'<div class="{cls}">{embeds.render(emb, lambda aid: self._asset_src(str(srcs.get(aid, ""))))}</div>'
        if wt == "counter":
            t = {k.replace("typography_number_", "typography_", 1): v for k, v in s.items() if k.startswith("typography_number_")}
            self._responsive_typo(cls, t)
            d = self._typo(t) + ["display:flex"]
            if _HEX.match(str(s.get("number_color", ""))): d.append(f"color:{s['number_color']}")
            d.append({"center": "justify-content:center", "end": "justify-content:flex-end"}.get(s.get("number_position"), "justify-content:flex-start"))
            self._rule("", cls, d)
            num = _n(s.get("ending_number")); num = "" if num is None else f"{num:g}"
            parts = [html.escape(str(s.get("prefix", ""))[:4]), num, html.escape(str(s.get("suffix", ""))[:4])]
            return f'<div class="{cls} e-counter">{"".join(f"<span>{p}</span>" for p in parts)}</div>'
        self.issues.append(f"{e.get('id')}: widget {wt!r} not renderable in preview")
        return ""

    def _font_links(self) -> str:
        """Elementor loads Google Fonts by family name; the preview does the same so text looks right."""
        out = []
        for fam, ws in sorted(self.fonts.items()):
            if fam.lower() in SYSTEM_FONTS: continue
            q = fam.replace(" ", "+") + ":wght@" + ";".join(str(w) for w in sorted(ws))
            out.append(f'<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family={q}&amp;display=swap">')
        return "".join(out)

    def render_page(self, title: str, elements: list[dict]) -> str:
        self.css = {}; self.issues = []; self.fonts = {}
        body = "".join(self._el(e) for e in elements if isinstance(e, dict))
        parts = ["*{box-sizing:border-box}body{margin:0;overflow-wrap:break-word}.e-container>.e-container{min-width:0}.e-text p,.e-text ul{margin:0}.e-text ul{padding-left:1.5em}"]
        for bp, maxw in BREAKPOINTS:
            rules = self.css.get(bp, [])
            if rules: parts.append("".join(rules) if maxw is None else f"@media (max-width:{maxw}px){{{''.join(rules)}}}")
        if self.css.get("desktop"): parts.append(f"@media (min-width:{BREAKPOINTS[1][1] + 1}px){{{''.join(self.css['desktop'])}}}")
        return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<meta name="robots" content="noindex,nofollow">'
                f"<title>{html.escape(title)}</title>{self._font_links()}<style>{''.join(parts)}</style></head><body>{body}</body></html>")
