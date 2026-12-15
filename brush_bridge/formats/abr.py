"""Adobe Photoshop brushes (.abr v1/v2/v6/v10) and the Photoshop preset library (Brushes.psp).

File layout (v6+)::

    u16 version, u16 subversion             6.1 / 6.2 for exported files, 10.x for Brushes.psp
    8BIM samp <u32 len>  sampled tip images (UUID + Virtual Memory Array List)
    8BIM patt <u32 len>  texture patterns  (same layout as .pat files)
    8BIM desc <u32 len>  u32 16 + action descriptor { Brsh: VlLs[ brushPreset ... ] }
    8BIM phry <u32 len>  u32 16 + descriptor { hierarchy: VlLs[ Grup | preset | groupEnd ] }

Clip Studio Paint (tested 5.1.2) rejects v10 files but happily imports the very same data
written as v6.2, which is the most common "cannot import" problem this module fixes.
"""
from __future__ import annotations

import hashlib
import io
import math
import mmap
import struct
import threading
import uuid as _uuid
from contextlib import contextmanager
from functools import partial
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

import numpy as np
from PIL import Image

from ..core.model import Brush, BrushRef, BrushSource, ColorDynamics, DualTip, Dynamic, Texture, WetMix
from ..core.imaging import tip_mask
from ..core.plugin import FileInfo, Fix, FormatCodec, register_codec

# ---------------------------------------------------------------------------------------------
# Action descriptor (de)serialisation
# ---------------------------------------------------------------------------------------------


class Desc:
    """Ordered Photoshop action descriptor. ``items`` keeps (key, type, value) for exact rewrite."""

    __slots__ = ("cls", "name", "items")

    def __init__(self, cls: str = "null", name: str = "", items: Optional[list] = None):
        self.cls = cls
        self.name = name
        self.items: list[tuple[str, str, Any]] = items if items is not None else []

    def get(self, key: str, default: Any = None) -> Any:
        for k, _t, v in self.items:
            if k == key:
                return v
        return default

    def __contains__(self, key: str) -> bool:
        return any(k == key for k, _t, _v in self.items)

    def num(self, key: str, default: float = 0.0) -> float:
        v = self.get(key)
        if isinstance(v, tuple) and len(v) == 2 and isinstance(v[1], (int, float)):
            return float(v[1])
        if isinstance(v, bool):
            return float(v)
        if isinstance(v, (int, float)):
            return float(v)
        return default

    def sub(self, key: str) -> "Desc":
        v = self.get(key)
        return v if isinstance(v, Desc) else Desc()

    def enum(self, key: str, default: str = "") -> str:
        v = self.get(key)
        return v[1] if isinstance(v, tuple) and len(v) == 2 and isinstance(v[1], str) else default

    # builder helpers -----------------------------------------------------------------------
    def add(self, key: str, typ: str, value: Any) -> "Desc":
        self.items.append((key, typ, value))
        return self

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Desc({self.cls!r}, {[k for k, _, _ in self.items]})"


class _Reader:
    __slots__ = ("d", "p")

    def __init__(self, data, pos: int = 0):
        self.d = data
        self.p = pos

    def u8(self) -> int:
        v = self.d[self.p]
        self.p += 1
        return v

    def u16(self) -> int:
        v = struct.unpack_from(">H", self.d, self.p)[0]
        self.p += 2
        return v

    def u32(self) -> int:
        v = struct.unpack_from(">I", self.d, self.p)[0]
        self.p += 4
        return v

    def i32(self) -> int:
        v = struct.unpack_from(">i", self.d, self.p)[0]
        self.p += 4
        return v

    def f64(self) -> float:
        v = struct.unpack_from(">d", self.d, self.p)[0]
        self.p += 8
        return v

    def raw(self, n: int) -> bytes:
        v = bytes(self.d[self.p:self.p + n])
        if len(v) != n:
            raise ValueError("unexpected end of file")
        self.p += n
        return v

    def key(self) -> str:
        n = self.u32()
        return self.raw(4 if n == 0 else n).decode("latin1")

    def ustr(self) -> str:
        n = self.u32()
        return self.raw(n * 2).decode("utf-16-be", "replace").rstrip("\x00")

    def pstr(self) -> str:
        n = self.u8()
        return self.raw(n).decode("latin1")


def read_descriptor(r: _Reader) -> Desc:
    name = r.ustr()
    cls = r.key()
    d = Desc(cls, name)
    for _ in range(r.u32()):
        k = r.key()
        t = r.raw(4).decode("latin1")
        d.items.append((k, t, _read_value(r, t)))
    return d


def _read_value(r: _Reader, t: str) -> Any:
    if t in ("Objc", "GlbO"):
        return read_descriptor(r)
    if t == "VlLs":
        out = []
        for _ in range(r.u32()):
            tt = r.raw(4).decode("latin1")
            out.append((tt, _read_value(r, tt)))
        return out
    if t == "doub":
        return r.f64()
    if t == "UntF":
        return (r.raw(4).decode("latin1"), r.f64())
    if t == "UnFl":  # unit float list
        unit = r.raw(4).decode("latin1")
        return (unit, [r.f64() for _ in range(r.u32())])
    if t == "TEXT":
        return r.ustr()
    if t == "enum":
        return (r.key(), r.key())
    if t == "long":
        return r.i32()
    if t == "comp":
        return struct.unpack(">q", r.raw(8))[0]
    if t == "bool":
        return r.u8() != 0
    if t in ("type", "GlbC"):
        return (r.ustr(), r.key())
    if t in ("alis", "tdta", "Pth "):
        return r.raw(r.u32())
    if t == "obj ":
        raise ValueError("reference descriptors are not supported")
    raise ValueError(f"unknown descriptor type {t!r} at {r.p}")


class _Writer:
    def __init__(self):
        self.b = io.BytesIO()

    def u8(self, v): self.b.write(struct.pack(">B", v))
    def u16(self, v): self.b.write(struct.pack(">H", v))
    def u32(self, v): self.b.write(struct.pack(">I", v))
    def i32(self, v): self.b.write(struct.pack(">i", int(v)))
    def f64(self, v): self.b.write(struct.pack(">d", float(v)))
    def raw(self, v): self.b.write(v)

    def key(self, k: str):
        kb = k.encode("latin1")
        if len(kb) == 4:
            self.u32(0)
        else:
            self.u32(len(kb))
        self.raw(kb)

    def ustr(self, s: str):
        data = (s + "\x00").encode("utf-16-be")
        self.u32(len(data) // 2)
        self.raw(data)

    def pstr(self, s: str):
        b = s.encode("latin1")
        self.u8(len(b))
        self.raw(b)

    def getvalue(self) -> bytes:
        return self.b.getvalue()


def write_descriptor(w: _Writer, d: Desc) -> None:
    w.ustr(d.name)
    w.key(d.cls)
    w.u32(len(d.items))
    for k, t, v in d.items:
        w.key(k)
        w.raw(t.encode("latin1"))
        _write_value(w, t, v)


def _write_value(w: _Writer, t: str, v: Any) -> None:
    if t in ("Objc", "GlbO"):
        write_descriptor(w, v)
    elif t == "VlLs":
        w.u32(len(v))
        for tt, vv in v:
            w.raw(tt.encode("latin1"))
            _write_value(w, tt, vv)
    elif t == "doub":
        w.f64(v)
    elif t == "UntF":
        w.raw(v[0].encode("latin1"))
        w.f64(v[1])
    elif t == "UnFl":
        w.raw(v[0].encode("latin1"))
        w.u32(len(v[1]))
        for x in v[1]:
            w.f64(x)
    elif t == "TEXT":
        w.ustr(v)
    elif t == "enum":
        w.key(v[0])
        w.key(v[1])
    elif t == "long":
        w.i32(v)
    elif t == "comp":
        w.raw(struct.pack(">q", v))
    elif t == "bool":
        w.u8(1 if v else 0)
    elif t in ("type", "GlbC"):
        w.ustr(v[0])
        w.key(v[1])
    elif t in ("alis", "tdta", "Pth "):
        w.u32(len(v))
        w.raw(v)
    else:
        raise ValueError(f"cannot write descriptor type {t!r}")


def descriptor_bytes(d: Desc) -> bytes:
    w = _Writer()
    write_descriptor(w, d)
    return w.getvalue()


# ---------------------------------------------------------------------------------------------
# Image data (Virtual Memory Array List, PackBits)
# ---------------------------------------------------------------------------------------------


def packbits_decode(data: bytes | memoryview, expected: int) -> bytes:
    out = bytearray()
    i, n = 0, len(data)
    while i < n and len(out) < expected:
        c = data[i]
        i += 1
        if c < 128:
            out += data[i:i + c + 1]
            i += c + 1
        elif c > 128:
            if i < n:
                out += bytes([data[i]]) * (257 - c)
            i += 1
    return bytes(out[:expected]).ljust(expected, b"\0")


def _encode_runs(row: memoryview, triples: np.ndarray) -> bytes:
    """Each contiguous group of triple starts represents one repeat of length n + 2."""
    edges = np.flatnonzero(triples[1:] != triples[:-1]) + 1
    bounds = edges.tolist()
    if triples[0]:
        bounds.insert(0, 0)
    if triples[-1]:
        bounds.append(len(triples))
    out = bytearray()

    def literals(pos: int, start: int) -> None:
        for i in range(pos, start, 128):
            size = min(128, start - i)
            out.append(size - 1)
            out.extend(row[i:i + size])

    pos = 0
    for start, stop in zip(bounds[::2], bounds[1::2]):
        if start > pos:
            literals(pos, start)
        pos = stop + 2
        blocks, tail = divmod(pos - start, 128)
        out += bytes((129, row[start])) * blocks
        if tail:
            out.extend((0 if tail == 1 else 257 - tail, row[start]))
    if pos < len(row):
        literals(pos, len(row))
    return bytes(out)


def packbits_encode_row(row: bytes) -> bytes:
    if len(row) < 3:
        return bytes((len(row) - 1,)) + row if row else b""
    a = np.frombuffer(row, np.uint8)
    same = a[1:] == a[:-1]
    return _encode_runs(memoryview(row), same[1:] & same[:-1])


def _decode_rows(r: _Reader, height: int, width: int) -> bytes:
    counts = struct.unpack_from(f">{height}H", r.d, r.p)
    r.p += 2 * height
    rows = []
    with memoryview(r.d) as data:
        for count in counts:
            rows.append(packbits_decode(data[r.p:r.p + count], width))
            r.p += count
    return b"".join(rows)


def _bare_channel(r: _Reader, end: int) -> Optional[Image.Image]:
    top, left, bottom, right = (r.i32() for _ in range(4))
    depth = r.u16()
    comp = r.u8()
    h, w = bottom - top, right - left
    if h <= 0 or w <= 0 or h > 30000 or w > 30000:
        return None
    bpp = 2 if depth == 16 else 1
    row_bytes = w * bpp
    if comp == 1:
        buf = _decode_rows(r, h, row_bytes)
    else:
        buf = bytes(r.d[r.p:r.p + h * row_bytes])
    if r.p > end or len(buf) < h * row_bytes:
        return None
    if bpp == 2:
        arr = (np.frombuffer(buf[:h * row_bytes], ">u2").reshape(h, w) >> 8).astype(np.uint8)
    else:
        arr = np.frombuffer(buf[:h * row_bytes], np.uint8).reshape(h, w)
    return Image.fromarray(arr, "L")


def decode_channel(r: _Reader, end: int) -> Optional[tuple[np.ndarray, int]]:
    """Read one VMAL channel at ``r.p`` → (uint8 array HxW, depth) or None if not written."""
    if r.p + 4 > end or r.u32() == 0:
        return None
    length = r.u32()
    ch_end = r.p + length
    depth = r.u32()
    top, left, bottom, right = (r.i32() for _ in range(4))
    r.u16()  # pixel depth again
    comp = r.u8()
    h, w = bottom - top, right - left
    if h <= 0 or w <= 0:
        r.p = ch_end
        return None
    bpp = 2 if depth == 16 else 1
    row_bytes = w * bpp
    if comp == 1:
        buf = _decode_rows(r, h, row_bytes)
    else:
        buf = bytes(r.d[r.p:r.p + h * row_bytes])
    r.p = ch_end
    if bpp == 2:
        arr = (np.frombuffer(buf, ">u2").reshape(h, w) >> 8).astype(np.uint8)
    else:
        arr = np.frombuffer(buf, np.uint8).reshape(h, w)
    return arr, depth


def _repeat_packets(a: np.ndarray, same: np.ndarray) -> Optional[bytes]:
    """Vectorize dense runs (e.g. quantized gradients) without a Python loop per packet."""
    h, w = a.shape
    # Every change starts a packet. Cut at 128-column boundaries as well
    # so a packet never exceeds the PackBits limit or crosses a scanline.
    starts = np.empty_like(a, dtype=bool)
    np.logical_not(same, out=starts[:, 1:])
    starts[:, ::128] = True
    counts = np.count_nonzero(starts, axis=1)
    if counts.max() > 32767 or 2 * (counts.sum() + h) >= a.size:
        return None
    offsets = np.flatnonzero(starts)
    lengths = np.diff(offsets, append=a.size)
    # A one-byte run is the literal packet 0,value. For runs of 2..128
    # the unsigned control byte is 257-length.
    packets = np.empty((len(offsets), 2), dtype=np.uint8)
    packets[:, 0] = (257 - lengths) & 255
    packets[:, 1] = a.ravel()[offsets]
    return (counts * 2).astype(">u2").tobytes() + packets.tobytes()


def encode_channel(img: Image.Image, top: int = 0, left: int = 0) -> bytes:
    """8-bit VMAL channel (written flag included), selecting PackBits RLE or raw bytes safely."""
    w, h = img.size
    raw_bytes = (img if img.mode == "L" else img.convert("L")).tobytes()
    a = np.frombuffer(raw_bytes, np.uint8).reshape(h, w)
    same = a[:, 1:] == a[:, :-1]
    rle = None
    changes = same.size - np.count_nonzero(same)
    # Sparse runs are cheaper to assemble by row. Dense, repetitive masks
    # benefit from packing all runs at once, including isolated pixels.
    if 32 * h < changes < a.size // 3:
        # Keep literal packets for noisy regions surrounded by flat borders.
        isolated = np.count_nonzero(~same[:, 1:] & ~same[:, :-1])
        if isolated <= changes // 10:
            rle = _repeat_packets(a, same)
    if rle is None:
        triples = same[:, 1:] & same[:, :-1]
        # Each triple start saves at most one byte. Noisy channels usually
        # cannot even pay for the two-byte row lengths, so skip packetization.
        if np.count_nonzero(triples) > 2 * h:
            data = memoryview(raw_bytes)
            rows = [_encode_runs(data[y * w:(y + 1) * w], flags) for y, flags in enumerate(triples)]
            lengths = list(map(len, rows))
            if 2 * h + sum(lengths) < len(raw_bytes) and max(lengths) <= 65535:
                rle = struct.pack(f">{h}H", *lengths) + b"".join(rows)
    body = _Writer()
    body.u32(8)
    for v in (top, left, top + h, left + w):
        body.i32(v)
    body.u16(8)
    body.u8(1 if rle is not None else 0)
    body.raw(rle if rle is not None else raw_bytes)
    data = body.getvalue()
    return struct.pack(">II", 1, len(data)) + data


# ---------------------------------------------------------------------------------------------
# Container parsing
# ---------------------------------------------------------------------------------------------


@dataclass
class _Section:
    key: str
    start: int  # first byte of payload
    length: int

    @property
    def end(self) -> int:
        return self.start + self.length


@dataclass
class AbrFile:
    path: Path
    data: Any  # bytes or mmap
    version: int
    subversion: int
    sections: dict[str, _Section] = field(default_factory=dict)
    samples: dict[str, tuple[int, int]] = field(default_factory=dict)  # uuid -> (entry start, len)
    patterns: dict[str, tuple[int, int]] = field(default_factory=dict)
    presets: list[tuple[Desc, int, int]] = field(default_factory=list)  # desc, raw start, raw end
    groups: list[str] = field(default_factory=list)  # group path per preset
    legacy: list[Brush] = field(default_factory=list)  # v1/v2 brushes

    decoded_samples: dict[str, Optional[Image.Image]] = field(default_factory=dict, repr=False)
    decoded_patterns: dict[str, tuple[Optional[Image.Image], str]] = field(default_factory=dict, repr=False)

    @property
    def version_str(self) -> str:
        return f"{self.version}.{self.subversion}" if self.version >= 6 else str(self.version)

    def raw(self, a: int, b: int) -> bytes:
        return bytes(self.data[a:b])

    def close(self) -> None:
        if isinstance(self.data, mmap.mmap):
            try:
                self.data.close()
            except Exception:
                pass


def _open(path: Path):
    f = open(path, "rb")
    try:
        if path.stat().st_size > 32 * 1024 * 1024:
            return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        return f.read()
    finally:
        f.close()


def _scan_sections(d) -> dict[str, _Section]:
    out: dict[str, _Section] = {}
    i, n = 4, len(d)
    while i + 12 <= n:
        if d[i:i + 4] != b"8BIM":
            i += 1  # sections may be padded
            continue
        key = bytes(d[i + 4:i + 8]).decode("latin1")
        ln = struct.unpack_from(">I", d, i + 8)[0]
        out[key] = _Section(key, i + 12, ln)
        i += 12 + ln
    return out


def _iter_entries(d, sec: _Section) -> Iterator[tuple[int, int]]:
    """(start, length) of length-prefixed entries, each padded to 4 bytes within the section."""
    i = sec.start
    while i + 4 <= sec.end:
        ln = struct.unpack_from(">I", d, i)[0]
        if ln == 0:
            break
        yield i, 4 + ln
        i += 4 + ln
        i = sec.start + ((i - sec.start + 3) // 4) * 4


def parse(path: Path) -> AbrFile:
    path = Path(path)
    d = _open(path)
    try:
        return _parse_data(path, d)
    except Exception:
        if isinstance(d, mmap.mmap):
            d.close()
        raise


def _parse_data(path: Path, d) -> AbrFile:
    version, sub = struct.unpack_from(">HH", d, 0)
    af = AbrFile(path, d, version, sub)
    if version in (1, 2):
        af.legacy = _parse_legacy(d, version, path)
        return af
    if not (6 <= version <= 12):
        raise ValueError(f"unsupported ABR version {version}")
    af.sections = _scan_sections(d)
    if "samp" in af.sections:
        for s, ln in _iter_entries(d, af.sections["samp"]):
            uid = _Reader(d, s + 4).pstr()
            af.samples[uid] = (s, ln)
    if "patt" in af.sections:
        for s, ln in _iter_entries(d, af.sections["patt"]):
            r = _Reader(d, s + 4 + 12)
            r.ustr()
            af.patterns[r.pstr()] = (s, ln)
    if "desc" in af.sections:
        sec = af.sections["desc"]
        r = _Reader(d, sec.start + 4)
        r.ustr()
        r.key()
        for _ in range(r.u32()):
            k = r.key()
            t = r.raw(4).decode("latin1")
            if k == "Brsh" and t == "VlLs":
                for _ in range(r.u32()):
                    tt = r.raw(4).decode("latin1")
                    start = r.p
                    v = _read_value(r, tt)
                    if isinstance(v, Desc):
                        af.presets.append((v, start, r.p))
            else:
                _read_value(r, t)
    af.groups = [""] * len(af.presets)
    if "phry" in af.sections:
        try:
            af.groups = _parse_groups(d, af.sections["phry"], len(af.presets))
        except Exception:
            pass
    return af


def _parse_groups(d, sec: _Section, n: int) -> list[str]:
    r = _Reader(d, sec.start + 4)
    h = read_descriptor(r).get("hierarchy") or []
    stack: list[str] = []
    out: list[str] = []
    for _t, item in h:
        if not isinstance(item, Desc):
            continue
        if item.cls == "Grup":
            stack.append(str(item.get("Nm  ", "")))
        elif item.cls == "groupEnd":
            if stack:
                stack.pop()
        elif item.cls == "preset":
            out.append(" / ".join(stack))
    return (out + [""] * n)[:n]


def sample_image(af: AbrFile, uid: str) -> Optional[Image.Image]:
    if uid not in af.decoded_samples:
        af.decoded_samples[uid] = _decode_sample(af, uid)
    img = af.decoded_samples[uid]
    return img.copy() if img is not None else None


def _decode_sample(af: AbrFile, uid: str) -> Optional[Image.Image]:
    if uid not in af.samples:
        return None
    s, ln = af.samples[uid]
    r = _Reader(af.data, s + 4)
    r.pstr()
    end = s + ln
    if af.version == 6 and af.subversion == 1:
        # ABR 6.1 (Photoshop CS): 10 unknown bytes, then a bare bounds/depth/compression header
        r.p += 10
        return _bare_channel(r, end)
    r.u32()  # 0x00010000
    r.u32()  # VMAL version 3
    r.u32()  # VMAL length
    for _ in range(4):
        r.i32()
    nch = r.u32()
    for _ in range(nch + 2):
        if r.p + 4 > end:
            break
        ch = decode_channel(r, end)
        if ch is not None:
            return Image.fromarray(ch[0], "L")
    return None


def pattern_image(af: AbrFile, uid: str) -> tuple[Optional[Image.Image], str]:
    if uid not in af.decoded_patterns:
        af.decoded_patterns[uid] = _decode_pattern(af, uid)
    img, name = af.decoded_patterns[uid]
    return (img.copy() if img is not None else None), name


def _decode_pattern(af: AbrFile, uid: str) -> tuple[Optional[Image.Image], str]:
    if uid not in af.patterns:
        return None, ""
    s, ln = af.patterns[uid]
    end = s + ln
    r = _Reader(af.data, s + 4)
    r.u32()  # version
    mode = r.u32()
    r.u16()
    r.u16()
    name = r.ustr()
    r.pstr()
    palette = None
    if mode == 2:  # indexed
        palette = np.frombuffer(r.raw(768), np.uint8).reshape(256, 3)
        r.raw(4)
    r.u32()  # VMAL version
    r.u32()
    for _ in range(4):
        r.i32()
    nch = r.u32()
    chans = []
    for _ in range(nch + 2):
        if r.p + 4 > end:
            break
        ch = decode_channel(r, end)
        if ch is not None:
            chans.append(ch[0])
        if (mode in (1, 2, 8) and chans) or len(chans) >= 3:
            break
    if not chans:
        return None, name
    if mode == 2 and palette is not None:
        rgb = palette[chans[0]]
        g = (rgb @ np.array([0.299, 0.587, 0.114])).astype(np.uint8)
    elif len(chans) >= 3 and chans[0].shape == chans[1].shape == chans[2].shape:
        g = (chans[0] * 0.299 + chans[1] * 0.587 + chans[2] * 0.114).astype(np.uint8)
    else:
        g = chans[0]
    return Image.fromarray(g, "L"), name


# ---------------------------------------------------------------------------------------------
# Legacy v1 / v2
# ---------------------------------------------------------------------------------------------


def _parse_legacy(d, version: int, path: Path) -> list[Brush]:
    r = _Reader(d, 2)
    count = r.u16()
    out: list[Brush] = []
    for i in range(count):
        if r.p + 6 > len(d):
            break
        btype = r.u16()
        size = r.u32()
        nxt = r.p + size
        try:
            if btype == 1:  # computed
                r.u32()
                spacing = r.u16()
                diameter = r.u16()
                roundness = r.u16()
                angle = r.u16()
                hardness = r.u16()
                b = Brush(name=f"Brush {i + 1}", size_px=diameter, spacing=spacing / 100 or 0.25,
                          roundness=roundness / 100, angle=angle, hardness=hardness / 100)
            elif btype == 2:  # sampled
                r.u32()
                spacing = r.u16()
                name = r.ustr() if version == 2 else f"Brush {i + 1}"
                r.u8()  # antialias
                for _ in range(4):
                    r.u16()
                top, left, bottom, right = (r.i32() for _ in range(4))
                depth = r.u16()
                comp = r.u8()
                h, w = bottom - top, right - left
                bpp = 2 if depth == 16 else 1
                if comp == 1:
                    buf = _decode_rows(r, h, w * bpp)
                else:
                    buf = bytes(d[r.p:r.p + h * w * bpp])
                arr = np.frombuffer(buf, ">u2" if bpp == 2 else np.uint8).reshape(h, w)
                if bpp == 2:
                    arr = (arr >> 8).astype(np.uint8)
                tip = Image.fromarray(np.ascontiguousarray(arr), "L")
                b = Brush(name=name or f"Brush {i + 1}", tips=[tip], size_px=max(w, h),
                          spacing=spacing / 100 or 0.25)
            else:
                r.p = nxt
                continue
            b.source = BrushSource(app="photoshop", format="abr", version=str(version), path=str(path), index=i)
            out.append(b)
        except Exception:
            pass
        r.p = nxt
    return out


# ---------------------------------------------------------------------------------------------
# Descriptor  <->  neutral Brush
# ---------------------------------------------------------------------------------------------

_BLEND_TO = {
    "Nrml": "normal", "Mltp": "multiply", "Scrn": "screen", "Ovrl": "overlay", "Drkn": "darken",
    "Lghn": "lighten", "CDdg": "color_dodge", "CBrn": "color_burn", "linearBurn": "linear_burn",
    "linearDodge": "add", "Sbtr": "subtract", "Dfrn": "difference", "hardMix": "hard_mix",
    "linearHeight": "linear_height", "Hght": "height", "Dslv": "dissolve", "Bhnd": "behind",
    "Clar": "clear", "SftL": "soft_light", "HrdL": "hard_light", "Xclu": "exclusion",
    "H   ": "hue", "Strt": "saturation", "Clr ": "color", "Lmns": "luminosity", "blendDivide": "divide",
}
_BLEND_FROM = {v: k for k, v in _BLEND_TO.items()}
_TEX_BLEND_MODES = frozenset({
    "Mltp", "Sbtr", "Drkn", "Ovrl", "CDdg", "CBrn", "linearBurn", "hardMix", "linearHeight", "Hght",
})
_MAX_TIP_DIM = 5000
_MAX_PATTERN_DIM = 4096

# brVr.bVTy control values
_OFF, _FADE, _PRESSURE, _TILT, _WHEEL, _ROTATION, _INIT_DIR, _DIRECTION = range(8)


def _clamp(value: float, lo: float, hi: float, default: Optional[float] = None) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return lo if default is None else default
    if not math.isfinite(v):
        return lo if default is None else default
    return max(lo, min(hi, v))


def _norm_angle(deg: float) -> float:
    try:
        v = float(deg)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(v):
        return 0.0
    if -180.0 <= v <= 180.0:
        return v
    return ((v + 180.0) % 360.0) - 180.0


def _resize_if_needed(img: Image.Image, max_dim: int) -> Image.Image:
    if img.width <= max_dim and img.height <= max_dim:
        return img
    scale = max_dim / float(max(img.width, img.height))
    nw = max(1, int(round(img.width * scale)))
    nh = max(1, int(round(img.height * scale)))
    return img.resize((nw, nh), Image.Resampling.LANCZOS)


def _dyn(v: Desc, minimum: float) -> Dynamic:
    """Convert a brVr (variation) descriptor. ``minimum`` 0..1 is the floor with control active."""
    d = Dynamic()
    ctrl = int(v.num("bVTy"))
    strength = max(0.0, min(1.0, 1.0 - minimum))
    if ctrl == _PRESSURE:
        d.pressure = strength
    elif ctrl in (_TILT, _WHEEL):
        d.tilt = strength
    d.jitter = v.num("jitter") / 100
    return d


def _pct(d: Desc, key: str, default: float) -> float:
    return d.num(key, default * 100) / 100 if key in d else default


def preset_to_brush(af: AbrFile, idx: int) -> Brush:
    p, a, b = af.presets[idx]
    tip_d = p.sub("Brsh")
    name = str(p.get("Nm  ", "") or tip_d.get("Nm  ", "") or f"Brush {idx + 1}")
    br = Brush(name=name, uid=str(p.get("zuid") or _uuid.uuid4()))
    br.group = af.groups[idx] if idx < len(af.groups) else ""
    br.source = BrushSource(app="photoshop", format="abr", version=af.version_str, path=str(af.path), index=idx)

    br.size_px = tip_d.num("Dmtr", 30.0)
    br.angle = tip_d.num("Angl", 0.0)
    br.roundness = tip_d.num("Rndn", 100.0) / 100
    br.spacing = tip_d.num("Spcn", 25.0) / 100 if tip_d.get("Intr", True) else 0.25
    br.flip_x = bool(tip_d.get("flipX", False))
    br.flip_y = bool(tip_d.get("flipY", False))
    br.hardness = tip_d.num("Hrdn", 100.0) / 100
    sid = tip_d.get("sampledData")
    if tip_d.cls == "sampledBrush" and sid:
        img = sample_image(af, sid)
        if img is not None:
            br.tips = [img]
        else:
            br.resources["tip"] = {"status": "missing", "name": str(sid), "required": True}
            br.warn("笔尖图像缺失（引用的样本不在此文件中），已用圆形笔尖代替。")
    elif tip_d.cls not in ("computedBrush", "sampledBrush", ""):
        br.warn(f"特殊笔尖类型「{tip_d.cls}」（如侵蚀/喷枪笔尖）只能近似转换。")

    if p.get("useTipDynamics", False):
        br.size_dynamic = _dyn(p.sub("szVr"), p.num("minimumDiameter", 0) / 100)
        ang = p.sub("angleDynamics")
        br.angle_jitter = ang.num("jitter") / 100
        if int(ang.num("bVTy")) in (_INIT_DIR, _DIRECTION):
            br.angle_follow_stroke = True
        br.roundness_jitter = p.sub("roundnessDynamics").num("jitter") / 100
    if p.get("useScatter", False):
        br.scatter = p.sub("scatterDynamics").num("jitter") / 100
        if br.scatter == 0.0 and "Sctr" in p:
            br.scatter = p.num("Sctr") / 100
        br.scatter_both_axes = bool(p.get("bothAxes", False))
        br.count = max(1, int(p.num("Cnt ", p.num("Cnt", 1))))
        br.count_jitter = p.sub("countDynamics").num("jitter") / 100

    tool = p.sub("toolOptions")
    br.opacity = tool.num("Opct", 100) / 100
    br.flow = tool.num("flow", 100) / 100
    br.blend_mode = _BLEND_TO.get(tool.enum("Md  "), "normal")
    if tool.cls == "MixB":
        br.wet = WetMix(enabled=True, mix=tool.num("mix", 0) / 100, load=tool.num("dryness", 100) / 100,
                        wetness=tool.num("wetness", 0) / 100)
    if tool.cls in ("ErTl", "Ersr"):
        br.is_eraser = True
    if p.get("usePaintDynamics", False):
        br.opacity_dynamic = _dyn(p.sub("opVr"), p.sub("opVr").num("Mnm ") / 100)
        br.flow_dynamic = _dyn(p.sub("prVr"), p.sub("prVr").num("Mnm ") / 100)
    elif tool.get("usePressureOverridesOpacity", False):
        br.opacity_dynamic.pressure = 1.0
    if tool.get("usePressureOverridesSize", False) and not br.size_dynamic.is_active():
        br.size_dynamic.pressure = 1.0

    if p.get("useColorDynamics", False):
        br.color = ColorDynamics(
            fg_bg_jitter=p.sub("clVr").num("jitter") / 100,
            hue_jitter=p.num("H   ") / 100,
            saturation_jitter=p.num("Strt") / 100,
            brightness_jitter=p.num("Brgh") / 100,
            per_tip=bool(p.get("colorDynamicsPerTip", True)),
        )

    if p.get("useTexture", False):
        tx = p.sub("Txtr")
        img, pname = pattern_image(af, str(tx.get("Idnt", "")))
        if img is not None:
            br.texture = Texture(
                image=img, name=str(tx.get("Nm  ", pname)), scale=p.num("textureScale", 100) / 100,
                depth=p.num("textureDepth", 100) / 100, invert=bool(p.get("InvT", False)),
                mode=_BLEND_TO.get(p.enum("textureBlendMode"), "multiply"),
                brightness=p.num("textureBrightness") / 150, contrast=p.num("textureContrast") / 100,
                per_tip=bool(p.get("TxtC", True)),
                depth_dynamic=_dyn(p.sub("textureDepthDynamics"), p.num("minimumDepth") / 100),
            )
        else:
            br.resources["grain"] = {"status": "missing", "name": str(tx.get("Idnt", "")), "required": False}
            br.warn("纹理图案缺失（引用的图案不在此文件中），已忽略纹理。")

    dual = p.sub("dualBrush")
    if dual.get("useDualBrush", False):
        dtip = dual.sub("Brsh")
        img = sample_image(af, dtip.get("sampledData", "")) if dtip.get("sampledData") else None
        if img is None:
            from ..core.imaging import round_tip

            img = round_tip(max(8, int(dtip.num("Dmtr", 30))), dtip.num("Hrdn", 100) / 100)
        dual_scatter = dual.sub("scatterDynamics").num("jitter") / 100
        if dual_scatter == 0.0 and "Sctr" in dual:
            dual_scatter = dual.num("Sctr") / 100
        br.dual = DualTip(image=img, size_px=dtip.num("Dmtr", 30), spacing=dtip.num("Spcn", 25) / 100,
                          scatter=dual_scatter, count=max(1, int(dual.num("Cnt ", dual.num("Cnt", 1)))),
                          mode=_BLEND_TO.get(dual.enum("BlnM"), "multiply"), name=str(dtip.get("Nm  ", "")))

    if p.get("Wtdg", False):
        br.warn("「湿边」效果在其他软件中可能无法还原。")
    if p.get("Nose", False):
        br.warn("「杂色」效果在其他软件中可能无法还原。")
    if p.get("brushGroup", Desc()).get("useBrushGroup", False) if isinstance(p.get("brushGroup"), Desc) else False:
        br.warn("「画笔笔势/笔刷组」设置无法转换。")

    sample_ids = [x for x in (sid, dual.sub("Brsh").get("sampledData") if dual.get("useDualBrush") else None) if x]
    pattern_ids = [str(p.sub("Txtr").get("Idnt"))] if p.get("useTexture") and p.sub("Txtr").get("Idnt") else []
    br.source.native = {
        "abr_desc": af.raw(a, b),
        "abr_samples": _native_samples(af, sample_ids),
        "abr_patterns": {u: af.raw(*_span(af.patterns[u])) for u in pattern_ids if u in af.patterns},
    }
    return br


def _span(t: tuple[int, int]) -> tuple[int, int]:
    return t[0], t[0] + t[1]


def _native_samples(af: AbrFile, ids) -> dict[str, bytes]:
    """Raw sample entries for lossless re-export; 6.1 entries are re-encoded since we always write 6.2."""
    out = {}
    for u in ids:
        if not u or u not in af.samples:
            continue
        if af.version == 6 and af.subversion == 1:
            img = sample_image(af, u)
            if img is not None:
                out[u] = _sample_entry(img, u)
        else:
            out[u] = af.raw(*_span(af.samples[u]))
    return out


def _brvr(dyn: Dynamic, minimum_out: list, *, store_mnm: bool = True, max_jitter: float = 100.0) -> Desc:
    pressure = _clamp(dyn.pressure, 0.0, 1.0, 0.0)
    tilt = _clamp(dyn.tilt, 0.0, 1.0, 0.0)
    jitter = round(_clamp(dyn.jitter * 100.0, 0.0, max_jitter, 0.0), 2)
    ctrl = _PRESSURE if pressure > 0 else (_TILT if tilt > 0 else _OFF)
    strength = pressure or tilt
    mnm = round((1.0 - strength) * 100.0, 2) if ctrl else 0.0
    minimum_out.append(mnm)
    return (Desc("brVr").add("bVTy", "long", ctrl).add("fStp", "long", 25)
            .add("jitter", "UntF", ("#Prc", jitter))
            .add("Mnm ", "UntF", ("#Prc", mnm if store_mnm else 0.0)))


def _tool_options(br: Brush) -> Optional[Desc]:
    # A dry mixer with no paint load cannot pick up colour or replenish paint.
    wet = br.wet
    mixer = wet.enabled and (wet.wetness > 0 or wet.load > 0)
    if wet.enabled and not mixer:
        br.warn("源笔刷的湿度和载漆量均为零，Photoshop 导出为普通画笔；原始混色设置可保存在 .brushpkg。")
    opacity = int(round(_clamp(br.opacity * 100.0, 1.0, 100.0, 100.0)))
    flow = int(round(_clamp(br.flow * 100.0, 1.0, 100.0, 100.0)))
    blend_enum = _BLEND_FROM.get(br.blend_mode, "Nrml")
    # Native Photoshop omits toolOptions for default normal paint brushes.
    if not mixer and not br.is_eraser and blend_enum == "Nrml" and opacity == 100 and flow == 100:
        return None
    if mixer:
        tool = Desc("MixB").add("flow", "long", flow)
        tool.add("wetness", "doub", _clamp(wet.wetness * 100.0, 0.0, 100.0, 0.0))
        tool.add("dryness", "doub", _clamp(wet.load * 100.0, 1.0, 100.0, 100.0))
        tool.add("mix", "doub", _clamp(wet.mix * 100.0, 0.0, 100.0, 0.0))
        tool.add("prVr", "Objc", _brvr(br.flow_dynamic, []))
        tool.add("wtVr", "Objc", _brvr(Dynamic(), []))
        tool.add("mxVr", "Objc", _brvr(Dynamic(), []))
        tool.add("Md  ", "enum", ("BlnM", blend_enum))
        tool.add("Opct", "long", opacity)
        tool.add("szVr", "Objc", _brvr(br.size_dynamic, [], store_mnm=False))
        tool.add("smoothing", "bool", True)
        tool.add("usePressureOverridesSize", "bool", False)
        tool.add("usePressureOverridesOpacity", "bool", False)
        tool.add("useLegacy", "bool", False)
        tool.add("autoFill", "bool", True)
        tool.add("autoClean", "bool", False)
        tool.add("loadSolidColorOnly", "bool", True)
        tool.add("sampleAllLayers", "bool", False)
        return tool.add("brushPreset", "bool", True)
    if br.is_eraser:
        tool = Desc("ErTl").add("Opct", "long", opacity).add("flow", "long", flow)
        tool.add("prVr", "Objc", _brvr(br.flow_dynamic, []))
        tool.add("opVr", "Objc", _brvr(br.opacity_dynamic, []))
        tool.add("szVr", "Objc", _brvr(br.size_dynamic, [], store_mnm=False))
        tool.add("smoothing", "bool", True)
        tool.add("usePressureOverridesSize", "bool", False)
        tool.add("usePressureOverridesOpacity", "bool", False)
        tool.add("useLegacy", "bool", False)
        tool.add("MgcE", "bool", False)
        tool.add("ErsB", "long", 1)
        return tool.add("brushPreset", "bool", True)
    tool = Desc("PbTl").add("flow", "long", flow)
    tool.add("prVr", "Objc", _brvr(br.flow_dynamic, []))
    tool.add("opVr", "Objc", _brvr(br.opacity_dynamic, []))
    tool.add("Md  ", "enum", ("BlnM", blend_enum))
    tool.add("Opct", "long", opacity)
    tool.add("szVr", "Objc", _brvr(br.size_dynamic, [], store_mnm=False))
    tool.add("smoothing", "bool", True)
    tool.add("usePressureOverridesSize", "bool", False)
    tool.add("usePressureOverridesOpacity", "bool", False)
    tool.add("useLegacy", "bool", False)
    return tool.add("brushPreset", "bool", True)


def brush_to_preset(br: Brush, sample_id: Optional[str], dual_id: Optional[str],
                    pattern_id: Optional[str]) -> Desc:
    tip = Desc("sampledBrush" if sample_id else "computedBrush")
    tip.add("Dmtr", "UntF", ("#Pxl", _clamp(br.size_px, 1.0, float(_MAX_TIP_DIM), 30.0)))
    if not sample_id:
        tip.add("Hrdn", "UntF", ("#Prc", _clamp(br.hardness * 100.0, 0.0, 100.0, 100.0)))
    tip.add("Angl", "UntF", ("#Ang", _norm_angle(br.angle)))
    tip.add("Rndn", "UntF", ("#Prc", _clamp(br.roundness * 100.0, 1.0, 100.0, 100.0)))
    if sample_id:
        tip.add("Nm  ", "TEXT", br.name)
    tip.add("Spcn", "UntF", ("#Prc", _clamp(br.spacing * 100.0, 1.0, 1000.0, 25.0)))
    if sample_id and br.tips and max(br.tips[0].size) >= 1024 and tip.num("Spcn") <= 2:
        br.warn("大尺寸笔尖的间距不超过 2%，Photoshop 绘制时可能卡顿。可在「画笔笔尖形状」中增大间距。")
    tip.add("Intr", "bool", True)
    tip.add("flipX", "bool", bool(br.flip_x))
    tip.add("flipY", "bool", bool(br.flip_y))
    if sample_id:
        tip.add("sampledData", "TEXT", sample_id)

    p = Desc("brushPreset")
    p.add("Nm  ", "TEXT", br.name)
    p.add("Brsh", "Objc", tip)
    use_tip_dyn = (br.size_dynamic.is_active() or br.angle_jitter > 0
                   or br.roundness_jitter > 0 or br.angle_follow_stroke)
    p.add("useTipDynamics", "bool", use_tip_dyn)
    if use_tip_dyn:
        p.add("flipX", "bool", False).add("flipY", "bool", False).add("brushProjection", "bool", False)
        mins: list = []
        szvr = _brvr(br.size_dynamic, mins, store_mnm=False)
        p.add("minimumDiameter", "UntF", ("#Prc", mins[-1]))
        p.add("minimumRoundness", "UntF", ("#Prc", 25.0))
        p.add("tiltScale", "UntF", ("#Prc", 200.0))
        p.add("szVr", "Objc", szvr)
        ang = (Desc("brVr").add("bVTy", "long", _DIRECTION if br.angle_follow_stroke else _OFF)
               .add("fStp", "long", 25)
               .add("jitter", "UntF", ("#Prc", round(_clamp(br.angle_jitter * 100.0, 0.0, 100.0, 0.0), 2)))
               .add("Mnm ", "UntF", ("#Prc", 0.0)))
        p.add("angleDynamics", "Objc", ang)
        rnd = (Desc("brVr").add("bVTy", "long", 0).add("fStp", "long", 25)
               .add("jitter", "UntF", ("#Prc", round(_clamp(br.roundness_jitter * 100.0, 0.0, 100.0, 0.0), 2)))
               .add("Mnm ", "UntF", ("#Prc", 0.0)))
        p.add("roundnessDynamics", "Objc", rnd)

    scatter_pct = round(_clamp(br.scatter * 100.0, 0.0, 1000.0, 0.0), 2)
    count_val = int(_clamp(br.count, 1.0, 16.0, 1.0))
    count_jitter = round(_clamp(br.count_jitter * 100.0, 0.0, 100.0, 0.0), 2)
    use_scatter = scatter_pct > 0.0 or count_val > 1 or count_jitter > 0.0
    p.add("useScatter", "bool", use_scatter)
    if use_scatter:
        p.add("Cnt ", "doub", float(count_val))
        p.add("bothAxes", "bool", bool(br.scatter_both_axes))
        cnt = (Desc("brVr").add("bVTy", "long", 0).add("fStp", "long", 25)
               .add("jitter", "UntF", ("#Prc", count_jitter)).add("Mnm ", "UntF", ("#Prc", 0.0)))
        p.add("countDynamics", "Objc", cnt)
        sct = (Desc("brVr").add("bVTy", "long", 0).add("fStp", "long", 25)
               .add("jitter", "UntF", ("#Prc", scatter_pct)).add("Mnm ", "UntF", ("#Prc", 0.0)))
        p.add("scatterDynamics", "Objc", sct)

    dual = Desc("dualBrush").add("useDualBrush", "bool", bool(br.dual and dual_id))
    if br.dual and dual_id:
        # Photoshop does not expose Procreate's linked dual-brush size.  Its
        # dual brush stores a second absolute diameter, so using Procreate's
        # internal linked value directly can turn a small outline brush into a
        # large filled circle.  Match the primary diameter when the source
        # explicitly links both sizes.  Unlinked dual tips retain their own
        # absolute diameter.
        dual_size = br.size_px if br.dual.link_size else br.dual.size_px
        dt = Desc("sampledBrush").add("Dmtr", "UntF", ("#Pxl", _clamp(dual_size, 1.0, float(_MAX_TIP_DIM), 30.0)))
        dt.add("Angl", "UntF", ("#Ang", 0.0)).add("Rndn", "UntF", ("#Prc", 100.0))
        dt.add("Nm  ", "TEXT", br.dual.name or "Dual")
        dt.add("Spcn", "UntF", ("#Prc", _clamp(br.dual.spacing * 100.0, 1.0, 1000.0, 25.0)))
        dt.add("Intr", "bool", True).add("flipX", "bool", False).add("flipY", "bool", False)
        dt.add("sampledData", "TEXT", dual_id)
        dual.add("Flip", "bool", False).add("Brsh", "Objc", dt)
        dual.add("BlnM", "enum", ("BlnM", _BLEND_FROM.get(br.dual.mode, "Mltp")))
        dual_scatter_pct = round(_clamp(br.dual.scatter * 100.0, 0.0, 1000.0, 0.0), 2)
        dual_count = int(_clamp(br.dual.count, 1.0, 16.0, 1.0))
        dual_use_scatter = dual_scatter_pct > 0.0 or dual_count > 1
        dual.add("useScatter", "bool", dual_use_scatter)
        if dual_use_scatter:
            dual.add("Cnt ", "doub", float(dual_count))
            dual.add("bothAxes", "bool", False)
            dual.add("countDynamics", "Objc", Desc("brVr").add("bVTy", "long", 0).add("fStp", "long", 25)
                     .add("jitter", "UntF", ("#Prc", 0.0)).add("Mnm ", "UntF", ("#Prc", 0.0)))
            dual.add("scatterDynamics", "Objc", Desc("brVr").add("bVTy", "long", 0).add("fStp", "long", 25)
                     .add("jitter", "UntF", ("#Prc", dual_scatter_pct)).add("Mnm ", "UntF", ("#Prc", 0.0)))
    p.add("dualBrush", "Objc", dual)
    p.add("brushGroup", "Objc", Desc("brushGroup").add("useBrushGroup", "bool", False))

    tx = br.texture if pattern_id else None
    p.add("useTexture", "bool", tx is not None)
    if tx is not None:
        tex_blend = _BLEND_FROM.get(tx.mode, "Mltp")
        if tex_blend not in _TEX_BLEND_MODES:
            tex_blend = "Mltp"
        p.add("TxtC", "bool", bool(tx.per_tip)).add("interpretation", "bool", True)
        p.add("textureBlendMode", "enum", ("BlnM", tex_blend))
        p.add("textureDepth", "UntF", ("#Prc", round(_clamp(tx.depth * 100.0, 0.0, 100.0, 100.0), 2)))
        tmins: list = []
        tdd = _brvr(tx.depth_dynamic, tmins, store_mnm=False)
        p.add("minimumDepth", "UntF", ("#Prc", tmins[-1]))
        p.add("textureDepthDynamics", "Objc", tdd)
        p.add("Txtr", "Objc", Desc("Ptrn").add("Nm  ", "TEXT", tx.name or "Texture").add("Idnt", "TEXT", pattern_id))
        p.add("textureScale", "UntF", ("#Prc", round(_clamp(tx.scale * 100.0, 1.0, 1000.0, 100.0), 2)))
        p.add("InvT", "bool", bool(tx.invert)).add("protectTexture", "bool", False)
        p.add("textureBrightness", "long", int(round(_clamp(tx.brightness * 150.0, -150.0, 150.0, 0.0))))
        p.add("textureContrast", "long", int(round(_clamp(tx.contrast * 100.0, -50.0, 100.0, 0.0))))

    use_paint = br.opacity_dynamic.is_active() or br.flow_dynamic.is_active()
    p.add("usePaintDynamics", "bool", use_paint)
    if use_paint:
        p.add("prVr", "Objc", _brvr(br.flow_dynamic, []))
        p.add("opVr", "Objc", _brvr(br.opacity_dynamic, []))
        p.add("wtVr", "Objc", _brvr(Dynamic(), []))
        p.add("mxVr", "Objc", _brvr(Dynamic(), []))

    c = br.color
    use_color = c.has_jitter()
    p.add("useColorDynamics", "bool", use_color)
    if use_color:
        p.add("clVr", "Objc", Desc("brVr").add("bVTy", "long", 0).add("fStp", "long", 25)
              .add("jitter", "UntF", ("#Prc", round(_clamp(c.fg_bg_jitter * 100.0, 0.0, 100.0, 0.0), 2)))
              .add("Mnm ", "UntF", ("#Prc", 0.0)))
        p.add("H   ", "UntF", ("#Prc", round(_clamp(c.hue_jitter * 100.0, 0.0, 100.0, 0.0), 2)))
        p.add("Strt", "UntF", ("#Prc", round(_clamp(c.saturation_jitter * 100.0, 0.0, 100.0, 0.0), 2)))
        p.add("Brgh", "UntF", ("#Prc", round(_clamp(c.brightness_jitter * 100.0, 0.0, 100.0, 0.0), 2)))
        p.add("purity", "UntF", ("#Prc", 0.0))
        p.add("colorDynamicsPerTip", "bool", bool(c.per_tip))

    p.add("Wtdg", "bool", False).add("Nose", "bool", False).add("Rpt ", "bool", False)
    p.add("useBrushSize", "bool", True).add("useBrushPose", "bool", False)

    tool = _tool_options(br)
    if tool is not None:
        p.add("toolOptions", "Objc", tool)
    br.warn_extras("Photoshop")
    return p


# ---------------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------------

def _phry_section(brushes: list[Brush]) -> bytes:
    """Write group paths and preset tokens in descriptor order."""
    hierarchy: list[tuple[str, Desc]] = []
    # Photoshop's own ungrouped v6.2 exports omit hierarchy entries entirely.
    # Some Photoshop versions accept explicit preset tokens here, while others
    # reject the same file even though the desc/samp data is valid.  Keep the
    # native empty hierarchy for the common ungrouped case.
    if not any((br.group or "").strip() for br in brushes):
        root = Desc("null").add("hierarchy", "VlLs", hierarchy)
        payload = struct.pack(">I", 16) + descriptor_bytes(root)
        return _section("phry", payload)

    opened: list[str] = []
    for br in brushes:
        path = [p.strip() for p in br.group.split(" / ") if p.strip()]
        common = 0
        while common < len(opened) and common < len(path) and opened[common] == path[common]:
            common += 1
        for _ in range(len(opened) - common):
            hierarchy.append(("Objc", Desc("groupEnd")))
        opened = opened[:common]
        for name in path[common:]:
            hierarchy.append(("Objc", Desc("Grup").add("Nm  ", "TEXT", name)
                              .add("zuid", "TEXT", str(_uuid.uuid4()))
                              .add("ccLibrariesElement", "TEXT", "")))
            opened.append(name)
        hierarchy.append(("Objc", Desc("preset")))
    for _ in opened:
        hierarchy.append(("Objc", Desc("groupEnd")))
    root = Desc("null").add("hierarchy", "VlLs", hierarchy)
    payload = struct.pack(">I", 16) + descriptor_bytes(root)
    return _section("phry", payload)


def _sample_entry(img: Image.Image, uid: str) -> bytes:
    if img.mode != "L":
        img = tip_mask(img)
    img = _resize_if_needed(img, _MAX_TIP_DIM)
    w = _Writer()
    w.pstr(uid)
    vm = _Writer()
    for v in (0, 0, img.height, img.width):
        vm.i32(v)
    vm.u32(56)
    vm.raw(b"\0" * 4 * 55)
    vm.raw(encode_channel(img))
    vm.raw(b"\0" * 8)
    vmb = vm.getvalue()
    w.u32(0x00010000)
    w.u32(3)
    w.u32(len(vmb))
    w.raw(vmb)
    body = w.getvalue()
    return struct.pack(">I", len(body)) + body


def _pattern_entry(img: Image.Image, uid: str, name: str) -> bytes:
    img = _resize_if_needed(img.convert("L"), _MAX_PATTERN_DIM)
    w = _Writer()
    w.u32(1)
    w.u32(1)  # grayscale
    w.u16(img.height)
    w.u16(img.width)
    w.ustr(name or "Texture")
    w.pstr(uid)
    vm = _Writer()
    for v in (0, 0, img.height, img.width):
        vm.i32(v)
    vm.u32(24)
    vm.raw(encode_channel(img))
    # Photoshop VMAL requires nch + 2 = 26 channel slots (1 written grayscale + 23 unwritten image + 2 mask slots).
    vm.raw(b"\0" * 4 * 25)
    vmb = vm.getvalue()
    w.u32(3)
    w.u32(len(vmb))
    w.raw(vmb)
    body = w.getvalue()
    return struct.pack(">I", len(body)) + body


def _pattern_vmal_valid(entry: bytes) -> bool:
    """Verify a raw `patt` entry has a well-formed VMAL with exactly nch + 2 channel slots."""
    try:
        if len(entry) < 28:
            return False
        body_len = struct.unpack_from(">I", entry, 0)[0]
        if 4 + body_len > len(entry):
            return False
        r = _Reader(entry, 4)
        r.u32()  # version
        mode = r.u32()
        r.u16()
        r.u16()
        r.ustr()
        r.pstr()
        if mode == 2:
            r.p += 772
        vm_ver = r.u32()
        vm_len = r.u32()
        vm_start = r.p
        vm_end = vm_start + vm_len
        if vm_ver != 3 or vm_end > 4 + body_len:
            return False
        for _ in range(4):
            r.i32()
        nch = r.u32()
        cp = r.p
        slots = 0
        while cp + 4 <= vm_end:
            written = struct.unpack_from(">I", entry, cp)[0]
            cp += 4
            if written:
                if cp + 4 > vm_end:
                    return False
                clen = struct.unpack_from(">I", entry, cp)[0]
                cp += 4 + clen
            slots += 1
        return slots == nch + 2 and cp == vm_end
    except Exception:
        return False


def _native_entry_valid(preset: Desc, raw_samples: dict[str, bytes], raw_patterns: dict[str, bytes]) -> bool:
    """Return True only when a native v6.2 preset and its embedded resources are free of structural defects."""
    brsh = preset.sub("Brsh")
    if brsh.cls == "computedBrush" and "Nm  " in brsh:
        return False
    if brsh.cls == "sampledBrush":
        sid = brsh.get("sampledData")
        if not sid or sid not in raw_samples:
            return False

    if "Sctr" in preset:
        return False
    if preset.get("useScatter") and "scatterDynamics" not in preset:
        return False
    if not preset.get("useTipDynamics") and any(k in preset for k in ("szVr", "angleDynamics", "roundnessDynamics")):
        return False
    if not preset.get("useScatter") and any(k in preset for k in ("Cnt ", "bothAxes", "countDynamics", "scatterDynamics")):
        return False

    dual = preset.sub("dualBrush")
    if dual.get("useDualBrush"):
        if "Sctr" in dual:
            return False
        dtip = dual.sub("Brsh")
        if dtip.cls == "sampledBrush":
            dsid = dtip.get("sampledData")
            if not dsid or dsid not in raw_samples:
                return False

    if preset.get("useTexture"):
        pid = str(preset.sub("Txtr").get("Idnt", ""))
        if not pid or pid not in raw_patterns or not _pattern_vmal_valid(raw_patterns[pid]):
            return False

    pkeys = {k for k, _, _ in preset.items}
    if preset.get("usePaintDynamics"):
        if not {"prVr", "opVr", "wtVr", "mxVr"} <= pkeys:
            return False
    elif any(k in pkeys for k in ("prVr", "opVr", "wtVr", "mxVr")):
        return False

    if not preset.get("useColorDynamics") and any(k in pkeys for k in ("clVr", "H   ", "Strt", "Brgh", "purity")):
        return False

    if "toolOptions" in preset:
        tool = preset.sub("toolOptions")
        tkeys = {k for k, _, _ in tool.items}
        if tool.cls == "PbTl" and not {"flow", "Md  ", "Opct", "smoothing", "useLegacy", "brushPreset"} <= tkeys:
            return False
        if tool.cls == "MixB" and not {
            "flow", "wetness", "dryness", "mix", "Md  ", "Opct", "smoothing", "useLegacy", "brushPreset"
        } <= tkeys:
            return False
    return True


def _section(key: str, payload: bytes) -> bytes:
    # Photoshop's tagged blocks align to four bytes. The stored length excludes padding.
    return (b"8BIM" + key.encode("latin1") + struct.pack(">I", len(payload))
            + payload + b"\0" * (-len(payload) % 4))


def _join_entries(entries: list[bytes]) -> bytes:
    out = bytearray()
    for e in entries:
        out += e
        out += b"\0" * ((-len(out)) % 4)
    return bytes(out)


def write_abr(brushes: list[Brush], out_path: Path, *, prefer_native: bool = True) -> Path:
    """Write a v6.2 ABR."""
    samples: dict[str, bytes] = {}
    patterns: dict[str, bytes] = {}
    presets: list[bytes] = []
    image_ids = {}

    def image_id(img: Image.Image, pattern_name: Optional[str] = None) -> str:
        key = (pattern_name is not None, img.mode, img.size, hashlib.sha256(img.tobytes()).digest())
        if key not in image_ids:
            uid = str(_uuid.uuid4())
            if pattern_name is None:
                samples[uid] = _sample_entry(img, uid)
            else:
                patterns[uid] = _pattern_entry(img, uid, pattern_name)
            image_ids[key] = uid
        return image_ids[key]

    for br in brushes:
        nat = br.source.native if br.source.format == "abr" else {}
        # A Photoshop v10 descriptor can contain fields that Photoshop rejects
        # when the file header is rewritten as v6.2.  Replaying native bytes is
        # safe for v6.1/v6.2 sources, while newer sources must go through the
        # common model so the output really matches the advertised version.
        source_version = str(br.source.version or "")
        native_version_ok = False
        try:
            parts = source_version.split(".")
            native_version_ok = int(parts[0]) == 6 and (len(parts) == 1 or int(parts[1]) <= 2)
        except (TypeError, ValueError):
            native_version_ok = False
        if prefer_native and native_version_ok and nat.get("abr_desc"):
            raw = nat["abr_desc"]
            raw_samples = nat.get("abr_samples", {})
            raw_patterns = nat.get("abr_patterns", {})
            try:
                preset = read_descriptor(_Reader(raw))
            except Exception:
                preset = None
            if preset is not None and _native_entry_valid(preset, raw_samples, raw_patterns):
                presets.append(raw)
                samples.update(raw_samples)
                patterns.update(raw_patterns)
                continue
        sid = did = pid = None
        if br.tips:
            sid = image_id(br.tips[0])
            if len(br.tips) > 1:
                br.warn("Photoshop 笔刷只支持单个笔尖图像，已使用第一张。")
        if br.dual is not None:
            did = image_id(br.dual.image)
        if br.texture is not None:
            pid = image_id(br.texture.image, br.texture.name or "Texture")
        presets.append(descriptor_bytes(brush_to_preset(br, sid, did, pid)))

    desc = _Writer()
    desc.u32(16)
    desc.ustr("")
    desc.key("null")
    desc.u32(1)
    desc.key("Brsh")
    desc.raw(b"VlLs")
    desc.u32(len(presets))
    for raw in presets:
        desc.raw(b"Objc")
        desc.raw(raw)

    out = bytearray(struct.pack(">HH", 6, 2))
    out += _section("samp", _join_entries(list(samples.values())))
    out += _section("patt", _join_entries(list(patterns.values())))
    out += _section("desc", desc.getvalue())
    out += _phry_section(brushes)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(bytes(out))
    return out_path


def convert_to_v62(src: Path, out_path: Path, indices: Optional[list[int]] = None) -> Path:
    """Rewrite (a subset of) an ABR / Brushes.psp as v6.2."""
    af = parse(src)
    try:
        if af.legacy:
            brushes = [b for i, b in enumerate(af.legacy) if indices is None or i in indices]
        else:
            idx = range(len(af.presets)) if indices is None else indices
            brushes = [preset_to_brush(af, i) for i in idx]
        return write_abr(brushes, out_path)
    finally:
        af.close()


# ---------------------------------------------------------------------------------------------
# Codec
# ---------------------------------------------------------------------------------------------


_CACHE: dict[tuple, AbrFile] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TIMER: Optional[threading.Timer] = None


def _close_cache() -> None:
    with _CACHE_LOCK:
        for af in _CACHE.values():
            af.close()
        _CACHE.clear()


def _thumb(af_path: Path, idx: int):
    """Thumbnail loader. Parsed files are shared between thumbnails of the same library (parsing a
    large Brushes.psp dominates), and closed again after a short idle period so the file isn't
    kept locked while Photoshop wants to write it."""
    def f():
        global _CACHE_TIMER
        with _CACHE_LOCK:
            st = Path(af_path).stat()
            key = (str(af_path), st.st_mtime_ns, st.st_size)
            af = _CACHE.get(key)
            if af is None:
                for k in [k for k in _CACHE if k[0] == key[0] or len(_CACHE) >= 4]:
                    _CACHE.pop(k).close()
                af = _CACHE[key] = parse(af_path)
            if _CACHE_TIMER is not None:
                _CACHE_TIMER.cancel()
            _CACHE_TIMER = threading.Timer(3.0, _close_cache)
            _CACHE_TIMER.daemon = True
            _CACHE_TIMER.start()
            if af.legacy:
                return af.legacy[idx].main_tip()
            p = af.presets[idx][0]
            sid = p.sub("Brsh").get("sampledData")
            img = sample_image(af, sid) if sid else None
            if img is None:
                from ..core.imaging import round_tip

                t = p.sub("Brsh")
                img = round_tip(64, t.num("Hrdn", 100) / 100, t.num("Rndn", 100) / 100, t.num("Angl", 0))
            return img

    return f


@register_codec
class AbrCodec(FormatCodec):
    id = "abr"
    name = "Photoshop 笔刷 (.abr)"
    extensions = (".abr", ".psp")
    can_read = True
    can_write = True

    def sniff(self, path: Path) -> Optional[FileInfo]:
        path = Path(path)
        try:
            with open(path, "rb") as f:
                head = f.read(16)
        except OSError:
            return None
        if len(head) < 4:
            return None
        ver, sub = struct.unpack(">HH", head[:4])
        if ver in (1, 2):
            if path.suffix.lower() != ".abr":
                return None
            vs = str(ver)
            count = sub
        elif 6 <= ver <= 12 and head[4:8] == b"8BIM":
            vs = f"{ver}.{sub}"
            count = -1
        else:
            return None
        info = FileInfo(path=path, format_id=self.id, format_name=self.name, version=vs, brush_count=count)
        info.details["文件版本"] = f"ABR v{vs}"
        if path.suffix.lower() == ".psp":
            info.details["说明"] = "Photoshop 预设库（Brushes.psp）"
        if ver >= 7:
            info.problems.append(
                f"这是新版 Photoshop 的 ABR v{vs} 格式，Clip Studio Paint、Krita、GIMP 等软件以及旧版 Photoshop 可能无法导入。")
            info.fixes.append(Fix(
                title="转换为通用的 v6.2 格式",
                description="转换为 ABR v6.2。新版 Photoshop 特有的工具设置或动态可能丢失。",
                apply=lambda src, out_dir: [convert_to_v62(src, Path(out_dir) / (Path(src).stem + "_v6.abr"))],
            ))
        return info

    def list_refs(self, path: Path) -> list[BrushRef]:
        path = Path(path)
        af = parse(path)
        try:
            if af.legacy:
                return [BrushRef(name=b.name, key=str(i), loader=(lambda b=b: b), thumbnail=(lambda b=b: b.main_tip()),
                                 detail=f"ABR v{af.version}") for i, b in enumerate(af.legacy)]
            refs = []
            batch = partial(self._open_batch, path)
            for i, (p, _a, _b) in enumerate(af.presets):
                tip = p.sub("Brsh")
                name = str(p.get("Nm  ", "") or tip.get("Nm  ", "") or f"Brush {i + 1}")
                size = tip.num("Dmtr", 0)
                refs.append(BrushRef(
                    name=name, key=str(i), group=af.groups[i] if i < len(af.groups) else "",
                    open_batch=batch, loader=(lambda i=i: self.read_one(path, i)), thumbnail=_thumb(path, i),
                    detail=f"{int(size)} px" + ("，含纹理" if p.get("useTexture") else "") +
                           ("，双重画笔" if p.sub("dualBrush").get("useDualBrush") else "")))
            return refs
        finally:
            af.close()

    @contextmanager
    def _open_batch(self, path: Path):
        af = parse(Path(path))
        try:
            yield lambda idx: af.legacy[idx] if af.legacy else preset_to_brush(af, idx)
        finally:
            af.close()
            # A recent thumbnail request may still hold another mapping on Windows.
            with _CACHE_LOCK:
                for key in [k for k in _CACHE if k[0] == str(path)]:
                    _CACHE.pop(key).close()

    def read_one(self, path: Path, idx: int) -> Brush:
        with self._open_batch(path) as read:
            return read(idx)

    def read(self, path: Path) -> list[Brush]:
        af = parse(Path(path))
        try:
            if af.legacy:
                return list(af.legacy)
            return [preset_to_brush(af, i) for i in range(len(af.presets))]
        finally:
            af.close()

    def write(self, brushes: list[Brush], out_path: Path, **options) -> list[Path]:
        return [write_abr(brushes, Path(out_path), prefer_native=options.get("prefer_native", True))]

    def compatibility(self, info: FileInfo, app_id: str, app_version: str) -> Optional[str]:
        try:
            major = int(info.version.split(".")[0])
        except ValueError:
            return None
        if major >= 7 and app_id in ("csp", "krita", "sai2"):
            return f"ABR v{info.version} 是 Photoshop CC 2018 之后的新格式，该软件只认 v6 及更早的格式。"
        if app_id == "photoshop":
            try:
                ps_major = int(app_version.split(".")[0])
            except ValueError:
                return None
            if major >= 7 and 0 < ps_major < 19:
                return "该笔刷是 Photoshop CC 2018 及以后的格式（ABR v10），旧版 Photoshop 无法读取。"
            if major >= 6 and 0 < ps_major < 7:
                return "该笔刷需要 Photoshop 7.0 或更高版本。"
        return None
