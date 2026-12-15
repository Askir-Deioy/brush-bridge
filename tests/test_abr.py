import os
import struct
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from brush_bridge.core.model import Brush, DualTip, Dynamic, Texture, WetMix
from brush_bridge.core.plugin import codec, sniff
from brush_bridge.formats import abr


def _tip(w=64, h=48):
    im = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(im)
    d.ellipse((4, 4, w - 5, h - 5), fill=200)
    d.rectangle((10, 10, 20, 30), fill=255)
    return im


def _brush(name="测试笔刷"):
    tex = Image.fromarray((np.random.default_rng(1).random((40, 50)) * 255).astype(np.uint8), "L")
    return Brush(
        name=name, tips=[_tip()], size_px=80, spacing=0.12, angle=30, roundness=0.8,
        size_dynamic=Dynamic(pressure=0.75, jitter=0.1), opacity_dynamic=Dynamic(pressure=0.5),
        scatter=1.5, count=3, opacity=0.9, flow=0.7, blend_mode="multiply",
        texture=Texture(image=tex, name="纸纹", scale=0.6, depth=0.4, invert=True, mode="subtract"),
        dual=DualTip(image=_tip(30, 30), size_px=40, spacing=0.3, scatter=0.2, count=2, mode="darken"),
    )


def test_packbits_roundtrip():
    rng = np.random.default_rng(0)
    for row in (b"", b"\0" * 300, bytes(rng.integers(0, 4, 513, dtype=np.uint8)), bytes(range(256)) * 3):
        enc = abr.packbits_encode_row(row)
        assert abr.packbits_decode(enc, len(row)) == row


def test_write_read_roundtrip(tmp_path):
    out = tmp_path / "x.abr"
    c = codec("abr")
    b = _brush()
    c.write([b, Brush(name="computed", size_px=25, hardness=0.5)], out, prefer_native=False)
    info = sniff(out)
    assert info.format_id == "abr" and info.version == "6.2" and not info.problems
    r = c.read(out)
    assert [x.name for x in r] == ["测试笔刷", "computed"]
    x = r[0]
    assert np.array_equal(np.asarray(x.tips[0]), np.asarray(b.tips[0]))
    assert x.size_px == 80 and abs(x.spacing - 0.12) < 1e-9 and x.angle == 30 and abs(x.roundness - 0.8) < 1e-9
    assert abs(x.size_dynamic.pressure - 0.75) < 1e-6 and abs(x.size_dynamic.jitter - 0.1) < 1e-6
    assert abs(x.opacity_dynamic.pressure - 0.5) < 1e-6
    assert x.count == 3 and abs(x.scatter - 1.5) < 1e-9
    assert x.blend_mode == "multiply" and abs(x.opacity - 0.9) < 1e-9 and abs(x.flow - 0.7) < 1e-9
    assert np.array_equal(np.asarray(x.texture.image), np.asarray(b.texture.image))
    assert x.texture.invert and x.texture.mode == "subtract" and abs(x.texture.scale - 0.6) < 1e-9
    assert x.dual is not None and x.dual.mode == "darken" and x.dual.count == 2
    assert np.array_equal(np.asarray(x.dual.image), np.asarray(b.dual.image))
    assert r[1].tips == [] and abs(r[1].hardness - 0.5) < 1e-9


def test_linked_dual_tip_uses_primary_diameter_in_photoshop(tmp_path):
    brush = Brush(name="描边", tips=[_tip()], size_px=80,
                  dual=DualTip(image=_tip(30, 30), size_px=640, link_size=True, mode="difference"))
    out = codec("abr").write([brush], tmp_path / "linked.abr", prefer_native=False)[0]
    af = abr.parse(out)
    try:
        preset = af.presets[0][0]
        primary = preset.sub("Brsh")
        dual = preset.sub("dualBrush").sub("Brsh")
        assert dual.num("Dmtr") == pytest.approx(primary.num("Dmtr"))
        assert preset.sub("dualBrush").enum("BlnM") == "Dfrn"
    finally:
        af.close()


def test_ungrouped_export_uses_empty_phry_hierarchy(tmp_path):
    out = tmp_path / "ungrouped.abr"
    codec("abr").write([Brush(name="一", tips=[_tip()]), Brush(name="二", tips=[_tip()])], out,
                       prefer_native=False)
    af = abr.parse(out)
    try:
        sec = af.sections["phry"]
        reader = abr._Reader(af.data, sec.start + 4)
        hierarchy = abr.read_descriptor(reader).get("hierarchy")
        assert hierarchy == []
    finally:
        af.close()


def test_native_passthrough_is_lossless(tmp_path):
    c = codec("abr")
    a = tmp_path / "a.abr"
    c.write([_brush("一"), _brush("二")], a, prefer_native=False)
    second = tmp_path / "b.abr"
    c.write(c.read(a)[::-1], second)  # re-export uses the raw bytes
    pa, pb = abr.parse(a), abr.parse(second)
    assert [pa.raw(s, e) for _, s, e in pa.presets][::-1] == [pb.raw(s, e) for _, s, e in pb.presets]
    assert set(pa.samples) == set(pb.samples) and set(pa.patterns) == set(pb.patterns)
    pa.close()
    pb.close()


def test_v10_detection_and_fix(tmp_path):
    src = tmp_path / "new.abr"
    codec("abr").write([_brush()], src, prefer_native=False)
    data = bytearray(src.read_bytes())
    data[0:4] = struct.pack(">HH", 10, 2)
    src.write_bytes(bytes(data))
    info = sniff(src)
    assert info.version == "10.2" and info.problems and info.fixes
    assert codec("abr").compatibility(info, "csp", "5.1.2")
    files = info.fixes[0].apply(src, tmp_path / "out")
    assert sniff(files[0]).version == "6.2"
    assert [b.name for b in codec("abr").read(files[0])] == ["测试笔刷"]


def test_legacy_v2_sampled(tmp_path):
    tip = np.asarray(_tip(20, 10))
    body = bytearray()
    body += struct.pack(">IH", 0, 25)  # misc, spacing
    name = "Old\0"
    body += struct.pack(">I", len(name)) + name.encode("utf-16-be")
    body += b"\x01" + struct.pack(">4h", 0, 0, 10, 20) + struct.pack(">4i", 0, 0, 10, 20)
    body += struct.pack(">HB", 8, 0) + tip.tobytes()
    data = struct.pack(">HH", 2, 1) + struct.pack(">HI", 2, len(body)) + bytes(body)
    p = tmp_path / "old.abr"
    p.write_bytes(data)
    assert sniff(p).version == "2"
    (b,) = codec("abr").read(p)
    assert b.name == "Old" and np.array_equal(np.asarray(b.tips[0]), tip) and b.spacing == 0.25


PSP = Path(os.path.expandvars(r"%APPDATA%\Adobe\Adobe Photoshop 2021\Adobe Photoshop 2021 Settings\Brushes.psp"))


@pytest.mark.skipif(not PSP.exists(), reason="no local Photoshop 2021 library")
def test_local_photoshop_library(tmp_path):
    refs = codec("abr").list_refs(PSP)
    assert refs
    b = refs[min(10, len(refs) - 1)].load()
    assert b.name
    out = abr.convert_to_v62(PSP, tmp_path / "subset.abr", [0, 1])
    assert sniff(out).version == "6.2" and len(codec("abr").read(out)) == 2


def _inspect_pattern_vmal(abr_path: Path) -> list[tuple[int, int, int, int]]:
    """Return [(nch, slots, remaining_bytes, comp), ...] for every patt entry."""
    af = abr.parse(abr_path)
    try:
        d = af.data
        results = []
        for s, _ln in abr._iter_entries(d, af.sections["patt"]):
            r = abr._Reader(d, s + 4)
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
            assert vm_ver == 3
            vm_end = r.p + vm_len
            for _ in range(4):
                r.i32()
            nch = r.u32()
            cp = r.p
            slots = 0
            comp = -1
            while cp + 4 <= vm_end:
                written = struct.unpack_from(">I", d, cp)[0]
                cp += 4
                if written:
                    clen = struct.unpack_from(">I", d, cp)[0]
                    if comp < 0:
                        comp = d[cp + 4 + 4 + 16 + 2]
                    cp += 4 + clen
                slots += 1
            results.append((nch, slots, vm_end - cp, comp))
        return results
    finally:
        af.close()


def test_pattern_entry_vmal_has_26_channel_slots_and_safe_compression(tmp_path):
    noisy = Image.fromarray((np.random.default_rng(7).integers(0, 256, (64, 64), dtype=np.uint8)), "L")
    smooth = Image.new("L", (64, 64), 128)
    out = tmp_path / "textures.abr"
    codec("abr").write([
        Brush(name="噪点纸纹", tips=[_tip()], texture=Texture(image=noisy, name="Noisy")),
        Brush(name="纯色纹理", tips=[_tip()], texture=Texture(image=smooth, name="Smooth")),
    ], out, prefer_native=False)

    vmals = _inspect_pattern_vmal(out)
    assert len(vmals) == 2
    for nch, slots, rem, _comp in vmals:
        assert nch == 24
        assert slots == 26  # nch + 2 slots required by Photoshop VMAL
        assert rem == 0
    # Noisy grain should pick uncompressed (comp=0); flat image should pick RLE (comp=1)
    assert vmals[0][3] == 0
    assert vmals[1][3] == 1

    back = codec("abr").read(out)
    assert np.array_equal(np.asarray(back[0].texture.image), np.asarray(noisy))
    assert np.array_equal(np.asarray(back[1].texture.image), np.asarray(smooth))


def test_scatter_and_dual_scatter_use_scatter_dynamics_without_sctr(tmp_path):
    out = tmp_path / "scatter.abr"
    b = Brush(
        name="散布笔刷", tips=[_tip()], scatter=1.75, scatter_both_axes=True, count=4, count_jitter=0.25,
        dual=DualTip(image=_tip(24, 24), size_px=32, spacing=0.2, scatter=0.35, count=2, mode="multiply"),
    )
    codec("abr").write([b], out, prefer_native=False)
    af = abr.parse(out)
    try:
        pr = af.presets[0][0]
        assert "Sctr" not in pr
        assert pr.get("useScatter") is True
        assert pr.sub("scatterDynamics").num("jitter") == pytest.approx(175.0)
        dual = pr.sub("dualBrush")
        assert "Sctr" not in dual
        assert dual.get("useScatter") is True
        assert dual.sub("scatterDynamics").num("jitter") == pytest.approx(35.0)
    finally:
        af.close()

    (back,) = codec("abr").read(out)
    assert back.scatter == pytest.approx(1.75)
    assert back.scatter_both_axes is True
    assert back.count == 4 and back.count_jitter == pytest.approx(0.25)
    assert back.dual is not None and back.dual.scatter == pytest.approx(0.35)


def test_descriptor_schema_matches_native_photoshop_v62(tmp_path):
    out = tmp_path / "schema.abr"
    brushes = [
        Brush(name="默认圆笔", size_px=25, hardness=0.5),
        Brush(name="常规画笔", tips=[_tip()], opacity=0.8, flow=0.6, blend_mode="multiply",
              size_dynamic=Dynamic(pressure=0.7), opacity_dynamic=Dynamic(pressure=0.5)),
        Brush(name="橡皮擦", tips=[_tip()], is_eraser=True, opacity=0.9),
        Brush(name="混色笔", tips=[_tip()], wet=WetMix(enabled=True, wetness=0.4, load=0.6, mix=0.3)),
    ]
    codec("abr").write(brushes, out, prefer_native=False)
    af = abr.parse(out)
    try:
        # 1. Plain default computed brush omits disabled dynamics and toolOptions
        p0 = af.presets[0][0]
        assert p0.sub("Brsh").cls == "computedBrush"
        assert "Nm  " not in p0.sub("Brsh")
        assert not any(k in p0 for k in ("szVr", "angleDynamics", "roundnessDynamics"))
        assert not any(k in p0 for k in ("Sctr", "Cnt ", "bothAxes", "countDynamics", "scatterDynamics"))
        assert not any(k in p0 for k in ("prVr", "opVr", "wtVr", "mxVr"))
        assert not any(k in p0 for k in ("clVr", "H   ", "Strt", "Brgh", "purity"))
        assert "toolOptions" not in p0

        # 2. Active paint dynamics writes all 4 keys in native order + complete PbTl toolOptions
        p1 = af.presets[1][0]
        assert p1.num("minimumDiameter") == pytest.approx(30.0)
        assert p1.sub("szVr").num("Mnm ") == pytest.approx(0.0)
        pd_keys = [k for k, _, _ in p1.items if k in ("prVr", "opVr", "wtVr", "mxVr")]
        assert pd_keys == ["prVr", "opVr", "wtVr", "mxVr"]
        pb = p1.sub("toolOptions")
        assert pb.cls == "PbTl"
        assert {
            "flow", "prVr", "opVr", "Md  ", "Opct", "szVr", "smoothing",
            "usePressureOverridesSize", "usePressureOverridesOpacity", "useLegacy", "brushPreset",
        } <= {k for k, _, _ in pb.items}

        # 3. Eraser uses complete ErTl
        p2 = af.presets[2][0]
        er = p2.sub("toolOptions")
        assert er.cls == "ErTl"
        assert {"Opct", "flow", "smoothing", "useLegacy", "MgcE", "ErsB", "brushPreset"} <= {k for k, _, _ in er.items}

        # 4. Mixer uses complete MixB
        p3 = af.presets[3][0]
        mx = p3.sub("toolOptions")
        assert mx.cls == "MixB"
        assert {"flow", "wetness", "dryness", "mix", "prVr", "wtVr", "mxVr", "szVr", "smoothing", "useLegacy"} <= {
            k for k, _, _ in mx.items
        }
    finally:
        af.close()

    back = codec("abr").read(out)
    assert back[2].is_eraser is True
    assert back[3].wet.enabled is True


def test_out_of_range_parameters_and_invalid_texture_mode_are_clamped(tmp_path):
    wide_tip = Image.new("L", (5040, 12), 200)
    tex = Image.new("L", (32, 32), 180)
    b = Brush(
        name="极值笔刷", tips=[wide_tip], size_px=99999.0, spacing=0.0, roundness=0.0, angle=540.0,
        scatter=50.0, count=99, opacity=0.0, flow=2.5,
        texture=Texture(image=tex, name="T", scale=50.0, depth=5.0, brightness=5.0, contrast=-5.0, mode="screen"),
    )
    out = tmp_path / "clamped.abr"
    codec("abr").write([b], out, prefer_native=False)
    af = abr.parse(out)
    try:
        pr = af.presets[0][0]
        brsh = pr.sub("Brsh")
        assert brsh.num("Dmtr") == pytest.approx(5000.0)
        assert brsh.num("Spcn") == pytest.approx(1.0)
        assert brsh.num("Rndn") == pytest.approx(1.0)
        assert -180.0 <= brsh.num("Angl") <= 180.0
        assert abs(brsh.num("Angl")) == pytest.approx(180.0)
        assert pr.sub("scatterDynamics").num("jitter") == pytest.approx(1000.0)
        assert pr.num("Cnt ") == pytest.approx(16.0)
        assert pr.enum("textureBlendMode") == "Mltp"
        assert pr.num("textureScale") == pytest.approx(1000.0)
        assert pr.num("textureDepth") == pytest.approx(100.0)
        assert pr.num("textureBrightness") == 150
        assert pr.num("textureContrast") == -50
        tool = pr.sub("toolOptions")
        assert tool.num("Opct") == 1 and tool.num("flow") == 100
    finally:
        af.close()

    (back,) = codec("abr").read(out)
    assert back.tips[0].width <= 5000


def test_prefer_native_repairs_legacy_defective_abr_on_reexport(tmp_path):
    """Re-exporting an older Brush Bridge ABR with truncated 3-slot patt, Sctr, and short PbTl repairs it."""
    tex = Image.fromarray((np.random.default_rng(3).integers(0, 256, (32, 32), dtype=np.uint8)), "L")
    pid = "11111111-2222-3333-4444-555555555555"
    # Build a defective legacy patt entry (nch=24, only 2 trailing zero u32s -> 3 slots instead of 26)
    w = abr._Writer()
    w.u32(1)
    w.u32(1)
    w.u16(32)
    w.u16(32)
    w.ustr("LegacyTex")
    w.pstr(pid)
    vm = abr._Writer()
    for v in (0, 0, 32, 32):
        vm.i32(v)
    vm.u32(24)
    vm.raw(abr.encode_channel(tex))
    vm.raw(b"\0" * 8)  # buggy 3-slot VMAL
    vmb = vm.getvalue()
    w.u32(3)
    w.u32(len(vmb))
    w.raw(vmb)
    bad_body = w.getvalue()
    bad_patt = struct.pack(">I", len(bad_body)) + bad_body

    # Build a defective legacy descriptor (computedBrush with Nm, Sctr, short PbTl, missing wtVr/mxVr)
    tip = (abr.Desc("computedBrush").add("Dmtr", "UntF", ("#Pxl", 40.0)).add("Hrdn", "UntF", ("#Prc", 80.0))
           .add("Angl", "UntF", ("#Ang", 0.0)).add("Rndn", "UntF", ("#Prc", 100.0)).add("Nm  ", "TEXT", "旧版笔刷")
           .add("Spcn", "UntF", ("#Prc", 25.0)).add("Intr", "bool", True)
           .add("flipX", "bool", False).add("flipY", "bool", False))
    short_pb = (abr.Desc("PbTl").add("flow", "long", 80).add("Md  ", "enum", ("BlnM", "Nrml"))
                .add("Opct", "long", 90).add("usePressureOverridesSize", "bool", False)
                .add("usePressureOverridesOpacity", "bool", False).add("brushPreset", "bool", True))
    legacy_preset = (abr.Desc("brushPreset").add("Nm  ", "TEXT", "旧版笔刷").add("Brsh", "Objc", tip)
                     .add("useTipDynamics", "bool", False)
                     .add("useScatter", "bool", True).add("Sctr", "UntF", ("#Prc", 125.0))
                     .add("bothAxes", "bool", True).add("Cnt ", "doub", 2.0)
                     .add("dualBrush", "Objc", abr.Desc("dualBrush").add("useDualBrush", "bool", False))
                     .add("brushGroup", "Objc", abr.Desc("brushGroup").add("useBrushGroup", "bool", False))
                     .add("useTexture", "bool", True).add("TxtC", "bool", True).add("interpretation", "bool", True)
                     .add("textureBlendMode", "enum", ("BlnM", "Mltp")).add("textureDepth", "UntF", ("#Prc", 50.0))
                     .add("minimumDepth", "UntF", ("#Prc", 0.0))
                     .add("textureDepthDynamics", "Objc", abr._brvr(Dynamic(), [], store_mnm=False))
                     .add("Txtr", "Objc", abr.Desc("Ptrn").add("Nm  ", "TEXT", "LegacyTex").add("Idnt", "TEXT", pid))
                     .add("textureScale", "UntF", ("#Prc", 100.0)).add("InvT", "bool", False)
                     .add("protectTexture", "bool", False).add("textureBrightness", "long", 0).add("textureContrast", "long", 0)
                     .add("usePaintDynamics", "bool", True)
                     .add("opVr", "Objc", abr._brvr(Dynamic(pressure=0.5), []))
                     .add("prVr", "Objc", abr._brvr(Dynamic(), []))
                     .add("useColorDynamics", "bool", False)
                     .add("Wtdg", "bool", False).add("Nose", "bool", False).add("Rpt ", "bool", False)
                     .add("useBrushSize", "bool", True).add("useBrushPose", "bool", False)
                     .add("toolOptions", "Objc", short_pb))

    desc = abr._Writer()
    desc.u32(16)
    desc.ustr("")
    desc.key("null")
    desc.u32(1)
    desc.key("Brsh")
    desc.raw(b"VlLs")
    desc.u32(1)
    desc.raw(b"Objc")
    desc.raw(abr.descriptor_bytes(legacy_preset))

    legacy_path = tmp_path / "legacy_broken.abr"
    raw = bytearray(struct.pack(">HH", 6, 2))
    raw += abr._section("samp", b"")
    raw += abr._section("patt", abr._join_entries([bad_patt]))
    raw += abr._section("desc", desc.getvalue())
    raw += abr._phry_section([Brush(name="旧版笔刷")])
    legacy_path.write_bytes(bytes(raw))

    assert _inspect_pattern_vmal(legacy_path)[0][:2] == (24, 3)

    brushes = codec("abr").read(legacy_path)
    assert brushes[0].scatter == pytest.approx(1.25)
    repaired_path = tmp_path / "repaired.abr"
    codec("abr").write(brushes, repaired_path, prefer_native=True)

    assert _inspect_pattern_vmal(repaired_path)[0][:3] == (24, 26, 0)
    af = abr.parse(repaired_path)
    try:
        pr = af.presets[0][0]
        assert "Sctr" not in pr
        assert pr.sub("scatterDynamics").num("jitter") == pytest.approx(125.0)
        assert "Nm  " not in pr.sub("Brsh")
        assert {"prVr", "opVr", "wtVr", "mxVr"} <= {k for k, _, _ in pr.items}
        assert {"smoothing", "useLegacy"} <= {k for k, _, _ in pr.sub("toolOptions").items}
    finally:
        af.close()
    repaired = codec("abr").read(repaired_path)[0]
    assert np.array_equal(np.asarray(repaired.texture.image), np.asarray(tex))


def test_sniff_and_downgrade_future_v11_abr(tmp_path):
    src = tmp_path / "future.abr"
    codec("abr").write([_brush("新版PS")], src, prefer_native=False)
    data = bytearray(src.read_bytes())
    data[0:4] = struct.pack(">HH", 11, 2)
    src.write_bytes(bytes(data))
    info = sniff(src)
    assert info is not None and info.version == "11.2" and info.problems and info.fixes
    files = info.fixes[0].apply(src, tmp_path / "out")
    assert sniff(files[0]).version == "6.2"
    assert [b.name for b in codec("abr").read(files[0])] == ["新版PS"]


def test_packbits_boundaries_and_channel_speed():
    from time import perf_counter

    rng = np.random.default_rng(42)
    for n in (1, 2, 3, 127, 128, 129, 255, 256, 257, 1024):
        for row in (b"x" * n, b"ab" * n, rng.bytes(n), rng.bytes(n) + b"a" * 129 + b"bbb"):
            encoded = abr.packbits_encode_row(row)
            assert abr.packbits_decode(memoryview(encoded), len(row)) == row
    for pixels in (np.array([[7]], np.uint8), np.zeros((1024, 1024), np.uint8),
                   rng.integers(0, 256, (1024, 1024), dtype=np.uint8),
                   np.tile((np.arange(1025) // 7).astype(np.uint8), (32, 1)),
                   rng.integers(0, 4, (100, 513), dtype=np.uint8)):
        img = Image.fromarray(pixels)
        start = perf_counter()
        data = abr.encode_channel(img)
        assert perf_counter() - start < 0.5  # tolerate slow CI hosts
        decoded, depth = abr.decode_channel(abr._Reader(data), len(data))
        assert depth == 8 and np.array_equal(decoded, pixels)


def test_shared_bitmaps_encoded_and_decoded_once(tmp_path, monkeypatch):
    brushes = [_brush("first"), _brush("second")]
    brushes[1].dual.image = brushes[0].tips[0].copy()
    path = abr.write_abr(brushes, tmp_path / "shared.abr")
    af = abr.parse(path)
    try:
        assert len(af.samples) == 2 and len(af.patterns) == 1
        calls = []
        decode = abr.decode_channel

        def counted(*args):
            channel = decode(*args)
            if channel is not None:
                calls.append(1)
            return channel

        monkeypatch.setattr(abr, "decode_channel", counted)
        a, b = [abr.preset_to_brush(af, i) for i in range(2)]
        assert len(calls) == 3
        assert a.tips[0].tobytes() == b.dual.image.tobytes()
        assert a.texture.image.tobytes() == b.texture.image.tobytes()
    finally:
        af.close()


@pytest.mark.parametrize("scatter,count,enabled", [(0, 1, False), (0, 2, True), (0.3, 1, True)])
def test_dual_scatter_and_dense_spacing(scatter, count, enabled):
    b = Brush(name="dense", spacing=0.015, tips=[Image.new("L", (1024, 32))],
              dual=DualTip(image=_tip(), scatter=scatter, count=count))
    preset = abr.brush_to_preset(b, "tip", "dual", None)
    dual = preset.sub("dualBrush")
    assert dual.get("useScatter") is enabled
    for key in ("Cnt ", "bothAxes", "countDynamics", "scatterDynamics"):
        assert (key in dual) is enabled
    assert preset.sub("Brsh").num("Spcn") == 1.5
    assert any("卡顿" in note for note in b.notes)
