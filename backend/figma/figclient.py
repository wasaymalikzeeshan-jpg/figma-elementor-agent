"""A Figma client that reads an uploaded .fig file instead of calling Figma: same methods as FigmaClient
(get_file, get_node, image_fills, render_nodes, download), so FigmaImporter converts an uploaded file exactly
like a Figma link. No token, no file access, no network.

The upload is kept on disk in a private temporary folder (pictures unpacked one by one), and removed by close().
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile

from .client import FigmaError
from .figfile import FigFileError, read_fig
from .figrender import FigRenderer
from .figtree import FigTree

IMG = re.compile(r"fig-image://([0-9a-f]{40})")
REN = re.compile(r"fig-render://([0-9A-Za-z:;I\-]{1,400})\?s=(\d+(?:\.\d+)?)")


class FigFileClient:
    def __init__(self, path: str):
        self.dir = tempfile.mkdtemp(prefix="f2e-fig-")
        try:
            msg, self.meta, self.images = read_fig(path, image_dir=self.dir)
            self.tree = FigTree(msg)
            self.doc = self.tree.document()
            self.render = FigRenderer(self.tree, msg.get("blobs") or [], self.images, image_dir=self.dir)
        except FigFileError as e:
            self.close(); raise FigmaError(f"Couldn't read the .fig file: {e}.")
        except Exception:
            logging.getLogger("f2e").exception("reading an uploaded .fig failed")   # the details stay in the server log
            self.close(); raise FigmaError("Couldn't read the .fig file. Save it again from Figma (File → Save local copy) and retry.")
        if not any(p.get("children") for p in self.doc.get("children") or []):
            self.close(); raise FigmaError("The .fig file has no pages with layers.")

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self): return self
    def __exit__(self, *a): self.close()

    # ---------------------------------------------------------------- FigmaClient interface
    def get_file(self, key: str) -> dict:
        return {"name": str(self.meta.get("file_name") or "Uploaded design")[:120], "document": self.doc}

    def get_node(self, key: str, node_id: str) -> dict:
        def find(n):
            if n.get("id") == node_id: return n
            for c in n.get("children") or []:
                if (r := find(c)) is not None: return r
            return None
        n = find(self.doc)
        if n is None: raise FigmaError("That frame (node-id) wasn't found in the .fig file.")
        return {"name": str(self.meta.get("file_name") or ""), "document": n}

    def image_fills(self, key: str) -> dict[str, str]:
        return {ref: f"fig-image://{ref}" for ref in self.images}

    def render_nodes(self, key: str, ids: list[str], scale: float = 2) -> dict[str, str | None]:
        return {i: f"fig-render://{i}?s={float(scale):g}" if self.tree.geometry(i) else None for i in ids}

    def download(self, url: str) -> bytes:
        if (m := IMG.fullmatch(url or "")):
            p = self.images.get(m.group(1))
            if not isinstance(p, str) or os.path.dirname(os.path.abspath(p)) != os.path.abspath(self.dir):
                raise FigmaError("Picture not found in the .fig file.")
            with open(p, "rb") as f: return f.read()
        if (m := REN.fullmatch(url or "")):
            try: png = self.render.png(m.group(1), min(4.0, float(m.group(2))))
            except Exception: png = None
            if not png: raise FigmaError("Couldn't draw that layer from the .fig file.")
            return png
        raise FigmaError("Refused to read an unexpected address.")
