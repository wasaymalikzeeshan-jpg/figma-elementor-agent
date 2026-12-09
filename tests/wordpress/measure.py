"""Accuracy + responsive checks on the page as rendered by real WordPress + Elementor (same checker as the dashboard)."""
import json, sys, urllib.request
from playwright.sync_api import sync_playwright
pid, url = sys.argv[1], sys.argv[2]
qa = json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:8002/previews/{pid}/qa.json", headers={"x-api-key": "demo-key"})))
ref = qa["layout"]["index"]; js = open("/home/claude/proj/figma-elementor-agent/backend/api/qa.js").read()
IDMAP = json.load(open("/tmp/wp_idmap.json"))   # Elementor gives imported elements new ids; same tree, so map by position
TAG = "m => document.querySelectorAll('[data-id]').forEach(el => m[el.dataset.id] && el.classList.add('e-' + m[el.dataset.id]))"
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1920, "height": 1000})
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(url, wait_until="networkidle"); pg.evaluate(TAG, IDMAP); pg.add_script_tag(content=js); pg.wait_for_timeout(500)
    acc = pg.evaluate("r => F2EQA.accuracy(window, r)", ref); base = pg.evaluate("r => F2EQA.lines(window, r)", ref)
    print(f"ELEMENTOR DESKTOP accuracy {acc['score']}% ({acc['matched']}/{acc['total']}), median offset {acc['medianOffset']}px, page {acc['pageHeight']} vs Figma {round(acc['figmaHeight'])}")
    for w in acc["worst"][:8]: print("   ", w.get("kind"), (w.get("name") or "")[:30], "missing" if w.get("missing") else (w["dx"], w["dy"], w["dw"], w["dh"]))
    pg.screenshot(path="wp_desk.png", full_page=True)
    for w in [320, 375, 414, 480, 600, 768, 1024, 1280, 1366, 1440, 1536, 1920, 2560]:
        pg.set_viewport_size({"width": w, "height": 900}); pg.wait_for_timeout(250)
        r = pg.evaluate("([w, b]) => F2EQA.responsive(window, w, b)", [w, base])
        kinds = {}
        for i in r["issues"]: kinds[i["code"]] = kinds.get(i["code"], 0) + 1
        print(f"   {w:>5}px errors {r['errors']:>3} warnings {r['warnings']:>3} {kinds}")
        if w == 390 or w == 375: pg.screenshot(path="wp_mob.png", full_page=True)
    print("page JS errors:", errs[:3]); b.close()
