# figma-elementor-agent — WordPress-independent preview architecture

Primary flow (no WordPress hosting, staging, credentials or API at any stage):
Figma link → Figma REST API → Design IR → **Elementor-compatible document (single source of truth)** →
(a) preview renderer → unique tokenised preview URL, and (b) Elementor export zip.
Preview and export are built from the same stored `document.json`; a test asserts they are identical.

**Put it online:** see [documentation/DEPLOY.md](documentation/DEPLOY.md) (GitHub + Render, free).
**Run on Windows:** double-click `start-windows.bat`, then open http://127.0.0.1:8000/ (app key: `local-dev-only-please-change`).

## Verified (`python -m pytest tests`: 77 passed; plus a real-Chromium check of the dashboard and previews)
- **Web dashboard** at `/`: app key, Figma link + token, Convert, Desktop/Tablet/Mobile preview, page switcher,
  conversion notes, Elementor ZIP download, recent previews, demo button that needs no Figma
- **Figma import** (`POST /figma/import`): link parsing (file, design, proto, branch, node-id), read-only REST
  client, image fills downloaded, vectors/icons rasterised to PNG by Figma, host allow-list for downloads,
  friendly errors for a bad token, missing file or rate limit; the token is never stored
- **Figma → IR mapping:** top-level frames → pages; Auto Layout → exact flex (direction, gap, padding,
  alignment, grid); frames without Auto Layout → rows stacked by position (flagged); text styles; buttons
  (layers named button/btn/cta with one text) with prototype links to other pages; full-size background
  rectangles or photos; layers drawn on top of a shape/photo become its children (text over images, shape+text
  buttons); layers keep their left offset and Figma text widths; hidden layers skipped; inferred mobile layout
  (16px sides, wide rows stack), flagged as inferred; "Download design data" button for troubleshooting
- Design IR validation; version-aware Elementor generator (flex, grid + fallback, responsive overrides, page links)
- Multi-page preview with navigation, assets, responsive CSS; unguessable URL token; expiry; cleanup; delete
- Regenerate after corrections, version history, rollback; a failed regenerate leaves the live version untouched
- Export package: per-page template JSON, assets, manifest with sha256, IMPORT.md
- Security: management API key, hostile-document sanitising, CSP/nosniff/noindex, path-traversal and token tests
- Test asserting core code never imports or needs WordPress

## NOT done / NOT verified
- **Not yet run against the live Figma API.** Tests use responses shaped like Figma's documented API;
  the first real import on the hosted app is the live test.
- **Export not imported into real Elementor.** The template shape and settings keys are my model of Elementor's
  format. This is the biggest open risk; it needs a test on a real install (a local one is fine, no staging needed).
- Figma import limits: layers that only partly overlap (not fully on top of another layer) are placed side by side;
  gradients (first colour used), mixed text styles inside one text box and wrapping Auto Layout are simplified
  and reported as notes.
- Not built yet: file upload, AI Design Understanding/Responsive agents, Figma-vs-preview visual comparison,
  auto-repair loop, DB, Celery, user accounts.
- Global design settings and custom CSS are not exported (listed under `not_included` in the manifest).
- Preview fonts: font families are referenced by name only; web fonts are not bundled.
- Storage is local disk (on free hosting it is wiped on restart). S3-style hosting and per-user access are not implemented.

## Running
`F2E_API_KEY=... uvicorn backend.api.main:app`  — env: `F2E_PREVIEW_DIR`, `F2E_PREVIEW_TTL`, `F2E_PUBLIC_BASE`.
Tests: `pip install -r requirements-dev.txt` then `python -m pytest tests`.
Optional WordPress containers: `docker compose -f infrastructure/docker-compose.yml --profile wp-optional up` (untested).
