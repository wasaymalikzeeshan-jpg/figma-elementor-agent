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
               assets: dict[str, bytes]) -> tuple[list[Page], list[dict]]:
        vdir = self._dir(pid) / f"v{version}"
        warnings: list[dict] = []; files: dict[str, str] = {}
        (vdir / "assets").mkdir(parents=True)
        for a in ir.assets:
            data = assets.get(a.id)
            if data is None:
                warnings.append({"node": a.id, "code": "asset_missing", "message": f"no bytes supplied for asset {a.id}"}); continue
            if len(data) > MAX_ASSET: raise BuildError(f"asset {a.id} exceeds {MAX_ASSET} bytes")
            if not _sniff(a.kind, data): raise BuildError(f"asset {a.id} content does not match declared type {a.kind}")
            name = f"{re.sub(r'[^A-Za-z0-9_-]', '_', a.id)[:40]}-{hashlib.sha1(a.id.encode()).hexdigest()[:6]}.{a.kind}"
            (vdir / "assets" / name).write_bytes(data); files[a.id] = name
        gen = ElementorGenerator(profile, {aid: ASSET_BASE + n for aid, n in files.items()})
        pages = gen.generate_pages(ir)
        errs = [e for p in pages for e in validate_document(p.elements, profile)]
        if errs: raise BuildError("; ".join(errs[:5]))
        warnings += gen.warnings
        internal = {p.path: f"{p.slug}.html" for p in pages}
        r = PreviewRenderer(internal, ASSET_BASE)
        for p in pages:
            (vdir / f"{p.slug}.html").write_text(r.render_page(p.title, p.elements))
            warnings += [{"node": p.ir_id, "code": "render_issue", "message": m} for m in r.issues]
        links = "".join(f'<li><a href="{p.slug}.html">{_html.escape(p.title)}</a></li>' for p in pages)
        (vdir / "_pages.html").write_text(
            f'<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex"><title>Preview</title><h1>{_html.escape(title)}</h1><ul>{links}</ul>')
        (vdir / "document.json").write_text(json.dumps({
            "title": title, "profile": list(profile.version), "warnings": warnings, "id_map": gen.id_map,
            "assets": files, "pages": [{"ir_id": p.ir_id, "slug": p.slug, "title": p.title, "elements": p.elements} for p in pages]}))
        return pages, warnings

    def create(self, ir: DesignIR, *, profile: ElementorProfile, title: str = "Untitled",
               assets: dict[str, bytes] | None = None) -> PreviewInfo:
        pid, token = secrets.token_hex(8), secrets.token_urlsafe(24)
        self._dir(pid).mkdir(parents=True)
        try: pages, warns = self._build(pid, 1, ir, profile, title, assets or {})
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

    def export_zip(self, pid: str) -> bytes:
        m = self._live_meta(pid); vdir = self._dir(pid) / f"v{m['current']}"
        doc = json.loads((vdir / "document.json").read_text())
        pages = [Page(p["ir_id"], p["slug"], p["title"], p["elements"]) for p in doc["pages"]]
        assets = {n: (vdir / "assets" / n).read_bytes() for n in doc["assets"].values()}
        return build_package(pages, assets, doc["warnings"], ElementorProfile.from_version(".".join(map(str, doc["profile"]))), doc["title"])

    def delete(self, pid: str):
        self._meta(pid); shutil.rmtree(self._dir(pid))

    def cleanup_expired(self) -> int:
        n = 0
        for d in self.root.iterdir():
            if not (d.is_dir() and PID.match(d.name)): continue
            try: expired = json.loads((d / "meta.json").read_text())["expires_at"] <= self.clock()
            except Exception: expired = True
            if expired: shutil.rmtree(d, ignore_errors=True); n += 1
        return n
