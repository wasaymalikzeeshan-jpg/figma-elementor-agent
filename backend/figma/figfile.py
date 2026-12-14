"""Read a Figma .fig file (File -> Save local copy) without the Figma API, token or file access.

A .fig file is a ZIP with `canvas.fig` (the document), `meta.json` and `images/<sha1>` (the picture files).
`canvas.fig` is "fig-kiwi" + a version number + length-prefixed chunks: chunk 0 is the kiwi schema (deflate),
chunk 1 the document message (zstd in current files, deflate in older ones). Kiwi is Evan Wallace's open
binary format (github.com/evanw/kiwi); the schema travels inside every file, so the decoder below follows
whatever version of Figma wrote it.

Only reading is done here; nothing is executed from the file. Sizes are capped so a hostile file can't
exhaust memory.
"""
from __future__ import annotations

import io
import json
import re
import struct
import zipfile
import zlib

MAX_FILE = 200 * 1024 * 1024        # the uploaded .fig
MAX_MESSAGE = 400 * 1024 * 1024     # the decompressed document
MAX_ARRAY = 5_000_000               # items in any one list of the document


class FigFileError(ValueError):
    pass


# ------------------------------------------------------------------ kiwi binary reader
class _Buf:
    __slots__ = ("b", "i")

    def __init__(self, b: bytes):
        self.b = b; self.i = 0

    def byte(self) -> int:
        if self.i >= len(self.b): raise FigFileError("the file ends too early")
        v = self.b[self.i]; self.i += 1
        return v

    def uint(self) -> int:
        shift = v = 0
        while True:
            c = self.byte(); v |= (c & 127) << shift; shift += 7
            if not c & 128 or shift >= 35: return v & 0xFFFFFFFF

    def int(self) -> int:
        v = self.uint()
        return ~(v >> 1) if v & 1 else v >> 1

    def uint64(self) -> int:
        shift = v = 0
        while True:
            c = self.byte(); v |= (c & 127) << shift; shift += 7
            if not c & 128 or shift >= 70: return v & 0xFFFFFFFFFFFFFFFF

    def int64(self) -> int:
        v = self.uint64()
        return ~(v >> 1) if v & 1 else v >> 1

    def float(self) -> float:
        first = self.byte()
        if first == 0: return 0.0
        if self.i + 3 > len(self.b): raise FigFileError("the file ends too early")
        bits = first | (self.b[self.i] << 8) | (self.b[self.i + 1] << 16) | (self.b[self.i + 2] << 24); self.i += 3
        bits = ((bits << 23) | (bits >> 9)) & 0xFFFFFFFF   # kiwi stores the exponent first
        return struct.unpack("<f", struct.pack("<I", bits))[0]

    def string(self) -> str:
        j = self.b.find(b"\0", self.i)
        if j < 0: raise FigFileError("the file ends too early")
        s = self.b[self.i:j].decode("utf-8", "replace"); self.i = j + 1
        return s

    def bytes_(self) -> bytes:
        n = self.uint()
        if self.i + n > len(self.b): raise FigFileError("the file ends too early")
        v = self.b[self.i:self.i + n]; self.i += n
        return v


_BUILTIN = ["bool", "byte", "int", "uint", "float", "string", "int64", "uint64"]


def _schema(raw: bytes) -> dict:
    """Kiwi's binary schema -> {name: (kind, [(field name, type, is_array, value)])}."""
    b = _Buf(raw); defs = []
    for _ in range(b.uint()):
        name = b.string(); kind = b.byte(); fields = []
        for _ in range(b.uint()):
            fname = b.string(); t = b.int(); arr = b.byte() == 1; val = b.uint()
            fields.append([fname, t, arr, val])
        defs.append((name, kind, fields))
    out = {}
    for name, kind, fields in defs:
        for f in fields:   # types: negative = built-in, otherwise the index of another definition
            t = f[1]
            if t < 0:
                if -t > len(_BUILTIN): raise FigFileError("unknown value type in the file")
                f[1] = _BUILTIN[-t - 1]
            else:
                if t >= len(defs): raise FigFileError("broken type list in the file")
                f[1] = defs[t][0]
        out[name] = (("enum", "struct", "message")[kind] if kind < 3 else "?", fields)
    return out


class _Decoder:
    def __init__(self, schema: dict):
        self.s = schema
        self.enums = {n: {f[3]: f[0] for f in fs} for n, (k, fs) in schema.items() if k == "enum"}
        self.msgfields = {n: {f[3]: f for f in fs} for n, (k, fs) in schema.items() if k == "message"}

    def value(self, b: _Buf, t: str):
        if t == "bool": return b.byte() != 0
        if t == "byte": return b.byte()
        if t == "int": return b.int()
        if t == "uint": return b.uint()
        if t == "float": return b.float()
        if t == "string": return b.string()
        if t == "int64": return b.int64()
        if t == "uint64": return b.uint64()
        kind, fields = self.s[t]
        if kind == "enum": return self.enums[t].get(b.uint(), "")
        if kind == "struct": return {f[0]: self.field(b, f) for f in fields}
        if kind == "message":
            out, by = {}, self.msgfields[t]
            while True:
                tag = b.uint()
                if tag == 0: return out
                f = by.get(tag)
                if f is None: raise FigFileError("the file uses a field this reader does not know")
                out[f[0]] = self.field(b, f)
        raise FigFileError("unknown definition kind in the file")

    def field(self, b: _Buf, f):
        name, t, arr, _ = f
        if arr:
            if t == "byte": return b.bytes_()   # blobs (vector paths, hashes)
            n = b.uint()
            if n > MAX_ARRAY: raise FigFileError("the file is too large")
            return [self.value(b, t) for _ in range(n)]
        return self.value(b, t)


def _inflate(data: bytes, limit: int) -> bytes:
    if data[:4] == b"\x28\xb5\x2f\xfd":   # zstd (current Figma files)
        import zstandard
        r = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data))
        out = r.read(limit + 1)
        if len(out) > limit: raise FigFileError("the file is too large")
        return out
    d = zlib.decompressobj(15 if data[:1] == b"\x78" else -15)
    out = d.decompress(data, limit + 1)
    if len(out) > limit: raise FigFileError("the file is too large")
    return out


def _ext(head: bytes) -> str:
    if head[:8] == b"\x89PNG\r\n\x1a\n": return ".png"
    if head[:3] == b"\xff\xd8\xff": return ".jpg"
    if head[:4] == b"GIF8": return ".gif"
    if head[8:12] == b"WEBP": return ".webp"
    return ".png"


def read_fig(src, image_dir: str | None = None) -> tuple[dict, dict, dict]:
    """(.fig bytes or file path) -> (document message, meta.json, images).

    images: {sha1 hex: bytes}, or with image_dir {sha1 hex: file path} - the pictures are then unpacked to that
    folder one by one instead of being held in memory (a design can carry hundreds of MB of photos)."""
    import os
    path = src if isinstance(src, (str, os.PathLike)) else None
    if path is not None:
        if os.path.getsize(path) > MAX_FILE: raise FigFileError("the .fig file is larger than 200 MB")
        with open(path, "rb") as fh: head = fh.read(12)
    else:
        if len(src) > MAX_FILE: raise FigFileError("the .fig file is larger than 200 MB")
        head = src[:12]
    meta: dict = {}; images: dict = {}
    if head[:2] == b"PK":
        try: z = zipfile.ZipFile(path if path is not None else io.BytesIO(src))
        except zipfile.BadZipFile: raise FigFileError("this is not a .fig file (broken ZIP)")
        with z:
            names = z.namelist()
            canvas = next((n for n in names if n.rsplit("/", 1)[-1] == "canvas.fig"), None)
            if canvas is None: raise FigFileError("this is not a .fig file (no canvas.fig inside)")
            if sum(i.file_size for i in z.infolist()) > MAX_MESSAGE: raise FigFileError("the .fig file unpacks to more than 400 MB")
            raw = z.read(canvas)
            if "meta.json" in names:
                try: meta = json.loads(z.read("meta.json").decode("utf-8", "replace"))
                except ValueError: meta = {}
            for n in names:
                parts = n.split("/")
                if len(parts) == 2 and parts[0] == "images" and re.fullmatch(r"[0-9a-f]{40}", parts[1]):
                    if image_dir is None: images[parts[1]] = z.read(n)
                    else:
                        # name checked above (40 hex characters); the drawing library needs the real file extension
                        with z.open(n) as r:
                            head = r.read(12)
                            out = os.path.join(image_dir, parts[1] + _ext(head))
                            with open(out, "wb") as w:
                                w.write(head)
                                while chunk := r.read(1 << 20): w.write(chunk)
                        images[parts[1]] = out
    else:
        if path is not None:
            with open(path, "rb") as fh: raw = fh.read()
        else: raw = src   # a bare canvas.fig
    if raw[:8] != b"fig-kiwi":
        if raw[:8] in (b"fig-jam.", b"fig-deck"): raise FigFileError("this is a FigJam/Slides file; export a Figma Design file")
        raise FigFileError("this is not a Figma design file")
    pos = 12; chunks = []
    while pos + 4 <= len(raw):
        n = struct.unpack_from("<I", raw, pos)[0]; pos += 4
        if pos + n > len(raw): raise FigFileError("the file ends too early")
        chunks.append(raw[pos:pos + n]); pos += n
    if len(chunks) < 2: raise FigFileError("the file has no document data")
    schema = _schema(_inflate(chunks[0], 8 * 1024 * 1024))
    if "Message" not in schema: raise FigFileError("the file has no document data")
    message = _Decoder(schema).value(_Buf(_inflate(chunks[1], MAX_MESSAGE)), "Message")
    return message, meta, images
