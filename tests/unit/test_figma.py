"""Figma import tests. A fake client returns JSON shaped like the real Figma REST API."""
import hashlib, io, json, os, re, urllib.error, zipfile
import pytest
from pathlib import Path
from fastapi.testclient import TestClient
from backend.figma.client import FigmaClient, FigmaError, parse_figma_url
from backend.figma.importer import FigmaImporter
from backend.elementor.generator import ElementorGenerator
from backend.elementor.profiles import ElementorProfile
from backend.preview.store import PreviewStore

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
JPG = b"\xff\xd8\xff" + b"0" * 64
PROFILE = ElementorProfile.from_version("3.28.0")
RGB = lambda r, g, b, a=1: {"r": r, "g": g, "b": b, "a": a}
BB = lambda x, y, w, h: {"x": x, "y": y, "width": w, "height": h}


def text(id, chars, x, y, w, h, size=16, weight=400, color=RGB(0, 0, 0), align="LEFT", **kw):
    return {"id": id, "type": "TEXT", "name": chars[:20], "characters": chars, "absoluteBoundingBox": BB(x, y, w, h),
            "style": {"fontFamily": "Inter", "fontSize": size, "fontWeight": weight, "lineHeightPx": size * 1.3,
                      "letterSpacing": 0, "textAlignHorizontal": align},
            "fills": [{"type": "SOLID", "color": color}], **kw}


def figma_file():
    nav = {"id": "1:10", "type": "FRAME", "name": "Nav", "layoutMode": "HORIZONTAL", "itemSpacing": 32,
           "paddingTop": 20, "paddingRight": 80, "paddingBottom": 20, "paddingLeft": 80,
           "primaryAxisAlignItems": "SPACE_BETWEEN", "counterAxisAlignItems": "CENTER",
           "absoluteBoundingBox": BB(0, 0, 1440, 80), "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}],
           "children": [text("1:11", "Acme", 80, 25, 100, 30, size=24, weight=700),
                        {"id": "1:12", "type": "VECTOR", "name": "menu icon", "absoluteBoundingBox": BB(1330, 28, 24, 24)},
                        {"id": "1:13", "type": "TEXT", "name": "hidden", "visible": False, "characters": "secret",
                         "absoluteBoundingBox": BB(0, 0, 10, 10), "style": {}}]}
    hero = {"id": "1:20", "type": "FRAME", "name": "Hero", "absoluteBoundingBox": BB(0, 80, 1440, 600), "fills": [],
            "children": [
                {"id": "1:21", "type": "RECTANGLE", "name": "bg", "absoluteBoundingBox": BB(0, 80, 1440, 600),
                 "fills": [{"type": "SOLID", "color": RGB(0.1, 0.1, 0.2)}]},
                text("1:22", "Build faster", 420, 200, 600, 70, size=56, weight=700, color=RGB(1, 1, 1), align="CENTER"),
                text("1:23", "Turn designs into sites.", 520, 290, 400, 30, size=20, color=RGB(0.8, 0.8, 0.8), align="CENTER"),
                {"id": "1:24", "type": "INSTANCE", "name": "Button/Primary", "absoluteBoundingBox": BB(560, 360, 150, 50),
                 "transitionNodeID": "2:1", "cornerRadius": 8, "fills": [{"type": "SOLID", "color": RGB(0.15, 0.4, 0.9)}],
                 "children": [text("1:25", "About us", 580, 372, 110, 26, color=RGB(1, 1, 1))]},
                {"id": "1:26", "type": "FRAME", "name": "Button/Ghost", "absoluteBoundingBox": BB(730, 360, 150, 50),
                 "fills": [], "children": [text("1:27", "Docs", 750, 372, 110, 26)]},
                {"id": "1:28", "type": "RECTANGLE", "name": "photo", "absoluteBoundingBox": BB(420, 450, 600, 200),
                 "fills": [{"type": "IMAGE", "imageRef": "ref_photo", "scaleMode": "FILL"}]},
            ]}
    home = {"id": "1:2", "type": "FRAME", "name": "Home", "layoutMode": "VERTICAL", "itemSpacing": 0,
            "absoluteBoundingBox": BB(0, 0, 1440, 900), "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}],
            "children": [nav, hero]}
    about = {"id": "2:1", "type": "FRAME", "name": "About Us", "absoluteBoundingBox": BB(2000, 0, 1440, 900),
             "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}],
             "children": [text("2:2", "About Acme", 2080, 80, 600, 50, size=40, weight=700),
                          text("2:3", "We make tools.", 2080, 150, 600, 30)]}
    return {"name": "Acme Site", "document": {"id": "0:0", "type": "DOCUMENT", "children": [
        {"id": "0:1", "type": "CANVAS", "name": "Website", "children": [home, about]},
        {"id": "0:2", "type": "CANVAS", "name": "Drafts", "children": []}]}}


class FakeClient:
    def __init__(self, f=None): self.f = f or figma_file(); self.downloads = []
    def get_file(self, key): return self.f
    def get_node(self, key, nid):
        def find(n):
            if n.get("id") == nid: return n
            for k in n.get("children") or []:
                r = find(k)
                if r: return r
        n = find(self.f["document"])
        if not n: raise FigmaError("That frame (node-id) wasn't found in the file.")
        return {"name": self.f["name"], "document": n}
    def image_fills(self, key): return {"ref_photo": "https://s3-alpha.figma.com/img/photo"}
    def render_nodes(self, key, ids, scale=2): return {i: f"https://figma-alpha-api.s3.us-west-2.amazonaws.com/images/{i}" for i in ids}
    def download(self, url): self.downloads.append(url); return JPG if "photo" in url else PNG


def run(node=None, client=None, animate=True):
    return FigmaImporter(client or FakeClient(), "AbCdEfGhIjKlMn", animate=animate).run(node)


# ------------------------------------------------------------------ URL parsing
@pytest.mark.parametrize("url,key,node", [
    ("https://www.figma.com/design/AbCdEfGhIjKlMn/My-Site?node-id=12-34&t=x", "AbCdEfGhIjKlMn", "12:34"),
    ("https://www.figma.com/file/AbCdEfGhIjKlMn/My-Site", "AbCdEfGhIjKlMn", None),
    ("https://figma.com/proto/AbCdEfGhIjKlMn/x?node-id=1%3A2", "AbCdEfGhIjKlMn", "1:2"),
    ("AbCdEfGhIjKlMn", "AbCdEfGhIjKlMn", None),
])
def test_parse_url(url, key, node): assert parse_figma_url(url) == (key, node)

@pytest.mark.parametrize("bad", ["", "https://evil.com/design/AbCdEfGhIjKlMn/x", "http://www.figma.com/design/AbCdEfGhIjKlMn/x",
                                 "https://www.figma.com/community/file/123", "https://figma.com.evil.io/design/AbCdEfGhIjKlMn/x"])
def test_parse_url_rejects(bad):
    with pytest.raises(FigmaError): parse_figma_url(bad)


# ------------------------------------------------------------------ conversion
def by_fid(r): return {n.figma_id: n for n in r.ir.nodes}

def test_pages_and_other_canvas_warning():
    r = run(); pages = [n for n in r.ir.nodes if n.type.value == "page"]
    assert [p.name for p in pages] == ["Home", "About Us"] and r.pages == ["Home", "About Us"]
    assert any(w["code"] == "other_figma_pages" and "Drafts" in w["message"] for w in r.warnings)

def test_auto_layout_is_exact():
    nav = by_fid(run())["1:10"]
    assert nav.layout.mode == "flex" and nav.layout.direction == "row" and nav.layout.gap == 32
    assert nav.layout.padding == (20, 80, 20, 80) and nav.layout.main_align == "space-between" and nav.layout.cross_align == "center"
    assert nav.style.fills[0].color == "#FFFFFF"

def test_text_styles_and_hidden_skipped():
    m = by_fid(run()); t = m["1:22"]
    assert t.text.content == "Build faster" and t.text.font_size == 56 and t.text.font_weight == 700
    assert t.text.color == "#FFFFFF" and t.text.align == "center" and t.text.font_family == "Inter"
    assert "1:13" not in m

def test_free_layout_background_rows_and_warning():
    r = run(); m = by_fid(r); hero = m["1:20"]
    assert hero.style.fills[0].color == "#1A1A33"           # full-size first rectangle -> background
    assert "1:21" not in m                                   # ...and not rendered as a layer
    assert hero.layout.direction == "column" and hero.layout.gap == 0      # spacing comes from exact offsets
    row = m["1:24:row"]                                       # two buttons side by side -> one row
    assert row.layout.direction == "row" and m["1:24"].parent_id == row.id == m["1:26"].parent_id
    assert m["1:26"].place.ml == round(20 / 320 * 100, 3)     # 20px gap after the first 150px button (row is 320 wide)
    assert any(w["code"] == "layout_approximated" and w["node"] == "1:20" for w in r.warnings)

def test_button_detection_and_page_link():
    m = by_fid(run()); b = m["1:24"]
    assert b.type.value == "button" and b.text.content == "About us" and b.style.radius == (8, 8, 8, 8)
    about_page = next(n for n in run().ir.nodes if n.type.value == "page" and n.figma_id == "2:1")
    assert b.link_page_id == about_page.id and b.style.fills[0].color == "#2666E6"
    assert m["1:26"].type.value == "button"

def test_images_and_icons_become_assets():
    c = FakeClient(); r = run(client=c); m = by_fid(r)
    photo, icon = m["1:28"], m["1:12"]
    assert photo.type.value == "image" and icon.type.value == "image"
    kinds = {a.id: a.kind for a in r.ir.assets}
    assert kinds[photo.asset_ref] == "jpg" and kinds[icon.asset_ref] == "png"
    assert r.assets[photo.asset_ref] == JPG and r.assets[icon.asset_ref] == PNG
    assert len(c.downloads) == 4 and len(r.references) == 2   # 2 assets + Figma's render of the 2 page frames

def test_link_to_single_frame_imports_one_page():
    r = run("2:1"); pages = [n for n in r.ir.nodes if n.type.value == "page"]
    assert [p.name for p in pages] == ["About Us"] and not any(w["code"] == "other_figma_pages" for w in r.warnings)

def test_link_to_single_text_layer_is_rejected():
    with pytest.raises(FigmaError): run("2:2")

def test_end_to_end_preview_has_real_content(tmp_path):
    r = run(); store = PreviewStore(tmp_path)
    info = store.create(r.ir, profile=PROFILE, title=r.title, assets=r.assets)
    assert info.pages == ["index", "about-us"]
    home = store.get_file(info.project_id, info.token, "index.html")[0].decode()
    for s in ("Build faster", "Turn designs into sites.", 'href="about-us.html"', "Acme", "<img"):
        assert s in home
    assert "About Acme" in store.get_file(info.project_id, info.token, "about-us.html")[0].decode()
    assert not [w for w in info.warnings if w["code"] in ("asset_missing", "render_issue")]

def test_missing_image_bytes_are_reported_not_crashing(tmp_path):
    class NoImg(FakeClient):
        def image_fills(self, key): return {}
    r = run(client=NoImg()); info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, assets=r.assets)
    assert any(w["code"] == "asset_missing" for w in info.warnings)

def test_unsupported_and_limits():
    f = figma_file(); home = f["document"]["children"][0]["children"][0]
    home["children"].append({"id": "1:90", "type": "STICKY", "name": "note", "absoluteBoundingBox": BB(0, 0, 10, 10)})
    r = FigmaImporter(FakeClient(f), "k", max_nodes=5).run()
    assert any(w["code"] == "too_many_layers" for w in r.warnings) and len(r.ir.nodes) == 5
    r = run(client=FakeClient(f))
    assert any(w["code"] == "unsupported_layer" for w in r.warnings)


# ------------------------------------------------------------------ client
class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): self.close()

def test_client_sends_token_and_maps_errors():
    seen = {}
    def ok(req, timeout): seen["h"] = dict(req.header_items()); seen["u"] = req.full_url; return _Resp(json.dumps({"name": "x", "document": {}}).encode())
    FigmaClient("figd_abc", opener=ok).get_file("KEY")
    assert seen["h"]["X-figma-token"] == "figd_abc" and seen["u"] == "https://api.figma.com/v1/files/KEY"
    def denied(req, timeout): raise urllib.error.HTTPError(req.full_url, 403, "no", {}, None)
    with pytest.raises(FigmaError, match="refused access"): FigmaClient("t", opener=denied).get_file("KEY")

def test_client_refuses_foreign_image_hosts_and_bad_tokens():
    c = FigmaClient("t", opener=lambda req, timeout: _Resp(PNG))
    assert c.download("https://s3-alpha.figma.com/img/a") == PNG
    for bad in ("http://s3-alpha.figma.com/x", "https://169.254.169.254/latest", "https://evil.com/x.png"):
        with pytest.raises(FigmaError): c.download(bad)
    with pytest.raises(FigmaError): FigmaClient("")
    with pytest.raises(FigmaError): FigmaClient("has space")


# ------------------------------------------------------------------ API + dashboard
@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("F2E_API_KEY", "k")
    import backend.api.main as m
    monkeypatch.setitem(m.app.state._state, "store", PreviewStore(tmp_path))
    monkeypatch.setattr(m, "make_figma_client", lambda token: FakeClient())
    return TestClient(m.app)

def test_server_figma_token_means_nothing_to_paste(api, monkeypatch):
    import backend.api.main as m
    seen = []
    monkeypatch.setattr(m, "make_figma_client", lambda token: seen.append(token) or FakeClient())
    url = {"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMn/Acme"}
    monkeypatch.delenv("FIGMA_TOKEN", raising=False)
    assert api.get("/health").json()["figma_token"] is False
    r = api.post("/figma/import", headers={"x-api-key": "k"}, json=url)
    assert r.status_code == 400 and "FIGMA_TOKEN" in r.json()["detail"]               # clear message, nothing sent
    monkeypatch.setenv("FIGMA_TOKEN", " figd_server ")
    h = api.get("/health").json()
    assert h["figma_token"] is True and "figd" not in str(h)                            # says it has one, never shows it
    assert api.post("/figma/import", headers={"x-api-key": "k"}, json=url).status_code == 200
    assert api.post("/figma/import", headers={"x-api-key": "k"}, json={**url, "figma_token": "figd_mine"}).status_code == 200
    assert seen == ["figd_server", "figd_mine"]                                         # a pasted token still wins
    page = api.get("/").text
    assert 'id="tokenbox"' in page and 'id="tokensaved" hidden' in page

def test_api_figma_import_creates_preview(api):
    r = api.post("/figma/import", headers={"x-api-key": "k"},
                 json={"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMn/Acme", "figma_token": "figd_x"})
    assert r.status_code == 200, r.text
    j = r.json(); assert j["pages"] == ["index", "about-us"] and j["title"] == "Acme Site"
    assert any(w["code"] == "layout_approximated" for w in j["warnings"])
    path = j["preview_url"].split("://", 1)[1].split("/", 1)[1]
    page = api.get("/" + path)
    assert page.status_code == 200 and "Build faster" in page.text
    assert api.get(f"/previews/{j['project_id']}/export.zip", headers={"x-api-key": "k"}).status_code == 200

def test_api_figma_import_needs_key_and_reports_figma_errors(api):
    body = {"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMn/Acme", "figma_token": "figd_x"}
    assert api.post("/figma/import", json=body).status_code == 401
    r = api.post("/figma/import", headers={"x-api-key": "k"}, json={**body, "figma_url": "https://evil.com/x"})
    assert r.status_code == 400 and "figma.com" in r.json()["detail"]

def test_dashboard_is_served(api):
    r = api.get("/")
    assert r.status_code == 200 and "Figma" in r.text and "text/html" in r.headers["content-type"]
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_mobile_layout_is_inferred_and_flagged():
    m = by_fid(run()); hero = m["1:20"]
    assert m["1:22"].place.ml == round(420 / 1440 * 100, 3)      # desktop keeps the exact Figma offset (420px in)
    mob = hero.responsive[0]
    assert mob.breakpoint == "mobile" and mob.inferred and mob.layout.padding[1] == 16 and mob.layout.padding[3] == 16
    nav = m["1:10"]                                              # narrow row (logo + icon) stays a row on phones
    assert all(o.layout.direction == "row" for o in nav.responsive)

def test_wide_rows_stack_on_mobile_in_rendered_preview(tmp_path):
    f = figma_file(); hero = f["document"]["children"][0]["children"][0]["children"][1]
    hero["children"][3]["absoluteBoundingBox"] = BB(300, 360, 400, 50)
    hero["children"][4]["absoluteBoundingBox"] = BB(740, 360, 400, 50)
    r = run(client=FakeClient(f)); m = by_fid(r)
    assert m["1:24:row"].responsive[0].layout.direction == "column"
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, assets=r.assets)
    css = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert "@media (max-width:767px)" in css and "flex-direction:column" in css.split("@media (max-width:767px)")[1]

def test_api_groups_repeated_warnings(api):
    j = api.post("/figma/import", headers={"x-api-key": "k"},
                 json={"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMn/Acme", "figma_token": "figd_x"}).json()
    codes = [w["code"] for w in j["warnings"]]
    assert len(codes) == len(set(codes))
    la = next(w for w in j["warnings"] if w["code"] == "layout_approximated")
    assert la["count"] == 2 and "1 more like this" in la["message"]


# ------------------------------------------------------------------ layers on top of shapes/photos
def overlap_file():
    f = figma_file(); about = f["document"]["children"][0]["children"][1]
    about["children"] += [
        # red rectangle with white text on top = a button drawn without Auto Layout
        {"id": "2:10", "type": "RECTANGLE", "name": "Rectangle 5", "absoluteBoundingBox": BB(2080, 220, 260, 60),
         "cornerRadius": 4, "fills": [{"type": "SOLID", "color": RGB(0.5, 0, 0)}], "transitionNodeID": "1:2"},
        text("2:11", "Book a call", 2120, 236, 180, 28, color=RGB(1, 1, 1)),
        # photo with a headline and a line of text on top of it
        {"id": "2:20", "type": "RECTANGLE", "name": "hero photo", "absoluteBoundingBox": BB(2000, 320, 1440, 500),
         "fills": [{"type": "IMAGE", "imageRef": "ref_photo"}]},
        text("2:21", "Infinite Growth", 2200, 420, 900, 80, size=64, weight=800, color=RGB(1, 1, 1)),
        text("2:22", "Media that scales", 2200, 520, 600, 30, size=20, color=RGB(1, 1, 1)),
    ]
    return f

def test_text_on_shape_becomes_button_inside_shape():
    r = run(client=FakeClient(overlap_file())); m = by_fid(r)
    b = m["2:10:stack"]
    assert b.type.value == "button" and b.text.content == "Book a call" and b.style.fills[0].color == "#800000"
    assert b.text.color == "#FFFFFF" and b.link_page_id.startswith("pg-") and "2:11" not in m

def test_text_on_photo_becomes_children_of_image_background():
    r = run(client=FakeClient(overlap_file())); m = by_fid(r)
    hero = m["2:20:stack"]
    assert hero.type.value == "container" and hero.style.fills[0].kind == "image"
    assert m["2:21"].parent_id == hero.id and m["2:22"].parent_id == hero.id
    p = m["2:21"].place                                          # text keeps its offset on the photo (1440 wide)
    assert p.mt == round(100 / 1440 * 100, 3) and p.ml == round(200 / 1440 * 100, 3)

def test_overlaps_render_on_top_with_background_image(tmp_path):
    r = run(client=FakeClient(overlap_file())); st = PreviewStore(tmp_path)
    info = st.create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    about = st.get_file(info.project_id, info.token, "about-us.html")[0].decode()
    assert 'background-image:url("assets/img-ref_photo' in about and "min-height:500px" in about
    assert ">Book a call</a>" in about and ".e-container>.e-container{min-width:0}" in about
    head, body = about.split("<body>")
    assert body.index("Infinite Growth") > body.index("e-container")    # text is inside the photo container
    assert not [w for w in info.warnings if w["code"] in ("asset_unresolved", "render_issue")]

def test_renderer_ignores_foreign_background_urls():
    from backend.preview.renderer import PreviewRenderer
    el = {"id": "abcdef1", "elType": "container", "settings": {"background_image": {"url": "javascript:alert(1)"},
          "min_height": {"unit": "px", "size": "1e9"}}, "elements": []}
    out = PreviewRenderer({}, "https://f2e-assets.example.invalid/").render_page("t", [el])
    assert "javascript" not in out and "background-image" not in out and "min-height" not in out

def test_api_raw_figma_download_for_troubleshooting(api):
    body = {"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMn/Acme", "figma_token": "figd_x"}
    assert api.post("/figma/raw", json=body).status_code == 401
    r = api.post("/figma/raw", headers={"x-api-key": "k"}, json=body)
    assert r.status_code == 200 and r.json()["name"] == "Acme Site" and "attachment" in r.headers["content-disposition"]
    assert "figd_x" not in r.text

def test_layers_keep_their_left_offset():
    m = by_fid(run(client=FakeClient(overlap_file())))
    title = m["2:2"]; wrap = next(n for n in run(client=FakeClient(overlap_file())).ir.nodes if n.id == title.parent_id)
    assert title.place.ml == round(80 / 1440 * 100, 3)           # 80px in from the frame edge, as in Figma
    assert wrap.responsive and wrap.responsive[0].layout.padding[3] == 16  # ...and 16px from the screen edge on phones


# ------------------------------------------------------------------ free-form (no Auto Layout) pages like real designs
def freeform_file():
    R = lambda id, x, y, w, h, fills, **kw: {"id": id, "type": "RECTANGLE", "name": id, "absoluteBoundingBox": BB(x, y, w, h), "fills": fills, **kw}
    kids = [
        # hero photo with a dark overlay; headline + text + badges on the left, a form box on the right
        R("h", 0, 0, 1920, 1000, [{"type": "IMAGE", "imageRef": "ref_photo"}, {"type": "SOLID", "opacity": 0.75, "color": RGB(0, 0, 0)}]),
        text("t1", "Stop Guessing.", 160, 300, 1000, 280, size=80, weight=700, color=RGB(1, 1, 1)),
        text("t2", "Most agencies focus on clicks.", 160, 600, 780, 160, size=25, color=RGB(1, 1, 1)),
        R("badge", 160, 800, 120, 130, [{"type": "IMAGE", "imageRef": "ref_photo"}]),
        R("form", 1280, 330, 480, 540, [{"type": "SOLID", "opacity": 0.64, "color": RGB(0, 0, 0)}]),
        text("f1", "Is your budget wasted?", 1300, 360, 430, 110, size=50, weight=700, color=RGB(1, 1, 1)),
        {**text("lbl", "full name", 1360, 530, 91, 40, size=20, color=RGB(1, 1, 1)),
         "style": {"fontFamily": "Inter", "fontSize": 20, "textAutoResize": "WIDTH_AND_HEIGHT", "textCase": "TITLE"}},
        # faint full-width glow and a slider card mostly off the page
        {"id": "glow", "type": "GROUP", "name": "glow", "opacity": 0.2, "absoluteBoundingBox": BB(0, 700, 1920, 500),
         "children": [{"id": "gv", "type": "VECTOR", "name": "v", "absoluteBoundingBox": BB(0, 700, 1920, 500)}]},
        R("offcard", 1600, 1100, 1368, 600, [{"type": "SOLID", "color": RGB(0.9, 0.9, 0.9)}]),
        # step card drawn as a vector; its title is listed BELOW it in the layers but shows through
        text("st", "The Audit", 190, 1640, 230, 70, size=50, weight=700),
        {"id": "card", "type": "GROUP", "name": "card", "absoluteBoundingBox": BB(150, 1530, 420, 320),
         "children": [{"id": "cv", "type": "VECTOR", "name": "shape", "absoluteBoundingBox": BB(150, 1530, 420, 320),
                       "fills": [{"type": "SOLID", "color": RGB(0.7, 0, 0)}]}]},
        text("sd", "We build a roadmap.", 190, 1720, 290, 100, size=23),
        # a logo made of many small vectors
        {"id": "logo", "type": "GROUP", "name": "Group 1", "absoluteBoundingBox": BB(160, 40, 220, 86), "children": [
            {"id": f"lv{i}", "type": "VECTOR", "name": "Vector", "absoluteBoundingBox": BB(160 + 20 * i, 40, 18, 40)} for i in range(9)]},
    ]
    page = {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True, "absoluteBoundingBox": BB(0, 0, 1920, 2000),
            "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}], "children": kids}
    return {"name": "Free form", "document": page}

def test_freeform_page_like_a_real_design(tmp_path):
    c = FakeClient(freeform_file()); r = run("1:2", client=c); m = by_fid(r); codes = [w["code"] for w in r.warnings]
    hero = m["h:stack"]
    assert [f.kind for f in hero.style.fills] == ["image", "solid"]                       # photo + overlay kept in order
    col = m["t1:col"]; assert col.layout.direction == "column"                            # left column...
    assert m["t1"].parent_id == m["t2"].parent_id == m["badge"].parent_id == col.id       # ...holds headline, text, badges
    assert m["f1"].parent_id == m["form:stack"].id                                        # form content inside the form box
    assert m["lbl"].text.content == "Full Name" and m["lbl"].text.auto_width              # text case + auto width
    g = m["glow"]                                                                        # big faint glow: kept behind its section,
    assert g.decor is not None and g.place is None and "decoration_kept" in codes       # never part of the layout flow
    assert "offcard" not in m and "off_canvas" in codes                                   # slider card off the page ignored
    card = m["card:stack"]
    assert m["st"].parent_id == card.id and m["sd"].parent_id == card.id                  # text shows through drawn card
    assert m["logo"].type.value == "image"                                                # logo = one picture
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    html_ = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert "linear-gradient(#000000BF,#000000BF)" in html_ and "overflow:hidden" in html_
    assert "fonts.googleapis.com/css2?family=Inter" in html_
    assert "@media (max-width:767px)" in html_ and "font-size:32px" in html_            # 80px headline -> 32px on phones

def test_icon_inside_form_field_joins_the_field_and_one_line_text_keeps_one_line(tmp_path):
    f = freeform_file(); kids = f["document"]["children"]
    kids.append({"id": "field", "type": "GROUP", "name": "Group 20", "absoluteBoundingBox": BB(1300, 900, 426, 51), "children": [
        text("fl", "Email", 1360, 900, 90, 40, size=20, color=RGB(1, 1, 1)),
        {"id": "fline", "type": "LINE", "name": "Line", "absoluteBoundingBox": BB(1300, 950, 426, 0),
         "strokes": [{"type": "SOLID", "color": RGB(1, 1, 1)}]}]})
    kids.append({"id": "icon", "type": "FRAME", "name": "ic:email", "absoluteBoundingBox": BB(1320, 908, 24, 24),
                 "children": [{"id": "iv", "type": "VECTOR", "name": "Vector", "absoluteBoundingBox": BB(1322, 912, 20, 16)}]})
    m = by_fid(run("1:2", client=FakeClient(f)))
    field = m["field"]
    def ancestors(n):
        ids = []; byid = {x.id: x for x in m.values()}
        while n.parent_id in byid: n = byid[n.parent_id]; ids.append(n.id)
        return ids
    assert field.id in ancestors(m["icon"]) and field.id in ancestors(m["fl"])      # icon now lives in the field
    assert m["icon"].parent_id == m["fl"].parent_id                                   # ...on the same line as the label
    gen = ElementorGenerator(PROFILE); gen.generate_pages(run("1:2", client=FakeClient(f)).ir)


def test_rich_text_lists_outlines_and_phone_order(tmp_path):
    f = freeform_file(); kids = f["document"]["children"]
    kids += [
        {**text("hl", "Stop Guessing. Start", 160, 1900, 900, 90, size=80, weight=700, color=RGB(1, 1, 1)),
         "characterStyleOverrides": [0] * 5 + [7] * 8, "styleOverrideTable": {"7": {"fills": [{"type": "SOLID", "color": RGB(0.95, 0.02, 0.02)}]}}},
        {**text("ls", "One thing.\nTwo things.", 160, 1950, 600, 80, size=25), "lineTypes": ["UNORDERED", "UNORDERED"]},
        {**text("ol", "google ads", 1000, 1950, 600, 90, size=110, weight=700), "fills": [],
         "strokes": [{"type": "SOLID", "color": RGB(0.68, 0, 0)}], "strokeWeight": 2},
    ]
    f["document"]["absoluteBoundingBox"] = BB(0, 0, 1920, 2100)
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    assert m["hl"].text.runs[0].start == 5 and m["hl"].text.runs[0].color == "#F20505"
    assert m["ls"].text.list_lines == [True, True] and m["ol"].text.stroke_color == "#AD0000"
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    h = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert 'Stop <span style="color:#F20505">Guessing</span>' in h
    assert "<ul><li>One thing.</li><li>Two things.</li></ul>" in h
    assert "-webkit-text-stroke:2px #AD0000" in h

def test_rows_sharing_columns_become_columns_for_phone_order():
    f = freeform_file(); page = f["document"]
    page["children"] = [text("lh", "Old way", 140, 100, 670, 90, size=50), text("rh", "New way", 1080, 100, 740, 90, size=50),
                        text("lp", "Left text", 140, 200, 650, 80), text("rp", "Right text", 1080, 200, 650, 80),
                        text("ll", "Left list", 150, 330, 600, 240), text("rl", "Right list", 1130, 330, 640, 360)]
    m = by_fid(run("1:2", client=FakeClient(f)))
    assert m["lh"].parent_id == m["lp"].parent_id and m["rh"].parent_id == m["rp"].parent_id != m["lh"].parent_id
    assert m["lh"].parent_id.endswith("col")    # one left column, one right column -> phones read left side first

def test_hostile_span_styles_are_dropped():
    from backend.preview.renderer import PreviewRenderer
    el = {"id": "abcdef1", "elType": "widget", "widgetType": "heading", "settings": {
        "title": 'a <span style="color:#ff0000;background:url(javascript:x);font-size:9999px">b</span>'}, "elements": []}
    out = PreviewRenderer({}, "https://x.invalid/").render_page("t", [el])
    assert '<span style="color:#ff0000">b</span>' in out and "javascript" not in out and "9999" not in out

def test_phone_header_badges_and_stats(tmp_path):
    f = freeform_file(); kids = f["document"]["children"]
    kids += [text("nav", "About Us      Services      Case Study", 970, 70, 400, 26, size=20),
             {"id": "ph", "type": "VECTOR", "name": "phone", "absoluteBoundingBox": BB(1440, 64, 38, 38)},
             text("num", "(925) 391-0389", 1500, 66, 260, 35, size=35, weight=700)]
    for i, x in enumerate((160, 600, 1000)):
        kids.append({"id": f"st{i}", "type": "GROUP", "name": "stat", "absoluteBoundingBox": BB(x, 1100, 300, 150), "children": [
            text(f"sn{i}", "$125M+", x, 1100, 300, 90, size=90, weight=700), text(f"sc{i}", "in Ad Spend", x, 1200, 260, 40, size=25)]})
    m = by_fid(run("1:2", client=FakeClient(f)))
    assert m["nav"].hide_on == ["tablet", "mobile"] and m["num"].hide_on == ["tablet", "mobile"]   # hamburger on tablets + phones
    assert m["logo"].responsive[0].box.width == 160                                     # ...logo smaller
    hdr = m["logo:row"] if "logo:row" in m else next(n for n in m.values() if n.id == m["logo"].parent_id)
    assert hdr.responsive[0].layout.direction == "row"                                  # ...stays one row
    assert m["sc0"].text.align_mobile == "center"                                       # stats centred on phones


# ---------- laptop widths, image cropping, accuracy-check data
def _flat(els):
    for e in els:
        yield e; yield from _flat(e.get("elements", []))

def _settings(r, fid, ir_id=None):
    from backend.elementor.generator import _eid
    m = by_fid(r); urls = {a.id: "https://x.test/" + a.id + ".png" for a in r.ir.assets}
    pages = ElementorGenerator(PROFILE, urls).generate_pages(r.ir)
    want = _eid(ir_id or m[fid].id)
    return next(e["settings"] for p in pages for e in _flat(p.elements) if e["id"] == want)

def test_desktop_text_scales_with_narrower_laptop_screens(tmp_path):
    r = run("1:2", client=FakeClient(freeform_file()))
    s = _settings(r, "t1")                                        # 80px headline in a 1920 frame
    assert s["typography_font_size"] == {"unit": "custom", "size": "clamp(48px, 4.1667vw, 80px)", "sizes": []}
    assert s["typography_line_height"]["unit"] == "em"             # line spacing follows the text size
    assert s["typography_font_size_mobile"]["size"] == 32           # phones keep their own px size
    s2 = _settings(r, "t2")                                        # 25px body text: own px size on tablet/phone too
    assert s2["typography_font_size_tablet"]["size"] == 22 and s2["typography_font_size"]["size"].startswith("clamp(15px")
    old = ElementorGenerator(ElementorProfile.from_version("3.16.0")).generate_pages(r.ir)   # no custom units before 3.18
    assert not any(isinstance(e["settings"].get("typography_font_size"), dict) and e["settings"]["typography_font_size"].get("unit") == "custom"
                   for p in old for e in _flat(p.elements))
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    html_ = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert "font-size:clamp(48px, 4.1667vw, 80px)" in html_

def test_renderer_only_accepts_the_generators_clamp_values():
    from backend.preview.renderer import _fs, _lh
    assert _fs({"unit": "custom", "size": "clamp(12px, 0.8333vw, 16px)"}) == "clamp(12px, 0.8333vw, 16px)"
    for bad in ("clamp(1px, 1vw, 2px);background:url(x)", "calc(100vw)", "expression(alert(1))", "16px} body{display:none"):
        assert _fs({"unit": "custom", "size": bad}) is None
    assert _lh({"unit": "em", "size": 1.25}) == "1.25em" and _lh({"unit": "em", "size": 99}) is None

def test_images_keep_figma_frame_size_and_crop_instead_of_stretching(tmp_path):
    r = run("1:2", client=FakeClient(freeform_file()))
    s = _settings(r, "badge")
    assert s["height"]["size"] == f"{round(130 / 1920 * 100, 4):g}vw" and s["object-fit"] == "cover"   # Figma 130px at 1920, scales with the page
    assert s["height_mobile"] == {"unit": "custom", "size": "auto", "sizes": []}                          # natural proportions on phones
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    html_ = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert "object-fit:cover" in html_ and "height:auto" in html_       # phones go back to natural height

def test_accuracy_data_has_figma_positions_and_figma_render(tmp_path, monkeypatch):
    c = FakeClient(freeform_file()); r = run("1:2", client=c)
    st = PreviewStore(tmp_path); info = st.create(r.ir, profile=PROFILE, title="x", assets=r.assets, references=[PNG])
    q = st.qa(info.project_id)
    page = q["layout"]["index"]
    assert page["frame"] == {"w": 1920, "h": 2000}
    from backend.elementor.generator import _eid
    t1 = page["elements"][_eid(by_fid(r)["t1"].id)]
    assert (t1["x"], t1["y"], t1["w"], t1["kind"]) == (160, 300, 1000, "text")
    assert q["references"] == {"index": "figma-ref-index.png"}
    assert st.get_file(info.project_id, info.token, "assets/figma-ref-index.png")[0] == PNG
    monkeypatch.setenv("F2E_API_KEY", "secret")
    from backend.api.main import app
    app.state.store = st; cl = TestClient(app)
    assert cl.get(f"/previews/{info.project_id}/qa.json").status_code == 401           # needs the app key
    assert cl.get(f"/previews/{info.project_id}/qa.json", headers={"x-api-key": "secret"}).json()["references"] == {"index": "figma-ref-index.png"}
    js = cl.get("/qa.js"); assert js.status_code == 200 and "F2EQA" in js.text and "extra_wrap" in js.text

def test_drawn_card_shape_is_drawn_by_figma_not_filled_solid(tmp_path):
    r = run("1:2", client=FakeClient(freeform_file())); m = by_fid(r)
    card = m["card:stack"]                                     # outlined red card drawn as a vector group
    assert [f.kind for f in card.style.fills] == ["image"] and card.style.fills[0].asset_ref == "gfx-card"
    assert "gfx-card" in r.assets                              # Figma's render of the shape was downloaded
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    html_ = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    from backend.elementor.generator import _eid
    rule = re.search(r"\.e-%s\{[^}]*\}" % _eid(card.id), html_).group(0)
    assert "gfx-card" in rule and "background-size:contain" in rule and "background-color" not in rule

def test_repeated_spaces_in_figma_text_are_kept():
    from backend.elementor.generator import _html_text, _spaces
    assert _spaces("About Us   Services") == "About Us   Services" and _spaces("a b") == "a b"
    assert _html_text("A  <b>") == "A  &lt;b&gt;"

def _phone_art_file():
    R = lambda id, x, y, w, h, fills: {"id": id, "type": "RECTANGLE", "name": id, "absoluteBoundingBox": BB(x, y, w, h), "fills": fills}
    vs = {"id": "vs", "type": "FRAME", "name": "Problem", "absoluteBoundingBox": BB(0, 0, 1920, 900), "fills": [], "children": [
        R("vsbg", 0, 0, 1920, 900, [{"type": "SOLID", "color": RGB(0, 0, 0)}, {"type": "IMAGE", "imageRef": "ref_photo"}]),
        text("l1", "Old way", 140, 200, 600, 60, size=40), text("l2", "Agencies promise.", 140, 300, 600, 200, size=20),
        text("r1", "Our way", 1100, 200, 600, 60, size=40), text("r2", "We treat budget.", 1100, 300, 600, 200, size=20)]}
    caps = {"id": "caps", "type": "FRAME", "name": "Caps", "absoluteBoundingBox": BB(0, 900, 1920, 900),
            "fills": [{"type": "SOLID", "color": RGB(0.5, 0, 0)}], "children": [
        text("c1", "Meta Ads", 140, 1100, 500, 60, size=40), text("c2", "We build funnels.", 140, 1180, 500, 120, size=20),
        {"id": "rocket", "type": "GROUP", "name": "rocket", "absoluteBoundingBox": BB(800, 1000, 320, 700), "children": [
            {"id": "rv", "type": "VECTOR", "name": "v", "absoluteBoundingBox": BB(800, 1000, 320, 700), "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}]}]},
        text("c3", "Google Ads", 1300, 1100, 500, 60, size=40), text("c4", "Capture intent.", 1300, 1180, 500, 120, size=20)]}
    return {"name": "Art", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
            "absoluteBoundingBox": BB(0, 0, 1920, 1800), "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}], "children": [vs, caps]}}

def test_phones_keep_artwork_behind_stacked_text_faded(tmp_path):
    from backend.elementor.generator import _eid
    r = run("1:2", client=FakeClient(_phone_art_file())); m = by_fid(r)
    sec = next(n for n in r.ir.nodes if n.mobile_backdrop and not n.mobile_backdrop.asset_ref)   # photo section
    assert sec.mobile_backdrop.fade == "#000000" and sec.mobile_backdrop.opacity == 0.6
    rocket = m["rocket"]; row = next(n for n in r.ir.nodes if n.id == rocket.parent_id)
    assert rocket.hide_on == ["mobile"] and row.mobile_backdrop.asset_ref == rocket.asset_ref
    assert row.mobile_backdrop.fade == "#800000"                                 # faded into the section's red
    assert m["c3"].text.align_mobile == "center"
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    html_ = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    desktop, phone = html_.split("@media (max-width:1024px)", 1)                  # tablets share the phone layout
    assert "linear-gradient(#00000099,#00000099)" in phone and "#00000099" not in desktop   # desktop exactly as Figma
    assert "linear-gradient(#80000099,#80000099),url(" in phone and "100% 100%,contain" in phone
    st = _settings(r, None, row.id)                                           # imported by Elementor: in the main image field
    assert st["background_image"]["url"].endswith(".png") and st["background_bg_width"]["size"] == 0 and "background_image_mobile" not in st
    assert st["background_size_mobile"] == "contain"
    assert "url(" not in re.search(r"\.e-%s\{[^}]*\}" % _eid(row.id), desktop).group(0)     # invisible on desktop

def test_trailing_spaces_dropped_but_indent_kept():
    from backend.elementor.generator import _spaces
    assert _spaces("Efficiency     \n       Ratio)") == "Efficiency\n " + " " * 6 + "Ratio)"
    from backend.elementor.generator import _html_text
    assert _html_text("end   ") == "end" and _spaces("Stop ") == "Stop "   # a space before the next coloured word stays

def test_phone_line_spacing_is_capped_for_wrapping_headings():
    from backend.elementor.generator import _small_lh
    from backend.design_ir.schema import Text
    t = Text(content="The Old Way", font_family="Inter", font_size=50, line_height=90)
    assert _small_lh(t, 30) == 37.5                     # 1.25x on phones, not Figma's 1.8x
    assert _small_lh(Text(content="x", font_family="Inter", font_size=16, line_height=24), 16) == 24.0   # normal spacing kept

def _ticker_file():
    star = {"id": "star", "type": "RECTANGLE", "name": "star", "absoluteBoundingBox": BB(1340, 115, 49, 60), "fills": [{"type": "IMAGE", "imageRef": "ref_photo"}]}
    rows = [text("t1", "FACEBOOK ADS", 500, 100, 800, 90, size=110), star, text("t2", "GOOGLE ADS", 1450, 100, 650, 90, size=110)]
    return {"name": "T", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
            "absoluteBoundingBox": BB(0, 0, 1920, 400), "fills": [{"type": "SOLID", "color": RGB(1, 1, 1)}], "children": rows}}

def test_ticker_row_running_past_the_page_edge_stays_one_line_on_phones(tmp_path):   # animations switched off
    r = run("1:2", client=FakeClient(_ticker_file()), animate=False); m = by_fid(r)
    row = next(n for n in r.ir.nodes if n.id == m["t1"].parent_id)
    mob = row.responsive[0].layout
    assert mob.direction == "row" and not mob.wrap and m["t1"].text.one_line and m["t2"].text.one_line
    s = _settings(r, "t1")
    assert s["_element_width_mobile"] == "auto" and "_element_custom_width_mobile" not in s and "_flex_size_mobile" not in s
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    phone = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode().split("@media (max-width:767px)", 1)[1]
    assert "white-space:nowrap" in phone
    assert "\u00a0" in s["title"] and " " not in s["title"]                      # cannot break inside Elementor's width cap
    assert m["t2"].hide_on == ["mobile"] and m["star"].hide_on == ["mobile"] and not m["t1"].hide_on   # phones: first phrase only
    assert row.mobile_backdrop is None                                          # stars between phrases are not an artwork column
    fs = s["typography_font_size_mobile"]                                       # sized to fit the screen, scales with it
    assert fs["unit"] == "custom" and fs["size"] == f"clamp(12px, {round(80 / (800 / 110), 3):g}vw, 44px)"

def test_export_links_images_to_the_app_so_elementor_imports_them(tmp_path, monkeypatch):
    r = run("1:2", client=FakeClient(freeform_file()))
    st = PreviewStore(tmp_path); info = st.create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    z = zipfile.ZipFile(io.BytesIO(st.export_zip(info.project_id, media_base="https://app.example.com/media/")))
    t = z.read("templates/index.json").decode()
    urls = set(re.findall(r'"url": "([^"]+)"', t))
    assert urls and all(re.fullmatch(r"https://app\.example\.com/media/[0-9a-f]{24}\.(png|jpg)", u) for u in urls)
    assert "example.invalid" not in t and "copies them into your Media Library" in z.read("IMPORT.md").decode()
    name = next(iter(urls)).rsplit("/", 1)[1]
    data, ctype = st.get_media(name)
    assert ctype.startswith("image/") and hashlib.sha256(data).hexdigest()[:24] == name.split(".")[0]
    old = zipfile.ZipFile(io.BytesIO(st.export_zip(info.project_id))).read("templates/index.json").decode()
    assert "example.invalid" in old                                          # without a public address: placeholders as before
    monkeypatch.setenv("F2E_API_KEY", "secret"); monkeypatch.setenv("F2E_PUBLIC_URL", "https://f2e.example.com")
    from backend.api.main import app
    app.state.store = st; cl = TestClient(app)
    img = cl.get(f"/media/{name}"); assert img.status_code == 200 and img.content == data   # public: WordPress fetches it
    assert "sandbox" in img.headers["content-security-policy"]
    for bad in ("../meta.json", "abc.png", name.rsplit(".", 1)[0] + ".html"): assert cl.get(f"/media/{bad}").status_code == 404
    zz = cl.get(f"/previews/{info.project_id}/export.zip", headers={"x-api-key": "secret"})
    assert "https://f2e.example.com/media/" in zipfile.ZipFile(io.BytesIO(zz.content)).read("templates/index.json").decode()

def test_old_public_image_copies_are_cleaned_after_30_days(tmp_path):
    now = [1_000_000.0]; st = PreviewStore(tmp_path, clock=lambda: now[0])
    r = run("1:2", client=FakeClient(freeform_file())); st.create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    files = list((tmp_path / "_media").glob("*")); assert files
    for f in files: os.utime(f, (now[0], now[0]))
    now[0] += 29 * 86400; st.cleanup_expired(); assert all(f.exists() for f in files)
    now[0] += 2 * 86400; st.cleanup_expired(); assert not any(f.exists() for f in files)


# ---------- live-site motion: scrolling ticker, phone menu, count-up numbers, typing headline
def test_ticker_strip_becomes_an_endless_scrolling_line(tmp_path):
    r = run("1:2", client=FakeClient(_ticker_file())); m = by_fid(r)
    assert "t1" not in m and "t2" not in m                                       # one block instead of separate words
    mq = next(n for n in r.ir.nodes if n.type.value == "embed")
    e = mq.embed
    assert e.kind == "marquee" and [i.text for i in e.items if i.text] == ["FACEBOOK ADS", "GOOGLE ADS"] and not e.reverse
    assert any(i.asset_ref for i in e.items) and e.font_size == 110
    row = next(n for n in r.ir.nodes if n.id == mq.parent_id)
    assert row.box.x == 0 and row.box.width <= 1920                               # clipped to the page, scrolls inside it
    s = _settings(r, None, mq.id)
    assert "f2e-mq-track" in s["html"] and "data:image/" in s["html"] or "https://x.test/" in s["html"]
    assert "<script" not in s["html"] and s["_element_custom_width"]["size"] == 100
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    page = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert "@keyframes f2e-mq" in page and page.count("FACEBOOK ADS") == 2       # set repeated for a seamless loop

def test_second_ticker_line_scrolls_the_other_way():
    f = _ticker_file(); doc = f["document"]
    doc["children"] += [text("t3", "TIKTOK ADS", -300, 250, 900, 90, size=110), text("t4", "SEO", 800, 250, 1400, 90, size=110)]
    r = run("1:2", client=FakeClient(f))
    lines = [n.embed for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "marquee"]
    assert [e.reverse for e in lines] == [False, True]

def _header_file():
    logo = {"id": "logo", "type": "RECTANGLE", "name": "logo", "absoluteBoundingBox": BB(160, 40, 200, 80), "fills": [{"type": "IMAGE", "imageRef": "ref_photo"}]}
    icon = {"id": "ph", "type": "RECTANGLE", "name": "phone icon", "absoluteBoundingBox": BB(1440, 60, 38, 38), "fills": [{"type": "IMAGE", "imageRef": "ref_icon"}]}
    nav = text("nav", "About Us      Services      Case Study", 970, 70, 400, 26, size=20)
    phone = text("tel", "(925)\u00a0391-0389", 1500, 66, 260, 35, size=35)
    return {"name": "H", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
            "absoluteBoundingBox": BB(0, 0, 1920, 600), "fills": [{"type": "SOLID", "color": RGB(0, 0, 0)}],
            "children": [logo, nav, icon, phone]}}

def test_header_menu_becomes_a_hamburger_on_phones(tmp_path):
    r = run("1:2", client=FakeClient(_header_file())); m = by_fid(r)
    menu = next(n for n in r.ir.nodes if n.type.value == "embed")
    assert [l.label for l in menu.embed.links] == ["About Us", "Services", "Case Study", "(925) 391-0389"]
    assert [l.href for l in menu.embed.links] == ["/about-us/", "/services/", "/case-study/", "tel:9253910389"]
    assert m["nav"].hide_on == ["tablet", "mobile"] and m["ph"].hide_on == ["tablet", "mobile"] and not m["logo"].hide_on
    s = _settings(r, None, menu.id)
    assert s["hide_desktop"] == "hidden-desktop" and "hide_tablet" not in s and "hide_mobile" not in s
    assert "<details>" in s["html"] and 'href="/services/"' in s["html"] and "<script" not in s["html"]
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    page = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert 'class="f2e-menu"' in page and "Case Study</a>" in page

def test_menu_links_cannot_carry_scripts():
    from backend.elementor.embeds import safe_href
    for bad in ("javascript:alert(1)", "data:text/html,x", "//evil.com", "http://x.com", "/a b"): assert safe_href(bad) == "#"
    for ok in ("/about-us/", "tel:+19253910389", "#top", "https://example.com/x"): assert safe_href(ok) == ok

def test_statistics_count_up_with_elementors_counter_widget(tmp_path):
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 400), "fills": [], "children": [
             text("a", "$125M+", 160, 100, 340, 90, size=90), text("b", "4.5X", 900, 100, 200, 90, size=90),
             text("c", "Since 1947", 1400, 100, 300, 40, size=20)]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    a, b = m["a"].text.counter, m["b"].text.counter
    assert (a.prefix, a.value, a.suffix, a.decimals) == ("$", 125, "M+", 0) and (b.value, b.suffix, b.decimals) == (4.5, "X", 1)
    assert m["c"].text.counter is None                                             # small/ordinary text stays text
    s = _settings(r, "a")
    assert s["ending_number"] == 125 and s["starting_number"] == 0 and s["prefix"] == "$" and s["suffix"] == "M+"
    assert s["duration"] == 2000 and s["typography_number_font_size"]["size"] == 90 or s["typography_number_font_size"]["unit"] == "custom"
    assert _settings(r, "b")["ending_number"] == 4.5
    assert run("1:2", client=FakeClient(f), animate=False).ir.nodes and by_fid(run("1:2", client=FakeClient(f), animate=False))["a"].text.counter is None
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    page = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert "<span>$</span><span>125</span><span>M+</span>" in page                # preview shows the final number

def test_main_headline_types_its_last_words(tmp_path):
    f = {"name": "T", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 900), "fills": [], "children": [
             text("t1", "We Turn Ad Spend Into Infinite Revenue.", 160, 300, 1000, 280, size=80, weight=700),
             text("t2", "Small print under the headline text here", 160, 700, 800, 40, size=25)]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    h = m["t1"]
    assert h.text.typing == "Infinite Revenue." and m["t2"].text.typing is None
    s = _settings(r, "t1")
    assert f'<span class="f2e-type" style="--n:{len(h.text.typing)}">' in s["title"]
    style = next(n for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "style")
    st = _settings(r, None, style.id)
    assert "@keyframes f2e-type" in st["html"] and st["hide_mobile"] == "hidden-mobile"
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    page = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    assert 'class="f2e-type"' in page and "@keyframes f2e-type" in page

def test_icon_and_label_side_by_side_stay_together_on_phones():
    from backend.figma.importer import _beside
    icon, label = {"x": 234, "y": 5493, "width": 94, "height": 94}, {"x": 351, "y": 5506, "width": 152, "height": 70}
    assert _beside(icon, label)                                                  # STEP 1 next to its icon
    assert not _beside(icon, {"x": 351, "y": 5700, "width": 152, "height": 70})    # below, not beside
    assert not _beside(icon, {"x": 351, "y": 5506, "width": 400, "height": 70})    # pair too wide for a phone
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 600), "fills": [], "children": [
             {"id": "card", "type": "FRAME", "name": "card", "absoluteBoundingBox": BB(156, 100, 418, 400), "fills": [], "children": [
                 {"id": "ic", "type": "RECTANGLE", "name": "icon", "absoluteBoundingBox": BB(234, 100, 94, 94), "fills": [{"type": "IMAGE", "imageRef": "ref_icon"}]},
                 text("lb", "STEP 1", 351, 113, 152, 70, size=50),
                 text("bd", "We build a roadmap.", 183, 260, 289, 99, size=23)]}]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    p = m["lb"].place; row = next(n for n in r.ir.nodes if n.id == m["lb"].parent_id)
    assert row.responsive[0].layout.direction == "row" and not row.responsive[0].layout.wrap   # not stacked on phones
    assert p.mobile_ml == 351 - 234 - 94 and p.mobile_mt == 13                    # Figma gap and top offset kept
    s = _settings(r, "lb")
    assert s["_margin_mobile"]["left"] == "23" and s["_element_custom_width_mobile"]["unit"] == "px"
    assert m["bd"].place.mobile_ml is None

def test_phone_menu_is_just_the_button_on_phones():
    r = run("1:2", client=FakeClient(_header_file()))
    menu = next(n for n in r.ir.nodes if n.type.value == "embed")
    s = _settings(r, None, menu.id)
    assert s["_element_custom_width_mobile"]["size"] == 44 and s["_margin_mobile"]["left"] == "0"

def test_desktop_menu_words_are_links_and_hamburger_is_for_tablet_and_phone(tmp_path):
    r = run("1:2", client=FakeClient(_header_file())); m = by_fid(r)
    nav = m["nav"]
    assert nav.hide_on == ["tablet", "mobile"] and [l.href for l in nav.text.links] == ["/about-us/", "/services/", "/case-study/"]
    s = _settings(r, "nav")
    t = s.get("title") or s.get("editor")
    assert '<a href="/about-us/" style="color:inherit;text-decoration:none">About Us</a>' in t and '>Case Study</a>' in t
    assert " " in t                                                          # Figma's spacing between the words kept
    menu = next(n for n in r.ir.nodes if n.type.value == "embed")
    ms = _settings(r, None, menu.id)
    assert ms["hide_desktop"] == "hidden-desktop" and "hide_tablet" not in ms and ms["_element_custom_width_tablet"]["size"] == 44
    assert m["tel"].hide_on == ["tablet", "mobile"] and m["ph"].hide_on == ["tablet", "mobile"]

def test_cropped_or_turned_pictures_are_drawn_by_figma():
    from backend.figma.importer import _cropped
    pic = lambda **kw: {"type": "RECTANGLE", "absoluteBoundingBox": BB(0, 0, 222, 206), **kw,
                        "fills": [{"type": "IMAGE", "imageRef": "r", "scaleMode": "STRETCH",
                                   "imageTransform": [[0.181, 0, 0.203], [0, 0.168, 0.119]]}]}
    assert _cropped(pic())                                                        # one icon out of a sheet of icons
    turned = pic(); turned["fills"][0]["imageTransform"] = [[1, 0, 0], [0, 1, 0]]; turned["rotation"] = 3.14159
    assert _cropped(turned)
    plain = pic(); plain["fills"][0]["imageTransform"] = [[0.95, 0, 0.02], [0, 0.97, 0]]
    assert not _cropped(plain)                                                    # nearly whole picture: used as is
    big = pic(); big["absoluteBoundingBox"] = BB(0, 0, 1920, 997)
    assert not _cropped(big)
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 600), "fills": [], "children": [dict(pic(), id="orb", name="orbit"),
                                                                                text("t", "Hello there", 600, 100, 400, 40, size=30)]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    assert m["orb"].asset_ref == "gfx-orb"                                          # Figma's render, not the raw sheet

def test_preview_hides_the_hamburger_on_desktop(tmp_path):
    r = run("1:2", client=FakeClient(_header_file()))
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    page = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    desk = re.search(r"@media \(min-width:1025px\)\{([^@]*)\}", page).group(1)
    menu = next(n for n in r.ir.nodes if n.type.value == "embed")
    from backend.elementor.generator import _eid
    assert f".e-{_eid(menu.id)}{{display:none!important}}" in desk


def test_tablets_get_the_stacked_phone_layout_with_their_own_text_sizes():
    r = run("1:2", client=FakeClient(freeform_file()))
    from backend.elementor.generator import _eid
    pages = ElementorGenerator(PROFILE).generate_pages(r.ir)
    els = {e["id"]: e for p in pages for e in _flat(p.elements)}
    phone_only = [e for e in els.values() if any(k.endswith("_mobile") and not k.startswith("typography_") for k in e["settings"])]
    assert phone_only
    for e in phone_only:
        st = e["settings"]
        for k in st:
            if k.endswith("_mobile") and not k.startswith(("typography_", "_f2e", "hide_")):
                assert k[:-7] + "_tablet" in st, k                                   # same layout on tablets
        if "hide_mobile" in st: assert st["hide_tablet"] == "hidden-tablet"
    h = els[_eid(by_fid(r)["t1"].id)]["settings"]
    assert h["typography_font_size_tablet"]["size"] > h["typography_font_size_mobile"]["size"]   # bigger text on tablets

def test_centred_headings_stay_centred_and_corner_icons_stay_small_on_phones():
    f = {"name": "C", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 900), "fills": [], "children": [
             text("h", "Our Core Capabilities", 556, 100, 809, 90, size=80),          # box centred on the page
             text("l", "Featured Case Studies", 165, 300, 867, 90, size=80),          # left side of the page
             {"id": "ic", "type": "RECTANGLE", "name": "icon", "absoluteBoundingBox": BB(1754, 600, 181, 168),
              "fills": [{"type": "IMAGE", "imageRef": "ref_photo"}]}]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    assert m["h"].text.align_mobile == "center" and m["l"].text.align_mobile is None
    ic = m["ic"]
    assert ic.align_mobile == "end" and ic.responsive[0].box.width == 96             # small, stays at the right edge
    s = _settings(r, "ic")
    assert s["_flex_align_self_mobile"] == "flex-end" and s["_flex_align_self_tablet"] == "flex-end"
    assert s["_element_custom_width_mobile"]["size"] == 96

def test_lines_of_lists_end_at_their_last_visible_character():
    from backend.elementor.generator import _rich_html
    from backend.design_ir.schema import Text
    t = Text(content="Matter: \n       CPA, ROAS (Efficiency     \n       Ratio)", font_family="Inter", font_size=25,
             list_lines=[True, False, False])
    h = _rich_html(t, True)
    assert "Efficiency</p>" in h or "Efficiency<br>" in h                          # no run of spaces wrapping onto a line
    assert "Efficiency \u00a0" not in h

def _slider_file():
    def card(i, x):
        return {"id": f"c{i}", "type": "GROUP", "name": f"Card {i}", "absoluteBoundingBox": BB(x, 300, 1368, 631),
                "absoluteRenderBounds": BB(x, 300, max(0, min(1368, 1920 - x)), 631), "children": [
                    {"id": f"bg{i}", "type": "RECTANGLE", "name": "bg", "absoluteBoundingBox": BB(x, 300, 1368, 631),
                     "fills": [{"type": "SOLID", "color": RGB(0.9, 0.9, 0.9)}]},
                    dict(text(f"t{i}", f"Case study {i}", x + 57, 420, 462, 130, size=60),
                         absoluteRenderBounds=BB(x + 57, 420, 400, 130) if x + 57 < 1920 else None)]}
    return {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
            "absoluteBoundingBox": BB(0, 0, 1920, 1200), "fills": [], "children": [
                text("h", "Featured Case Studies", 163, 100, 867, 90, size=80), card(1, 163), card(2, 1598)]}}

def test_slider_card_past_the_page_edge_is_kept_and_its_row_scrolls():
    r = run("1:2", client=FakeClient(_slider_file())); m = by_fid(r)
    assert "t2" in m and m["t2"].text.content == "Case study 2"                    # hidden part of the slide kept
    row = next(n for n in r.ir.nodes if n.slider)
    assert row.slider and row.box.x + row.box.width <= 1920                        # row ends at the page edge
    s = _settings(r, None, row.id)
    assert s["overflow"] == "auto" and s["css_classes"] == "f2e-slider"
    st = next(n for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "style")
    assert "scroll-snap-type:x mandatory" in _settings(r, None, st.id)["html"]          # snaps card by card, no scrollbar
    assert any(w["code"] == "slide_kept" for w in r.warnings)

def test_overlapping_icon_and_card_keep_their_arrangement_scaled_on_phones():
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 900), "fills": [], "children": [
             {"id": "col", "type": "GROUP", "name": "step", "absoluteBoundingBox": BB(156, 100, 418, 360), "children": [
                 {"id": "ic", "type": "RECTANGLE", "name": "icon", "absoluteBoundingBox": BB(234, 100, 94, 94), "fills": [{"type": "IMAGE", "imageRef": "ref_icon"}]},
                 {"id": "card", "type": "RECTANGLE", "name": "card", "absoluteBoundingBox": BB(156, 143, 418, 316),
                  "fills": [{"type": "IMAGE", "imageRef": "ref_photo"}]}]}]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    ic, card = m["ic"].place, m["card"].place
    assert ic.mobile_keep and card.mobile_keep and card.mt < 0                      # overlap kept, scales with the screen
    si = _settings(r, "ic")
    assert si["_margin_mobile"] == si["_margin"] and si["_element_custom_width_mobile"]["unit"] == "%"
    sc = _settings(r, None, m["card"].id) if m["card"].type.value == "container" else _settings(r, "card")
    assert sc.get("_margin_mobile", sc.get("margin_mobile")) is not None
    grp = next(n for n in r.ir.nodes if n.max_w)
    assert grp.max_w == 418 and _settings(r, None, grp.id)["width_mobile"]["size"] == "min(100%, 418px)"   # never wider on tablets
    assert si["_css_classes"] == "f2e-img"                                       # no empty text line around the icon
    st = next(n for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "style")
    assert ".f2e-img,.f2e-img .elementor-widget-container{line-height:0}" in _settings(r, None, st.id)["html"]

def test_full_width_sections_reach_the_screen_edges_on_phones_without_extra_top_space():
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 1400), "fills": [], "children": [
             {"id": "hero", "type": "GROUP", "name": "hero", "absoluteBoundingBox": BB(0, 0, 1920, 700), "children": [
                 {"id": "bg", "type": "RECTANGLE", "name": "bg", "absoluteBoundingBox": BB(0, 0, 1920, 700),
                  "fills": [{"type": "SOLID", "color": RGB(0.1, 0.1, 0.1)}]},
                 text("h1", "Big headline here", 163, 60, 900, 90, size=72),
                 text("p1", "Some words below it", 163, 200, 700, 60, size=20)]},
             text("h2", "Next section", 163, 800, 900, 90, size=60)]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    sec = next(n for n in r.ir.nodes if n.parent_id and n.parent_id.startswith("body-") and n.type.value == "container")
    ss = _settings(r, None, sec.id)
    assert ss["margin_mobile"]["left"] == "-16" and ss["margin_mobile"]["right"] == "-16"
    assert ss["width_mobile"]["size"] == "calc(100% + 32px)"                      # background runs edge to edge
    lay = next(o.layout for o in sec.responsive if o.layout)
    assert m["h1"].place.mobile_mt + lay.padding[0] <= 32                         # padding + margin don't stack up

def test_logo_rows_share_the_width_on_phones_and_body_text_gets_smaller():
    r = run("1:2", client=FakeClient(freeform_file()))
    s2 = _settings(r, "t2")                                                       # 25px body text
    assert s2["typography_font_size_mobile"]["size"] == 18 and s2["typography_font_size_tablet"]["size"] == 22

def test_badge_row_stays_one_tidy_line_on_phones():
    imgs = [(163, 798, 121, 130), (326, 799, 96, 130), (480, 825, 215, 78), (753, 825, 197, 77)]
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 1100), "fills": [], "children": [
             text("h", "Headline", 163, 600, 900, 90, size=72)] + [
             {"id": f"b{i}", "type": "RECTANGLE", "name": f"badge {i}", "absoluteBoundingBox": BB(*bx),
              "fills": [{"type": "IMAGE", "imageRef": f"ref_b{i}"}]} for i, bx in enumerate(imgs)]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    shares = [m[f"b{i}"].mobile_share for i in range(4)]
    assert all(shares) and sum(shares) + 5 * 3 <= 100.01                          # fits with its 12px gaps
    assert all(m[f"b{i}"].place.mobile_mt == 0 for i in range(4))                  # same line, not staggered
    row = m["b0"].parent_id
    lay = next(o.layout for o in next(n for n in r.ir.nodes if n.id == row).responsive if o.layout)
    assert lay.padding[1] == lay.padding[3] == 0 and lay.wrap                     # its section already has the 16px sides


def _form_file():
    W = RGB(1, 1, 1)
    def fld(i, label, y):
        return {"id": f"g{i}", "type": "GROUP", "name": f"Group {i}", "absoluteBoundingBox": BB(1305, y, 426, 51), "children": [
            {"id": f"ic{i}", "type": "RECTANGLE", "name": "icon", "absoluteBoundingBox": BB(1321, y + 8, 24, 24),
             "fills": [{"type": "IMAGE", "imageRef": f"ref_ic{i}"}]},
            text(f"l{i}", label, 1360, y, 140, 40, size=20, color=W),
            {"id": f"ln{i}", "type": "LINE", "name": "Line", "absoluteBoundingBox": BB(1305, y + 51, 426, 0), "strokeWeight": 1,
             "strokes": [{"type": "SOLID", "color": W}]}]}
    card = {"id": "card", "type": "FRAME", "name": "Form card", "absoluteBoundingBox": BB(1277, 327, 481, 537),
            "fills": [{"type": "SOLID", "color": RGB(0.1, 0.1, 0.1)}], "children": [
                text("h", "Is your budget wasted?", 1302, 355, 432, 110, size=50, weight=700, color=W),
                fld(1, "Full name", 531), fld(2, "Email address", 611), fld(3, "Phone number", 691),
                {"id": "btn", "type": "GROUP", "name": "Button", "absoluteBoundingBox": BB(1305, 768, 426, 63), "children": [
                    {"id": "bg", "type": "RECTANGLE", "name": "bg", "absoluteBoundingBox": BB(1305, 768, 426, 63),
                     "fills": [{"type": "SOLID", "color": RGB(0.68, 0, 0)}]},
                    text("bt", "Get Free Growth Audit", 1380, 782, 280, 32, size=25, color=W, align="CENTER")]}]}
    return {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
            "absoluteBoundingBox": BB(0, 0, 1920, 1000), "fills": [], "children": [card]}}

def test_drawn_form_becomes_a_working_form_that_emails_through_the_plugin(tmp_path):
    r = run("1:2", client=FakeClient(_form_file())); m = by_fid(r)
    form = next(n for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "form")
    e = form.embed
    assert [(f.label, f.kind, f.required) for f in e.fields] == [("Full name", "text", True), ("Email address", "email", True),
                                                               ("Phone number", "tel", False)]
    assert e.button.text == "Get Free Growth Audit" and e.button.h == 63 and e.line == "#FFFFFF"
    assert e.fields[0].icon and e.fields[0].text_x == 55 and e.field_gap == 29 and e.button_gap == 26
    assert (form.box.x, form.box.y, form.box.width, form.box.height) == (1305, 531, 426, 300)   # same spot as in Figma
    assert "l1" not in m and "bt" not in m and m["h"].text.content.startswith("Is your")      # drawn layers replaced; heading kept
    assert any(w["code"] == "form_added" for w in r.warnings)
    h = _settings(r, None, form.id)["html"]
    assert '<form class="f2e-form"' in h and 'type="email"' in h and 'required' in h and "<script>" in h
    assert "f2e/v1/form" in h and 'class="f2e-hp"' in h                                     # plugin endpoint + spam trap
    # preview: same form, never a script
    from backend.preview.renderer import PreviewRenderer
    from backend.elementor.generator import ElementorGenerator
    pages = ElementorGenerator(PROFILE, {a.id: "https://x.test/" + a.id + ".png" for a in r.ir.assets}).generate_pages(r.ir)
    page = PreviewRenderer({}, "https://x.test/").render_page("t", pages[0].elements)
    assert '<form class="f2e-form"' in page and "<script" not in page

def test_export_ships_the_forms_plugin_and_steps_when_the_design_has_a_form():
    import io, zipfile
    from backend.elementor.export import build_package
    from backend.elementor.generator import ElementorGenerator
    r = run("1:2", client=FakeClient(_form_file()))
    pages = ElementorGenerator(PROFILE, {a.id: "https://x.test/" + a.id + ".png" for a in r.ir.assets}).generate_pages(r.ir)
    z = zipfile.ZipFile(io.BytesIO(build_package(pages, {}, [], PROFILE, "T", media_base="https://x.test/")))
    assert "figma-elementor-forms.zip" in z.namelist() and "## Forms" in z.read("IMPORT.md").decode()
    p = zipfile.ZipFile(io.BytesIO(z.read("figma-elementor-forms.zip")))
    php = p.read("figma-elementor-forms/figma-elementor-forms.php").decode()
    assert "Plugin Name:" in php and "register_rest_route( 'f2e/v1', '/form'" in php and "wp_mail(" in php
    assert "is_email" in php and "set_transient" in php                                     # checked and rate-limited
    r2 = run("1:2", client=FakeClient(freeform_file()))                                      # no form: no plugin
    pages2 = ElementorGenerator(PROFILE, {}).generate_pages(r2.ir)
    z2 = zipfile.ZipFile(io.BytesIO(build_package(pages2, {}, [], PROFILE, "T", media_base="https://x.test/")))
    assert "figma-elementor-forms.zip" not in z2.namelist()

def test_faint_full_width_decoration_sits_behind_its_section(tmp_path):
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 1600), "fills": [], "children": [
             {"id": "sec", "type": "FRAME", "name": "Section", "absoluteBoundingBox": BB(0, 0, 1920, 1250),
              "fills": [{"type": "SOLID", "color": RGB(0.5, 0, 0)}], "children": [
                  text("t", "Our Core Capabilities", 556, 70, 809, 90, size=72),
                  {"id": "clouds", "type": "GROUP", "name": "Clouds", "opacity": 0.2, "absoluteBoundingBox": BB(0, 820, 1920, 528),
                   "children": [{"id": "cv", "type": "VECTOR", "name": "v", "absoluteBoundingBox": BB(0, 820, 1920, 528)}]}]},
             text("n", "Next section", 163, 1350, 900, 90, size=60)]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    c = m["clouds"]; d = c.decor
    assert d.bottom and d.y == -98 and abs(d.w - 100) < 0.01                                # 98px past the section's bottom
    s = _settings(r, "clouds")
    assert s["_position"] == "absolute" and s["_offset_orientation_v"] == "end" and s["_offset_y_end"]["size"] == -98
    assert s["_z_index"] == 0 and "f2e-decor" in s["_css_classes"]
    kids = [n.id for n in r.ir.nodes if n.parent_id == c.parent_id]
    assert kids[0] == c.id                                                                   # first: under the content
    ps = _settings(r, None, c.parent_id)
    assert ps["z_index"] == 0 and ps["overflow"] == "hidden"                                 # behind the text, cut at the edge

def test_case_studies_are_swiped_on_phones_and_dragged_with_a_mouse():
    r = run("1:2", client=FakeClient(_slider_file()))
    row = next(n for n in r.ir.nodes if n.slider)
    lay = next(o.layout for o in row.responsive if o.breakpoint == "mobile")
    assert lay.direction == "row" and not lay.wrap                                          # cards side by side, swiped
    cards = [n for n in r.ir.nodes if n.parent_id == row.id]
    assert cards and all(n.mobile_share == 88 for n in cards)                                # next card peeks in
    s = _settings(r, None, cards[0].id) if cards[0].type.value == "container" else _settings(r, cards[0].figma_id)
    assert s["_flex_size_mobile"] == "none"                                                  # never squeezed
    st = next(n for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "style")
    h = _settings(r, None, st.id)["html"]
    assert "pointerdown" in h and "scroll-snap-type:x mandatory" in h

def test_preview_places_the_form_at_its_figma_spot_like_wordpress(tmp_path):
    r = run("1:2", client=FakeClient(_form_file()))
    info = PreviewStore(tmp_path).create(r.ir, profile=PROFILE, title="x", assets=r.assets)
    page = PreviewStore(tmp_path).get_file(info.project_id, info.token, "index.html")[0].decode()
    form = next(n for n in r.ir.nodes if n.type.value == "embed" and n.embed.kind == "form")
    w = f"width:{round(form.place.w, 2):g}%;max-width:none;margin:{form.place.mt:g}% 0% 0% {form.place.ml:g}%"
    assert w in page                                                                        # its Figma width and spot, not shrunk

def test_button_label_and_its_arrow_stay_on_one_centred_line_on_phones():
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 600), "fills": [], "children": [
             text("h", "Ready to break through?", 556, 100, 809, 90, size=60),
             text("cta", "BOOK YOUR STRATEGY CALL", 773, 300, 327, 35, size=24),
             {"id": "arr", "type": "RECTANGLE", "name": "arrow", "absoluteBoundingBox": BB(1121, 305, 25, 25),
              "fills": [{"type": "IMAGE", "imageRef": "ref_arrow"}]}]}}
    r = run("1:2", client=FakeClient(f)); m = by_fid(r)
    row = next(n for n in r.ir.nodes if n.id == m["cta"].parent_id)
    lay = next(o.layout for o in row.responsive if o.breakpoint == "mobile")
    assert lay.direction == "row" and not lay.wrap and lay.cross_align == "center"
    assert m["cta"].place.mobile_mt == 0 and m["arr"].place.mobile_mt == 0 and m["arr"].place.mobile_ml == 21

def test_step_card_group_scales_as_a_whole_text_and_spacing_included():
    f = {"name": "S", "document": {"id": "1:2", "type": "FRAME", "name": "Website", "clipsContent": True,
         "absoluteBoundingBox": BB(0, 0, 1920, 900), "fills": [], "children": [
             {"id": "col", "type": "GROUP", "name": "step", "absoluteBoundingBox": BB(156, 100, 418, 360), "children": [
                 {"id": "ic", "type": "RECTANGLE", "name": "icon", "absoluteBoundingBox": BB(234, 100, 94, 94), "fills": [{"type": "IMAGE", "imageRef": "ref_icon"}]},
                 text("lbl", "STEP 1", 351, 113, 160, 60, size=48, weight=700),
                 {"id": "card", "type": "FRAME", "name": "card", "absoluteBoundingBox": BB(156, 143, 418, 316), "fills": [],
                  "children": [text("tt", "The Audit", 182, 260, 239, 64, size=50, weight=700),
                               text("tb", "We build a roadmap based on unit economics.", 182, 340, 287, 90, size=20)]}]}]}}
    r = run("1:2", client=FakeClient(f))
    s = _settings(r, "tt")
    assert "calc(min(100vw - 32px, 418px) * 0.11962)" in s["typography_font_size_mobile"]["size"]   # 50/418 of the group
    assert s["typography_font_size_tablet"] == s["typography_font_size_mobile"]
    ls = _settings(r, "lbl")
    assert "418px) * 0.11483" in ls["typography_font_size_mobile"]["size"]                    # STEP label scales with its icon
    card = next(n for n in r.ir.nodes if n.figma_id == "card" or n.figma_id.startswith("card:"))
    if card.type.value == "container":
        cs = _settings(r, None, card.id)
        assert cs["padding_mobile"]["unit"] == "%"                                            # spacing scales too

def test_drawn_shapes_and_pictures_keep_their_proportions_on_laptops():
    r = run("1:2", client=FakeClient(freeform_file()))
    s = _settings(r, "badge")
    assert s["height"]["size"].endswith("vw")                                                 # height follows the page width
    shapes = [n for n in r.ir.nodes if n.type.value == "container" and n.place is not None
              and any(f.kind == "image" and (f.asset_ref or "").startswith("gfx-") for f in n.style.fills)]
    for n in shapes:
        assert _settings(r, None, n.id)["min_height"]["size"].endswith("vw")


# ------------------------------------------------------------------ .fig upload (no token, no Figma access)
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

def _tiny_fig() -> bytes:
    return (FIXTURES / "tiny.fig").read_bytes()

def test_fig_reader_decodes_a_real_figma_file():
    from backend.figma.figfile import read_fig, FigFileError
    msg, meta, images = read_fig(_tiny_fig())
    types = [n.get("type") for n in msg["nodeChanges"]]
    assert "DOCUMENT" in types and "CANVAS" in types and len(msg["blobs"]) > 0
    for bad in (b"", b"hello world, not a figma file", b"PK\x03\x04broken"):
        with pytest.raises(FigFileError): read_fig(bad)

def test_fig_tree_matches_the_figma_api_shape():
    from backend.figma.figfile import read_fig
    from backend.figma.figtree import FigTree
    msg, _, _ = read_fig(_tiny_fig())
    doc = FigTree(msg).document()
    assert doc["type"] == "DOCUMENT" and doc["children"][0]["type"] == "CANVAS"
    layers = []
    def walk(n):
        layers.append(n)
        for c in n.get("children", []): walk(c)
    walk(doc)
    shape = next(n for n in layers if n["type"] not in ("DOCUMENT", "CANVAS", "FRAME", "GROUP"))
    b = shape["absoluteBoundingBox"]
    assert b["width"] > 0 and b["height"] > 0 and "fills" in shape and "strokes" in shape

def test_fig_upload_endpoint_converts_without_token(api):
    r = api.post("/figma/upload", headers={"x-api-key": "k", "Content-Type": "application/octet-stream"}, content=_tiny_fig())
    assert r.status_code == 200, r.text
    assert r.json()["preview_url"] and r.json()["pages"]
    bad = api.post("/figma/upload", headers={"x-api-key": "k"}, content=b"not a fig file at all")
    assert bad.status_code == 400 and "fig" in bad.json()["detail"].lower()
    assert api.post("/figma/upload", content=_tiny_fig()).status_code == 401              # app key still required
    page = api.get("/").text
    assert 'id="ffile"' in page and "Save local copy" in page
