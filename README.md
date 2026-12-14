# figma-elementor-agent — WordPress-independent preview architecture

Primary flow (no WordPress hosting, staging, credentials or API at any stage):
Figma link → Figma REST API → Design IR → **Elementor-compatible document (single source of truth)** →
(a) preview renderer → unique tokenised preview URL, and (b) Elementor export zip.
Preview and export are built from the same stored `document.json`; a test asserts they are identical.

**Put it online:** see [documentation/DEPLOY.md](documentation/DEPLOY.md) (GitHub + Render, free).
**Run on Windows:** double-click `start-windows.bat`, then open http://127.0.0.1:8000/ (app key: `local-dev-only-please-change`).

## Verified (`python -m pytest tests`: 126 passed; real-Chromium check of dashboard and previews; real WordPress + Elementor 4.5 import, see tests/wordpress)
- **Web dashboard** at `/`: app key, Figma link + token, Convert, Desktop/Tablet/Mobile preview, page switcher,
  conversion notes, Elementor ZIP download, recent previews, demo button that needs no Figma
- **Check accuracy** (dashboard button, `backend/api/qa.js`): measures every text/image/button against its Figma
  position at the frame width (score = share within 10px and 12% size), then checks 17 screen widths (320–2560, incl. 390, 430, 820, 1600) for
  sideways scrolling, cut-off text, overlaps, stretched images, small tap targets, tiny text and laptop text wrapping
  more than in Figma; optional Figma-render overlay with an opacity slider
- **Images import by themselves:** the Elementor ZIP links every image to this app (`/media/<hash>.png`, public,
  kept 30 days); Elementor's importer copies them into the WordPress Media Library. Set `F2E_PUBLIC_URL` if the app
  is not on Render (Render's `RENDER_EXTERNAL_URL` is used automatically)
- **Elementor-faithful output:** paragraph spacing zeroed inline (themes add margins), explicit no-wrap rows
  (Elementor wraps rows on phones by default), row items keep their Figma width, phone-only artwork stored where
  Elementor's importer picks it up
- **Live-site motion (free Elementor, no Pro):** header menu text -> hamburger menu on phones (HTML widget, no
  JavaScript; links /about-us/ etc. + phone number); ticker strips -> endlessly scrolling lines in alternating
  directions (HTML widget, CSS); statistics such as $125M+ -> Elementor Counter widget counting up over 2 s; the main
  headline's last two words type themselves out (CSS on an ordinary heading). Dashboard switch "Add live-site
  animations" (API `animations: false`) keeps everything static; the phone menu is always added
- **Tablets (768-1024px) use the stacked phone layout** with their own larger text sizes (a desktop free-form
  layout shrunk to tablet width splits words); desktop menu words are real links, the hamburger shows on tablets
  and phones only
- **Pictures Figma crops or turns** (e.g. one icon out of a sheet of icons) are taken from Figma's own render;
  corner decorations stay small on their side on phones; images keep natural proportions on tablets/phones;
  centred headings stay centred
- **Check accuracy** also flags words split over two lines
- **Sliders:** a card Figma shows only the edge of at the page edge (e.g. case study 2) is kept whole; its row
  scrolls sideways card by card: swipe on phones (each card 88% wide, the next one peeks in), trackpad or mouse
  drag on desktop, no scrollbar
- **Figma token on the server (optional):** set `FIGMA_TOKEN` in Render → Environment and the token box disappears
  from the app; a token pasted in the app still wins
- **Upload a .fig file (no token, no shared access):** in Figma use File → Save local copy… (if it is greyed
  out on a view-only file, first use "Duplicate to your drafts", then Save local copy from the copy), then
  "Convert .fig file" in the app. The file is read on the server (zip + kiwi format, zstd), images are taken
  from inside it, and the reference picture used for checking is drawn locally from the file's own shapes and
  letter outlines. Checked on the 163 MB "IGM - Website Design" file: the result equals the Figma-link result
  (174 of 174 parts, 0 differences). Limits: 200 MB per file; FigJam and Slides files are refused; radial
  gradients in the reference picture are approximate. New libraries: `zstandard`, `resvg-py`
- **Working forms (free Elementor):** a form drawn in Figma (fields with an icon, a placeholder such as "Email
  address" and an underline or box, then a button) becomes a real form in the same spot and look: required name and
  email, email/phone checks, "Sending..." state, success and error messages, spam trap. Submissions are e-mailed by
  the small plugin `figma-elementor-forms.zip` that comes inside the Elementor ZIP (install once; Settings >
  General > "Form submissions e-mail" sets the address; 10 messages per visitor per hour)
- **Proportions on every screen:** drawn shapes (icon circles, card outlines) and placed pictures scale their
  height with the page on laptops, like their width; a card-sized group (step icon + "STEP 1" + card) scales as a
  whole on tablets and phones, text and inner spacing included, so labels stay centred on their icons
- **Buttons with an arrow icon** keep the label and the arrow on one centred line on phones
- **Faint decorations kept:** large faint layers such as clouds or light beams (opacity under 35%) are drawn by
  Figma and placed behind their section's content at their Figma spot (they used to be left out)
- **Phones, spacing:** full-width sections with a background reach the screen edges; a section's top padding and
  its first layer's margin no longer stack up (logo near the top); badge/logo rows stay one tidy line; card-sized
  groups of overlapping layers (step icon on a card's border) keep their Figma arrangement, scaled with the screen
  and never wider than in Figma on tablets; small pictures get no empty text line around them (Elementor shows
  pictures inline, which added a few px under each icon)
- **Phones:** a small icon with its label (e.g. a step icon and "STEP 1") stays side by side; tall Figma line spacing capped when headings wrap; ticker/marquee rows (running past the page edge)
  show one phrase per line sized to the screen; artwork behind stacked text kept but faded
- **Exact placement:** free-form layers keep their Figma offsets as % of the frame width (negative margins keep
  overlaps); text scales between 1025px and the frame width (CSS clamp, Elementor 3.18+ custom unit) so laptop
  screens keep Figma's line breaks; images keep their Figma frame size and crop instead of stretching
- **Figma import** (`POST /figma/import`): link parsing (file, design, proto, branch, node-id), read-only REST
  client, image fills downloaded, vectors/icons rasterised to PNG by Figma, host allow-list for downloads,
  friendly errors for a bad token, missing file or rate limit; the token is never stored
- **Figma → IR mapping:** top-level frames → pages; Auto Layout → exact flex (direction, gap, padding,
  alignment, grid); frames without Auto Layout → rows stacked by position (flagged); text styles; buttons
  (layers named button/btn/cta with one text) with prototype links to other pages; full-size background
  rectangles or photos; layers drawn on top of a shape/photo become its children (text over images, shape+text
  buttons); layers keep their left offset and Figma text widths; hidden layers skipped; inferred mobile layout
  (16px sides, wide rows stack), flagged as inferred; "Download design data" button for troubleshooting
- **Free-form designs (no Auto Layout)**, tested on a real 1920x6897 landing page: side-by-side areas become columns
  (XY-cut), photo + colour layers become background + overlay, vector-only groups (logos, illustrations) become one
  image, drawn card shapes become backgrounds with their text inside, faint glows/soft shadows and layers mostly
  outside the frame are left out (reported), text case (UPPER/Title) applied, auto-width text never forced to wrap,
  page crops like the Figma frame, big headings scale down on tablet/phone, Google Fonts loaded in the preview
- **Rich text:** coloured/bold words inside a text (spans), bullet lists, outlined text (Elementor Text Stroke)
- **Phones:** rows that share the same columns become real columns (left side read first), capped gaps,
  right-aligned text goes left, one-line text may wrap, tall illustrations shrink; header row (logo + menu + phone)
  stays one compact row with the menu text hidden; badge/logo rows stay one small wrapping row; stat rows centred;
  full-width sections keep 16px side spacing. Not automatic: hamburger menus (need a WordPress menu), sliders,
  floating buttons.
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
  gradients (first colour used), font-family changes inside one text box and wrapping Auto Layout are simplified
  and reported as notes. The phone layout is inferred (Figma file has no phone design) and flagged as such.
- Not built yet: file upload, AI Design Understanding/Responsive agents, Figma-vs-preview visual comparison,
  auto-repair loop, DB, Celery, user accounts.
- Global design settings and custom CSS are not exported (listed under `not_included` in the manifest).
- Preview fonts: font families are referenced by name only; web fonts are not bundled.
- Storage is local disk (on free hosting it is wiped on restart). S3-style hosting and per-user access are not implemented.

## Running
`F2E_API_KEY=... uvicorn backend.api.main:app`  — env: `F2E_PREVIEW_DIR`, `F2E_PREVIEW_TTL`, `F2E_PUBLIC_BASE`.
Tests: `pip install -r requirements-dev.txt` then `python -m pytest tests`.
Optional WordPress containers: `docker compose -f infrastructure/docker-compose.yml --profile wp-optional up` (untested).
