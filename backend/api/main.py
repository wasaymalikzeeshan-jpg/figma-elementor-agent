import base64, binascii, hmac, json, os
from pathlib import Path
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from backend.design_ir.schema import DesignIR
from backend.elementor.generator import ElementorGenerator, UnsupportedProfile
from backend.elementor.profiles import ElementorProfile
from backend.elementor.validator import validate_document
from backend.preview.store import BuildError, PreviewNotFound, PreviewStore
from backend.figma.client import FigmaClient, FigmaError, parse_figma_url
from backend.figma.importer import FigmaImporter
from backend.figma.figfile import MAX_FILE

app = FastAPI(title="Figma→Elementor Agent", version="0.3.0")
app.state.store = PreviewStore(Path(os.getenv("F2E_PREVIEW_DIR", ".previews")), ttl=int(os.getenv("F2E_PREVIEW_TTL", "86400")))
VERSION_RE = r"^\d+\.\d+(\.\d+)?$"


def require_key(x_api_key: str | None = Header(None)):
    expected = os.getenv("F2E_API_KEY")
    if not expected: raise HTTPException(503, "management API key not configured")
    if not x_api_key or not hmac.compare_digest(x_api_key, expected): raise HTTPException(401, "invalid API key")


def _profile(v: str) -> ElementorProfile:
    p = ElementorProfile.from_version(v)
    if not p.flex_containers: raise HTTPException(422, f"Elementor {v} lacks Flexbox Containers (need >= 3.16)")
    return p


@app.get("/health")
def health():
    # figma_token: only whether the server has its own Figma token (FIGMA_TOKEN), never the token itself
    return {"status": "ok", "figma_token": bool(os.getenv("FIGMA_TOKEN", "").strip())}


@app.post("/convert/preview")
def dry_run(ir: DesignIR, elementor_version: str = Query("3.28.0", pattern=VERSION_RE)):
    """Dry run: generate + validate Elementor JSON. Stores nothing."""
    try: gen = ElementorGenerator(ElementorProfile.from_version(elementor_version))
    except UnsupportedProfile as e: raise HTTPException(422, str(e))
    doc = gen.generate(ir); errs = validate_document(doc)
    if errs: raise HTTPException(500, {"validation_errors": errs})
    return {"elements": doc, "warnings": gen.warnings, "id_map": gen.id_map}


class PreviewRequest(BaseModel):
    ir: DesignIR
    title: str = Field("Untitled", max_length=120)
    elementor_version: str = Field("3.28.0", pattern=VERSION_RE)
    assets_b64: dict[str, str] = {}


def _decode(a: dict[str, str]) -> dict[str, bytes]:
    try: return {k: base64.b64decode(v, validate=True) for k, v in a.items()}
    except (binascii.Error, ValueError): raise HTTPException(422, "assets_b64 contains invalid base64")


def _out(request: Request, i) -> dict:
    base = os.getenv("F2E_PUBLIC_BASE", str(request.base_url).rstrip("/"))
    return {"project_id": i.project_id, "version": i.version, "expires_at": i.expires_at, "pages": i.pages, "warnings": i.warnings,
            **({"preview_url": f"{base}/preview/{i.project_id}/{i.token}/"} if i.token else {})}


@app.post("/previews", dependencies=[Depends(require_key)])
def create_preview(body: PreviewRequest, request: Request):
    try: info = request.app.state.store.create(body.ir, profile=_profile(body.elementor_version), title=body.title, assets=_decode(body.assets_b64))
    except BuildError as e: raise HTTPException(422, str(e))
    return _out(request, info)


@app.post("/previews/{pid}/regenerate", dependencies=[Depends(require_key)])
def regenerate(pid: str, body: PreviewRequest, request: Request):
    try: info = request.app.state.store.regenerate(pid, body.ir, profile=_profile(body.elementor_version), title=body.title, assets=_decode(body.assets_b64))
    except PreviewNotFound: raise HTTPException(404, "not found")
    except BuildError as e: raise HTTPException(422, str(e))
    return _out(request, info)


class RollbackRequest(BaseModel):
    version: int


@app.post("/previews/{pid}/rollback", dependencies=[Depends(require_key)])
def rollback(pid: str, body: RollbackRequest, request: Request):
    try: return {"current": request.app.state.store.rollback(pid, body.version)}
    except PreviewNotFound: raise HTTPException(404, "not found")


@app.get("/previews/{pid}/export.zip", dependencies=[Depends(require_key)])
def export(pid: str, request: Request):
    try: data = request.app.state.store.export_zip(pid, media_base=public_base(request) + "media/")
    except PreviewNotFound: raise HTTPException(404, "not found")
    return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="elementor-export.zip"'})


@app.delete("/previews/{pid}", dependencies=[Depends(require_key)])
def delete(pid: str, request: Request):
    try: request.app.state.store.delete(pid)
    except PreviewNotFound: raise HTTPException(404, "not found")
    return {"deleted": pid}


@app.post("/previews/cleanup", dependencies=[Depends(require_key)])
def cleanup(request: Request): return {"removed": request.app.state.store.cleanup_expired()}


HTML_HEADERS = {"Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; base-uri 'none'; form-action 'none'; frame-ancestors 'self'",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "Cache-Control": "no-store"}
ASSET_HEADERS = {**HTML_HEADERS, "Content-Security-Policy": "sandbox; default-src 'none'"}


def public_base(request: Request) -> str:
    """This app's public address (Render sets RENDER_EXTERNAL_URL); images in exports are linked from here."""
    base = os.environ.get("F2E_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or str(request.base_url)
    return base.rstrip("/") + "/"


@app.get("/media/{name}", include_in_schema=False)
def media(name: str, request: Request):
    try: data, ctype = request.app.state.store.get_media(name)
    except PreviewNotFound: raise HTTPException(404, "not found")
    return Response(data, media_type=ctype, headers={**ASSET_HEADERS, "Cache-Control": "public, max-age=2592000",
                                                     "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


@app.get("/preview/{pid}/{token}/{path:path}")
def serve(pid: str, token: str, path: str, request: Request):
    try: data, ctype = request.app.state.store.get_file(pid, token, path)
    except PreviewNotFound: raise HTTPException(404, "not found")
    return Response(data, media_type=ctype, headers=HTML_HEADERS if ctype.startswith("text/html") else ASSET_HEADERS)


# ---------------------------------------------------------------- Figma import
def make_figma_client(token: str) -> FigmaClient:  # replaced in tests
    return FigmaClient(token)


class FigmaImportRequest(BaseModel):
    figma_url: str = Field(..., max_length=2000)
    figma_token: str = Field("", max_length=200)   # empty: the server's own FIGMA_TOKEN is used
    title: str | None = Field(None, max_length=120)
    elementor_version: str = Field("3.28.0", pattern=VERSION_RE)
    animations: bool = True   # scrolling ticker, count-up numbers, typing headline (phone menu is always added)


def _figma_token(body: "FigmaImportRequest") -> str:
    """The token pasted in the page, else the one saved on the server (Render -> Environment -> FIGMA_TOKEN)."""
    t = body.figma_token.strip() or os.getenv("FIGMA_TOKEN", "").strip()
    if not t: raise HTTPException(400, "No Figma token: paste one, or save it once on the server as FIGMA_TOKEN.")
    return t


@app.post("/figma/import", dependencies=[Depends(require_key)])
def figma_import(body: FigmaImportRequest, request: Request):
    """Read a Figma file with the user's token, convert it and create a preview. The token is not stored."""
    try:
        key, node = parse_figma_url(body.figma_url)
        result = FigmaImporter(make_figma_client(_figma_token(body)), key, animate=body.animations).run(node)
    except FigmaError as e: raise HTTPException(400, str(e))
    title = body.title or result.title
    try: info = request.app.state.store.create(result.ir, profile=_profile(body.elementor_version), title=title,
                                               assets=result.assets, references=result.references)
    except BuildError as e: raise HTTPException(422, f"Preview could not be built: {e}")
    out = _out(request, info)
    out.update(title=title, figma_pages=result.pages, warnings=_group(result.warnings + info.warnings))
    return out


@app.post("/figma/upload", dependencies=[Depends(require_key)])
async def figma_upload(request: Request, title: str | None = Query(None, max_length=120),
                       frame: str | None = Query(None, max_length=60, pattern=r"^\d+[:-]\d+$"),
                       animations: bool = True, elementor_version: str = Query("3.28.0", pattern=VERSION_RE)):
    """Convert an uploaded .fig file (Figma: File -> Save local copy). No Figma token or file access is needed.
    The body is the file itself; it is kept in a private temporary folder only while converting."""
    import tempfile
    from starlette.concurrency import run_in_threadpool
    from backend.figma.figclient import FigFileClient
    fd, path = tempfile.mkstemp(prefix="f2e-upload-", suffix=".fig")
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_FILE: raise HTTPException(413, "The .fig file is larger than 200 MB.")
                out.write(chunk)
        if size < 16: raise HTTPException(400, "No file received. Choose a .fig file and try again.")

        def convert():
            with FigFileClient(path) as c:
                return FigmaImporter(c, "upload", animate=animations).run(frame.replace("-", ":") if frame else None)
        try: result = await run_in_threadpool(convert)
        except FigmaError as e: raise HTTPException(400, str(e))
    finally:
        try: os.unlink(path)
        except OSError: pass
    name = title or result.title
    try: info = await run_in_threadpool(lambda: request.app.state.store.create(
            result.ir, profile=_profile(elementor_version), title=name, assets=result.assets, references=result.references))
    except BuildError as e: raise HTTPException(422, f"Preview could not be built: {e}")
    out = _out(request, info)
    out.update(title=name, figma_pages=result.pages, warnings=_group(result.warnings + info.warnings))
    return out


def _group(ws: list[dict]) -> list[dict]:
    """Collapse repeated warnings ("12 layers had no Auto Layout") so people can read them."""
    out: dict[str, dict] = {}
    for w in ws:
        g = out.setdefault(w.get("code", ""), {**w, "count": 0, "nodes": []}); g["count"] += 1; g["nodes"].append(w.get("node"))
    for g in out.values():
        if g["count"] > 1: g["message"] = f"{g['message']} (and {g['count'] - 1} more like this)"
    return list(out.values())


@app.get("/previews/{pid}/qa.json", dependencies=[Depends(require_key)])
def qa_data(pid: str, request: Request):
    """Figma positions of every element + Figma's own render, for the accuracy check in the dashboard."""
    try: return request.app.state.store.qa(pid)
    except PreviewNotFound: raise HTTPException(404, "not found")


@app.post("/figma/raw", dependencies=[Depends(require_key)])
def figma_raw(body: FigmaImportRequest):
    """Download the raw Figma JSON for this link (for troubleshooting conversions). Token not stored."""
    try:
        key, node = parse_figma_url(body.figma_url)
        c = make_figma_client(_figma_token(body))
        data = c.get_node(key, node) if node else c.get_file(key)
    except FigmaError as e: raise HTTPException(400, str(e))
    return Response(json.dumps(data), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="figma-design-data.json"'})


# ---------------------------------------------------------------- dashboard
DASHBOARD = Path(__file__).with_name("dashboard.html")
DASHBOARD_HEADERS = {"Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
                     "img-src 'self' data:; frame-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex", "Cache-Control": "no-store"}


@app.get("/qa.js", include_in_schema=False)
def qa_js():
    return Response(Path(__file__).with_name("qa.js").read_bytes(), media_type="text/javascript; charset=utf-8",
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.get("/", include_in_schema=False)
def dashboard():
    return Response(DASHBOARD.read_bytes(), media_type="text/html; charset=utf-8", headers=DASHBOARD_HEADERS)
