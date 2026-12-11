"""HTML for the converter's own small blocks (Elementor's free HTML widget): the phone hamburger menu, the endless
scrolling ticker and the CSS of the typing headline. Used by the Elementor export and by the preview, so both show
the same thing. Everything comes from validated Design IR fields (escaped text, checked colours and numbers). Only
two small scripts go to WordPress (never to the preview): mouse-drag for sliders and sending forms.""" 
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


SLIDER_CSS = (".f2e-slider{scroll-snap-type:x mandatory;scrollbar-width:none;-webkit-overflow-scrolling:touch;cursor:grab}"
              ".f2e-slider.f2e-drag{scroll-snap-type:none;cursor:grabbing;user-select:none}"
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
IMG_CSS = (".f2e-img,.f2e-img .elementor-widget-container{line-height:0}"
           ".f2e-decor{max-width:none!important;pointer-events:none}")   # decorations may be wider than their section


# Phones and trackpads scroll a slider natively; a mouse can't, so a mouse drag scrolls it too (then it snaps to the
# nearest card). Clicks right after a drag are swallowed so links inside cards don't fire by accident.
SLIDER_JS = ("(function(){function go(){document.querySelectorAll('.f2e-slider').forEach(function(s){"
             "if(s.dataset.f2e)return;s.dataset.f2e='1';var x0=0,l0=0,down=false,moved=false;"
             "s.addEventListener('pointerdown',function(e){if(e.pointerType!=='mouse'||e.button!==0)return;"
             "down=true;moved=false;x0=e.clientX;l0=s.scrollLeft;});"
             "window.addEventListener('pointermove',function(e){if(!down)return;var dx=e.clientX-x0;"
             "if(!moved&&Math.abs(dx)>5){moved=true;s.classList.add('f2e-drag');}if(moved)s.scrollLeft=l0-dx;});"
             "window.addEventListener('pointerup',function(){if(!down)return;down=false;"
             "if(moved){var c=s.scrollLeft;s.classList.remove('f2e-drag');s.scrollLeft=c;}});"
             "s.addEventListener('click',function(e){if(moved){e.preventDefault();e.stopPropagation();moved=false;}},true);"
             "s.addEventListener('dragstart',function(e){e.preventDefault();});});}"
             "if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',go);else go();})();")


FORM_CSS = (".f2e-form{position:relative;display:flex;flex-direction:column;width:100%;margin:0}"
            ".f2e-form .f2e-f{position:relative;box-sizing:border-box;height:var(--fh);margin:0;"
            "border:var(--bd);border-bottom:var(--ul);background:var(--fb);border-radius:var(--fr)}"
            ".f2e-form .f2e-f+.f2e-f{margin-top:var(--fg)}"
            ".f2e-form .f2e-f.f2e-ta{height:auto;min-height:var(--fh)}"
            ".f2e-form .f2e-f img{position:absolute;left:var(--ix);top:50%;transform:translateY(-50%);width:var(--iw);height:auto;pointer-events:none}"
            ".f2e-form .f2e-f input,.f2e-form .f2e-f textarea{display:block;box-sizing:border-box;width:100%;height:100%;margin:0;"
            "padding:0 12px 0 var(--tx);border:0!important;border-radius:0;background:transparent!important;box-shadow:none!important;"
            "outline:0;color:var(--c);font-family:inherit;font-size:var(--fs);font-weight:var(--fw);line-height:1.3}"
            ".f2e-form .f2e-f textarea{min-height:calc(var(--fh) * 2);padding-top:12px;resize:vertical}"
            ".f2e-form .f2e-f input::placeholder,.f2e-form .f2e-f textarea::placeholder{color:var(--c);opacity:.85}"
            ".f2e-form .f2e-f:focus-within{box-shadow:0 2px 0 var(--c)}"
            ".f2e-form .f2e-f.f2e-bad{box-shadow:0 2px 0 #e5484d}"
            ".f2e-form button.f2e-btn{display:block;box-sizing:border-box;width:100%;height:var(--bh);margin:var(--bg) 0 0;padding:0 16px;"
            "border:0;border-radius:var(--br);background:var(--bb);color:var(--bc);font-family:inherit;font-size:var(--bfs);"
            "font-weight:var(--bfw);text-transform:none;letter-spacing:normal;cursor:pointer}"
            ".f2e-form button.f2e-btn:hover,.f2e-form button.f2e-btn:focus{background:var(--bb);color:var(--bc)}"
            ".f2e-form button.f2e-btn:hover{filter:brightness(1.12)}"
            ".f2e-form button.f2e-btn:focus-visible{outline:2px solid var(--c);outline-offset:2px}"
            ".f2e-form button.f2e-btn:disabled{opacity:.7;cursor:wait}"
            # under the button, outside the form's Figma height, so a message never moves the page
            ".f2e-form .f2e-msg{position:absolute;top:100%;left:0;right:0;margin:6px 0 0;color:var(--c);font-size:14px;line-height:1.3}"
            ".f2e-form .f2e-msg.f2e-err::before{content:'\\26A0\\FE0E  '}"
            ".f2e-form .f2e-hp{position:absolute!important;left:-9999px!important;width:1px;height:1px;opacity:0}"
            "@media (max-width:767px){.f2e-form .f2e-f input,.f2e-form .f2e-f textarea{font-size:min(var(--fs),18px)}"
            ".f2e-form button.f2e-btn{font-size:min(var(--bfs),16px)}}")

# Checks the fields in the browser, sends them as JSON to the WordPress plugin (figma-elementor-forms), shows
# the result under the button. The plugin's address comes from WordPress's own REST link in the page head.
FORM_JS = ("(function(){function api(){var l=document.querySelector('link[rel=\"https://api.w.org/\"]');"
           "return (l&&l.href?l.href:'/?rest_route=/')+'f2e/v1/form';}"
           "function setup(f){if(f.dataset.f2e)return;f.dataset.f2e='1';var t0=Date.now(),msg=f.querySelector('.f2e-msg'),"
           "btn=f.querySelector('.f2e-btn'),ins=f.querySelectorAll('[data-label]');"
           "function say(t,ok){msg.textContent=t;msg.className='f2e-msg'+(t?(ok?' f2e-ok':' f2e-err'):'');}"
           "ins.forEach(function(i){i.addEventListener('input',function(){i.parentNode.classList.remove('f2e-bad');"
           "i.removeAttribute('aria-invalid');});});"
           "f.addEventListener('submit',function(e){e.preventDefault();var bad=null,data={};"
           "ins.forEach(function(i){var v=i.value.trim(),err='';"
           "if(i.required&&!v)err='Please fill in '+i.dataset.label.toLowerCase().replace(/[*:]/g,'').trim()+'.';"
           "else if(v&&i.type==='email'&&!/^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/.test(v))err='Please enter a valid email address.';"
           "else if(v&&i.type==='tel'&&(v.replace(/\\D/g,'').length<7||!/^[+\\d\\s().-]+$/.test(v)))err='Please enter a valid phone number.';"
           "i.parentNode.classList.toggle('f2e-bad',!!err);if(err){i.setAttribute('aria-invalid','true');if(!bad)bad=[i,err];}"
           "data[i.dataset.label]=v;});"
           "if(bad){say(bad[1],false);bad[0].focus();return;}"
           "var label=btn.textContent;btn.disabled=true;btn.textContent='Sending\\u2026';say('',true);"
           "fetch(api(),{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',"
           "body:JSON.stringify({fields:data,hp:f.querySelector('.f2e-hp').value,t:Date.now()-t0,page:location.href})})"
           ".then(function(r){return r.json().catch(function(){return {};}).then(function(j){return {ok:r.ok&&j.ok===true,j:j};});})"
           ".then(function(x){if(x.ok){say(f.dataset.ok,true);f.reset();}"
           "else{say(x.j&&typeof x.j.code==='string'&&x.j.code.indexOf('f2e_')===0&&x.j.message?x.j.message:f.dataset.err,false);"
           "if(!(x.j&&x.j.code&&String(x.j.code).indexOf('f2e_')===0))console.warn('Form not sent: is the figma-elementor-forms plugin active?',x.j);}})"
           ".catch(function(){say(f.dataset.err,false);})"
           ".then(function(){btn.disabled=false;btn.textContent=label;});});}"
           "function go(){document.querySelectorAll('form.f2e-form').forEach(setup);}"
           "if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',go);else go();})();")

FORM_OK = "Thank you! We'll be in touch soon."
FORM_ERR = "Sorry, it could not be sent. Please try again."


def form_html(e: Embed, src: Callable[[str], str], scripts: bool = False) -> str:
    """A real form drawn like the Figma one. Every value is escaped or a checked number/colour."""
    if not e.fields or not e.button: return ""
    b = e.button; f0 = e.fields[0]
    fam = re.sub(r"[^\w \-]", "", e.font_family)[:60]
    ul = f"1px solid {e.line}" if e.line else "0"
    bd = f"1px solid {e.border}" if e.border else "0"
    vars_ = (f"--c:{e.color};--fs:{e.font_size:g}px;--fw:{e.font_weight};--fh:{f0.h:g}px;--fg:{e.field_gap:g}px;--ul:{ul};--bd:{bd};"
             f"--fb:{e.box or 'transparent'};--fr:{e.field_radius:g}px;--bh:{b.h:g}px;--bg:{e.button_gap:g}px;--bb:{b.bg};--bc:{b.color};"
             f"--bfs:{b.font_size:g}px;--bfw:{b.font_weight};--br:{b.radius:g}px;" + (f"font-family:'{fam}',sans-serif;" if fam else ""))
    rows = []
    for i, f in enumerate(e.fields):
        lab = html.escape(f.label, quote=True)
        name = f"f2e_{i}"
        req = " required aria-required=\"true\"" if f.required else ""
        auto = {"email": "email", "tel": "tel"}.get(f.kind, "name" if re.search(r"name", f.label, re.I) else "off")
        if f.kind == "textarea":
            ctl = f'<textarea name="{name}" placeholder="{lab}" aria-label="{lab}" data-label="{lab}" maxlength="2000" rows="3"{req}></textarea>'
        else:
            ctl = (f'<input type="{f.kind}" name="{name}" placeholder="{lab}" aria-label="{lab}" data-label="{lab}" '
                   f'autocomplete="{auto}" maxlength="200"{req}>')
        ic = ""
        if f.icon and (u := src(f.icon)):
            ic = f'<img src="{html.escape(u, quote=True)}" alt="" aria-hidden="true">'
        st = f"--ix:{f.icon_x:g}px;--iw:{f.icon_w:g}px;--tx:{max(f.text_x, 12):g}px;--fh:{f.h:g}px"
        rows.append(f'<div class="f2e-f{" f2e-ta" if f.kind == "textarea" else ""}" style="{st}">{ic}{ctl}</div>')
    js = f"<script>{FORM_JS}</script>" if scripts else ""
    return (f"<style>{FORM_CSS}</style>"
            f'<form class="f2e-form" style="{vars_}" novalidate data-ok="{html.escape(FORM_OK, quote=True)}" '
            f'data-err="{html.escape(FORM_ERR, quote=True)}">' + "".join(rows) +
            '<input class="f2e-hp" type="text" name="f2e_website" tabindex="-1" autocomplete="off" aria-hidden="true">'
            f'<button class="f2e-btn" type="submit">{html.escape(b.text)}</button>'
            '<p class="f2e-msg" role="status" aria-live="polite"></p></form>' + js)


def style_html(scripts: bool = False) -> str:
    return f"<style>{TYPE_CSS}{SLIDER_CSS}{IMG_CSS}</style>" + (f"<script>{SLIDER_JS}</script>" if scripts else "")


def render(e: Embed, src: Callable[[str], str], scripts: bool = False) -> str:
    """scripts: the WordPress page gets the small slider-drag script; the preview never runs scripts."""
    if e.kind == "menu": return menu_html(e)
    if e.kind == "marquee": return marquee_html(e, src)
    if e.kind == "form": return form_html(e, src, scripts)
    return style_html(scripts)
