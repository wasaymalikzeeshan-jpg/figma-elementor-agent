# Architecture
IR (Pydantic) -> ElementorGenerator -> pages[] (Elementor element trees)
  -> validate_document(profile) -> PreviewStore (v1, v2, ... per project; document.json is the source of truth)
       -> PreviewRenderer -> static HTML (served at /preview/{id}/{token}/)
       -> build_package   -> export zip
Element ids are deterministic per IR node (id_map in document.json) so repair can target single elements.
Optional future WordPress deployment lives only under backend/wordpress/.
- Figma: backend/figma/client.py (REST, stdlib only) -> backend/figma/importer.py (Figma JSON -> IR + asset bytes) -> POST /figma/import -> PreviewStore
- Dashboard: backend/api/dashboard.html served at / (same origin as previews, so the preview iframe is allowed)
