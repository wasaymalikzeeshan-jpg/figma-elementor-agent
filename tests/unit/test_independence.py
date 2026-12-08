import pathlib, re
ROOT = pathlib.Path(__file__).resolve().parents[2] / "backend"

def test_core_never_imports_wordpress_or_needs_credentials():
    bad = []
    for f in ROOT.rglob("*.py"):
        rel = f.relative_to(ROOT).parts
        if rel[0] == "wordpress": continue
        t = f.read_text()
        if re.search(r"(from|import)\s+backend\.wordpress|application[_ ]password|WP_PASSWORD|wp-json", t, re.I): bad.append(str(f))
    assert bad == []
