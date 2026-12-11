/* Figma -> Elementor QA: one implementation used by the dashboard and by the automated tests.
 *
 *   F2EQA.accuracy(win, pageRef)  where each element lands vs. where Figma puts it (desktop, at frame width)
 *   F2EQA.responsive(win, width)  layout problems at one screen width
 *
 * Both only READ the page; they never change it.
 */
(function (root) {
  "use strict";

  // An element "matches Figma" when its top-left corner is within POS_TOL px of the Figma position
  // and its width/height are within SIZE_TOL (relative) of the Figma size.
  var POS_TOL = 10, SIZE_TOL = 0.12, SIZE_MIN_PX = 10;

  function docRect(win, el) {
    var r = el.getBoundingClientRect();
    return { x: r.left + win.scrollX, y: r.top + win.scrollY, w: r.width, h: r.height };
  }

  // Text boxes in Figma are the line boxes; in the browser the widget box can be taller/shorter only because of
  // line-height rounding, so we compare text by its first rendered line's top and the block width.
  function accuracy(win, pageRef) {
    var doc = win.document, items = [], ok = 0, total = 0, errs = [];
    var els = pageRef.elements || {};
    Object.keys(els).forEach(function (eid) {
      var want = els[eid], el = doc.querySelector(".e-" + eid);
      // elements Figma draws outside its frame are cropped there too: not part of the score
      if (want.x >= pageRef.frame.w || want.x + want.w <= 0) return;
      total++;
      if (!el) { items.push({ eid: eid, name: want.name, kind: want.kind, missing: true, err: Infinity }); return; }
      var got = docRect(win, el);
      var dx = got.x - want.x, dy = got.y - want.y, dw = got.w - want.w, dh = got.h - want.h;
      var tolW = Math.max(SIZE_MIN_PX, want.w * SIZE_TOL), tolH = Math.max(SIZE_MIN_PX, want.h * SIZE_TOL);
      var good = Math.abs(dx) <= POS_TOL && Math.abs(dy) <= POS_TOL && Math.abs(dw) <= tolW &&
                 (want.kind === "text" || Math.abs(dh) <= tolH);
      if (good) ok++;
      var err = Math.max(Math.abs(dx), Math.abs(dy));
      errs.push(err);
      items.push({ eid: eid, name: want.name, kind: want.kind, ok: good, dx: Math.round(dx), dy: Math.round(dy),
                   dw: Math.round(dw), dh: Math.round(dh), err: err });
    });
    errs.sort(function (a, b) { return a - b; });
    var median = errs.length ? errs[Math.floor(errs.length / 2)] : 0;
    items.sort(function (a, b) { return b.err - a.err; });
    return {
      score: total ? Math.round(1000 * ok / total) / 10 : 100, matched: ok, total: total,
      medianOffset: Math.round(median), pageHeight: doc.documentElement.scrollHeight, figmaHeight: pageRef.frame.h,
      worst: items.filter(function (i) { return !i.ok; }).slice(0, 25),
      tolerance: "position within " + POS_TOL + "px, size within " + Math.round(SIZE_TOL * 100) + "%"
    };
  }

  function visibleArea(win, el) {
    // part of the element that is not hidden by an ancestor with overflow:hidden (intentional cropping)
    var r = el.getBoundingClientRect(), box = { l: r.left, t: r.top, r: r.right, b: r.bottom };
    for (var a = el.parentElement; a && a !== win.document.body; a = a.parentElement) {
      if (win.getComputedStyle(a).overflowX === "hidden" || win.getComputedStyle(a).overflow === "hidden") {
        var ar = a.getBoundingClientRect();
        box = { l: Math.max(box.l, ar.left), t: box.t, r: Math.min(box.r, ar.right), b: box.b };
      }
    }
    return box;
  }

  function label(el) {
    return ((el.innerText || el.getAttribute("alt") || el.className || el.tagName) + "").trim().replace(/\s+/g, " ").slice(0, 50);
  }

  function shown(win, el) {
    var cs = win.getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return false;
    var r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  }

  // how many lines each Figma text block runs to (measure at the frame width first, then compare per width)
  function lines(win, pageRef) {
    var out = {}, els = (pageRef && pageRef.elements) || {};
    Object.keys(els).forEach(function (eid) {
      if (els[eid].kind !== "text" && els[eid].kind !== "button") return;
      var el = win.document.querySelector(".e-" + eid); if (!el || !shown(win, el)) return;
      var t = el.querySelector("p,h1,h2,h3,h4,h5,h6,ul,a,span") || el, cs = win.getComputedStyle(t);
      var lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.2, r = t.getBoundingClientRect();
      if (r.width) out[eid] = { n: Math.round(r.height / lh), name: els[eid].name };
    });
    return out;
  }

  function responsive(win, width, baseLines) {
    var doc = win.document, issues = [];
    function add(sev, code, el, msg) { issues.push({ severity: sev, code: code, element: el ? label(el) : "", message: msg }); }

    var sw = doc.documentElement.scrollWidth;
    if (sw > width + 1) add("error", "horizontal_scroll", null, "Page is " + sw + "px wide on a " + width + "px screen (sideways scrolling).");

    var texts = Array.prototype.filter.call(doc.querySelectorAll("h1,h2,h3,h4,h5,h6,.e-text,.e-button,.e-counter,.f2e-menu summary,.elementor-widget-text-editor,.elementor-counter"), function (e) { return shown(win, e); });
    var media = Array.prototype.filter.call(doc.querySelectorAll("img"), function (e) {
      return shown(win, e) && !e.closest(".f2e-mq") && !e.closest(".f2e-decor");   // tickers scroll off the edge, decorations are cut off on purpose
    });

    // content running off the screen (not counting things the design deliberately crops)
    texts.concat(media).forEach(function (el) {
      var v = visibleArea(win, el), r = el.getBoundingClientRect();
      if (v.r > width + 1 || v.l < -1) add("error", "off_screen", el, "Sticks out of the screen by " + Math.round(Math.max(v.r - width, -v.l)) + "px.");
      else if (r.width > 0 && (v.r - v.l) < r.width * 0.5 && width < 1281 && !el.closest(".f2e-slider"))   // slides are scrolled to
        add("warning", "cropped", el, "More than half of it is cropped by its section on a " + width + "px screen.");
    });

    // a word split over two lines (its column is narrower than the word): "Conversio / n"
    texts.slice(0, 400).forEach(function (el) {
      var walker = doc.createTreeWalker(el, 4), node, broken = null;
      while (!broken && (node = walker.nextNode())) {
        var re = /[^\s\u00a0\-\u2010-\u2014\/]{4,}/g, m;   // hyphens and slashes are normal break points
        while ((m = re.exec(node.data))) {
          var rg = doc.createRange(); rg.setStart(node, m.index); rg.setEnd(node, m.index + m[0].length);
          var tops = Array.prototype.map.call(rg.getClientRects(), function (r) { return Math.round(r.top); });
          if (tops.length > 1 && Math.max.apply(null, tops) - Math.min.apply(null, tops) > 4) { broken = m[0]; break; }
        }
      }
      if (broken) add("error", "word_break", el, "The word \u201c" + broken.slice(0, 30) + "\u201d is split over two lines (column too narrow).");
    });

    // text overflowing its own box (cut-off text)
    texts.forEach(function (el) {
      if (el.scrollWidth > el.clientWidth + 2 && win.getComputedStyle(el).overflow !== "visible")
        add("error", "text_cut_off", el, "Text is wider than its box and gets cut off.");
      var fs = parseFloat(win.getComputedStyle(el).fontSize);
      if (width <= 480 && fs < 12) add("warning", "tiny_text", el, "Text is " + fs + "px on a phone (hard to read; 12px minimum).");
    });

    // overlapping text blocks (only between separate blocks, not parent/child)
    for (var i = 0; i < texts.length; i++) {
      var a = texts[i].getBoundingClientRect();
      for (var j = i + 1; j < texts.length; j++) {
        if (texts[i].contains(texts[j]) || texts[j].contains(texts[i])) continue;
        var b = texts[j].getBoundingClientRect();
        var ox = Math.min(a.right, b.right) - Math.max(a.left, b.left), oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ox > 2 && oy > 2) {
          var small = Math.min(a.width * a.height, b.width * b.height) || 1;
          if (ox * oy / small > 0.2) add("error", "overlap", texts[i], "Overlaps \"" + label(texts[j]) + "\".");
        }
      }
    }

    // squashed / stretched images
    media.forEach(function (img) {
      if (!img.naturalWidth || !img.naturalHeight) { add("warning", "image_not_loaded", img, "Image did not load."); return; }
      var r = img.getBoundingClientRect(), want = img.naturalWidth / img.naturalHeight, got = r.width / r.height;
      if (Math.abs(got - want) / want > 0.03 && win.getComputedStyle(img).objectFit === "fill")
        add("error", "image_distorted", img, "Image is stretched (" + got.toFixed(2) + " vs " + want.toFixed(2) + " aspect ratio).");
    });

    // touch targets on phones/tablets
    if (width <= 768) Array.prototype.forEach.call(doc.querySelectorAll("a,button,.e-button"), function (el) {
      if (!shown(win, el)) return;
      var r = el.getBoundingClientRect();
      if (r.height < 44 || r.width < 44) add("warning", "small_tap_target", el, "Tap area is " + Math.round(r.width) + "x" + Math.round(r.height) + "px (44x44 recommended).");
    });

    // desktop/laptop (wider than tablet): text that fits on N lines in Figma should not need more here
    if (baseLines && width > 1024) {
      var now = lines(win, { elements: Object.keys(baseLines).reduce(function (o, k) { o[k] = { kind: "text", name: baseLines[k].name }; return o; }, {}) });
      Object.keys(baseLines).forEach(function (k) {
        if (now[k] && now[k].n > baseLines[k].n)
          issues.push({ severity: "warning", code: "extra_wrap", element: (baseLines[k].name || "").slice(0, 50),
                        message: "Text wraps onto " + now[k].n + " lines (" + baseLines[k].n + " in Figma)." });
      });
    }

    var counts = { error: 0, warning: 0 };
    issues.forEach(function (x) { counts[x.severity]++; });
    return { width: width, errors: counts.error, warnings: counts.warning, issues: issues };
  }

  var WIDTHS = [320, 375, 390, 414, 430, 480, 600, 768, 820, 1024, 1280, 1366, 1440, 1536, 1600, 1920, 2560];
  root.F2EQA = { accuracy: accuracy, responsive: responsive, lines: lines, WIDTHS: WIDTHS, POS_TOL: POS_TOL, SIZE_TOL: SIZE_TOL };
})(typeof window !== "undefined" ? window : this);
