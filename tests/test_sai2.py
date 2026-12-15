"""PaintTool SAI Ver.2 codec and app adapter.

Everything runs on temporary folders; the user's real SAI2 settings are only ever read (copied).
"""
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from brush_bridge.apps import sai2 as app_mod
from brush_bridge.core import system
from brush_bridge.core.model import Brush, Dynamic, Texture, WetMix
from brush_bridge.core.plugin import AppInstall, app, codec, sniff
from brush_bridge.formats import sai2 as s

WATER_TOOL = """tidstr=S:water
xidstr=S:
vkc=I:67
tabflt=I:0
tfmode=I:0
bzintf=I:1
name=U:水彩笔
addt=U:
.
modstr=I:1836216174
wavno=I:4
curszscl=I:1
cursize=I:12000
minsize=I:60
curdens=I:100
mindens=I:0
fomgid=I:0
fomcat=I:3
fomnam=U:水彩洇染
blotval=I:50
blotscl=I:100
blotinvf=I:0
blotivtf=I:1
blotsharpf=I:0
brslmin=I:0
brslsiz=I:50
brslrnd=I:0
brsldir=I:1
brslturnf=I:1
scatden=I:100
scatanc=I:0
scatang=I:0
scatanj=I:100
scatscl=I:125
scatszj=I:25
scatspc=I:4
scatsct=I:15
scathqsf=I:0
texgid=I:0
texcat=I:2
texnam=U:图画纸
texval=I:95
texscl=I:100
texscr=I:0
texinvf=I:0
texivtf=I:1
blend=I:30
dilution=I:30
persist=I:50
keepaf=I:0
blurthres=I:50
hardness=I:0
densamp=I:50
v1dnprsf=I:1
flattenf=I:1
szprsf=I:1
dnprsf=I:1
blprsf=I:1
dlprsf=I:0
szsens=I:100
dnsens=I:100
blsens=I:100
sbpos_patlist=I:272
previewbg=I:1
showf_fom=I:0
showf_tex=I:0
.
.
.
--EOF--
"""

SELPEN_TOOL = WATER_TOOL.replace("tidstr=S:water", "tidstr=S:selpen").replace("name=U:水彩笔", "name=U:选区笔")

SCATTER_INI_SJIS = """;
; 初期パラメータ
;
[Parameters]
\t; [角度制御]
\tAngleControl = 1
\tAngleJitter = 50
\tShapeSize = 64
\tSizeJitter = 30
\tSpacing = 150
\tScattering = 200
\tWxHRatio = 100:50
\tCount = 4
\tCountJitter = 25
\tHueJitter = 10
"""

BRSHAPE_INI_GBK = """; 笔刷形状参数
[Parameters]
\tOpacity = 80
\tScaling = 150
\tSpacing = 10
\tScattering = 5
"""


def _tip(w=64, h=48):
    im = Image.new("L", (w, h), 0)
    ImageDraw.Draw(im).ellipse((4, 4, w - 5, h - 5), fill=255)
    return im


def _noise(n=128, seed=1):
    return Image.fromarray((np.random.default_rng(seed).random((n, n)) * 255).astype(np.uint8), "L")


def _save_bmp(path: Path, img: Image.Image) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(s.encode_bmp(img))
    return path


@pytest.fixture(autouse=True)
def _no_real_settings(monkeypatch, tmp_path):
    """Never resolve assets from (or write to) the user's real SAI2 settings during tests."""
    monkeypatch.setattr(s, "default_settings_dir", lambda: tmp_path / "no-real-settings")


@pytest.fixture
def settings(tmp_path) -> Path:
    """A small synthetic SAI2 settings folder (2020-01-07+ layout)."""
    root = tmp_path / "settings"
    nrm = root / "custool" / "nrm"
    nrm.mkdir(parents=True)
    (nrm / "bak").mkdir()
    (nrm / "1.saitdat").write_bytes(WATER_TOOL.encode("utf-8"))
    (nrm / "2.saitdat").write_bytes(SELPEN_TOOL.encode("utf-8"))
    (nrm / "bak" / "7.saitdat").write_bytes(WATER_TOOL.encode("utf-8"))  # SAI2 keeps old versions here
    (nrm / "_0.saitset").write_bytes(b"curgid=I:1\ntabno=I:0\nnewgid=I:2\n.\n0=1\n.\n--EOF--\n")
    (nrm / "_1.saitgrp").write_bytes("vsbpos=I:0\nname=U:基本\ncsrbid0=I:-1879048191\ncsrbid1=I:0\ncsrbid2=I:0\n.\n"
                                     "0=1\n1=2\n.\n--EOF--\n".encode("utf-8"))
    (root / "custool" / "ink").mkdir()
    _save_bmp(root / "brushfom" / "brshape" / "水彩洇染.bmp", _tip(80, 80))
    (root / "brushfom" / "brshape" / "水彩洇染.ini").write_bytes(BRSHAPE_INI_GBK.encode("gbk"))
    (root / "brushfom" / "blotmap").mkdir(parents=True)
    _save_bmp(root / "brushtex" / "图画纸.bmp", _noise(512))
    _save_bmp(root / "papertex" / "画布.bmp", _noise(512, 2))
    _save_bmp(root / "scatter" / "星.bmp", _tip(40, 40))
    (root / "scatter" / "星.ini").write_bytes(SCATTER_INI_SJIS.encode("cp932"))
    return root


def _inst(root: Path, **extra) -> AppInstall:
    return AppInstall("sai2", "PaintTool SAI Ver.2", "2021-02-28", Path(r"Z:\no-such\sai2.exe"), root,
                      extra={"build": "2021-02-28", **extra})


def _snapshot(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# ---------------------------------------------------------------------------------------------
# Text formats
# ---------------------------------------------------------------------------------------------
def test_sait_roundtrip_is_lossless():
    secs = s.parse_sait(WATER_TOOL)
    assert len(secs) == 4 and secs[2] == [] and secs[3] == []
    assert s.sait_values(secs[0])["name"] == "水彩笔"
    assert s.sait_values(secs[1])["cursize"] == 12000
    assert s.dump_sait(secs) == WATER_TOOL


def test_ini_decoding_utf8_sjis_gbk():
    assert "初期" in s.decode_text(SCATTER_INI_SJIS.encode("cp932"))
    assert "笔刷形状" in s.decode_text(BRSHAPE_INI_GBK.encode("gbk"))
    assert "初期" in s.decode_text(SCATTER_INI_SJIS.encode("utf-8"))
    p = s.parse_ini(s.decode_text(SCATTER_INI_SJIS.encode("cp932")))
    assert p["Count"] == "4" and p["WxHRatio"] == "100:50"


def test_format_ini_parses_back():
    values = {"AngleControl": "0", "Angle": "+15", "Spacing": "120", "WxHRatio": "100:50"}
    text = s.format_ini(values)
    assert "[Parameters]" in text and "\r" not in text
    assert s.parse_ini(text) == values


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------
def test_read_tool_resolves_shape_and_texture(settings):
    [b] = codec("sai2").read(settings / "custool" / "nrm" / "1.saitdat")
    assert b.name == "水彩笔" and b.group == "基本"
    assert b.size_px == pytest.approx(1200 * 1.25)  # cursize 0.1 px x shape scaling 125 %
    assert b.min_size_px == pytest.approx(b.size_px * 0.6)
    assert b.size_dynamic.pressure == pytest.approx(0.4)
    assert b.tips and b.tips[0].size == (80, 80) and b.tips[0].mode == "L"
    assert b.spacing == pytest.approx(0.04) and b.scatter == pytest.approx(0.15)
    assert b.angle_jitter == pytest.approx(1.0) and b.size_dynamic.jitter == pytest.approx(0.25)
    assert b.texture is not None and b.texture.name == "图画纸" and b.texture.depth == pytest.approx(0.95)
    assert b.wet.enabled and b.wet.mix == pytest.approx(0.3) and b.wet.wetness == pytest.approx(0.3)
    assert b.source.native["sai2_tid"] == "water"


def test_read_settings_skips_selection_tools_and_adds_loose_shapes(settings):
    brushes = codec("sai2").read(settings)
    names = [b.name for b in brushes]
    assert "选区笔" not in names
    assert names.count("水彩笔") == 1
    star = next(b for b in brushes if b.name == "星")
    assert star.count == 4 and star.count_jitter == pytest.approx(0.25)
    assert star.spacing == pytest.approx(1.5) and star.scatter == pytest.approx(2.0)
    assert star.size_px == 64 and star.roundness == pytest.approx(0.5)
    assert star.color.hue_jitter == pytest.approx(0.1)


def test_read_brush_shape_with_gbk_ini(settings):
    [b] = codec("sai2").read(settings / "brushfom" / "brshape" / "水彩洇染.bmp")
    assert b.flow == pytest.approx(0.8) and b.spacing == pytest.approx(0.1)
    assert b.size_px == pytest.approx(80 * 1.5)


def test_sniff_claims_only_sai2_bmps(settings, tmp_path):
    plain = _save_bmp(tmp_path / "loose" / "photo.bmp", _noise(64))
    info = sniff(plain)
    assert info is None or info.format_id != "sai2"
    assert sniff(settings / "scatter" / "星.bmp").format_id == "sai2"
    assert sniff(settings / "scatter" / "星.ini").format_id == "sai2"
    # a loose BMP with a SAI2 parameter INI next to it is a scatter shape
    loose = _save_bmp(tmp_path / "dl" / "leaf.bmp", _tip())
    (tmp_path / "dl" / "leaf.ini").write_bytes(SCATTER_INI_SJIS.encode("cp932"))
    info = sniff(loose)
    assert info.format_id == "sai2" and info.version == "scatter"
    assert info.details["min_build"] == "2018-09-17"
    tool = sniff(settings / "custool" / "nrm" / "1.saitdat")
    assert tool.format_id == "sai2" and tool.brush_count == 1
    assert sniff(settings).format_id == "sai2"


def test_sniff_reports_non_grey_bmp_with_fix(settings, tmp_path):
    rgb = settings / "scatter" / "彩色.bmp"
    Image.new("RGB", (32, 32), (255, 0, 0)).save(rgb)
    info = sniff(rgb)
    assert info.format_id == "sai2" and info.problems and info.fixes
    out = info.fixes[0].apply(rgb, tmp_path / "fixed")
    with Image.open(out[0]) as im:
        assert im.mode in ("L", "P") and im.size == (32, 32)


def test_compatibility_by_build():
    from brush_bridge.core.plugin import FileInfo

    c = codec("sai2")
    info = FileInfo(Path("x.bmp"), "sai2", "", "brshape", 1, {"min_build": "2019-05-18"})
    assert c.compatibility(info, "sai2", "2018-10-01")
    assert "2019-05-18" in c.compatibility(info, "sai2", "2018-10-01")
    assert c.compatibility(info, "sai2", "2021-02-28") is None
    assert c.compatibility(info, "krita", "5.0") is None


# ---------------------------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------------------------
def _brushes():
    scat = Brush(name="测试散布", tips=[_tip()], size_px=40, spacing=1.2, scatter=1.5, count=3, count_jitter=0.2,
                 angle_jitter=0.5, size_dynamic=Dynamic(pressure=0.5, jitter=0.3))
    shaped = Brush(name="测试形状", tips=[_tip(50, 30)], size_px=30, spacing=0.1, opacity=0.8,
                   size_dynamic=Dynamic(pressure=1.0), texture=Texture(image=_noise(100), name="噪点", depth=0.6))
    wet = Brush(name="湿画笔", size_px=60, hardness=0.5, wet=WetMix(enabled=True, mix=0.4, load=0.5, wetness=0.5))
    pen = Brush(name="圆头", size_px=12, hardness=1.0)
    eraser = Brush(name="橡皮", size_px=25, is_eraser=True)
    return [scat, shaped, wet, pen, eraser]


def test_write_package_and_read_back(tmp_path):
    files = codec("sai2").write(_brushes(), tmp_path / "pkg.saitdat")
    pkg = tmp_path / "pkg"
    rel = {f.relative_to(pkg).as_posix() for f in files}
    assert {"scatter/测试散布.bmp", "scatter/测试散布.ini", "brushfom/brshape/测试形状.bmp",
            "brushtex/噪点.bmp", "安装说明.txt"} <= rel
    assert len(list((pkg / "custool" / "nrm").glob("*.saitdat"))) == 5
    with Image.open(pkg / "brushtex" / "噪点.bmp") as im:
        assert im.size == (512, 512) and im.mode in ("L", "P")
    raw = (pkg / "scatter" / "测试散布.bmp").read_bytes()
    assert raw[:2] == b"BM" and int.from_bytes(raw[28:30], "little") == 8
    # tips keep model polarity (255 = paint) when read back
    with Image.open(pkg / "scatter" / "测试散布.bmp") as im:
        assert np.array_equal(np.asarray(im.convert("L")), np.asarray(_tip()))

    back = {b.name: b for b in codec("sai2").read(pkg)}
    scat = back["测试散布"]
    assert scat.source.native["sai2_tid"] == "scatter"
    assert scat.count == 3 and scat.spacing == pytest.approx(1.2) and scat.scatter == pytest.approx(1.5)
    assert scat.size_px == pytest.approx(40, rel=0.05)
    shaped = back["测试形状"]
    assert shaped.tips and shaped.texture is not None and shaped.texture.name == "噪点"
    assert shaped.opacity == pytest.approx(0.8) and shaped.size_dynamic.pressure == pytest.approx(1.0)
    assert back["湿画笔"].wet.enabled
    assert back["圆头"].hardness == pytest.approx(1.0)
    assert back["橡皮"].is_eraser
    # writing again never overwrites: a second package folder is created
    files2 = codec("sai2").write(_brushes()[:1], tmp_path / "pkg")
    assert all(pkg not in f.parents for f in files2)


@pytest.mark.parametrize("mode,count", [("brshape", 1), ("scatter", 2)])
@pytest.mark.parametrize("side,spacing,warn", [(512, .05, True), (511, .05, False), (512, .06, False)])
def test_sai2_sampling_and_dense_tip(tmp_path, mode, count, side, spacing, warn):
    from brush_bridge.core.reporting import _losses

    b = Brush("Dense", tips=[_tip(side, 100)], spacing=spacing, count=count)
    assert s.choose_mode(b) == mode
    assert s.shape_params_from_brush(b, mode)["HighQualitySampling"] == 0
    result = s.export_brushes([b], tmp_path, tools_dir=tmp_path / "custool" / "nrm")
    assert "scathqsf=I:0" in result.tools[0][1].read_text("utf8").splitlines()
    assert (s.DENSE_TIP_WARNING in b.notes) is warn
    assert not _losses(b)


@pytest.mark.parametrize("from_file", [False, True])
@pytest.mark.parametrize("limited", [False, True])
def test_install_native_limits(settings, closed_sai2, tmp_path, from_file, limited):
    package = tmp_path / "source"
    codec("sai2").write([Brush("Dense", size_px=150, spacing=.04, tips=[_tip(640, 320)])], package)
    [src] = (package / "custool" / "nrm").glob("*.saitdat")
    original = src.read_bytes().replace(b"scathqsf=I:0", b"scathqsf=I:1")
    src.write_bytes(original)
    [brush] = codec("sai2").read(src)
    opts = dict(max_size_px=40, max_tip_px=256) if limited else dict(max_size_px=5000, max_tip_px=1024)
    if from_file:
        result = closed_sai2.install_files(_inst(settings), [src], **opts)
    else:
        result = closed_sai2.install(_inst(settings), [brush], **opts)
    assert result.ok, result.message
    [tool] = [p for p in result.files if p.suffix == ".saitdat"]
    [installed] = codec("sai2").read(tool)
    assert installed.size_px == (40 if limited else 150)
    assert installed.tips[0].size == ((256, 128) if limited else (640, 320))
    assert (s.DENSE_TIP_WARNING in result.message) is (not limited)
    if limited:
        assert b"scathqsf=I:0" in tool.read_bytes()
    else:
        assert tool.read_bytes() == original
    assert src.read_bytes() == original
    assert brush.size_px == 150 and brush.tips[0].size == (640, 320)
    assert brush.source.native["sai2_sections"] and not brush.notes


def test_install_limits_leave_standalone_texture_intact(settings, closed_sai2, tmp_path):
    path = tmp_path / "brushtex" / "Paper.bmp"
    _save_bmp(path, _noise(320))
    result = closed_sai2.install_files(_inst(settings), [path], max_size_px=20, max_tip_px=256)
    assert result.ok and not any(p.suffix == ".saitdat" for p in result.files)
    assert (settings / "brushtex" / path.name).read_bytes() == path.read_bytes()


def test_native_roundtrip_keeps_tool_bytes(settings, tmp_path):
    [b] = codec("sai2").read(settings / "custool" / "nrm" / "1.saitdat")
    codec("sai2").write([b], tmp_path / "out")
    [dat] = (tmp_path / "out" / "custool" / "nrm").glob("*.saitdat")
    assert dat.read_bytes() == WATER_TOOL.encode("utf-8")
    assert (tmp_path / "out" / "brushfom" / "brshape" / "水彩洇染.ini").read_bytes() == \
        BRSHAPE_INI_GBK.encode("gbk")


# ---------------------------------------------------------------------------------------------
# App adapter
# ---------------------------------------------------------------------------------------------
def test_history_and_pe_build(tmp_path):
    (tmp_path / "history.txt").write_bytes("\ufeff2021-02-28版\n  修正\n2020-01-07b版\n".encode("utf-8"))
    assert app_mod.history_build(tmp_path) == "2021-02-28"
    d = app_mod.pe_build(Path(sys.executable))
    assert d is None or (len(d) == 10 and d[4] == "-")


def test_install_closed_creates_group_with_backups(settings, monkeypatch):
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: False)
    # an unrelated user file with the same name must survive
    _save_bmp(settings / "scatter" / "测试散布.bmp", _noise(20))
    before = _snapshot(settings)
    res = ad.install(_inst(settings), _brushes())
    assert res.ok and not res.needs_app_closed
    assert "导入笔刷" in res.message and "散布形状" in res.message
    nrm = settings / "custool" / "nrm"
    assert (settings / "scatter" / "测试散布 (2).bmp").is_file()
    assert (settings / "scatter" / "测试散布.bmp").read_bytes() == before["scatter/测试散布.bmp"]
    new_ids = sorted(int(f.stem) for f in nrm.glob("*.saitdat") if f.name not in ("1.saitdat", "2.saitdat"))
    assert new_ids[0] == 8  # after the highest id in custool and custool\bak
    groups = s.tool_groups(nrm)
    assert [g[1] for g in groups] == ["基本", "导入笔刷"]
    assert [t for _s, t in groups[1][2]] == new_ids
    # existing files are only modified after a backup, all others untouched
    changed = {k for k, v in before.items() if (settings / k).read_bytes() != v}
    assert changed == {"custool/nrm/_0.saitset"}
    assert res.backup and res.backup.read_bytes() == before["custool/nrm/_0.saitset"]

    refs = ad.list_brushes(_inst(settings))
    group_refs = [r.name for r in refs if r.group.endswith("导入笔刷")]
    assert group_refs == ["测试散布", "测试形状", "湿画笔", "圆头", "橡皮"]
    assert refs[0].thumbnail() is not None
    assert next(r for r in refs if r.name == "测试散布").load().count == 3

    # installing the same brushes again adds nothing new
    res2 = ad.install(_inst(settings), _brushes())
    assert res2.ok and "没有重复添加" in res2.message
    assert len(list(nrm.glob("*.saitdat"))) == 2 + 5


def test_install_running_only_copies_assets(settings, monkeypatch):
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: True)
    before = _snapshot(settings)
    res = ad.install(_inst(settings), _brushes())
    assert res.ok and res.needs_app_closed
    assert "关闭 SAI2" in res.message and "重新启动" in res.message
    after = _snapshot(settings)
    assert all(after[k] == v for k, v in before.items())
    assert not any(k.startswith("custool") for k in set(after) - set(before))
    assert "scatter/测试散布.bmp" in after and "brushtex/噪点.bmp" in after


def test_install_running_nothing_but_tools_is_refused(settings, monkeypatch):
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: True)
    res = ad.install(_inst(settings), [Brush(name="圆头", size_px=12, hardness=1.0)])
    assert not res.ok and res.needs_app_closed


def test_install_legacy_layout(tmp_path, monkeypatch):
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: False)
    exe_dir = tmp_path / "SAI2-2019"
    (exe_dir / "scatter").mkdir(parents=True)
    (exe_dir / "brshape").mkdir()
    res = ad.install(_inst(exe_dir, legacy_layout=True, build="2019-07-28"), _brushes()[:2])
    assert res.ok
    assert (exe_dir / "scatter" / "测试散布.bmp").is_file()
    assert (exe_dir / "brshape" / "测试形状.bmp").is_file()
    assert not (exe_dir / "custool").exists()


def test_install_missing_settings(tmp_path):
    res = app("sai2").install(_inst(tmp_path / "missing"), _brushes())
    assert not res.ok and "启动" in res.message


def test_install_files_from_package(settings, tmp_path, monkeypatch):
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: False)
    codec("sai2").write(_brushes()[:2], tmp_path / "pkg")
    res = ad.install_files(_inst(settings), [tmp_path / "pkg"])
    assert res.ok
    names = [r.name for r in ad.list_brushes(_inst(settings)) if r.group.endswith("导入笔刷")]
    assert names == ["测试散布", "测试形状"]
    res = ad.install_files(_inst(settings), [tmp_path / "pkg" / "scatter" / "测试散布.bmp"])
    assert res.ok


def test_detect_runs():
    for inst in app("sai2").detect():
        assert inst.exe.name.lower() == "sai2.exe" and inst.data_dir is not None


def test_loose_shared_sai2_package_reads_tools_and_assets(tmp_path):
    """Shared SAI2 packs often put .saitdat beside brushfom/brushtex, without custool/nrm."""
    source = tmp_path / "normal"
    codec("sai2").write(_brushes()[:2], source)
    root = tmp_path / "loose"
    shutil.copytree(source, root)
    for f in (root / "custool" / "nrm").glob("*.saitdat"):
        shutil.move(str(f), str(root / f.name))
    shutil.rmtree(root / "custool")
    info = sniff(root)
    assert info and info.format_id == "sai2"
    refs = codec("sai2").list_refs(root)
    assert len(refs) >= 2
    brushes, errors = __import__("brush_bridge.core.convert", fromlist=["load_brushes"]).load_brushes(refs[:2])
    assert not errors and len(brushes) == 2
    result = __import__("brush_bridge.core.convert", fromlist=["export_detailed"]).export_detailed(
        brushes, "csp", tmp_path / "csp.sut")
    assert result.ok


@pytest.mark.skipif(not (Path.home() / "Documents" / "SYSTEMAX Software Development" / "SAIv2" / "settings").is_dir(),
                    reason="no local SAI2 settings")
def test_real_settings_copy(tmp_path, monkeypatch):
    real = Path.home() / "Documents" / "SYSTEMAX Software Development" / "SAIv2" / "settings"
    copy = tmp_path / "real-copy"
    shutil.copytree(real, copy)
    brushes = codec("sai2").read(copy)
    assert brushes and all(b.size_px > 0 for b in brushes)
    refs = s.list_settings(copy)
    assert any(r.group.startswith("自定义工具") for r in refs)
    for f in list(copy.glob("custool/*/*.saitdat"))[:50]:
        text = s.decode_text(f.read_bytes())
        assert s.dump_sait(s.parse_sait(text)) == text
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: False)
    res = ad.install(_inst(copy), _brushes())
    assert res.ok
    assert [r.name for r in ad.list_brushes(_inst(copy)) if r.group.endswith("导入笔刷")][:5] == \
        ["测试散布", "测试形状", "湿画笔", "圆头", "橡皮"]


def test_standalone_export_group_and_install_into_existing_group_and_sut(settings, tmp_path, monkeypatch):
    ad = app("sai2")
    monkeypatch.setattr(ad, "is_running", lambda inst: False)
    inst = _inst(settings)
    assert ad.list_groups(inst) == ["基本"]

    # Standalone exported SAI2 package must not show a synthetic "自定义工具 / 普通" group
    pkg_dir = tmp_path / "妈妈勾线笔"
    codec("sai2").write([Brush(name="妈妈勾线笔", size_px=12, hardness=1.0)], pkg_dir)
    pkg_refs = codec("sai2").list_refs(pkg_dir)
    assert len(pkg_refs) == 1 and pkg_refs[0].group == ""

    # Installing exported package into an existing SAI2 group ("基本") places it directly in that tab
    res = ad.install_files(inst, [pkg_dir], group_name="基本")
    assert res.ok and "基本" in res.message
    basic_names = [r.name for r in ad.list_brushes(inst) if r.group.endswith(" / 基本")]
    assert "妈妈勾线笔" in basic_names

    # Direct import of a non-SAI2 .sut file via install_files converts and installs cleanly
    sut_path = codec("csp").write([Brush(name="直导CSP勾线", size_px=10, hardness=1.0)], tmp_path / "direct.sut")[0]
    res2 = ad.install_files(inst, [sut_path], group_name="测试分组")
    assert res2.ok and "测试分组" in res2.message
    assert "测试分组" in ad.list_groups(inst)
    custom_names = [r.name for r in ad.list_brushes(inst) if r.group.endswith(" / 测试分组")]
    assert "直导CSP勾线" in custom_names


def _numbered_brushes(count):
    return [Brush(name=f"笔刷 {i + 1}", size_px=12) for i in range(count)]


@pytest.fixture
def closed_sai2(monkeypatch):
    adapter = app("sai2")
    monkeypatch.setattr(adapter, "is_running", lambda inst: False)
    return adapter


@pytest.mark.parametrize(("group", "gid", "initial_slots"), [
    ("导入笔刷", 2, []),
    ("基本", 1, [(0, 1), (1, 2)]),
])
def test_install_sequential_tools_in_grid(settings, closed_sai2, group, gid, initial_slots):
    inst = _inst(settings)
    nrm = settings / "custool" / "nrm"
    slots = list(initial_slots)
    tabs = {"0": "1", "1": "2"} if gid == 2 else {"0": "1"}
    for offset, brush in enumerate(_numbered_brushes(20)):
        slot, tid = len(slots), offset + 8
        result = closed_sai2.install(inst, [brush], group_name=group)
        assert result.ok and not result.needs_app_closed, result.message
        assert result.files[0] == nrm / f"{tid}.saitdat"
        assert (nrm / f"_{gid}.saitgrp") in result.files
        assert s.sait_values(s.read_sait(result.files[0])[0])["name"] == brush.name
        slots.append((slot, tid))
        group_sections = s.read_sait(nrm / f"_{gid}.saitgrp")
        assert s.sait_values(group_sections[0])["name"] == group
        assert group_sections[1] == [(str(i), "", str(t)) for i, t in slots]
        assert s.sait_values(s.read_sait(nrm / "_0.saitset")[1]) == tabs
        assert "普通图层工具面板" in result.message and f"工具组「{group}」" in result.message
        row, col = divmod(slot, 4)
        assert f"第 {row + 1} 行第 {col + 1} 格起" in result.message
        assert ("在工具组内向下滚动工具面板" in result.message) == (row >= 4)
    assert [r.name for r in closed_sai2.list_brushes(inst) if r.group.endswith(f" / {group}")][-20:] == [
        b.name for b in _numbered_brushes(20)
    ]


def test_existing_group_fills_holes_and_sanitizes_slots(settings, closed_sai2):
    nrm = settings / "custool" / "nrm"
    gpath = nrm / "_1.saitgrp"
    gpath.write_bytes(("name=U:基本\n.\n0=1\n00=77\n997=2\n1000=123\n-1=123\n"
                       "²=123\n3=２\n4=I:２\n5=0\n6=65536\n.\n--EOF--\n").encode("utf-8"))
    assert s.tool_groups(nrm) == [(1, "基本", [(0, 1), (997, 2)])]
    result = closed_sai2.install(_inst(settings), _numbered_brushes(4), group_name="基本")
    assert result.ok and result.backup.read_bytes() != gpath.read_bytes()
    assert s.tool_groups(nrm) == [(1, "基本", [(0, 1), (1, 8), (2, 9), (3, 10), (4, 11), (997, 2)])]
    assert "第 1 行第 2 格起，至第 2 行第 1 格" in result.message
    assert s.read_sait(gpath)[1] == [(str(i), "", str(t)) for i, t in s.tool_groups(nrm)[0][2]]


def test_full_group_rolls_back_tools_and_same_batch_duplicates(settings, closed_sai2):
    nrm = settings / "custool" / "nrm"
    gpath = nrm / "_1.saitgrp"
    gpath.write_bytes(s.dump_sait([[("name", "U", "基本")],
                                   [(str(i), "", str(i + 1)) for i in range(1000)]]).encode("utf-8"))
    before = _snapshot(nrm)
    [brush] = _numbered_brushes(1)
    result = closed_sai2.install(_inst(settings), [brush, brush], group_name="基本")
    assert not result.ok and not result.files
    assert "1000" in result.message and "剩余格子不足" in result.message
    assert "没有重复添加" not in result.message
    assert _snapshot(nrm) == before


def test_group_ids_wrap_and_reserve_ids_from_tab_file(settings, closed_sai2):
    nrm = settings / "custool" / "nrm"
    (nrm / "bak" / "_254.saitgrp").touch()
    sset = nrm / "_0.saitset"
    sset.write_bytes(b"curgid=I:1\n.\n0=1\n1=2\n.\n--EOF--\n")
    assert s.saitset_group_ids(nrm) == {1, 2}
    for i, (gid, brush) in enumerate(zip([255, 3, 4], _numbered_brushes(3))):
        group = f"新组 {i}"
        result = closed_sai2.install(_inst(settings), [brush], group_name=group)
        assert result.ok and (nrm / f"_{gid}.saitgrp") in result.files
        assert (gid, group, [(0, i + 8)]) in s.tool_groups(nrm)
    assert [int(tid) for _index, _kind, tid in s.read_sait(sset)[1]] == [1, 2, 255, 3, 4]
    assert not (nrm / "_2.saitgrp").exists() and not (nrm / "_256.saitgrp").exists()


def test_tool_ids_wrap_and_reserve_links_and_unwritten_slots(settings, closed_sai2):
    nrm = settings / "custool" / "nrm"
    (nrm / "bak" / "65534.saitdat").touch()
    (nrm / "3.saitlnk").touch()
    (nrm / "².saitdat").touch()
    group = nrm / "_1.saitgrp"
    group.write_bytes(group.read_bytes().replace(b"1=2\n", b"1=2\n2=4\n"))
    assert s.next_tool_id(nrm) == 65535
    assert s.allocate_tool_ids(nrm, 3, first_id=65534) == [65535, 5, 6]
    result = closed_sai2.install(_inst(settings), _numbered_brushes(3))
    assert result.ok and [p.stem for p in result.files if p.suffix == ".saitdat"] == ["65535", "5", "6"]
    assert s.tool_groups(nrm)[1][2] == [(0, 65535), (1, 5), (2, 6)]
    assert s.next_tool_id(nrm) == 8
    assert not (nrm / "65536.saitdat").exists()
    assert s.list_settings(settings) and s.read_settings(settings)


def test_category_tool_limit_is_checked_after_dedup(settings, closed_sai2, monkeypatch):
    nrm = settings / "custool" / "nrm"
    assert s.MAX_CATEGORY_TOOLS == 10000
    monkeypatch.setattr(s, "MAX_CATEGORY_TOOLS", 3)
    first, second = _numbered_brushes(2)
    assert closed_sai2.install(_inst(settings), [first, first]).ok
    before = _snapshot(nrm)
    assert closed_sai2.install(_inst(settings), [first]).ok
    result = closed_sai2.install(_inst(settings), [first, second])
    assert not result.ok and "最多容纳 3 个" in result.message
    assert _snapshot(nrm) == before


@pytest.mark.parametrize("group", ["基本", "新建"])
def test_tab_ceiling_compacts_in_order_and_keeps_missing_group_refs(settings, group):
    nrm = settings / "custool" / "nrm"
    sset = nrm / "_0.saitset"
    sset.write_bytes("curgid=I:5\ntabno=I:99\n.\n99=5\n98=2\n98=7\n97=2\n96=256\n９５=8\n94=I:９\n.\n--EOF--\n".encode("utf-8"))
    assert s.saitset_group_ids(nrm) == {2, 5, 7}
    result = s.register_tools_detailed(nrm, [8], group)
    assert result.group_name == group
    assert result.group_id == (1 if group == "基本" else 8)
    assert result.created_group == (group == "新建")
    assert result.slots == ([(2, 8)] if group == "基本" else [(0, 8)])
    head, tabs = s.read_sait(sset)
    assert tabs == [("0", "", "2"), ("1", "", "5"), ("2", "", str(result.group_id))]
    assert s.sait_values(head)["tabno"] == 1
    assert sset in result.changed and any("_0." in f.name for f in result.backups)


def test_full_tab_list_refuses_new_group(settings):
    nrm = settings / "custool" / "nrm"
    sset = nrm / "_0.saitset"
    sset.write_bytes(s.dump_sait([[("curgid", "I", 1)],
                                   [(str(i), "", str(i + 1)) for i in range(100)]]).encode("utf-8"))
    before = _snapshot(nrm)
    with pytest.raises(ValueError, match="最多容纳 100 个工具组"):
        s.register_tools_detailed(nrm, [8], "新建")
    assert _snapshot(nrm) == before


def test_long_group_name_is_normalized_on_every_install(settings, closed_sai2):
    raw = "  这是一个\r\n很长的工具组名字\x00还要继续  "
    group = "这是一个很长的工具组名字还要继"
    assert s.normalize_group_name(raw) == group and len(group) == 15
    for brush in _numbered_brushes(2):
        result = closed_sai2.install(_inst(settings), [brush], group_name=raw)
        assert result.ok and "15 个字符" in result.message and f"「{group}」" in result.message
    assert s.tool_groups(settings / "custool" / "nrm")[1:] == [(2, group, [(0, 8), (1, 9)])]


def test_cross_group_copy_with_same_group_dedup(settings, closed_sai2):
    inst = _inst(settings)
    source = next(r for r in closed_sai2.list_brushes(inst) if r.name == "水彩笔").load()
    result = closed_sai2.install(inst, [source], group_name="副本")
    nrm = settings / "custool" / "nrm"
    assert result.ok and result.files[0] == nrm / "8.saitdat"
    assert (nrm / "8.saitdat").read_bytes() == (nrm / "1.saitdat").read_bytes()
    before = _snapshot(nrm)
    for name in ("基本", "副本"):
        result = closed_sai2.install(inst, [source], group_name=name)
        assert result.ok and "没有重复添加" in result.message and f"已在「{name}」组" in result.message
    assert _snapshot(nrm) == before
    assert s.export_brushes([source], settings, tools_dir=nrm).existing == [(1, "水彩笔")]


def test_install_mixed_nested_tree_and_report_partial_read_errors(settings, closed_sai2, tmp_path, monkeypatch):
    mixed = tmp_path / "mixed"
    pkg1 = mixed / "package"
    pkg2 = mixed / "nested" / "package"
    tool_path = codec("sai2").write([Brush(name="一级包")], pkg1)[0]
    codec("sai2").write([Brush(name="二级包")], pkg2)
    loose = mixed / "loose.saitdat"
    loose.write_bytes(WATER_TOOL.replace("水彩笔", "散装工具").encode("utf-8"))
    (mixed / "custool" / "nrm").mkdir(parents=True)
    _save_bmp(mixed / "brushfom" / "brshape" / "水彩洇染.bmp", _tip())
    broken_tool = pkg2 / "custool" / "nrm" / "9.saitdat"
    broken_tool.write_bytes(b"corrupt")
    broken_sut = mixed / "broken.sut"
    broken_sut.write_bytes(b"not sqlite")
    sut_path = codec("csp").write([Brush(name="CSP混合")], mixed / "nested" / "csp.sut")[0]
    shape = _save_bmp(mixed / "nested" / "loose-shape.bmp", _tip())
    shape.with_suffix(".ini").write_text(SCATTER_INI_SJIS, encoding="utf-8")
    ignored = mixed / "nested" / "bak" / "ignored.saitdat"
    ignored.parent.mkdir()
    ignored.write_bytes(WATER_TOOL.replace("水彩笔", "不应导入").encode("utf-8"))

    read_tool = s.brush_from_tool
    reads = []

    def tracked_read(path, *args, **kwargs):
        reads.append(path.resolve())
        return read_tool(path, *args, **kwargs)

    monkeypatch.setattr(s, "brush_from_tool", tracked_read)
    inst = _inst(settings)
    result = closed_sai2.install_files(inst, [mixed, pkg1, tool_path, loose, sut_path, shape.with_suffix(".ini")])
    assert result.ok and "\n以下文件读取失败（未安装）：\n" in result.message
    assert broken_tool.name in result.message and broken_sut.name in result.message
    assert len(reads) == len(set(reads)) == 4
    assert {r.name for r in closed_sai2.list_brushes(inst) if r.group.endswith(" / 导入笔刷")} == {
        "一级包", "二级包", "散装工具", "CSP混合", "loose-shape",
    }


@pytest.mark.parametrize("group", ["新建", "基本"])
def test_tab_write_failure_rolls_back_registration(settings, closed_sai2, monkeypatch, group):
    nrm = settings / "custool" / "nrm"
    sset = nrm / "_0.saitset"
    if group == "基本":
        sset.write_bytes(sset.read_bytes().replace(b"0=1\n", b"0=8\n"))
    before = _snapshot(nrm)
    replace = s.os.replace

    def fail_tab_write(src, dst):
        if dst == sset:
            raise OSError("模拟工具组标签写入失败")
        return replace(src, dst)

    monkeypatch.setattr(s.os, "replace", fail_tab_write)
    result = closed_sai2.install(_inst(settings), _numbered_brushes(2), group_name=group)
    assert not result.ok and not result.files and "模拟工具组标签写入失败" in result.message
    assert {k: v for k, v in _snapshot(nrm).items() if not k.startswith("brush-bridge-backups/")} == before


def test_partial_tool_write_rolls_back_entire_export_batch(settings, monkeypatch):
    nrm = settings / "custool" / "nrm"
    before = _snapshot(nrm)
    open_path = Path.open

    @contextmanager
    def inject_failure(path, mode="r", *args, **kwargs):
        with open_path(path, mode, *args, **kwargs) as fh:
            if path == nrm / "9.saitdat" and mode == "xb":
                def write_partial(_data):
                    fh.write(b"partial")
                    raise OSError("模拟第二个工具写入失败")

                yield SimpleNamespace(write=write_partial)
            else:
                yield fh

    monkeypatch.setattr(Path, "open", inject_failure)
    with pytest.raises(OSError, match="模拟第二个工具写入失败"):
        s.export_brushes(_numbered_brushes(3), settings, tools_dir=nrm, first_id=8)
    assert _snapshot(nrm) == before


def test_install_rechecks_running_and_rolls_back_before_registration(settings, monkeypatch):
    adapter = app("sai2")
    running = iter((False, True))
    monkeypatch.setattr(adapter, "is_running", lambda inst: next(running))
    before = _snapshot(settings)
    [brush] = _numbered_brushes(1)
    result = adapter.install(_inst(settings), [brush, brush])
    assert not result.ok and result.needs_app_closed and not result.files
    assert result.message.startswith("注意：SAI2 当前正在运行，自定义工具尚未写入")
    assert "没有重复添加" not in result.message
    assert _snapshot(settings) == before


def test_install_warns_when_normal_tool_folder_is_missing(settings, closed_sai2):
    shutil.rmtree(settings / "custool" / "nrm")
    result = closed_sai2.install(_inst(settings), _numbered_brushes(1))
    assert not result.ok and "custool\\nrm" in result.message and "启动并关闭一次 SAI2" in result.message


def test_same_second_backups_keep_snapshots_in_creation_order(tmp_path, monkeypatch):
    monkeypatch.setattr(system.time, "strftime", lambda *_: "20261211-121212")
    path = tmp_path / "_0.saitset"
    snapshots = []
    for i in range(1, 13):
        path.write_bytes(bytes([i]))
        snapshots.append(system.backup(path, keep=12))
    assert len(set(snapshots)) == 12
    assert [p.read_bytes() for p in snapshots] == [bytes([i]) for i in range(1, 13)]
    assert snapshots[1].name == "_0.20261211-121212-2.saitset"
    path.write_bytes(b"latest")
    latest = system.backup(path, keep=10)
    assert latest.read_bytes() == b"latest"
    assert sorted(p.read_bytes() for p in latest.parent.iterdir()) == [bytes([i]) for i in range(4, 13)] + [b"latest"]


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 process snapshot")
def test_process_running_uses_live_snapshot_without_subprocess(monkeypatch):
    def unexpected_tasklist(*_args, **_kwargs):
        pytest.fail("The native snapshot should not launch tasklist")

    monkeypatch.setattr(system.subprocess, "run", unexpected_tasklist)
    assert system.process_running(sys.executable)
    states = iter((["sai2.exe"], []))
    monkeypatch.setattr(system, "_snapshot_process_names", lambda: next(states))
    assert system.process_running(r"C:\Apps\SAI2\SAI2.EXE")
    assert not system.process_running("sai2.exe")


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 process snapshot")
def test_process_running_falls_back_to_tasklist_csv(monkeypatch):
    def fail_snapshot():
        raise OSError("snapshot failed")

    def run(command, **options):
        assert command == ["tasklist", "/FO", "CSV", "/NH"] and options["timeout"] > 0
        return SimpleNamespace(stdout='"SAI2.EXE","10","Console","1","30,000 K"\n')

    monkeypatch.setattr(system, "_snapshot_process_names", fail_snapshot)
    monkeypatch.setattr(system.subprocess, "run", run)
    assert system.process_running("sai2.exe")
    assert not system.process_running("other.exe")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("QT_QPA_PLATFORM", "offscreen")
        yield QApplication.instance() or QApplication([])


@pytest.mark.parametrize("action", ["import_files", "copy_selected"])
@pytest.mark.parametrize("running", [True, False])
def test_utility_page_routes_install_result_and_selects_group(settings, qapp, monkeypatch, action, running):
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings
    from brush_bridge.gui import app as gui

    inst = _inst(settings)
    adapter = app("sai2")
    monkeypatch.setattr(adapter, "is_running", lambda inst: running)
    monkeypatch.setattr(gui, "app_install_from_exe", lambda path: inst)
    test_settings = QSettings(str(settings.parent / "utility-test.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *_: test_settings)
    page = gui.UtilityPage(SimpleNamespace(busy=lambda _: None, idle=lambda: None))
    page._load_sai2()
    assert page.group_name.maxLength() == 15
    page.group_name.setText("测试分组")
    warnings, success, scrolled = [], [], []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda _page, title, message: warnings.append((title, message)))
    monkeypatch.setattr(gui, "result_dialog", lambda _page, ok, message, files: success.append((ok, message, files)))
    monkeypatch.setattr(gui.QListWidget, "scrollToItem", lambda _widget, item: scrolled.append(item.text()))
    buttons = (page.browse_button, page.detect_button, page.load_button, page.import_folder_button,
               page.import_files_button, page.export_button, page.install_button)

    def run_install(work, done, _failed):
        assert not any(button.isEnabled() for button in buttons)
        result = work()
        assert result.ok and result.needs_app_closed == running
        done(result)
        assert all(button.isEnabled() for button in buttons)

    monkeypatch.setattr(gui, "run_bg", run_install)
    if action == "import_files":
        pkg = settings.parent / "import"
        codec("sai2").write(_brushes()[:2], pkg)
        page._import_sai2_paths([pkg])
        expected = "测试形状"
    else:
        assert page._selected_ref().name == "水彩笔"
        page._install_selected()
        expected = "水彩笔"

    if running:
        assert not success and not scrolled and len(warnings) == 1
        assert warnings[0][0] == "请先关闭 SAI2（自定义工具尚未写入）"
        assert warnings[0][1].startswith("注意：SAI2 当前正在运行")
    else:
        assert not warnings and len(success) == 1 and success[0][0]
        assert page._selected_ref().name == expected and page._selected_ref().group.endswith(" / 测试分组")
        assert scrolled == [f"[测试分组] {expected}"]
    page.close()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()

