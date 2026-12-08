import base64, io, json, os, re, zipfile
import pytest
from fastapi.testclient import TestClient
from backend.design_ir.schema import *
from backend.elementor.profiles import ElementorProfile
from backend.preview.renderer import PreviewRenderer
from backend.preview.store import BuildError, PreviewNotFound, PreviewStore

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
B = lambda w=100, h=50: Box(x=0, y=0, width=w, height=h)
PROFILE = ElementorProfile.from_version("3.28.0")

def multipage_ir(**over):
    nodes = [
        Node(id="pg_home", figma_id="1", type=NodeType.PAGE, name="Home", box=B(1440, 900)),
        Node(id="pg_about", figma_id="2", type=NodeType.PAGE, name="About Us", box=B(1440, 900)),
        Node(id="hero", figma_id="3", parent_id="pg_home", type=NodeType.SECTION, box=B(1440, 600),
             layout=Layout(mode="flex", direction="row", gap=24, padding=(80, 40, 80, 40)),
             style=Style(fills=[Fill(color="#112233")]),
             responsive=[ResponsiveOverride(breakpoint="mobile", inferred=True, layout=Layout(mode="flex", direction="column", gap=8, padding=(16, 16, 16, 16)))]),
        Node(id="h1", figma_id="4", parent_id="hero", type=NodeType.TEXT, box=B(),
             text=Text(content="Exact <Headline> & more", font_family="Inter", font_size=48, font_weight=700, color="#ffffff")),
        Node(id="img", figma_id="5", parent_id="hero", type=NodeType.IMAGE, box=B(320, 200), asset_ref="a1"),
        Node(id="cta", figma_id="6", parent_id="hero", type=NodeType.BUTTON, box=B(), link_page_id="pg_about",
             text=Text(content="About us", font_family="Inter", font_size=16)),
        Node(id="t2", figma_id="7", parent_id="pg_about", type=NodeType.TEXT, box=B(),
             text=Text(content="About page body", font_family="Inter", font_size=16)),
    ]
    return DesignIR(project_id="p", source_file_key="k", fidelity=ImportFidelity.STRUCTURED, nodes=nodes,
                    assets=[Asset(id="a1", kind="png", storage_key="x")], **over)

@pytest.fixture
def store(tmp_path):
    t = [1000.0]
    s = PreviewStore(tmp_path / "pv", ttl=3600, clock=lambda: t[0]); s.t = t; return s

def make(store, **kw): return store.create(multipage_ir(), profile=PROFILE, title="Demo", assets={"a1": PNG}, **kw)

def test_multi_page_navigation_and_content(store):
    i = make(store); assert i.pages == ["index", "about-us"]
    home, _ = store.get_file(i.project_id, i.token, "index.html")
    assert b'href="about-us.html"' in home and b"Exact &lt;Headline&gt; &amp; more" in home
    assert b"About page body" in store.get_file(i.project_id, i.token, "about-us.html")[0]

def test_assets_served_and_responsive_css(store):
    i = make(store); home = store.get_file(i.project_id, i.token, "index.html")[0].decode()
    src = re.search(r'<img class="[^"]+" src="(assets/[^"]+)"', home).group(1)
    data, ct = store.get_file(i.project_id, i.token, src); assert data == PNG and ct == "image/png"
    assert "@media (max-width:767px)" in home and "flex-direction:column" in home

def test_preview_matches_export_document(store):
    i = make(store)
    z = zipfile.ZipFile(io.BytesIO(store.export_zip(i.project_id)))
    tpl = json.loads(z.read("templates/index.json"))
    doc = json.loads((store._dir(i.project_id) / "v1" / "document.json").read_text())
    assert tpl["content"] == doc["pages"][0]["elements"]       # single source of truth
    assert json.loads(z.read("templates/about-us.json"))["content"] == doc["pages"][1]["elements"]

def test_export_package_contents(store):
    i = make(store); z = zipfile.ZipFile(io.BytesIO(store.export_zip(i.project_id))); names = z.namelist()
    assert "IMPORT.md" in names and "f2e-manifest.json" in names and any(n.startswith("assets/") for n in names)
    man = json.loads(z.read("f2e-manifest.json"))
    assert man["elementor_target"] == "3.28.0" and "custom CSS" in man["not_included"]
    for k, h in man["files"].items():
        import hashlib; assert hashlib.sha256(z.read(k)).hexdigest() == h
    tpl = json.loads(z.read("templates/index.json"))
    assert tpl["type"] == "page" and "/about-us/" in json.dumps(tpl)

def test_wrong_token_and_bad_ids_are_404(store):
    i = make(store)
    for pid, tok in [(i.project_id, "nope"), ("../../etc", i.token), ("0" * 16, i.token)]:
        with pytest.raises(PreviewNotFound): store.get_file(pid, tok, "index.html")

def test_path_traversal_blocked(store):
    i = make(store)
    for rel in ["../meta.json", "assets/../../meta.json", "document.json", "v1/document.json", "assets/%2e%2e/x", "/etc/passwd"]:
        with pytest.raises(PreviewNotFound): store.get_file(i.project_id, i.token, rel)

def test_expiry_and_cleanup(store):
    i = make(store); store.t[0] += 3601
    with pytest.raises(PreviewNotFound): store.get_file(i.project_id, i.token, "index.html")
    with pytest.raises(PreviewNotFound): store.export_zip(i.project_id)
    assert store.cleanup_expired() == 1 and not store._dir(i.project_id).exists()

def test_delete(store):
    i = make(store); store.delete(i.project_id)
    with pytest.raises(PreviewNotFound): store.get_file(i.project_id, i.token, "index.html")

def test_regenerate_versions_and_rollback(store):
    i = make(store); ir2 = multipage_ir()
    ir2.nodes[3].text.content = "Corrected headline"
    j = store.regenerate(i.project_id, ir2, profile=PROFILE, assets={"a1": PNG})
    assert j.version == 2 and j.token is None
    assert b"Corrected headline" in store.get_file(i.project_id, i.token, "index.html")[0]
    store.rollback(i.project_id, 1)
    assert b"Exact &lt;Headline&gt;" in store.get_file(i.project_id, i.token, "index.html")[0]
    with pytest.raises(PreviewNotFound): store.rollback(i.project_id, 99)

def test_failed_regenerate_keeps_old_version_live(store):
    i = make(store)
    with pytest.raises(BuildError): store.regenerate(i.project_id, multipage_ir(), profile=PROFILE, assets={"a1": b"not a png"})
    assert store.versions(i.project_id) == {"current": 1, "versions": [1]}
    assert b"Exact" in store.get_file(i.project_id, i.token, "index.html")[0]

def test_version_pruning(tmp_path):
    s = PreviewStore(tmp_path, max_versions=2); i = s.create(multipage_ir(), profile=PROFILE, assets={"a1": PNG})
    for _ in range(3): s.regenerate(i.project_id, multipage_ir(), profile=PROFILE, assets={"a1": PNG})
    assert s.versions(i.project_id)["versions"] == [3, 4]

def test_asset_content_must_match_type(store):
    with pytest.raises(BuildError): store.create(multipage_ir(), profile=PROFILE, assets={"a1": b"<html>x</html>"})

def test_missing_asset_warns_and_shows_placeholder(store):
    i = store.create(multipage_ir(), profile=PROFILE, assets={})
    assert any(w["code"] == "asset_missing" for w in i.warnings) and any(w["code"] == "asset_unresolved" for w in i.warnings)
    assert b"e-missing-image" in store.get_file(i.project_id, i.token, "index.html")[0]

def test_renderer_neutralises_hostile_document():
    r = PreviewRenderer({"/about/": "about.html"}, "https://x.invalid/")
    doc = [{"id": "abcdef0", "elType": "widget", "widgetType": "text-editor", "settings": {
        "editor": '<p onclick="x()">hi<script>alert(1)</script><a href="javascript:alert(1)">l</a><img src=x onerror=y></p>',
        "typography_font_family": 'x";}</style><script>alert(1)</script>', "text_color": "red;background:url(//evil)"}, "elements": []},
        {"id": "abcdef1", "elType": "widget", "widgetType": "image", "settings": {"image": {"url": "https://evil.example/x.png"}}, "elements": []}]
    out = r.render_page("T</title><script>", doc)
    assert "<script" not in out and "onclick" not in out and "javascript:" not in out and "onerror" not in out
    assert "evil" not in out and "<title>T&lt;/title&gt;&lt;script&gt;</title>" in out

# ---------------- HTTP-level acceptance flow ----------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("F2E_API_KEY", "secret"); monkeypatch.setenv("F2E_PUBLIC_BASE", "http://testserver")
    from backend.api.main import app
    app.state.store = PreviewStore(tmp_path / "pv"); return TestClient(app)

H = {"x-api-key": "secret"}
def body(): return {"ir": multipage_ir().model_dump(mode="json"), "title": "Demo", "assets_b64": {"a1": base64.b64encode(PNG).decode()}}

def test_full_flow_without_any_wordpress(client):
    r = client.post("/previews", json=body(), headers=H); assert r.status_code == 200, r.text
    d = r.json(); url = d["preview_url"].replace("http://testserver", "")
    page = client.get(url); assert page.status_code == 200 and "Exact" in page.text
    assert page.headers["content-security-policy"].startswith("default-src 'none'") and page.headers["x-robots-tag"] == "noindex"
    assert client.get(url + "about-us.html").status_code == 200
    assert client.get(url + re.search(r'src="(assets/[^"]+)"', page.text).group(1)).headers["content-type"] == "image/png"
    b = body(); b["ir"]["nodes"][3]["text"]["content"] = "Fixed by AI"
    assert client.post(f"/previews/{d['project_id']}/regenerate", json=b, headers=H).json()["version"] == 2
    assert "Fixed by AI" in client.get(url).text
    z = client.get(f"/previews/{d['project_id']}/export.zip", headers=H)
    assert z.status_code == 200 and "templates/index.json" in zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert client.delete(f"/previews/{d['project_id']}", headers=H).status_code == 200
    assert client.get(url).status_code == 404

def test_management_requires_key(client, monkeypatch):
    assert client.post("/previews", json=body()).status_code == 401
    assert client.post("/previews", json=body(), headers={"x-api-key": "bad"}).status_code == 401
    monkeypatch.delenv("F2E_API_KEY"); assert client.post("/previews", json=body(), headers=H).status_code == 503

def test_api_rejects_bad_input(client):
    b = body(); b["assets_b64"] = {"a1": "!!!"}; assert client.post("/previews", json=b, headers=H).status_code == 422
    b = body(); b["elementor_version"] = "3.10.0"; assert client.post("/previews", json=b, headers=H).status_code == 422
    b = body(); b["elementor_version"] = "../x"; assert client.post("/previews", json=b, headers=H).status_code == 422
    assert client.post("/previews/zzzz/regenerate", json=body(), headers=H).status_code == 404

def test_home_is_index_and_page_list_is_separate(store):
    i = make(store)
    assert b"Exact" in store.get_file(i.project_id, i.token, "")[0]          # root URL serves Home
    assert b"about-us.html" in store.get_file(i.project_id, i.token, "_pages.html")[0]
