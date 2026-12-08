"""Figma REST API client (read-only). Uses only the standard library.

The personal access token is passed per call and is never stored or logged.
"""
from __future__ import annotations
import json, re, urllib.error, urllib.parse, urllib.request

API = "https://api.figma.com"
MAX_JSON = 80 * 1024 * 1024      # Figma file JSON can be large
MAX_IMAGE = 20 * 1024 * 1024
TIMEOUT = 60
# Image bytes may only be downloaded from Figma's own storage hosts.
IMAGE_HOSTS = re.compile(r"^(?:[a-z0-9-]+\.)*(?:figma\.com|amazonaws\.com|figmausercontent\.com)$")


class FigmaError(Exception):
    """A problem the user can fix (bad link, bad token, no access...). Message is safe to show."""


def parse_figma_url(url: str) -> tuple[str, str | None]:
    """Return (file_key, node_id or None) from a Figma link, or accept a bare file key."""
    url = (url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9]{10,64}", url):
        return url, None
    try: u = urllib.parse.urlparse(url)
    except ValueError: raise FigmaError("That doesn't look like a Figma link.")
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not (host == "figma.com" or host.endswith(".figma.com")):
        raise FigmaError("Please paste a link that starts with https://www.figma.com/")
    m = re.match(r"^/(?:file|design|proto)/([A-Za-z0-9]{10,64})(?:/|$)", u.path)
    if not m:
        raise FigmaError("Couldn't find a file key in that link. Use a figma.com/design/... or figma.com/file/... link.")
    key = m.group(1)
    m2 = re.match(r"^/(?:file|design|proto)/[A-Za-z0-9]+/branch/([A-Za-z0-9]{10,64})", u.path)
    if m2: key = m2.group(1)
    node = urllib.parse.parse_qs(u.query).get("node-id", [None])[0]
    if node:
        node = node.replace("-", ":")
        if not re.fullmatch(r"[0-9]+:[0-9]+", node): node = None
    return key, node


class FigmaClient:
    def __init__(self, token: str, opener=None):
        token = (token or "").strip()
        if not token or len(token) > 200 or not re.fullmatch(r"[\x21-\x7e]+", token):
            raise FigmaError("Please enter your Figma personal access token.")
        self._token = token
        self._open = opener or urllib.request.urlopen

    def _read(self, req, limit: int) -> bytes:
        try:
            with self._open(req, timeout=TIMEOUT) as r:
                data = r.read(limit + 1)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise FigmaError("Figma refused access. Check the token, and that it can read this file.")
            if e.code == 404: raise FigmaError("Figma file not found. Check the link.")
            if e.code == 429: raise FigmaError("Figma rate limit reached. Wait a minute and try again.")
            raise FigmaError(f"Figma returned an error (HTTP {e.code}).")
        except (urllib.error.URLError, TimeoutError, OSError):
            raise FigmaError("Couldn't reach Figma. Try again in a moment.")
        if len(data) > limit: raise FigmaError("The Figma response is too large to import.")
        return data

    def _get(self, path: str, params: dict | None = None) -> dict:
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        req = urllib.request.Request(API + path + q, headers={"X-Figma-Token": self._token, "User-Agent": "f2e-agent"})
        try: data = json.loads(self._read(req, MAX_JSON))
        except json.JSONDecodeError: raise FigmaError("Figma sent an unreadable response.")
        if isinstance(data, dict) and data.get("err"): raise FigmaError(f"Figma error: {data['err']}")
        return data

    def get_file(self, key: str) -> dict:
        return self._get(f"/v1/files/{key}")

    def get_node(self, key: str, node_id: str) -> dict:
        d = self._get(f"/v1/files/{key}/nodes", {"ids": node_id})
        n = (d.get("nodes") or {}).get(node_id)
        if not n or not n.get("document"): raise FigmaError("That frame (node-id) wasn't found in the file.")
        return {"name": d.get("name", ""), "document": n["document"]}

    def image_fills(self, key: str) -> dict[str, str]:
        """imageRef -> temporary download URL for every image fill in the file."""
        d = self._get(f"/v1/files/{key}/images")
        return (d.get("meta") or {}).get("images") or {}

    def render_nodes(self, key: str, ids: list[str], scale: float = 2) -> dict[str, str | None]:
        """Rasterise nodes (icons/vectors) to PNG; returns node id -> URL."""
        out: dict[str, str | None] = {}
        for i in range(0, len(ids), 50):
            d = self._get(f"/v1/images/{key}", {"ids": ",".join(ids[i:i + 50]), "format": "png", "scale": scale})
            out.update(d.get("images") or {})
        return out

    def download(self, url: str) -> bytes:
        u = urllib.parse.urlparse(url or "")
        if u.scheme != "https" or not IMAGE_HOSTS.match((u.hostname or "").lower()):
            raise FigmaError("Refused to download an image from an unexpected host.")
        return self._read(urllib.request.Request(url, headers={"User-Agent": "f2e-agent"}), MAX_IMAGE)
