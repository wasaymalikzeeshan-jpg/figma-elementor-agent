import pytest
from backend.design_ir.schema import *
from backend.elementor.generator import ElementorGenerator, UnsupportedProfile
from backend.elementor.profiles import ElementorProfile
from backend.elementor.validator import validate_document

B = lambda w=100, h=50: Box(x=0, y=0, width=w, height=h)

def sample_ir():
    return DesignIR(project_id="p", source_file_key="k", fidelity=ImportFidelity.STRUCTURED,
        assets=[Asset(id="a1", kind="png", storage_key="s/a1.png")],
        nodes=[
          Node(id="hero", figma_id="1:1", type=NodeType.SECTION, box=B(1440, 600),
               layout=Layout(mode="flex", direction="column", gap=24, padding=(80, 40, 80, 40), main_align="center", cross_align="center"),
               style=Style(fills=[Fill(color="#112233")], radius=(8, 8, 8, 8))),
          Node(id="h1", figma_id="1:2", parent_id="hero", type=NodeType.TEXT, box=B(),
               text=Text(content="Exact Headline", font_family="Inter", font_size=48, font_weight=700, line_height=56, letter_spacing=-1)),
          Node(id="p1", figma_id="1:3", parent_id="hero", type=NodeType.TEXT, box=B(),
               text=Text(content="Body copy.", font_family="Inter", font_size=16)),
          Node(id="img", figma_id="1:4", parent_id="hero", type=NodeType.IMAGE, box=B(), asset_ref="a1"),
          Node(id="cta", figma_id="1:5", parent_id="hero", type=NodeType.BUTTON, box=B(),
               text=Text(content="Get started", font_family="Inter", font_size=16)),
          Node(id="grid", figma_id="1:6", parent_id="hero", type=NodeType.CONTAINER, box=B(),
               layout=Layout(mode="grid", grid_columns=3)),
          Node(id="abs", figma_id="1:7", parent_id="hero", type=NodeType.CONTAINER, box=B(), layout=Layout(mode="absolute")),
        ])

def gen(version="3.28.0"):
    g = ElementorGenerator(ElementorProfile.from_version(version)); return g, g.generate(sample_ir())

def test_output_validates():
    _, doc = gen(); assert validate_document(doc) == []
def test_text_preserved_exactly():
    _, doc = gen(); kids = doc[0]["elements"]
    assert kids[0]["widgetType"] == "heading" and kids[0]["settings"]["title"] == "Exact Headline"
    assert kids[0]["settings"]["typography_font_family"] == "Inter"
    assert kids[1]["widgetType"] == "text-editor" and kids[1]["settings"]["editor"] == '<p style="margin:0">Body copy.</p>'  # inline: themes add margins Figma has not
def test_native_widgets_no_html_widget():
    _, doc = gen()
    def types(e): return [e.get("widgetType")] + [t for c in e.get("elements", []) for t in types(c)]
    assert "html" not in types(doc[0])
def test_autolayout_to_flex():
    _, doc = gen(); s = doc[0]["settings"]
    assert s["flex_direction"] == "column" and s["flex_justify_content"] == "center" and s["background_color"] == "#112233"
def test_grid_on_new_elementor():
    _, doc = gen("3.28.0"); assert doc[0]["elements"][4]["settings"]["container_type"] == "grid"
def test_grid_falls_back_with_warning():
    g, doc = gen("3.20.0")
    assert doc[0]["elements"][4]["settings"].get("flex_wrap") == "wrap"
    assert any(w["code"] == "grid_fallback" for w in g.warnings)
def test_absolute_layout_warns():
    g, _ = gen(); assert any(w["code"] == "absolute_layout" and w["node"] == "abs" for w in g.warnings)
def test_old_elementor_rejected():
    with pytest.raises(UnsupportedProfile): ElementorGenerator(ElementorProfile.from_version("3.10.0"))
def test_ids_deterministic_and_traceable():
    g1, d1 = gen(); g2, d2 = gen()
    assert d1 == d2 and set(g1.id_map.values()) == {n.id for n in sample_ir().nodes}
def test_validator_catches_problems():
    bad = [{"id": "XX", "elType": "widget", "widgetType": "nope", "settings": {}, "elements": [{}]}]
    assert len(validate_document(bad)) >= 3
