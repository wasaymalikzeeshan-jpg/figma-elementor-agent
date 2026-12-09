# Real WordPress + Elementor check (manual, not part of pytest)

How the export was verified against a real install (WordPress from github.com/WordPress/WordPress,
Elementor 4.5.0 from github.com/elementor/elementor, SQLite via WordPress/sqlite-database-integration):

1. Convert a Figma frame in the app, download the Elementor ZIP (images link to `<app>/media/...`).
2. `php import_check.php` runs Elementor's own `templates_manager->import_template()` (what
   Templates > Import Templates does), counts images copied into the Media Library, and builds a page.
   For a local test only it allows WordPress to fetch from 127.0.0.1:8002; real hosting fetches the
   public https address of the app.
3. `python measure.py <preview id> <page url>` runs the dashboard's accuracy + screen-size checks
   (backend/api/qa.js) on the page as Elementor renders it. Elementor gives imported elements new ids,
   so `measure.py` expects `/tmp/wp_idmap.json` (old id -> new id, same tree order).

Results (IGM design, Dec 2026): 40/40 images imported; 101/102 elements within 10px / 12% of Figma at
1920px (median 4px; page 6906px vs 6897px); no errors at 13 widths from 320 to 2560px.
