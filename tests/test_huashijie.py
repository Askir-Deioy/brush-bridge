import struct
from pathlib import Path

import pytest
from PIL import Image

from brush_bridge.core.model import Brush
from brush_bridge.core.plugin import codec, sniff


def test_huashijie_write_roundtrip(tmp_path):
    b = Brush("画世界测试", size_px=140, spacing=0.08, opacity=0.73, flow=0.91,
              tips=[Image.new("L", (32, 24), 180)])
    path = codec("huashijie").write([b], tmp_path / "out.bru")[0]
    info = sniff(path)
    assert info and info.format_id == "huashijie" and info.brush_count == 1
    data = path.read_bytes()
    assert struct.unpack_from(">I", data, 0x7C)[0] == len(data)
    r = codec("huashijie").read(path)[0]
    assert r.name == "画世界测试"
    assert r.size_px == pytest.approx(140)
    assert r.opacity == pytest.approx(0.73, abs=1e-5)
    assert r.flow == pytest.approx(0.91, abs=1e-5)
    assert r.tips[0].size == (200, 200)


@pytest.mark.parametrize("via_brushset", [False, True])
def test_v5_record_chain(tmp_path, via_brushset):
    from brush_bridge.core.convert import export_detailed

    brushes = [Brush(name, tips=[Image.new("L", (16, 16), i * 60)])
               for i, name in enumerate(("墨", "铅笔", "Watercolor"), 1)]
    path = tmp_path / "group.bru"
    if via_brushset:
        src = codec("procreate").write(brushes, tmp_path / "group.brushset")[0]
        result = export_detailed(codec("procreate").read(src), "huashijie", path)
        assert result.ok and result.succeeded == 3 and result.files == [path]
    else:
        codec("huashijie").write(brushes, path)
    data = path.read_bytes()
    assert data[:10] == b"hsjbru\x00\x00\x00\x05"
    assert struct.unpack_from(">I", data, 10)[0] == len(data)
    start = 0x64
    for i in range(3):
        meta, preview, tip, extra, end = struct.unpack_from(">5I", data, start + 8)
        assert extra == 0 and end == start + 50 + meta + preview + tip
        assert end < len(data) if i < 2 else end == len(data)
        start = end
    assert [b.name for b in codec("huashijie").read(path)] == [b.name for b in brushes]


def test_v5_legacy_eof_pointer_readable_but_rejected_on_write(tmp_path, monkeypatch):
    from brush_bridge.formats import huashijie

    brushes = [Brush("A"), Brush("B")]
    broken = bytearray(huashijie._encode(brushes))
    struct.pack_into(">I", broken, 0x7C, len(broken))
    legacy = tmp_path / "legacy.bru"
    legacy.write_bytes(broken)
    assert [b.name for b in codec("huashijie").read(legacy)] == ["A", "B"]
    monkeypatch.setattr(huashijie, "_encode", lambda brushes: bytes(broken))
    with pytest.raises(huashijie.HuaShiJieFormatError, match="偏移"):
        codec("huashijie").write(brushes, tmp_path / "bad.bru")
    assert list(tmp_path.iterdir()) == [legacy]


def test_huashijie_external_sample_if_available():
    path = Path.home() / "Downloads" / "罐牌厚涂混色.bru"
    if not path.is_file():
        pytest.skip("user supplied Huashijie sample is not available")
    info = sniff(path)
    assert info and info.brush_count == 11
    brushes = codec("huashijie").read(path)
    assert brushes[7].name == "果冻"
    assert brushes[7].size_px == pytest.approx(140)
    assert brushes[7].opacity == pytest.approx(0.97, abs=1e-4)
    assert brushes[7].flow == pytest.approx(1.0)
    assert brushes[7].tips[0].size == (200, 200)


def test_huashijie_v8_brush_group_if_available():
    path = Path.home() / "Downloads" / "测试笔刷组.bru"
    if not path.is_file():
        pytest.skip("user supplied Huashijie v8 brush group is not available")
    info = sniff(path)
    assert info and info.brush_count == 3
    brushes = codec("huashijie").read(path)
    assert [brush.name for brush in brushes] == ["舞线_1", "指笔_1", "钢笔_1"]


def test_huashijie_rejects_non_bru(tmp_path):
    p = tmp_path / "bad.bru"
    p.write_bytes(b"not hsjbru")
    assert sniff(p) is None


def test_huashijie_v8_custom_png_and_builtin_records(tmp_path):
    import io
    from brush_bridge.formats.huashijie import MAGIC

    def _varint(val: int) -> bytes:
        out = bytearray()
        while True:
            b = val & 0x7F
            val >>= 7
            out.append(b | (0x80 if val else 0))
            if not val:
                return bytes(out)

    def _pb_varint(field: int, val: int) -> bytes:
        return _varint((field << 3) | 0) + _varint(val)

    def _pb_float(field: int, val: float) -> bytes:
        return _varint((field << 3) | 5) + struct.pack("<f", val)

    def _pb_bytes(field: int, data: bytes) -> bytes:
        return _varint((field << 3) | 2) + _varint(len(data)) + data

    def png_bytes(img: Image.Image) -> bytes:
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def build_v8_record(meta: bytes, b1: bytes = b"", b2: bytes = b"", b3: bytes = b"", offset: int = 0x64) -> bytes:
        has_custom = 0 if (b1 or b2 or b3) else 1
        rec_end = offset + 50 + len(meta) + len(b1) + len(b2) + len(b3)
        prefix = struct.pack(">7I", has_custom, 1, len(meta), len(b1), len(b2), len(b3), rec_end) + b"\x00" * 22
        return prefix + meta + b1 + b2 + b3

    # Record 0: built-in parameter brush (no PNG blobs)
    meta0 = (
        _pb_bytes(1, b"uuid0")
        + _pb_bytes(3, "内建硬圆".encode("utf-8"))
        + _pb_bytes(6, b"pt100")
        + _pb_bytes(7, b"ps100")
        + _pb_float(24, 0.75)
        + _pb_varint(30, 1)
    )
    # Record 1: built-in shape + custom RGBA paper texture PNG in slot 2
    tex_rgba = Image.new("RGBA", (64, 48), (0, 0, 0, 0))
    for x in range(16, 48):
        for y in range(12, 36):
            tex_rgba.putpixel((x, y), (0, 0, 0, 200))
    tex_png = png_bytes(tex_rgba)
    meta1 = (
        _pb_bytes(1, b"uuid1")
        + _pb_bytes(3, "自制纸纹水彩".encode("utf-8"))
        + _pb_bytes(6, b"pt134")
        + _pb_bytes(7, b"1792831608")
        + _pb_float(24, 0.6)
    )
    # Record 2: custom tip PNG in slot 1 (field 6 is custom numeric ID, field 7 built-in)
    tip_rgba = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    tip_rgba.paste((0, 0, 0, 255), (10, 10, 30, 30))
    tip_png = png_bytes(tip_rgba)
    meta2 = (
        _pb_bytes(1, b"uuid2")
        + _pb_bytes(3, "自制笔尖".encode("utf-8"))
        + _pb_bytes(6, b"1792999999")
        + _pb_bytes(7, b"ps100")
    )

    body0 = build_v8_record(meta0, offset=0x64)
    body1 = build_v8_record(meta1, b2=tex_png, offset=0x64 + len(body0))
    body2 = build_v8_record(meta2, b1=tip_png, offset=0x64 + len(body0) + len(body1))
    total_len = 0x64 + len(body0) + len(body1) + len(body2)
    header = MAGIC + b"\x00\x00" + struct.pack(">HI", 8, total_len) + b"\x00" * (0x64 - len(MAGIC) - 8)
    path = tmp_path / "custom_v8.bru"
    path.write_bytes(header + body0 + body1 + body2)

    info = sniff(path)
    assert info and info.format_id == "huashijie" and info.version == "HSJBRU v8" and info.brush_count == 3
    refs = codec("huashijie").list_refs(path)
    assert [r.name for r in refs] == ["内建硬圆", "自制纸纹水彩", "自制笔尖"]
    assert all(r.thumbnail() is not None for r in refs)

    brushes = codec("huashijie").read(path)
    assert brushes[0].roundness == pytest.approx(0.75)
    assert brushes[1].texture is not None and brushes[1].texture.image.size == (64, 48)
    assert brushes[1].resources["grain"]["status"] == "embedded"
    assert brushes[2].tips and brushes[2].tips[0].size == (40, 40)


def test_huashijie_v8_custom_sample_if_available():
    path = Path.home() / "Downloads" / "77自调水彩.bru"
    if not path.is_file():
        pytest.skip("user supplied Huashijie v8 custom sample is not available")
    info = sniff(path)
    assert info and info.version == "HSJBRU v8" and info.brush_count == 11
    refs = codec("huashijie").list_refs(path)
    assert len(refs) == 11 and all(r.thumbnail() is not None for r in refs)
    brushes = codec("huashijie").read(path)
    by_name = {b.name: b for b in brushes}
    assert by_name["77流动水彩"].texture is not None
    assert by_name["77水润双色"].texture is not None


