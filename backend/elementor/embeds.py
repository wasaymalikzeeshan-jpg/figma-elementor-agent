"""HTML for the converter's own small blocks (Elementor's free HTML widget): the phone hamburger menu, the endless
scrolling ticker and the CSS of the typing headline. Used by the Elementor export and by the preview, so both show
the same thing. Everything comes from validated Design IR fields (escaped text, checked colours and numbers), and
none of it needs JavaScript."""
from __future__ import annotations

import html
import re
from typing import Callable

from ..design_ir.schema import Embed

_SAFE_HREF = re.compile(r"^(/(?!/)[\w\-./]*|#[\w\-]*|tel:\+?[\d]{5,20}|mailto:[^\s\"'<>]{3,100}|https://[^\s\"'<>]{1,180})$")


def safe_href(h: str) -> str:
    return h if _SAFE_HREF.match(h or "") else "#"


def _font(e: Embed) -> str:
    fam = re.sub(r"[^\w \-]", "", e.font_family)[:60]
    return f"font-family:'{fam}',sans-serif;" if fam else ""


MENU_CSS = (".f2e-menu{position:relative;display:flex;justify-content:flex-end}"
            ".f2e-menu summary{list-style:none;cursor:pointer;width:44px;height:44px;display:flex;flex-direction:column;"
            "justify-content:center;gap:6px;padding:10px}"
            ".f2e-menu summary::-webkit-details-marker{display:none}"
            ".f2e-menu summary span{display:block;height:3px;border-radius:2px;background:var(--f2e-c)}"
            ".f2e-menu details[open] summary span:nth-child(1){transform:translateY(9px) rotate(45deg)}"
            ".f2e-menu details[open] summary span:nth-child(2){opacity:0}"
            ".f2e-menu details[open] summary span:nth-child(3){transform:translateY(-9px) rotate(-45deg)}"
            ".f2e-menu summary span{transition:transform .2s,opacity .2s}"
            ".f2e-menu .f2e-panel{position:absolute;right:0;top:48px;z-index:999;width:min(300px,90vw);padding:8px 0;"
            "background:var(--f2e-bg);box-shadow:0 8px 24px rgba(0,0,0,.3)}"
            ".f2e-menu .f2e-panel a{display:block;padding:12px 20px;color:var(--f2e-c);text-decoration:none}"
            ".f2e-menu .f2e-panel a:hover,.f2e-menu .f2e-panel a:focus{background:rgba(255,255,255,.08)}")

MARQUEE_CSS = (".f2e-mq{overflow:hidden;width:100%}"
               ".f2e-mq-track{display:flex;width:max-content;animation:f2e-mq linear infinite}"
               ".f2e-mq-rev{animation-direction:reverse}"
               ".f2e-mq-set{display:flex;align-items:center;flex-shrink:0}"
               ".f2e-mq-set>*{margin-right:var(--f2e-gap);flex-shrink:0}"
               ".f2e-mq-txt{white-space:nowrap;line-height:inherit}"
               ".f2e-mq img{display:block;height:auto}"
               "@keyframes f2e-mq{to{transform:translateX(-50%)}}"
               "@media (prefers-reduced-motion:reduce){.f2e-mq-track{animation:none}}")

TYPE_CSS = (".f2e-type{display:inline-block;white-space:nowrap;vertical-align:bottom;"
            "animation:f2e-type 5s steps(var(--n,16)) infinite}"
            "@keyframes f2e-type{0%{clip-path:inset(0 100% 0 0)}40%,85%{clip-path:inset(0 0 0 0)}100%{clip-path:inset(0 100% 0 0)}}"
            "@media (prefers-reduced-motion:reduce){.f2e-type{animation:none}}")


SLIDER_CSS = (".f2e-slider{scroll-snap-type:x mandatory;scrollbar-width:none;-webkit-overflow-scrolling:touch}"
              ".f2e-slider::-webkit-scrollbar{display:none}"
              ".f2e-slider>.e-con,.f2e-slider>.elementor-element{scroll-snap-align:start}")


def menu_html(e: Embed) -> str:
    links = "".join(f'<a href="{html.escape(safe_href(l.href), quote=True)}">{html.escape(l.label)}</a>' for l in e.links)
    style = f"--f2e-c:{e.color};--f2e-bg:{e.panel};{_font(e)}font-size:{e.font_size:g}px;font-weight:{e.font_weight}"
    return (f'<nav class="f2e-menu" style="{style}" aria-label="Menu"><details>'
            f'<summary aria-label="Open menu"><span></span><span></span><span></span></summary>'
            f'<div class="f2e-panel">{links}</div></details></nav><style>{MENU_CSS}</style>')


def marquee_html(e: Embed, src: Callable[[str], str]) -> str:
    """One line of items scrolling endlessly; the set is repeated so the loop has no gap. Sizes are in vw (Figma
    frame width = 100vw) with a readable floor, so the line scales with the screen like the design."""
    vw = lambda px: f"max({px * 0.32:.1f}px,{px / e.frame_w * 100:.4f}vw)"
    parts = []
    for it in e.items:
        if it.text:
            col = f"color:transparent;-webkit-text-stroke:2px {it.color}" if it.stroke else f"color:{it.color}"
            parts.append(f'<span class="f2e-mq-txt" style="{col}">{html.escape(it.text)}</span>')
        elif it.asset_ref and (u := src(it.asset_ref)):
            parts.append(f'<img src="{html.escape(u, quote=True)}" alt="" style="width:{vw(it.w)}">')
    one = "".join(parts)
    style = f"--f2e-gap:{vw(e.gap)};{_font(e)}font-size:{vw(e.font_size)};font-weight:{e.font_weight};line-height:{e.line_h:g}"
    track = "f2e-mq-track f2e-mq-rev" if e.reverse else "f2e-mq-track"
    sets = f'<div class="f2e-mq-set">{one}</div><div class="f2e-mq-set" aria-hidden="true">{one}</div>'
    return (f'<div class="f2e-mq" style="{style}"><div class="{track}" style="animation-duration:{e.duration:g}s">'
            f'{sets}</div></div><style>{MARQUEE_CSS}</style>')


# Elementor shows a picture inline on a text line: one smaller than the line height (an icon) gets a few px of
# empty line around it, which moves everything below. The converter's pictures are sized exactly, so no line box.
IMG_CSS = ".f2e-img,.f2e-img .elementor-widget-container{line-height:0}"


def style_html() -> str:
    return f"<style>{TYPE_CSS}{SLIDER_CSS}{IMG_CSS}</style>"


def render(e: Embed, src: Callable[[str], str]) -> str:
    if e.kind == "menu": return menu_html(e)
    if e.kind == "marquee": return marquee_html(e, src)
    return style_html()
