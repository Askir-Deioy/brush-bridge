import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

from brush_bridge.core import convert
from brush_bridge.core.model import Brush, BrushRef

QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


def test_documents_dir_ignores_blank_shell_path(tmp_path, monkeypatch):
    import ctypes
    from pathlib import Path
    from types import SimpleNamespace
    from brush_bridge.core import system

    def blank_path(*args):
        args[-1].value = "   "
        return 0

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(system, "IS_WINDOWS", True)
    shell = SimpleNamespace(SHGetFolderPathW=blank_path)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(shell32=shell), raising=False)
    assert system.documents_dir() == tmp_path / "Documents"


@pytest.mark.parametrize("failure", ["lookup", "missing_drive", "protected"])
def test_export_dir_falls_back_from_documents(tmp_path, monkeypatch, failure):
    from pathlib import Path
    from brush_bridge.core import system

    monkeypatch.delenv("BRUSH_BRIDGE_EXPORT_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    documents = tmp_path / "Documents"
    blocked = documents / "BrushBridge" / "导出"

    def lookup():
        if failure == "lookup":
            raise PermissionError("shell lookup denied")
        return documents

    monkeypatch.setattr(system, "documents_dir", lookup)
    expected = blocked
    if failure == "missing_drive":
        mkdir = Path.mkdir

        def guarded_mkdir(directory, *args, **kwargs):
            if directory == blocked:
                raise FileNotFoundError("drive unavailable")
            return mkdir(directory, *args, **kwargs)

        monkeypatch.setattr(Path, "mkdir", guarded_mkdir)
        expected = tmp_path / "Desktop" / "BrushBridge" / "导出"
    elif failure == "protected":
        blocked.mkdir(parents=True)
        create = system.tempfile.NamedTemporaryFile

        def guarded_create(*args, **kwargs):
            if kwargs["dir"] == blocked:
                raise PermissionError("write denied")
            return create(*args, **kwargs)

        monkeypatch.setattr(system.tempfile, "NamedTemporaryFile", guarded_create)
        expected = tmp_path / "Desktop" / "BrushBridge" / "导出"
    assert system.export_dir("导出") == expected
    assert list(expected.iterdir()) == []


def test_export_dir_exhausts_candidates_in_order(tmp_path, monkeypatch):
    from pathlib import Path
    from brush_bridge.core import system

    monkeypatch.setenv("BRUSH_BRIDGE_EXPORT_DIR", str(tmp_path / "override"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(system, "documents_dir", lambda: tmp_path / "redirected")
    monkeypatch.setattr(system.sys, "frozen", True, raising=False)
    monkeypatch.setattr(system.sys, "executable", str(tmp_path / "app.exe"))
    monkeypatch.setattr(system.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    attempts = []
    monkeypatch.setattr(system, "_is_writable_dir", lambda path: attempts.append(path))
    assert system.export_dir() == tmp_path / "temp"
    assert attempts == [tmp_path / name for name in (
        "override", "redirected/BrushBridge", "Documents/BrushBridge", "Desktop/BrushBridge",
        "Downloads/BrushBridge", "BrushBridge输出", "temp/BrushBridge")]


@pytest.mark.parametrize("elapsed, offscreen, raises, retry", [
    (0.049, False, False, True), (0.05, False, False, False),
    (0.001, True, False, False), (0.001, True, True, True),
])
def test_pick_save_file(monkeypatch, elapsed, offscreen, raises, retry):
    from types import SimpleNamespace
    from brush_bridge.gui import app

    ticks = iter([0, elapsed])
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(app.theme, "is_offscreen", lambda: offscreen)
    calls = []
    args = (None, "选择导出位置", "test.abr", "*.abr")

    def pick(*params, **kwargs):
        assert params == args
        calls.append(kwargs)
        if kwargs:
            return "chosen.abr", "*.abr"
        if raises:
            raise RuntimeError("native failure")
        return "", ""

    monkeypatch.setattr(app.QFileDialog, "getSaveFileName", pick)
    assert app._pick_save_file(*args) == (("chosen.abr", "*.abr") if retry else ("", ""))
    assert calls == ([{}, {"options": app.QFileDialog.Option.DontUseNativeDialog}] if retry else [{}])


def test_transfer_start_reports_unexpected_error(qapp, monkeypatch, caplog):
    from brush_bridge.gui import app

    def broken_directory(sub):
        raise RuntimeError("unexpected export failure")

    warnings = []
    monkeypatch.setattr(app, "export_dir", broken_directory)
    monkeypatch.setattr(app.QMessageBox, "warning", lambda *args: warnings.append(args))
    app.load_plugins()
    win = app.MainWindow()
    try:
        win.transfer._show_refs([BrushRef(name="Test", key="1", loader=lambda: Brush(name="Test"))], "file", None)
        win.transfer._check_all(True)
        win.transfer.go.click()
        assert warnings == [(win.transfer, "无法打开导出对话框", f"unexpected export failure\n\n日志文件：{app.log_file_path()}")]
        assert any(record.exc_info for record in caplog.records)
    finally:
        win.close()


@pytest.mark.parametrize("error", ["PermissionError", "[WinError 5]", "拒绝访问", "Permission denied"])
def test_export_permission_hint(error):
    from brush_bridge.gui import app

    message = app._with_permission_hint(error)
    assert message.startswith(error) and "受控文件夹访问" in message and "桌面" in message
    assert app._with_permission_hint("格式错误") == "格式错误"


def test_logging_fallback_and_exception_visibility(qapp, tmp_path, monkeypatch, caplog):
    from brush_bridge.gui import app

    blocked = tmp_path / "blocked"
    blocked.touch()
    monkeypatch.setenv("LOCALAPPDATA", str(blocked))
    monkeypatch.setattr(app, "_log_path", None)
    monkeypatch.setattr(app.tempfile, "gettempdir", lambda: str(tmp_path))
    configured = []
    monkeypatch.setattr(app.logging, "basicConfig", lambda **kwargs: configured.append(kwargs["filename"]))
    app._setup_logging()
    expected = tmp_path / "BrushBridge" / "brush-bridge.log"
    assert configured == [expected] and app.log_file_path() == expected

    messages = []
    monkeypatch.setattr(app.QMessageBox, "critical", lambda parent, title, text: messages.append(text))
    for offscreen in (True, False):
        monkeypatch.setattr(app.theme, "is_offscreen", lambda: offscreen)
        app._handle_exception(RuntimeError, RuntimeError("test failure"), None)
    assert len(messages) == 1 and "test failure" in messages[0] and str(expected) in messages[0]
    assert sum(record.exc_info is not None for record in caplog.records if record.name == app.__name__) == 2


def test_open_export_diagnose(tmp_path):
    src = tmp_path / "a.abr"
    convert.export([Brush(name="A", size_px=20), Brush(name="B", tips=[Image.new("L", (8, 8), 255)])], "abr", src)
    o = convert.open_file(src)
    assert not o.error and [r.name for r in o.refs] == ["A", "B"]
    brushes, errors = convert.load_brushes(o.refs)
    assert not errors and len(brushes) == 2
    files = convert.export(brushes, "images", tmp_path / "png" / "x.png")
    assert len(files) == 2 and all(f.exists() for f in files)
    info = convert.diagnose(src, detected=[])
    assert info and info.format_id == "abr"
    assert convert.open_file(tmp_path / "png").error  # a folder is not a brush file
    assert len(convert.expand_paths([tmp_path])) >= 3


def test_site_404_redirect():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[1] / "site" / "404.html").read_text("utf8")
    assert '<meta http-equiv="refresh" content="0; url=https://brush.fallencinder.online/">' in page
    assert 'window.location.replace("/");' in page
    assert 'href="https://brush.fallencinder.online/"' in page


@pytest.mark.parametrize("extension", ["abr", "brushset"])
def test_batch_load_once_and_release(tmp_path, monkeypatch, extension):
    from brush_bridge.formats import abr, procreate

    module, method, codec = ((abr, "parse", abr.AbrCodec()) if extension == "abr" else
                             (procreate, "_list_entries", procreate.ProcreateCodec()))
    path = tmp_path / ("batch." + extension)
    codec.write([Brush(name=str(i)) for i in range(5)], path)
    refs = codec.list_refs(path)
    if extension == "abr":
        import mmap

        def mapped(source):
            with source.open("rb") as f:
                return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)

        monkeypatch.setattr(abr, "_open", mapped)
        refs[0].thumbnail()
    original = getattr(module, method)
    calls = []

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(module, method, counted)
    refs[1].key = "999"
    brushes, errors = convert.load_brushes([refs[4], refs[1], refs[0], refs[4]])
    assert len(calls) == 1 and len(errors) == 1
    assert [b.name for b in brushes] == ["4", "0", "4"]
    assert brushes[0].source.snapshots[path.name] is brushes[1].source.snapshots[path.name]
    path.unlink()


def _wait(qapp, cond, timeout=5.0):
    import time

    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def _refs(n, counter=None, groups=("", "g")):
    def thumb(i):
        def f():
            if counter is not None:
                counter.append(i)
            return Image.new("L", (10, 10), 128)
        return f

    return [BrushRef(name=f"b{i}", key=str(i), group=groups[i % len(groups)],
                     loader=lambda i=i: Brush(name=f"b{i}"), thumbnail=thumb(i)) for i in range(n)]


@pytest.fixture
def win(qapp, monkeypatch):
    """Main window that does not scan the real computer (no auto-selected source racing the test)."""
    from brush_bridge.gui import app as gui

    monkeypatch.setattr(convert, "detect_all", lambda: [])
    w = gui.MainWindow()
    w.resize(1100, 700)
    w.show()
    _wait(qapp, lambda: False, 0.1)  # let the (empty) detection finish
    yield gui, w
    w.close()
    w.transfer.thumb_loader.wait()


def test_main_window_smoke(qapp, win):
    gui, w = win
    t = w.transfer
    t._show_refs(_refs(5), "file", None)
    assert t.model.rowCount() == 5 and t.proxy.rowCount() == 5
    t._check_all(True)
    assert len(t.checked_refs()) == 5
    t.search.setText("b3")
    assert t.proxy.rowCount() == 1
    pm = gui.pil_to_pixmap(Image.new("L", (300, 100), 200))
    assert pm.width() == gui.THUMB


def test_vhsv_picker_nested_layout_and_numeric_commit(qapp, tmp_path):
    import sqlite3
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from brush_bridge.apps.csp_sync import (
        format_shortcut,
        parse_shortcut_text,
        read_csp_screen_picker_shortcut,
        sync_color_to_photoshop,
    )
    from brush_bridge.gui.app import ColorPickerDialog, HueRingWidget

    d = ColorPickerDialog()
    # Set manual mode during unit tests so offscreen tests don't send Win32 input.
    d.mode_combo.setCurrentIndex(ColorPickerDialog.MODE_MANUAL)
    d.show()
    qapp.processEvents()
    assert [d.mode_combo.itemText(i) for i in range(d.mode_combo.count())] == [
        "自动同步 CSP", "全程同步 CSP", "自动同步 Photoshop", "手动同步", "仅复制"
    ]
    assert d.screen_pick_button.text() == "吸色"
    d.freeze_combo.setCurrentIndex(2)
    assert d.freeze_combo.currentText() == "0.6 秒"
    d.mode_combo.setCurrentIndex(ColorPickerDialog.MODE_AUTO_PS)
    assert d.shortcut_button.text() == "PS:I" and not d.shortcut_button.isEnabled()
    d.mode_combo.setCurrentIndex(ColorPickerDialog.MODE_MANUAL)
    side = min(d.wheel.width(), d.wheel.height())
    _, _, inner_d = HueRingWidget.ring_geometry(side)
    assert d.square.width() * 1.41421356237 <= inner_d
    assert d.square.width() <= int((side - 30) / 1.41421356237)

    # Resizing the window must actually scale the color wheel up and keep the
    # square's corners strictly inside the circular inner hole.
    d.resize(460, 560)
    qapp.processEvents()
    larger_side = min(d.wheel.width(), d.wheel.height())
    assert larger_side > side
    _, _, larger_inner_d = HueRingWidget.ring_geometry(larger_side)
    assert d.square.width() * 1.41421356237 <= larger_inner_d

    # Clicking the outer corner of HueRingWidget must not jump the hue.
    d._hue_changed(30.0)
    QTest.mouseClick(d.ring, Qt.LeftButton, Qt.NoModifier, QPoint(2, 2))
    assert round(d.hue, 1) == 30.0

    # DualSwatch: changing the active slot's color must NOT overwrite the other
    # slot's saved color; clicking the other slot switches back to its color.
    assert d.swatch.active_slot == 0
    d._hue_changed(120.0)
    slot0_color = d.swatch.current.name()
    slot1_color = d.swatch.previous.name()
    assert slot0_color != slot1_color and slot1_color.lower() == "#ffffff"
    # Click visible bottom-right area of slot 1 to switch active slot
    QTest.mouseClick(d.swatch, Qt.LeftButton, Qt.NoModifier, QPoint(45, 35))
    assert d.swatch.active_slot == 1
    assert d.swatch.current.name().lower() == "#ffffff"
    assert d.swatch.previous.name() == slot0_color
    # Modify slot 1 to blue and verify slot 0 still retains green
    d._hue_changed(240.0)
    d._sv_changed(1.0, 1.0)
    blue_color = d.swatch.current.name()
    assert d.swatch.previous.name() == slot0_color
    # Click visible top-left area of slot 0 to switch back to slot 0
    QTest.mouseClick(d.swatch, Qt.LeftButton, Qt.NoModifier, QPoint(8, 8))
    assert d.swatch.active_slot == 0
    assert d.swatch.current.name() == slot0_color
    assert d.swatch.previous.name() == blue_color

    # SwatchPaletteBar: save two different colors into slots 0 and 1 separately
    d._save_current_to_palette(0)
    d._hue_changed(218.0)
    d._save_current_to_palette(1)
    assert d.palette_bar.slots[0][0] == 120.0
    assert d.palette_bar.slots[1][0] == 218.0

    d.toggle_fields_button.setChecked(True)
    qapp.processEvents()
    spin = d.fields["r"]
    spin.setFocus()
    spin.lineEdit().selectAll()
    QTest.keyClicks(spin.lineEdit(), "1")
    qapp.processEvents()
    assert spin.lineEdit().text() == "1"
    QTest.keyClick(spin.lineEdit(), Qt.Key_Return)
    qapp.processEvents()
    assert spin.value() == 1

    # Enter the three RGB channels as a group.  Intermediate focus changes
    # must not recalculate and overwrite the previous channel.
    for key, value in (("r", "12"), ("g", "34"), ("b", "56")):
        current = d.fields[key]
        current.setFocus()
        current.lineEdit().setText(value)
        qapp.processEvents()
    d.hex_edit.setFocus()
    qapp.processEvents()
    assert (d.fields["r"].value(), d.fields["g"].value(), d.fields["b"].value()) == (12, 34, 56)
    d.close()

    # CSP shortcut SQLite reader test
    khc = tmp_path / "default.khc"
    with sqlite3.connect(khc) as con:
        con.execute(
            "CREATE TABLE shortcutmenu(_PW_ID INTEGER PRIMARY KEY, "
            "menucommandtype TEXT, menucommand TEXT, shortcut TEXT, modifier INTEGER)"
        )
        con.execute(
            "INSERT INTO shortcutmenu VALUES (1, 'advancedcommand', "
            "'applicationscreeneyecolorpicker', 'F', 4)"
        )
    sc = read_csp_screen_picker_shortcut(khc)
    assert sc == ("F", 4) and format_shortcut(sc) == "Ctrl+F"
    assert parse_shortcut_text("Ctrl+Shift+X") == ("X", 6)
    assert sync_color_to_photoshop(10, 10)[0] is False


def test_grid_checking_updates_count(qapp, win):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    gui, w = win
    t = w.transfer
    t._show_refs(_refs(20), "file", None)
    assert t.count.text() == "已选 0 个" and t.go.text() == "开始转换"

    # through the model API (what the delegate/view use)
    assert t.proxy.setData(t.proxy.index(2, 0), Qt.Checked, Qt.CheckStateRole)
    assert t.model.checked == {2}
    assert t.proxy.index(2, 0).data(Qt.CheckStateRole) == Qt.Checked
    assert t.count.text() == "已选 1 个" and "（1）" in t.go.text()
    t.proxy.setData(t.proxy.index(2, 0), Qt.Unchecked, Qt.CheckStateRole)
    assert not t.model.checked and t.count.text() == "已选 0 个"

    # a plain click toggles, a second click un-toggles, shift+click checks the range
    grid = t.grid
    qapp.processEvents()
    centre = lambda r: grid.visualRect(t.proxy.index(r, 0)).center()  # noqa: E731
    QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier, centre(1))
    assert t.model.checked == {1} and t.count.text() == "已选 1 个"
    QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.ShiftModifier, centre(4))
    assert t.model.checked == {1, 2, 3, 4} and "（4）" in t.go.text()
    QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier, centre(3))
    assert t.model.checked == {1, 2, 4}

    # select all / none / invert act on the filtered rows only
    t.group.select_group("g")  # odd rows
    t._check_all(True)
    assert t.model.checked == {1, 2, 4} | set(range(1, 20, 2))
    t._invert()
    assert t.model.checked == {2, 4}
    t.group.select_group(None)
    t._check_all(False)
    assert not t.model.checked and t.count.text() == "已选 0 个"

    # the checked state is painted: blue check box in the corner of the cell
    t.model.set_checked([0], True)
    img = grid.viewport().grab().toImage()
    r0 = grid.visualRect(t.proxy.index(0, 0))
    on = img.pixelColor(r0.left() + 2 + 6 + 4, r0.top() + 2 + 6 + 4)
    r1 = grid.visualRect(t.proxy.index(1, 0))
    off = img.pixelColor(r1.left() + 2 + 6 + 4, r1.top() + 2 + 6 + 4)
    assert on.blue() > 200 and on.red() < 120, on.name()
    assert off.red() > 200, off.name()


def test_grid_large_library_is_virtualised(qapp, win):
    import time

    gui, w = win
    t = w.transfer
    calls: list[int] = []
    refs = _refs(5000, calls)
    t0 = time.perf_counter()
    t._show_refs(refs, "file", None)
    qapp.processEvents()
    assert time.perf_counter() - t0 < 1.0
    assert t.proxy.rowCount() == 5000

    # only on-screen (and a screen of prefetch) thumbnails get requested
    assert _wait(qapp, lambda: len(t.thumb_cache) > 0)
    _wait(qapp, lambda: t.thumb_loader.pending_count() == 0, 3)
    assert 0 < t.thumb_loader.requested < 300, t.thumb_loader.requested
    assert len(calls) < 300 and max(calls) < 400
    assert t.model.pixmap(0, request=False) is not None

    # scrolling to the bottom loads the bottom rows, not everything in between
    before = t.thumb_loader.requested
    t.grid.scrollToBottom()
    assert _wait(qapp, lambda: t.model.pixmap(4999, request=False) is not None)
    assert t.thumb_loader.requested - before < 300

    # filtering is cheap and does not rebuild anything
    t0 = time.perf_counter()
    t.search.setText("b4999")
    assert t.proxy.rowCount() == 1
    t.search.setText("b1")
    n = t.proxy.rowCount()
    t.search.setText("")
    t.group.select_group("g")
    assert t.proxy.rowCount() == 2500
    t.group.select_group(None)
    assert time.perf_counter() - t0 < 0.5
    assert n == 1111 and t.proxy.rowCount() == 5000
    t0 = time.perf_counter()
    t._check_all(True)
    assert len(t.checked_refs()) == 5000 and t.count.text() == "已选 5000 个"
    t._invert()
    assert not t.checked_refs()
    assert time.perf_counter() - t0 < 0.5


def test_thumbnail_loader_dedup_hold_and_retain(qapp):
    from PySide6.QtGui import QImage

    from brush_bridge.gui.brush_grid import ThumbnailLoader

    seen = []
    loader = ThumbnailLoader(lambda img: QImage(4, 4, QImage.Format_RGBA8888), max_threads=1)

    def job(k):
        def f():
            seen.append(k)
            return Image.new("L", (4, 4), 255)
        return f

    loader.hold(30)  # e.g. the user is scrolling: nothing starts
    for k in range(10):
        loader.request(k, job(k))
        loader.request(k, job(k))  # duplicates are ignored
    assert loader.requested == 10
    _wait(qapp, lambda: False, 0.1)
    assert seen == [] and loader.pending_count() == 10
    assert loader.retain({7, 8, 9}) == 7  # rows scrolled away are cancelled
    got = []
    loader.ready.connect(lambda k, q: got.append(k))
    loader.resume()
    assert _wait(qapp, lambda: len(got) == 3)
    assert seen == [9, 8, 7]  # most recently requested (= currently on screen) first
    loader.shutdown()
    assert loader.wait()


def test_targets_are_file_formats_only(qapp, win):
    gui, w = win
    t = w.transfer
    t.set_detected([])
    items = [(t.target.itemText(i), t.target.itemData(i)) for i in range(t.target.count())]
    kinds = [(d[0], getattr(d[1], "id", None)) for _, d in items]
    assert all(kind == "codec" for kind, _ in kinds)
    assert "导出为 Clip Studio Paint 笔刷 (.sut)" in [x for x, _ in items]
    writable = {c.id for c in convert.writable_codecs()}
    assert {d[1].id for _, d in items if d[0] == "codec"} == writable
    assert "导出为 通用笔刷分享包 / 中间格式 (.brushpkg)" in [x for x, _ in items]
    i = [x for x, _ in items].index("导出为 Clip Studio Paint 笔刷 (.sut)")
    t.target.setCurrentIndex(i)
    t.set_detected([])
    assert t.target.currentData()[0] == "codec" and t.target.currentData()[1].id == "csp"


def test_package_open_select_export_and_reopen(qapp, win, tmp_path):
    from brush_bridge.core.plugin import codec
    from brush_bridge.formats.brushpkg import write_package, read_package
    gui, w = win
    t = w.transfer
    src = write_package([Brush(name="中文主存档", size_px=31), Brush(name="第二支", size_px=44)],
                        tmp_path / "source.brushpkg")
    t.add_files([src])
    assert _wait(qapp, lambda: t.proxy.rowCount() == 2)
    t._check_all(True)
    brushes, errors = convert.load_brushes(t.checked_refs())
    assert not errors and len(brushes) == 2
    ok, message, files, _ = t._export(codec("brushpkg"), brushes, tmp_path / "saved.brushpkg")
    assert ok and any(p.suffix == ".json" for p in files)
    saved = next(p for p in files if p.suffix == ".brushpkg")
    assert [b.name for b in read_package(saved)] == ["中文主存档", "第二支"]
    t.set_detected([])
    ids = {t.target.itemData(i)[1].id for i in range(t.target.count()) if t.target.itemData(i)[0] == "codec"}
    assert {"brushpkg", "udongman", "csp", "abr", "procreate", "sai2"} <= ids
    t.cancel_button.setEnabled(True)
    t.cancel_button.click()
    assert t.cancel_event.is_set()


def test_group_tree_nested(qapp, win):
    gui, w = win
    t = w.transfer
    groups = ["笔刷包 / B / 常用", "", "笔刷包 / B / 叠加", "笔刷包 / A", "基础", "笔刷包 / B / 常用"]
    refs = [BrushRef(name=f"n{i}", key=str(i), group=g) for i, g in enumerate(groups)]
    t._show_refs(refs, "file", None)
    assert not t.group.isHidden()
    root = t.group.topLevelItem(0)
    assert root.text(0) == "全部笔刷（6）"
    # the app's own order is kept (not sorted), sub groups nest, counts include sub groups
    assert [root.child(i).text(0) for i in range(root.childCount())] == ["笔刷包（4）", "基础（1）", "未分组（1）"]
    pack = root.child(0)
    assert [pack.child(i).text(0) for i in range(pack.childCount())] == ["B（3）", "A（1）"]
    assert [pack.child(0).child(i).text(0) for i in range(2)] == ["常用（2）", "叠加（1）"]

    t.group.select_group("笔刷包 / B")
    assert sorted(t.proxy.source_rows()) == [0, 2, 5]
    t.group.select_group("笔刷包")
    assert sorted(t.proxy.source_rows()) == [0, 2, 3, 5]
    t.group.select_group("")
    assert t.proxy.source_rows() == [1]
    t.group.select_group(None)
    assert t.proxy.rowCount() == 6

    # flat sources hide the tree
    t._show_refs([BrushRef(name="x", key="0")], "file", None)
    assert t.group.isHidden()


def test_picker_dedup_eyedropper_and_bidirectional_csp_sync(qapp, monkeypatch):
    import numpy as np
    from PySide6.QtCore import QPointF, QSize, Qt
    from PySide6.QtTest import QTest
    import brush_bridge.gui.app as gui_app
    from brush_bridge.apps.csp_sync import (
        locate_csp_swatch_from_diff,
        locate_csp_swatch_passive_change,
        resolve_anchor_point,
    )
    from brush_bridge.gui import theme
    from brush_bridge.gui.app import ColorPickerDialog

    calls = []

    def fake_sync_csp(x, y, shortcut=None, exclude_hwnd=0, expected_rgb=None,
                      freeze_seconds=0.6, capture_anchor_out=None):
        calls.append(("csp", expected_rgb))
        if capture_anchor_out is not None:
            capture_anchor_out["anchor"] = {"corner": "bl", "dx": 28, "dy": -60}
        return True, "已同步到 CSP（测试）"

    monkeypatch.setattr(gui_app, "sync_color_to_csp", fake_sync_csp)

    d = ColorPickerDialog()
    d.mode_combo.setCurrentIndex(ColorPickerDialog.MODE_AUTO_CSP)
    d.show()
    qapp.processEvents()

    # 1. Rapid duplicate commits + Enter followed by focus loss must only sync ONCE.
    d.hex_edit.setFocus()
    d.hex_edit.setText("3388CC")
    d.hex_edit.setModified(True)
    QTest.keyClick(d.hex_edit, Qt.Key_Return)
    # Simulate immediate focus loss / tablet duplicate release right after Enter
    d._hex_changed()
    d._on_pick_committed()
    d._on_pick_committed()
    assert _wait(qapp, lambda: len(calls) >= 1, 0.5)
    _wait(qapp, lambda: False, 0.12)
    assert len(calls) == 1
    assert calls[0][1] == (0x33, 0x88, 0xCC)

    # Explicit click on "同步" (force=True) still forces an immediate sync even for the same RGB.
    d.sync_button.click()
    qapp.processEvents()
    assert len(calls) == 2

    # 2. Reverse screen eyedropper updates active slot & HEX without overwriting inactive slot.
    inactive_before = d.swatch.previous.name().lower()
    d.apply_picked_rgb(0xE6, 0x55, 0x22, commit=True)
    assert d.hex_edit.text() == "E65522"
    assert (d.fields["r"].value(), d.fields["g"].value(), d.fields["b"].value()) == (0xE6, 0x55, 0x22)
    assert d.swatch.previous.name().lower() == inactive_before
    assert _wait(qapp, lambda: len(calls) == 3, 0.5)

    # 3. Auto-calibration diff & passive dock swatch detection on synthetic CSP window frames.
    win_rect = (100, 100, 1300, 900)  # 1200x800 CSP window
    before = np.full((800, 1200, 3), 48, dtype=np.uint8)
    after = before.copy()
    # CSP left-toolbar 24x24 foreground swatch near bottom-left (x=18..42, y=710..734)
    before[710:734, 18:42] = (40, 90, 200)
    after[710:734, 18:42] = (230, 85, 34)
    # Also draw a huge 200x200 canvas fill in the middle that must NOT beat the dock swatch
    after[300:500, 500:700] = (230, 85, 34)
    anchor = locate_csp_swatch_from_diff(before, after, win_rect, (230, 85, 34))
    assert anchor is not None and anchor["corner"] == "bl"
    px, py = resolve_anchor_point(win_rect, anchor)
    assert 118 <= px <= 142 and 810 <= py <= 834

    passive = locate_csp_swatch_passive_change(before, after, win_rect)
    assert passive is not None
    p_anchor, p_rgb = passive
    assert p_rgb == (230, 85, 34) and p_anchor["corner"] == "bl"

    # 4. Bidirectional "全程同步 CSP": CSP color change updates picker silently WITHOUT echoing back.
    d.mode_combo.setCurrentIndex(ColorPickerDialog.MODE_LIVE_CSP)
    d._save_csp_anchor(anchor)
    d._poll_pause_until = 0.0
    monkeypatch.setattr(gui_app, "find_csp_window", lambda exclude_hwnd=0: 9999)
    monkeypatch.setattr(gui_app, "get_window_rect", lambda hwnd: win_rect)
    monkeypatch.setattr(gui_app, "is_point_on_window", lambda hwnd, x, y: True)
    monkeypatch.setattr(gui_app, "is_mouse_button_down", lambda: False)
    monkeypatch.setattr(gui_app, "read_uniform_patch_rgb", lambda x, y, radius=3, max_spread=3: (24, 188, 140))

    before_sync_count = len(calls)
    # Two consecutive uniform polls confirm the new CSP color
    d._poll_csp_foreground_color()
    assert d.hex_edit.text() == "E65522"
    d._poll_csp_foreground_color()
    assert d.hex_edit.text() == "18BC8C"
    assert (d.fields["r"].value(), d.fields["g"].value(), d.fields["b"].value()) == (24, 188, 140)
    _wait(qapp, lambda: False, 0.08)
    # Crucial: incoming CSP color change must NEVER fire outgoing sync_color_to_csp!
    assert len(calls) == before_sync_count
    d.close()

    # 5. Interactive dark-blue starfield & frosted glass blur smoke check
    sf = theme.Starfield()
    sz = QSize(640, 420)
    sf.set_pointer(QPointF(220.0, 180.0), sz, burst=True)
    assert sf.step(0.03, sz) is True
    blurred = sf.blurred_pixmap(sz, 1.0)
    assert not blurred.isNull() and blurred.width() == 640


def test_safe_filename_and_output_path_windows_edge_cases(tmp_path):
    from brush_bridge.core.system import safe_filename, safe_output_path

    assert safe_filename("嘉玛   画笔 ") == "嘉玛   画笔"
    assert safe_filename("尾部带点...") == "尾部带点"
    assert safe_filename('斜杠1/2:星*问?"<管>|') == "斜杠1_2_星_问___管__"
    # Truncating at 120 characters must never re-expose a trailing space or dot.
    assert not safe_filename("a" * 119 + " tail").endswith((" ", "."))
    assert not safe_filename("a" * 119 + ".tail").endswith((" ", "."))
    # Windows reserved device names must be escaped.
    for reserved in ("CON", "prn", "Aux", "nul", "COM1", "lpt9", "NUL.txt"):
        cleaned = safe_filename(reserved)
        assert cleaned.startswith("_")

    sai_exts = (".saitdat", ".bmp", ".ini")
    assert safe_output_path(tmp_path / "嘉玛   画笔 .saitdat", known_suffixes=sai_exts) == tmp_path / "嘉玛   画笔.saitdat"
    assert safe_output_path(tmp_path / "尾部带点..saitdat", known_suffixes=sai_exts) == tmp_path / "尾部带点.saitdat"
    assert safe_output_path(tmp_path / "嘉玛   画笔 ", known_suffixes=sai_exts) == tmp_path / "嘉玛   画笔"
    assert safe_output_path(tmp_path / "笔刷 v1.2", known_suffixes=sai_exts) == tmp_path / "笔刷 v1.2"
    assert safe_output_path(tmp_path / "笔刷 v1.2.sut", known_suffixes=(".sut",)) == tmp_path / "笔刷 v1.2.sut"
    assert safe_output_path(tmp_path / "NUL.abr", known_suffixes=(".abr",)) == tmp_path / "_NUL.abr"


def test_export_trailing_space_and_special_names_all_codecs(tmp_path):
    from brush_bridge.core.imaging import round_tip
    from brush_bridge.core.model import Brush
    from brush_bridge.core.plugin import load_plugins
    from brush_bridge.formats.images import ImagesCodec
    from brush_bridge.formats.sai2 import Sai2Codec

    load_plugins()
    tricky_names = ["嘉玛   画笔 ", "尾部带点.", "冒号:星号*画笔", "NUL"]
    for idx, name in enumerate(tricky_names):
        b = Brush(name=name, tips=[round_tip(48, 0.8)], size_px=48.0, spacing=0.2)
        for c in convert.writable_codecs():
            ext = c.extensions[0] if c.extensions else ""
            out_path = tmp_path / f"case_{idx}" / c.id / (name + ext)
            res = convert.export_detailed([b], c.id, out_path)
            assert res.ok, f"export failed for {name!r} -> {c.id}: {res.entries}"
            assert res.files and all(p.is_file() for p in res.files), f"missing files for {name!r} -> {c.id}"
            assert res.report_path is not None and res.report_path.is_file()
            assert not res.report_path.stem.endswith(" ")

    # Direct codec calls with folder-style trailing space/dot names must also succeed.
    b = Brush(name="嘉玛   画笔 ", tips=[round_tip(32, 0.8)], size_px=32.0, spacing=0.2)
    for bad_dir in ("嘉玛   画笔 ", "尾部带点.", "NUL"):
        sai_files = Sai2Codec().write([b], tmp_path / "direct_sai2" / bad_dir)
        assert len(sai_files) >= 2 and all(f.is_file() for f in sai_files)
        img_files = ImagesCodec().write([b], tmp_path / "direct_images" / bad_dir)
        assert len(img_files) >= 1 and all(f.is_file() for f in img_files)


def test_gui_export_sanitizes_default_save_filename(qapp, tmp_path, monkeypatch):
    from pathlib import Path
    from PySide6.QtWidgets import QFileDialog

    from brush_bridge.core.imaging import round_tip
    from brush_bridge.core.model import Brush, BrushRef
    from brush_bridge.core.plugin import load_plugins
    from brush_bridge.gui import app as gui_app

    load_plugins()
    monkeypatch.setenv("BRUSH_BRIDGE_EXPORT_DIR", str(tmp_path))
    win = gui_app.MainWindow()
    brush = Brush(name="嘉玛   画笔 / 1:2* ", tips=[round_tip(32, 0.8)], size_px=32.0, spacing=0.2)
    ref = BrushRef(name=brush.name, key="k0", loader=lambda: brush)
    win.transfer._show_refs([ref], "file", None)
    win.transfer._check_all(True)

    captured: list[str] = []

    def fake_save_dialog(_parent, _title, default_path, _filter):
        captured.append(default_path)
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", fake_save_dialog)
    win.transfer._go()
    win.close()

    assert len(captured) == 1
    suggested = Path(captured[0])
    assert suggested.parent == tmp_path / "导出"
    assert not suggested.stem.endswith((" ", "."))
    assert all(ch not in suggested.name for ch in ':*?"<>|')


def test_star_timer_stops_when_starfield_settles_and_resize_debounces_blur(qapp, monkeypatch):
    from PySide6.QtGui import QPaintEvent
    from brush_bridge.gui import app as gui_app, theme

    window = gui_app.MainWindow()
    window.resize(900, 640)
    window.show()
    qapp.processEvents()

    # Simulate interactive (non-offscreen) tick settling to 0 FPS idle
    monkeypatch.setattr(theme, "is_offscreen", lambda: False)
    monkeypatch.setattr(window._starfield, "step", lambda _dt, _size: False)
    monkeypatch.setattr(window.transfer.thumb_loader, "busy", lambda: False)

    window._star_timer.start()
    window._on_star_tick()
    assert not window._star_timer.isActive()

    # Warm initial blur cache, then verify live resize reuses stale cache without PIL GaussianBlur
    window._starfield.blurred_pixmap(window.size(), window.devicePixelRatioF(), allow_stale_scale=False)
    calls: list[bool] = []
    orig_blurred = window._starfield.blurred_pixmap

    def tracked_blurred(size, dpr=1.0, allow_stale_scale=False):
        calls.append(bool(allow_stale_scale))
        return orig_blurred(size, dpr, allow_stale_scale=allow_stale_scale)

    monkeypatch.setattr(window._starfield, "blurred_pixmap", tracked_blurred)
    window.resize(940, 680)
    assert window._resize_blur_timer.isActive()
    window.paintEvent(QPaintEvent(window.rect()))
    assert calls and calls[-1] is True

    assert _wait(qapp, lambda: not window._resize_blur_timer.isActive(), 0.5)
    window.paintEvent(QPaintEvent(window.rect()))
    assert calls[-1] is False
    window.close()


def test_find_csp_window_process_verification_and_dual_swatch_sync(qapp, monkeypatch):
    import numpy as np
    from brush_bridge.apps import csp_sync
    from brush_bridge.gui import app as gui_app

    # 1. Process-verified find_csp_window ignores browser tabs with "Clip Studio Paint" in title
    if hasattr(csp_sync.ctypes, "WINFUNCTYPE"):
        monkeypatch.setattr(csp_sync.sys, "platform", "win32")
        windows = [101, 102, 103]
        areas = {101: 1920 * 1080, 102: 1400 * 900, 103: 400 * 300}
        exes = {101: "chrome.exe", 102: "clipstudiopaint.exe", 103: "clipstudiopaint.exe"}
        titles = {101: "Clip Studio Paint Tutorial - Chrome", 102: "画布 1", 103: "色轮"}

        class FakeUser32:
            def EnumWindows(self, callback, value):
                for hwnd in windows:
                    callback(hwnd, value)

            def IsWindowVisible(self, _hwnd):
                return True

            def IsIconic(self, _hwnd):
                return False

            def GetWindowTextLengthW(self, hwnd):
                return len(titles[hwnd])

            def GetWindowTextW(self, hwnd, buffer, _length):
                buffer.value = titles[hwnd]

        with monkeypatch.context() as mp:
            mp.setattr(csp_sync.ctypes, "windll", type("W", (), {"user32": FakeUser32()})(), raising=False)
            mp.setattr(csp_sync, "_window_area", lambda h: areas[h])
            mp.setattr(csp_sync, "_process_exe_basename", lambda h: exes[h])
            assert csp_sync.find_csp_window() == 102

    # 2. Adjacent sub-swatch auto-discovery near main swatch
    frame = np.full((200, 200, 3), 48, dtype=np.uint8)
    frame[120:144, 18:42] = (220, 60, 40)   # Main swatch
    frame[136:160, 34:58] = (30, 140, 230)  # Overlapping Sub swatch (bottom-right)
    win_rect = (0, 0, 200, 200)
    main_anc = csp_sync.make_anchor_from_point(win_rect, 28, 130)
    sub_anc = csp_sync.locate_csp_sub_swatch_near_main(
        frame, win_rect, main_anc, (220, 60, 40), expected_sub_rgb=(30, 140, 230)
    )
    assert sub_anc is not None
    sx, sy = csp_sync.resolve_anchor_point(win_rect, sub_anc)
    assert 34 <= sx <= 58 and 136 <= sy <= 160

    # 3. Anchor survives >= 12 consecutive missed reads (hover / popup / transparent checkerboard)
    dialog = gui_app.ColorPickerDialog()
    dialog.show()
    qapp.processEvents()
    dialog.mode_combo.setCurrentIndex(dialog.MODE_LIVE_CSP)
    dialog._save_csp_anchor({"corner": "tl", "dx": 40, "dy": 40}, slot=0)
    dialog._save_csp_anchor({"corner": "tl", "dx": 80, "dy": 40}, slot=1)
    dialog._poll_pause_until = 0.0

    monkeypatch.setattr(gui_app, "find_csp_window", lambda exclude_hwnd=0: 321)
    monkeypatch.setattr(gui_app, "get_window_rect", lambda _hwnd: (0, 0, 500, 400))
    monkeypatch.setattr(gui_app, "is_point_on_window", lambda _h, _x, _y: True)
    monkeypatch.setattr(gui_app, "is_mouse_button_down", lambda: False)
    monkeypatch.setattr(gui_app, "read_uniform_patch_rgb", lambda *_a, **_kw: None)

    for _ in range(15):
        dialog._poll_csp_foreground_color()
    assert dialog._csp_anchor == {"corner": "tl", "dx": 40, "dy": 40}
    assert dialog._csp_sub_anchor == {"corner": "tl", "dx": 80, "dy": 40}

    # 4. Dual-swatch incoming polling updates BOTH Main (slot 0) and Sub (slot 1) without echoing
    sent_calls = []

    def fake_sync_csp(*args, **kwargs):
        sent_calls.append(kwargs)
        return True, "ok"

    monkeypatch.setattr(gui_app, "sync_color_to_csp", fake_sync_csp)
    samples = iter([(18, 92, 210), (240, 180, 45), (18, 92, 210), (240, 180, 45)])
    monkeypatch.setattr(gui_app, "read_uniform_patch_rgb", lambda *_a, **_kw: next(samples))

    dialog._poll_csp_foreground_color()
    dialog._poll_csp_foreground_color()
    assert dialog._rgb_for_slot(0) == (18, 92, 210)
    assert dialog._rgb_for_slot(1) == (240, 180, 45)
    assert len(sent_calls) == 0

    # 5. Outgoing Sub-slot sync passes target_slot=1 & swap_shortcut, and swap button sends swap key to CSP
    dialog.swatch.active_slot = 1
    dialog._on_slot_switched(1)
    assert len(sent_calls) == 0  # merely switching slot to inspect must NOT overwrite CSP main color
    dialog.sync_to_target(force=True)
    assert len(sent_calls) == 1
    assert sent_calls[-1]["target_slot"] == 1
    assert sent_calls[-1]["swap_shortcut"] == dialog.csp_swap_shortcut

    swap_keys = []
    monkeypatch.setattr(gui_app, "send_shortcut_to_csp", lambda sc, exclude_hwnd=0: swap_keys.append(sc) or True)
    dialog._on_slots_swapped()
    assert swap_keys == [dialog.csp_swap_shortcut]
    dialog.close()


def test_csp_sut_lag_optimizer_and_prerelease_meta_and_about_dialog(qapp, tmp_path):
    from pathlib import Path
    import sqlite3
    from PIL import Image
    from brush_bridge import __version__, meta
    from brush_bridge.core.model import Brush, DualTip, EdgeEffect, Texture, WetMix
    from brush_bridge.formats.csp import CspCodec
    from brush_bridge.formats.csp_optimize import analyze_sut, optimize_sut_file
    from brush_bridge.gui.app import AboutSponsorDialog, MainWindow

    assert __version__ == "0.7.5"

    # 1. Create a heavy synthetic .sut with 1200x1200 tip, 1024x1024 texture & dual tip, dense spacing, watercolor border & mixing
    big_tip = Image.new("L", (1200, 1200), 220)
    big_tex = Image.new("L", (1024, 1024), 180)
    big_dual = Image.new("L", (900, 900), 200)
    heavy = Brush(
        name="超重厚涂大笔刷",
        size_px=280.0,
        spacing=0.02,
        tips=[big_tip],
        texture=Texture(image=big_tex, depth=0.7),
        dual=DualTip(image=big_dual, size_px=140.0),
        edge=EdgeEffect(opacity=0.65, darken=0.5),
        wet=WetMix(enabled=True, mix=0.6, load=0.5),
    )
    src_sut = tmp_path / "heavy_test.sut"
    CspCodec().write([heavy], src_sut)
    with sqlite3.connect(str(src_sut)) as conn:
        cols = {row[1] for row in conn.execute('PRAGMA table_info("Variant")')}
        updates = []
        if "BrushUseWaterColor" in cols:
            updates.append('"BrushUseWaterColor" = 1')
        if "BrushMixColor" in cols:
            updates.append('"BrushMixColor" = 1')
        if "BrushInterval" in cols:
            updates.append('"BrushInterval" = 2.0')
        if updates:
            conn.execute(f'UPDATE "Variant" SET {", ".join(updates)}')
            conn.commit()
    orig_bytes = src_sut.read_bytes()

    report = analyze_sut(src_sut)
    assert report.level in ("可优化", "易卡顿")
    assert report.max_tip_px == 1200
    assert report.issues

    # Balanced mode: preserves native MaterialFile while tuning SQLite parameters; never overwrites original
    out_dir = tmp_path / "optimized"
    bal_path, bal_changes = optimize_sut_file(src_sut, out_dir, mode="balanced", reencode_large_materials=False)
    assert bal_path.is_file() and bal_path != src_sut
    assert src_sut.read_bytes() == orig_bytes
    assert bal_changes
    read_bal = CspCodec().read(bal_path)
    assert len(read_bal) == 1 and read_bal[0].tips[0].size == (1200, 1200)

    # Aggressive mode + reencode_large_materials=True: shrinks 1200x1200 tip down to <= 512px
    agg_path, agg_changes = optimize_sut_file(src_sut, out_dir, mode="aggressive", reencode_large_materials=True)
    assert agg_path.is_file() and agg_path != bal_path
    assert any("512" in c or "缩减" in c for c in agg_changes)
    read_agg = CspCodec().read(agg_path)
    assert len(read_agg) == 1 and max(read_agg[0].tips[0].size) <= 512
    assert src_sut.read_bytes() == orig_bytes

    # 2. Verify GUI UtilityPage CspBrushOptimizeCard + AboutSponsorDialog
    win = MainWindow()
    card = win.tools.csp_optimize_card
    card.load_paths([src_sut])
    assert card.export_button.isEnabled()
    assert card.files.count() == 1

    about = AboutSponsorDialog(__version__, win)
    assert "CanderFlower" in meta.CREDITS_LINE and "askir" in meta.CREDITS_LINE
    about._copy_email()
    assert qapp.clipboard().text() == meta.FEEDBACK_EMAIL
    about.close()
    win.close()

    # 3. Verify LICENSE, THIRD_PARTY_ZH.md, and static download site compliance
    repo_root = Path(__file__).resolve().parents[1]
    lic = (repo_root / "LICENSE").read_text(encoding="utf-8")
    assert "CanderFlower" in lic and "askir" in lic

    tp = (repo_root / "docs" / "THIRD_PARTY_ZH.md").read_text(encoding="utf-8")
    assert "LGPL-3.0" in tp and "CanderFlower" in tp and "askir" in tp

    site_html = (repo_root / "site" / "index.html").read_text(encoding="utf-8")
    assert "MyPaint" in site_html and "Infinite Painter" not in site_html
    assert "SITE_CONFIG" in site_html and ("严禁" in site_html or "倒卖" in site_html)
    assert "dl-modal" in site_html and "dl-agree-check" in site_html and "dl-confirm-btn" in site_html
    assert "pan.baidu.com" in site_html and "pwd=c2ca" in site_html
    for tester in ("怎见青山", "红辣椒大王", "小亚", "77", "茉莉白团", "Elowen_e", "希治阁"):
        assert tester in site_html and tester in meta.TESTER_THANKS
    assert "解除锁定" in site_html and "免安装便携版" in site_html


def test_updater_manifest_fallback_and_gui_dialogs(qapp, tmp_path):
    import io
    import json
    from pathlib import Path
    from urllib.error import URLError
    from PySide6.QtCore import QSettings

    from brush_bridge.core import updater
    from brush_bridge.gui.app import AboutSponsorDialog, MainWindow, UpdateNoticeDialog

    # 1. Version comparison
    assert updater.parse_version("v0.7.2-user") == (0, 7, 2)
    assert updater.is_newer_version("0.7.2", "0.7.1")
    assert not updater.is_newer_version("0.7.1", "0.7.1")
    assert not updater.is_newer_version("0.7.0", "0.7.1")

    # 2. Website manifest parsing (including real site/update.json)
    repo_root = Path(__file__).resolve().parents[1]
    site_manifest = json.loads((repo_root / "site" / "update.json").read_text(encoding="utf-8"))
    parsed_site = updater.parse_manifest_payload(site_manifest)
    assert parsed_site is not None and updater.parse_version(parsed_site.version) >= (0, 7, 1)

    class _FakeResp:
        def __init__(self, payload: dict):
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self):
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    # 3. Primary manifest fetch
    manifest_payload = {
        "version": "0.7.2",
        "date": "2026-12-10",
        "title": "Brush Bridge v0.7.2 更新公告",
        "highlights": ["修复画世界 v8 自制素材", "修复 SAI2 导出导入"],
        "notes": "推荐国内用户走网盘分流。",
        "website_url": "https://brush.fallencinder.online/",
        "mirror_url": "https://pan.baidu.com/example",
    }
    info = updater.check_for_updates(
        "0.7.1",
        opener=lambda req, timeout=5.0: _FakeResp(manifest_payload),
    )
    assert info is not None and info.version == "0.7.2" and info.source == "manifest"
    assert "修复画世界 v8 自制素材" in info.announcement_text()

    # 4. GitHub Releases API fallback when website manifest fails
    def fallback_opener(req, timeout=5.0):
        if "update.json" in req.full_url:
            raise URLError("offline")
        return _FakeResp({
            "tag_name": "v0.7.3-user",
            "name": "v0.7.3 Release",
            "published_at": "2026-12-12T00:00:00Z",
            "body": "Fallback release notes",
            "html_url": "https://github.com/Askir-Deioy/brush-bridge/releases/tag/v0.7.3-user",
        })

    fb = updater.check_for_updates("0.7.1", opener=fallback_opener)
    assert fb is not None and fb.version == "0.7.3" and fb.source == "github"

    # 5. Dismissible UpdateNoticeDialog & AboutSponsorDialog persistence with isolated QSettings
    ini = QSettings(str(tmp_path / "update_test.ini"), QSettings.IniFormat)
    assert updater.should_auto_check(ini) is True

    dlg_skip = UpdateNoticeDialog(info, "0.7.1", settings=ini)
    dlg_skip.skip_btn.click()
    assert updater.skipped_version(ini) == "0.7.2"
    assert updater.should_auto_check(ini) is True

    dlg_off = UpdateNoticeDialog(info, "0.7.1", settings=ini)
    dlg_off.disable_btn.click()
    assert updater.should_auto_check(ini) is False

    # AboutSponsorDialog reflects persisted setting & can toggle it back on and manually check
    about = AboutSponsorDialog("0.7.1", settings=ini, update_checker=lambda: info)
    assert about.auto_update_check.isChecked() is False
    about.auto_update_check.setChecked(True)
    assert updater.should_auto_check(ini) is True
    about.check_update_btn.click()
    assert _wait(qapp, lambda: about._update_dialog is not None, 2.0)
    assert "0.7.2" in about._update_dialog.windowTitle()
    about._update_dialog.close()
    about.close()

    # 6. MainWindow startup auto-check skips ignored version and disabled setting, pops for newer
    win = MainWindow()
    win.settings = ini
    win._update_checker = lambda: info
    # 0.7.2 is skipped -> must NOT pop
    win._maybe_check_updates()
    _wait(qapp, lambda: False, 0.15)
    assert win._update_dialog is None
    # Unskip -> must pop
    updater.set_skipped_version(ini, "")
    win._maybe_check_updates()
    assert _wait(qapp, lambda: win._update_dialog is not None, 2.0)
    win._update_dialog.close()
    # UtilityPage SAI2 external import buttons exist and are disabled before SAI2 is loaded
    assert hasattr(win.tools, "import_folder_button") and hasattr(win.tools, "import_files_button")
    assert hasattr(win.tools, "group_combo")
    win.close()








@pytest.mark.parametrize("source,target", [
    ("csp", "procreate"), ("procreate", "csp"), ("csp", "csp"),
    ("procreate", "procreate"), ("abr", "abr"), ("csp", "abr"),
])
@pytest.mark.parametrize("detailed", [False, True])
def test_export_inverted_texture(tmp_path, source, target, detailed):
    from brush_bridge.core.model import Texture
    from brush_bridge.core.plugin import codec

    grain = Image.new("L", (128, 128), 37)
    grain.paste(214, (64, 0, 128, 128))
    src = convert.export([Brush("Ink", texture=Texture(grain, name="Paper"))], source, tmp_path / "src")[0]
    brush = codec(source).read(src)[0]
    native = brush.source.native
    assert native
    pixels = brush.texture.image.tobytes()
    notes = list(brush.notes)
    path = tmp_path / "out"
    if detailed:
        result = convert.export_detailed([brush], target, path, invert_texture=True)
        assert result.ok, result.entries
        row = result.entries[0]
        assert "已按用户选项对纹理执行黑白反相。" in row["warnings"]
        assert not any("反相" in loss["message"] for loss in row["losses"])
        files = result.files
    else:
        files = convert.export([brush], target, path, invert_texture=True)
    image = codec(target).read(files[0])[0].texture.image.convert("L")
    assert [image.getpixel((image.width * x // 4, image.height // 2)) for x in (1, 3)] == [218, 41]
    assert brush.texture.image.tobytes() == pixels
    assert brush.source.native is native and native and brush.notes == notes


@pytest.mark.parametrize("target,suffix", [
    ("abr", ".abr"), ("procreate", ".brush"), ("csp", ".sut"), ("krita", ".bundle"),
    ("krita", ".kpp"), ("sai2", ".saitdat"), ("gimp", ".gbr"), ("mypaint", ".myb"),
    ("images", ".png"), ("brushpkg", ".brushpkg"),
])
def test_duplicate_brushset_exports(tmp_path, target, suffix):
    from brush_bridge.core.plugin import codec

    src = convert.export([Brush("Ink"), Brush("Ink"), Brush("Ink", size_px=71)],
                         "procreate", tmp_path / "src.brushset")[0]
    brushes = codec("procreate").read(src)
    result = convert.export_detailed(brushes, target, tmp_path / ("out" + suffix))
    assert result.ok and result.succeeded == 3, result.entries
    if target in {"abr", "procreate", "brushpkg"} or suffix == ".bundle":
        assert len(result.files) == 1 and len(codec(target).read(result.files[0])) == 3
    else:
        paths = [p for p in result.files if p.suffix == suffix]
        assert len(set(paths)) == 3


def test_invert_dual_and_textureless(tmp_path):
    from brush_bridge.core.imaging import invert_brush_textures
    from brush_bridge.core.model import Texture, DualTip
    from brush_bridge.core.plugin import codec

    brush = Brush("Plain")
    brush.source.native = {"original": b"data"}
    assert not invert_brush_textures(brush)
    for export in (convert.export, convert.export_detailed):
        out = export([brush], "brushpkg", tmp_path / export.__name__, invert_texture=True)
        files = out.files if hasattr(out, "files") else out
        saved = codec("brushpkg").read(files[0])[0]
        assert saved.source.native == brush.source.native == {"original": b"data"}
        assert saved.notes == brush.notes == [] and not brush.source.fingerprint
    brush.dual = DualTip(Image.new("L", (8, 8)), texture=Texture(Image.new("RGB", (8, 8), "white")))
    assert invert_brush_textures(brush)
    assert brush.dual.texture.image.mode == "L" and brush.dual.texture.image.getextrema() == (0, 0)
    assert not brush.source.native
    brush.texture = Texture(Image.new("L", (8, 8), 7))
    assert invert_brush_textures(brush)
    assert brush.texture.image.getextrema() == (248, 248)
    assert brush.dual.texture.image.getextrema() == (255, 255)


def _large_brush():
    from brush_bridge.core.model import DualTip

    b = Brush("Large", size_px=150, min_size_px=70, max_size_px=200,
              tips=[Image.new("L", (800, 400)), Image.new("L", (8, 4))],
              tip_colors=[Image.new("RGBA", (800, 400)), Image.new("RGBA", (8, 4))],
              dual=DualTip(Image.new("L", (300, 600)), size_px=120))
    b.source.native = {"original": b"raw"}
    return b


def _assert_limited(b):
    from brush_bridge.core.reporting import _losses

    assert b.size_px == b.max_size_px == b.min_size_px == b.dual.size_px == 35.5
    for images in (b.tips, b.tip_colors):
        assert [im.size for im in images] == [(256, 128), (8, 4)]
    assert b.tip_colors[0].mode == "RGBA" and b.dual.image.size == (128, 256)
    assert not b.source.native and not _losses(b)
    assert sum("已按用户选项" in note for note in b.notes) == 2


def test_apply_brush_limits():
    from brush_bridge.core.imaging import apply_brush_limits

    b = _large_brush()
    native = b.source.native
    for size, side in [(None, None), (0, -1), (200, 800)]:
        assert not apply_brush_limits(b, max_size_px=size, max_tip_px=side)
        assert b.source.native is native and not b.notes
    assert apply_brush_limits(b, max_size_px=35.5, max_tip_px=256)
    assert not apply_brush_limits(b, max_size_px=35.5, max_tip_px=256)
    _assert_limited(b)


@pytest.mark.parametrize("field", ["max_size_px", "min_size_px", "dual", "tips", "tip_colors", "dual_image"])
def test_single_limit_change_disables_native_replay(field):
    from brush_bridge.core.imaging import apply_brush_limits
    from brush_bridge.core.model import DualTip

    b = Brush("One", size_px=30, max_size_px=40)
    b.source.native = {"original": b"raw"}
    if field in ("max_size_px", "min_size_px"):
        setattr(b, field, 60)
    elif field in ("dual", "dual_image"):
        b.dual = DualTip(Image.new("L", (60 if field == "dual_image" else 10, 10)),
                         size_px=60 if field == "dual" else 30)
    else:
        getattr(b, field).append(Image.new("L", (60, 10)))
    assert apply_brush_limits(b, max_size_px=40, max_tip_px=40)
    assert not b.source.native and len(b.notes) == 1 and b.size_px == 30
    assert not apply_brush_limits(b, max_size_px=40, max_tip_px=40)


@pytest.mark.parametrize("detailed", [False, True])
@pytest.mark.parametrize("limited", [False, True])
def test_export_brush_limits(tmp_path, detailed, limited):
    from brush_bridge.core.plugin import codec

    b = _large_brush()
    dst = tmp_path / "limits.brushpkg"
    opts = dict(max_size_px=35.5, max_tip_px=256) if limited else dict(max_size_px=200, max_tip_px=800)
    if detailed:
        result = convert.export_detailed([b], "brushpkg", dst, **opts)
        assert result.ok and not result.entries[0]["losses"]
    else:
        convert.export([b], "brushpkg", dst, **opts)
    [out] = codec("brushpkg").read(dst)
    if limited:
        _assert_limited(out)
    else:
        assert out.source.native == b.source.native and not out.notes
    assert (b.size_px, b.min_size_px, b.max_size_px, b.dual.size_px) == (150, 70, 200, 120)
    assert b.tips[0].size == b.tip_colors[0].size == (800, 400)
    assert b.dual.image.size == (300, 600) and b.source.native == {"original": b"raw"} and not b.notes


def test_cli_brush_limits(tmp_path):
    from brush_bridge import cli
    from brush_bridge.core.plugin import codec

    src = convert.export([_large_brush()], "brushpkg", tmp_path / "input.brushpkg")[0]
    dst = tmp_path / "out.brushpkg"
    assert cli.main(["convert", str(src), "--to", "brushpkg", "-o", str(dst),
                     "--max-size-px", "35.5", "--max-tip-px", "256"]) == 0
    _assert_limited(codec("brushpkg").read(dst)[0])


def test_gui_brush_limits(qapp, tmp_path, monkeypatch):
    from brush_bridge.gui import app

    monkeypatch.setenv("BRUSH_BRIDGE_EXPORT_DIR", str(tmp_path))
    window = app.MainWindow()
    page, tools = window.transfer, window.tools
    for size, tip in [(page.max_size_px, page.max_tip_px), (tools.sai2_max_size_px, tools.sai2_max_tip_px)]:
        assert (size.minimum(), size.maximum(), size.singleStep(), size.value()) == (0, 5000, 5, 0)
        assert size.specialValueText() == "不限制" and size.suffix() == " px"
        assert tip.currentData() == 0 and [tip.itemData(i) for i in range(tip.count())] == [0, 512, 256, 1024]
        size.setValue(45)
        tip.setCurrentIndex(2)
    page._show_refs(_refs(1), "file", None)
    page._check_all(True)
    page.target.setCurrentIndex(next(i for i in range(page.target.count())
                                     if page.target.itemData(i) and page.target.itemData(i)[1].id == "images"))
    calls = []
    monkeypatch.setattr(app.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "out.png"), ""))
    monkeypatch.setattr(page, "_run_transfer", lambda refs, run, **kw: run([], []))
    monkeypatch.setattr(page, "_export", lambda *a, **kw: calls.append(kw))
    page._go()
    tools.install = object()
    monkeypatch.setattr(tools, "_selected_ref", lambda: _refs(1)[0])
    monkeypatch.setattr(tools, "_run_sai2_install", lambda work, *a: work())
    adapter = app.plugin_app("sai2")
    for method in ("install", "install_files"):
        monkeypatch.setattr(adapter, method, lambda *a, **kw: calls.append(kw))
    tools._install_selected()
    tools._import_sai2_paths([tmp_path])
    window.close()
    assert [(kw["max_size_px"], kw["max_tip_px"]) for kw in calls] == [(45, 256)] * 3


def test_gui_invert_texture_option(qapp, tmp_path, monkeypatch):
    from brush_bridge.gui import app

    monkeypatch.setenv("BRUSH_BRIDGE_EXPORT_DIR", str(tmp_path))
    window = app.MainWindow()
    page = window.transfer
    assert page.invert_texture.text() == "纹理反相（黑白反转）"
    assert not page.invert_texture.isChecked()
    page.invert_texture.setChecked(True)
    page._show_refs(_refs(1), "file", None)
    page._check_all(True)
    page.target.setCurrentIndex(next(i for i in range(page.target.count())
                                     if page.target.itemData(i) and page.target.itemData(i)[1].id == "images"))
    monkeypatch.setattr(app.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "out.png"), ""))
    captured = {}
    monkeypatch.setattr(page, "_run_transfer", lambda refs, run, **kw: run([], []))
    monkeypatch.setattr(page, "_export", lambda *a, **kw: captured.update(kw))
    page._go()
    window.close()
    assert captured["invert_texture"] is True


def test_cli_invert_texture(tmp_path):
    from brush_bridge import cli
    from brush_bridge.core.model import Texture
    from brush_bridge.core.plugin import codec

    src = convert.export([Brush("Ink", texture=Texture(Image.new("L", (16, 16), 35)))],
                         "brushpkg", tmp_path / "input.brushpkg")[0]
    dst = tmp_path / "out.brushpkg"
    assert cli.main(["convert", str(src), "--to", "brushpkg", "-o", str(dst), "--invert-texture"]) == 0
    assert codec("brushpkg").read(dst)[0].texture.image.getextrema() == (220, 220)


@pytest.mark.parametrize("detailed", [False, True])
def test_mypaint_preserves_existing_preview_and_pairs(tmp_path, detailed):
    from brush_bridge.formats.mypaint import preview_path

    existing = tmp_path / "Ink_prev.png"
    existing.write_bytes(b"keep")
    brushes = [Brush("Ink"), Brush("Ink")]
    if detailed:
        result = convert.export_detailed(brushes, "mypaint", tmp_path / "out.myb")
        assert result.ok, result.entries
        files = result.files
    else:
        files = convert.export(brushes, "mypaint", tmp_path / "out.myb")
    assert existing.read_bytes() == b"keep"
    outputs = [p for p in files if p.suffix == ".myb"]
    assert len(set(outputs)) == 2
    assert all(preview_path(p) in files and preview_path(p).is_file() for p in outputs)


def test_sai2_file_export_reports_skipped_brush(tmp_path, monkeypatch):
    from brush_bridge.formats import sai2

    original = sai2.choose_mode

    def choose_mode(brush):
        if brush.name == "Bad":
            raise ValueError("invalid brush")
        return original(brush)

    monkeypatch.setattr(sai2, "choose_mode", choose_mode)
    with pytest.raises(ValueError, match="Bad.*invalid brush"):
        convert.export([Brush("Good"), Brush("Bad")], "sai2", tmp_path / "tools")
