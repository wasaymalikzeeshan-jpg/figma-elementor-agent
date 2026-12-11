"""Export package: Elementor template JSON per page + assets + manifest + import guide.

Uses Elementor's template file shape (version/title/type/content/page_settings). Import checked against a
real WordPress + Elementor 4.5 install (tests/wordpress/README.md).
"""
from __future__ import annotations
import hashlib, io, json, zipfile
from pathlib import Path
from .generator import ASSET_BASE, Page
from .profiles import ElementorProfile

TEMPLATE_VERSION = "0.4"

IMPORT_GUIDE = """# Importing this package into WordPress + Elementor
No WordPress connection was used to create this package.

1. Upload every file in `assets/` to the Media Library or a folder under wp-content/uploads.
2. Image URLs in the templates start with `{base}`. Replace that prefix with the real URL of
   the uploaded files BEFORE importing (e.g. WP-CLI `wp search-replace`, or edit the JSON).
   `f2e-manifest.json` lists every asset and its sha256.
3. In WordPress: Templates > Saved Templates > Import Templates, and select each file in `templates/`.
4. Insert the saved template into a page ("Add Template" in the Elementor editor).
5. Links between pages use paths such as `/about/`; create pages with matching slugs.
Target Elementor version: {version}. Review `warnings` in the manifest before publishing.
"""


IMPORT_AUTO = """# Importing this package into WordPress + Elementor
Images are linked to {base} and Elementor copies them into your Media Library during the import,
so you do NOT need to upload the `assets/` folder (it is included as a backup).

1. WordPress dashboard: Templates > Saved Templates > Import Templates, choose a file from `templates/`.
   Do this soon after downloading: a free-plan converter can forget its images when it restarts.
2. Pages > Add New > Edit with Elementor > folder icon > My Templates > Insert.
3. Publish. Links between pages use paths such as `/about/`; create pages with matching slugs.
If an image shows as a grey placeholder, the converter could not be reached during the import:
convert again, download a fresh ZIP and import again (or upload that image from `assets/` yourself).
Target Elementor version: {version}. Review `warnings` in the manifest before publishing.
"""


FORMS_GUIDE = """
## Forms
This design has a form. It works with free Elementor, but WordPress needs the small plugin in this ZIP to send it:
1. WordPress dashboard: Plugins > Add New Plugin > Upload Plugin, choose `figma-elementor-forms.zip`, Install, Activate.
2. Submissions are e-mailed to your administration e-mail. To use another address: Settings > General >
   "Form submissions e-mail".
3. Send one test message from the published page. If it does not arrive, your host may block PHP e-mail:
   install an SMTP plugin (for example "WP Mail SMTP") and try again.
Without the plugin, visitors see "Sorry, it could not be sent", so a message is never lost without anyone knowing.
"""
PLUGIN = Path(__file__).resolve().parent / "wp_plugin" / "figma-elementor-forms.php"


def _plugin_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("figma-elementor-forms/figma-elementor-forms.php", PLUGIN.read_bytes())
    return out.getvalue()


def _has_form(elements) -> bool:
    if isinstance(elements, dict):
        if (elements.get("settings") or {}).get("_f2e_embed", {}).get("kind") == "form": return True
        return _has_form(elements.get("elements") or [])
    return any(_has_form(e) for e in elements) if isinstance(elements, list) else False


def build_template(page: Page, title: str) -> dict:
    return {"version": TEMPLATE_VERSION, "title": f"{title} - {page.title}", "type": "page",
            "content": page.elements, "page_settings": []}


def build_package(pages: list[Page], assets: dict[str, bytes], warnings: list[dict],
                  profile: ElementorProfile, title: str, media_base: str | None = None) -> bytes:
    buf = io.BytesIO()
    files = {f"templates/{p.slug}.json": json.dumps(build_template(p, title), indent=2, ensure_ascii=False).encode() for p in pages}
    for name, data in assets.items(): files[f"assets/{name}"] = data
    manifest = {
        "generator": "figma-elementor-agent", "title": title,
        "elementor_target": ".".join(map(str, profile.version)),
        "asset_base_placeholder": None if media_base else ASSET_BASE,
        "image_base": media_base,
        "pages": [{"slug": p.slug, "title": p.title, "link_path": p.path, "template": f"templates/{p.slug}.json"} for p in pages],
        "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
        "warnings": warnings,
        "not_included": ["global design settings", "custom CSS", "Elementor Kit manifest", "web fonts"],
    }
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in files.items(): z.writestr(k, v)
        z.writestr("f2e-manifest.json", json.dumps(manifest, indent=2))
        guide = IMPORT_AUTO if media_base else IMPORT_GUIDE
        forms = any(_has_form(p.elements) for p in pages)
        if forms: z.writestr("figma-elementor-forms.zip", _plugin_zip())
        z.writestr("IMPORT.md", guide.format(base=media_base or ASSET_BASE, version=manifest["elementor_target"]) + (FORMS_GUIDE if forms else ""))
    return buf.getvalue()
