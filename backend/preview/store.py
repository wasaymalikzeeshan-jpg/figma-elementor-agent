"""Temporary, token-protected preview storage. No WordPress anywhere in this module."""
from __future__ import annotations
import hashlib, hmac, html as _html, json, os, re, secrets, shutil, time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from backend.design_ir.schema import DesignIR
from backend.elementor.export import build_package
from backend.elementor.generator import ASSET_BASE, ElementorGenerator, Page
from backend.elementor.profiles import ElementorProfile
from backend.elementor.validator import validate_document
from .renderer import PreviewRenderer

PID = re.compile(r"^[0-9a-f]{16}$")
MEDIA = re.compile(r"^[0-9a-f]{24}\.(png|jpg|svg)$")
MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "svg": "image/svg+xml"}
MEDIA_TTL = 30 * 86400
FILE = re.compile(r"^(index\.html|_pages\.html|[a-z0-9-]+\.html|assets/[A-Za-z0-9_.\-]+)$")
MAX_ASSET = 20 * 1024 * 1024


class PreviewNotFound(Exception): ...
class BuildError(Exception): ...


@dataclass
class PreviewInfo:
    project_id: str
    token: str | None
    version: int
    expires_at: float
    pages: list[str]
    warnings: list[dict]


def _sniff(kind: str, data: bytes) -> bool:
    if kind == "png": return data.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "jpg": return data.startswith(b"\xff\xd8\xff")
    head = data.lstrip(b"\xef\xbb\xbf \t\r\n")[:512].lower()
    return head.startswith((b"<svg", b"<?xml")) and b"<svg" in data[:4096].lower()


def _hash(t: str) -> str: return hashlib.sha256(t.encode()).hexdigest()


def layout_reference(ir: DesignIR, pages: list[Page]) -> dict:
    """Where every text / image / button sits in the Figma frame (relative to the frame), keyed by element id.
    The QA module compares this with where the browser actually draws each element."""
    from backend.elementor.generator import _eid
    by_id = {n.id: n for n in ir.nodes}
    def page_of(n):
        while n.parent_id and n.parent_id in by_id: n = by_id[n.parent_id]
        return n
    out: dict[str, dict] = {}
    for p in pages:
        pn = by_id.get(p.ir_id)
        if pn is None or pn.type.value != "page": continue
        f = pn.box; els = {}
        for n in ir.nodes:
            rule = n.type.value == "container" and not any(m.parent_id == n.id for m in ir.nodes) and \
                any(f.kind == "solid" for f in n.style.fills)          # divider lines and colour blocks count too
            if (n.type.value not in ("text", "image", "button") and not rule) or page_of(n).id != pn.id: continue
            els[_eid(n.id)] = {"x": round(n.box.x - f.x, 1), "y": round(n.box.y - f.y, 1), "w": round(n.box.width, 1),
                               "h": round(n.box.height, 1), "kind": "line/block" if rule else n.type.value,
                               "name": (n.text.content if n.text else n.name)[:60]}
        out[p.slug] = {"frame": {"w": f.width, "h": f.height}, "elements": els}
    return out


class PreviewStore:
    def __init__(self, root: Path, ttl: int = 86400, clock: Callable[[], float] = time.time, max_versions: int = 10):
        self.root, self.ttl, self.clock, self.max_versions = Path(root), ttl, clock, max_versions
        self.root.mkdir(parents=True, exist_ok=True)

    def _dir(self, pid: str) -> Path:
        if not PID.match(pid): raise PreviewNotFound()
        return self.root / pid

    def _meta(self, pid: str) -> dict:
        p = self._dir(pid) / "meta.json"
        if not p.exists(): raise PreviewNotFound()
        return json.loads(p.read_text())

    def _save_meta(self, pid: str, m: dict):
        tmp = self._dir(pid) / "meta.json.tmp"; tmp.write_text(json.dumps(m)); os.replace(tmp, self._dir(pid) / "meta.json")

    def _live_meta(self, pid: str) -> dict:
        m = self._meta(pid)
        if m["expires_at"] <= self.clock(): raise PreviewNotFound()
        return m

    def _build(self, pid: str, version: int, ir: DesignIR, profile: ElementorProfile, title: str,
               assets: dict[str, bytes], references: list[bytes | None] | None = None) -> tuple[list[Page], list[dict]]:
        vdir = self._dir(pid) / f"v{version}"
        warnings: list[dict] = []; files: dict[str, str] = {}; media: dict[str, str] = {}
        (vdir / "assets").mkdir(parents=True)
        for a in ir.assets:
            data = assets.get(a.id)
            if data is None:
                warnings.append({"node": a.id, "code": "asset_missing", "message": f"no bytes supplied for asset {a.id}"}); continue
            if len(data) > MAX_ASSET: raise BuildError(f"asset {a.id} exceeds {MAX_ASSET} bytes")
            if not _sniff(a.kind, data): raise BuildError(f"asset {a.id} content does not match declared type {a.kind}")
            name = f"{re.sub(r'[^A-Za-z0-9_-]', '_', a.id)[:40]}-{hashlib.sha1(a.id.encode()).hexdigest()[:6]}.{a.kind}"
            (vdir / "assets" / name).write_bytes(data); files[a.id] = name
            mname = f"{hashlib.sha256(data).hexdigest()[:24]}.{a.kind}"   # public copy, named by its content
            mp = self.root / "_media" / mname
            if mp.exists(): os.utime(mp)
            else: mp.parent.mkdir(exist_ok=True); mp.write_bytes(data)
            media[name] = mname
        gen = ElementorGenerator(profile, {aid: ASSET_BASE + n for aid, n in files.items()},
                                 {aid: assets[aid] for aid in files})   # small images inside HTML blocks are embedded
        pages = gen.generate_pages(ir)
        errs = [e for p in pages for e in validate_document(p.elements, profile)]
        if errs: raise BuildError("; ".join(errs[:5]))
        warnings += gen.warnings
        internal = {p.path: f"{p.slug}.html" for p in pages}
        r = PreviewRenderer(internal, ASSET_BASE)
        for p in pages:
            (vdir / f"{p.slug}.html").write_text(r.render_page(p.title, p.elements))
            warnings += [{"node": p.ir_id, "code": "render_issue", "message": m} for m in r.issues]
        refs: dict[str, str] = {}
        for i, (p, data) in enumerate(zip(pages, references or [])):
            if data and len(data) <= MAX_ASSET and _sniff("png", data):
                name = f"figma-ref-{p.slug}.png"; (vdir / "assets" / name).write_bytes(data); refs[p.slug] = name
        links = "".join(f'<li><a href="{p.slug}.html">{_html.escape(p.title)}</a></li>' for p in pages)
        (vdir / "_pages.html").write_text(
            f'<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex"><title>Preview</title><h1>{_html.escape(title)}</h1><ul>{links}</ul>')
        (vdir / "document.json").write_text(json.dumps({
            "title": title, "profile": list(profile.version), "warnings": warnings, "id_map": gen.id_map,
            "assets": files, "media": media, "pages": [{"ir_id": p.ir_id, "slug": p.slug, "title": p.title, "elements": p.elements} for p in pages],
            "qa": {"layout": layout_reference(ir, pages), "references": refs}}))
        return pages, warnings

    def create(self, ir: DesignIR, *, profile: ElementorProfile, title: str = "Untitled",
               assets: dict[str, bytes] | None = None, references: list[bytes | None] | None = None) -> PreviewInfo:
        pid, token = secrets.token_hex(8), secrets.token_urlsafe(24)
        self._dir(pid).mkdir(parents=True)
        try: pages, warns = self._build(pid, 1, ir, profile, title, assets or {}, references)
        except Exception: shutil.rmtree(self._dir(pid), ignore_errors=True); raise
        exp = self.clock() + self.ttl
        self._save_meta(pid, {"token_sha256": _hash(token), "expires_at": exp, "current": 1, "versions": [1], "title": title})
        return PreviewInfo(pid, token, 1, exp, [p.slug for p in pages], warns)

    def regenerate(self, pid: str, ir: DesignIR, *, profile: ElementorProfile, title: str | None = None,
                   assets: dict[str, bytes] | None = None) -> PreviewInfo:
        m = self._live_meta(pid); v = max(m["versions"]) + 1
        try: pages, warns = self._build(pid, v, ir, profile, title or m["title"], assets or {})
        except Exception: shutil.rmtree(self._dir(pid) / f"v{v}", ignore_errors=True); raise  # old version stays live
        m["versions"].append(v); m["current"] = v
        for old in m["versions"][:-self.max_versions]: shutil.rmtree(self._dir(pid) / f"v{old}", ignore_errors=True)
        m["versions"] = m["versions"][-self.max_versions:]
        self._save_meta(pid, m)
        return PreviewInfo(pid, None, v, m["expires_at"], [p.slug for p in pages], warns)

    def rollback(self, pid: str, version: int) -> int:
        m = self._live_meta(pid)
        if version not in m["versions"]: raise PreviewNotFound()
        m["current"] = version; self._save_meta(pid, m); return version

    def versions(self, pid: str) -> dict:
        m = self._live_meta(pid); return {"current": m["current"], "versions": m["versions"]}

    def get_file(self, pid: str, token: str, rel: str) -> tuple[bytes, str]:
        m = self._live_meta(pid)
        if not hmac.compare_digest(_hash(token), m["token_sha256"]): raise PreviewNotFound()
        rel = rel or "index.html"
        if not FILE.match(rel): raise PreviewNotFound()
        base = (self._dir(pid) / f"v{m['current']}").resolve(); f = (base / rel).resolve()
        if base not in f.parents or not f.is_file(): raise PreviewNotFound()
        ctype = {"html": "text/html; charset=utf-8", "png": "image/png", "jpg": "image/jpeg", "svg": "image/svg+xml"}[f.suffix[1:]]
        return f.read_bytes(), ctype

    def qa(self, pid: str) -> dict:
        m = self._live_meta(pid); vdir = self._dir(pid) / f"v{m['current']}"
        doc = json.loads((vdir / "document.json").read_text())
        return doc.get("qa") or {"layout": {}, "references": {}}

    def export_zip(self, pid: str, media_base: str | None = None) -> bytes:
        """media_base (e.g. https://app.example.com/media/): image URLs in the templates point at this app's public
        copies, so Elementor downloads them into the Media Library while importing. Without it: placeholders."""
        m = self._live_meta(pid); vdir = self._dir(pid) / f"v{m['current']}"
        doc = json.loads((vdir / "document.json").read_text())
        swap = {ASSET_BASE + n: media_base + mn for n, mn in doc.get("media", {}).items()} if media_base else {}
        def fix(v):
            if isinstance(v, dict): return {k: fix(x) for k, x in v.items()}
            if isinstance(v, list): return [fix(x) for x in v]
            if not isinstance(v, str): return v
            if v in swap: return swap[v]
            if ASSET_BASE in v:   # an image address inside an HTML block
                for a, b in swap.items(): v = v.replace(a, b)
            return v
        pages = [Page(p["ir_id"], p["slug"], p["title"], fix(p["elements"])) for p in doc["pages"]]
        assets = {n: (vdir / "assets" / n).read_bytes() for n in doc["assets"].values()}
        return build_package(pages, assets, doc["warnings"], ElementorProfile.from_version(".".join(map(str, doc["profile"]))), doc["title"],
                             media_base=media_base if swap else None)

    def get_media(self, name: str) -> tuple[bytes, str]:
        """Public image copies (no key: they end up on the public website anyway)."""
        if not MEDIA.match(name): raise PreviewNotFound()
        p = self.root / "_media" / name
        if not p.exists(): raise PreviewNotFound()
        return p.read_bytes(), MEDIA_TYPES[name.rsplit(".", 1)[1]]

    def delete(self, pid: str):
        self._meta(pid); shutil.rmtree(self._dir(pid))

    def cleanup_expired(self) -> int:
        n = 0
        media = self.root / "_media"
        for f in media.glob("*") if media.exists() else []:   # public image copies are kept 30 days after last use
            if f.stat().st_mtime < self.clock() - MEDIA_TTL: f.unlink(missing_ok=True)
        for d in self.root.iterdir():
            if not (d.is_dir() and PID.match(d.name)): continue
            try: expired = json.loads((d / "meta.json").read_text())["expires_at"] <= self.clock()
            except Exception: expired = True
            if expired: shutil.rmtree(d, ignore_errors=True); n += 1
        return n
