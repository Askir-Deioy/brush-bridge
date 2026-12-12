import json
import os
import socket
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
import zipfile
from pathlib import Path
from textwrap import dedent

import pytest

from brush_bridge.core import patches, plugin
from brush_bridge.core.model import Brush
from brush_bridge.core.reporting import export_detailed


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "patch_template"
EXAMPLE_ID = "com.brushbridge.example-template"
VALID_MANIFEST = {"id": "test.patch", "name": "测试补丁", "version": "1.0.0",
                  "api_version": "1", "entry": "plugin.py"}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    home = tmp_path / "patches"
    monkeypatch.setenv("BRUSH_BRIDGE_PATCH_HOME", str(home))
    monkeypatch.delenv("BRUSH_BRIDGE_PATCH_DIR", raising=False)
    monkeypatch.delenv("BRUSH_BRIDGE_SAFE_MODE", raising=False)
    monkeypatch.setattr(patches, "_safe_mode", False)
    monkeypatch.setattr(patches, "portable_patches_dir", lambda: tmp_path / "portable")
    manager = patches.PatchManager(state_file=tmp_path / "state" / "patches_state.json",
                                   runtime_dir=tmp_path / "runtime")
    monkeypatch.setattr(patches, "_manager", manager)
    yield manager
    manager.unload_all_patches()


def _patch(root, patch_id="test.patch", code="def register(ctx): pass", **fields):
    root.mkdir(parents=True)
    manifest = {**VALID_MANIFEST, "id": patch_id, **fields}
    (root / "patch.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "plugin.py").write_text(dedent(code), encoding="utf-8")
    return root


def _pack_example(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("patch.json", "plugin.py", "README.md", "LICENSE"):
            archive.write(EXAMPLE / name, name)
    return path


def _rpc(client, descriptor, **request):
    payload = {"jsonrpc": "2.0", "id": 7, "method": "example.ping", "token": descriptor["token"], **request}
    client.write(json.dumps(payload).encode("utf-8") + b"\n")
    client.flush()
    return json.loads(client.readline())


def test_manifest():
    manifest = patches.PatchManifest.from_dict({
        **VALID_MANIFEST, "entry": "src/plugin.py", "min_app_version": "v0.7.2",
        "target_apps": ["csp", "krita"], "capabilities": ["app_bridge"],
    })
    assert manifest.target_apps == ("csp", "krita")
    assert manifest.capabilities == ("app_bridge",)
    assert manifest.permissions == ()


@pytest.mark.parametrize("fields,match", [
    ({"id": "Bad-ID"}, "ID"),
    ({"id": "a"}, "ID"),
    ({"id": "bad.id\n"}, "ID"),
    ({"api_version": "2"}, "API 2"),
    ({"api_version": 1}, "api_version"),
    ({"entry": "src/../plugin.py"}, "路径"),
    ({"entry": "/plugin.py"}, "路径"),
    ({"entry": "C:/plugin.py"}, "路径"),
    ({"entry": "src\\..\\plugin.py"}, "路径"),
    ({"entry": "plugin.txt"}, ".py"),
    ({"min_app_version": "999.0"}, "999.0"),
    ({"min_app_version": "invalid"}, "min_app_version"),
    ({"permissions": "network"}, "permissions"),
])
def test_invalid_manifest(fields, match):
    with pytest.raises(ValueError, match=match):
        patches.PatchManifest.from_dict({**VALID_MANIFEST, **fields})


def test_example_lifecycle(manager, tmp_path):
    package = _pack_example(tmp_path / "template.bbpatch")
    assert patches.install_patch(package).id == EXAMPLE_ID
    record, = patches.list_patches()
    assert (record.status, record.source_kind, len(record.sha256)) == ("discovered", "user", 64)
    assert patches.ensure_ipc_server() is None

    record, = patches.load_patches()
    assert record.loaded and record.status == "loaded"
    assert record.registered_items["ipc_handlers"] == ["example.ping"]
    ctx = manager.get_context(EXAMPLE_ID)
    assert ctx.get_config() == {}
    assert ctx.host_version and ctx.api_version == "1"
    ctx.save_config({"max_size_px": 42})
    brush = Brush(name="示例", size_px=160)
    changed = patches.apply_brush_transforms(brush, stage="pre_export", target="csp")
    assert brush.size_px == 160
    assert changed.size_px == 42 and "42 px" in changed.notes[0]
    assert patches.apply_brush_transforms(brush, stage="post_read") is brush
    assert patches.list_utility_cards()[0].patch_id == EXAMPLE_ID

    bridge, = patches.list_app_bridges()
    assert bridge.app_id == "csp" and bridge.patch_id == EXAMPLE_ID
    assert not bridge.detect_status(ctx).installed
    deployment = bridge.deploy(ctx)
    assert deployment.ok and deployment.paths[0].is_file()
    assert bridge.detect_status(ctx).installed
    assert bridge.undeploy(ctx).ok and not deployment.paths[0].exists()
    descriptor_path = manager.runtime_dir / "bridge.json"
    assert not descriptor_path.exists()
    assert bridge.start_bridge(ctx).paths == [descriptor_path]
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    assert descriptor["host"] == "127.0.0.1" and descriptor["pid"] == os.getpid()
    assert descriptor["api_version"] == "1" and len(descriptor["token"]) == 48
    assert descriptor["methods"] == ["example.ping"]
    with socket.create_connection((descriptor["host"], descriptor["port"]), timeout=3) as connection:
        with connection.makefile("rwb") as client:
            assert _rpc(client, descriptor, token="invalid")["error"]["code"] == -32001
            assert _rpc(client, descriptor, method="unknown")["error"]["code"] == -32601
            assert _rpc(client, descriptor, params=1)["error"]["code"] == -32602
            assert _rpc(client, descriptor, params={"文档": "画布"}) == {
                "jsonrpc": "2.0", "id": 7, "result": {"pong": True, "echo": {"文档": "画布"}},
            }
            patches.unload_all_patches()
            assert client.readline() == b""
    assert not descriptor_path.exists()

    patches.set_patch_enabled(EXAMPLE_ID, False)
    fresh = patches.PatchManager(state_file=manager.state_file)
    disabled, = fresh.load_patches()
    assert not disabled.enabled and disabled.status == "disabled"
    assert not patches.list_app_bridges()
    patches.set_patch_enabled(EXAMPLE_ID, True)
    record, = patches.load_patches()
    assert record.loaded and manager.get_context(EXAMPLE_ID).get_config() == {"max_size_px": 42}
    assert patches.ensure_ipc_server() is not None
    assert json.loads(descriptor_path.read_text(encoding="utf-8"))["token"] != descriptor["token"]
    patches.set_patch_enabled(EXAMPLE_ID, False)
    assert not record.loaded and record.status == "disabled"
    assert not record.registered_items and not descriptor_path.exists()
    patches.uninstall_patch(EXAMPLE_ID)
    assert not record.root.exists() and not patches.list_patches()
    assert (ctx.storage_dir / "config.json").is_file()


@pytest.mark.parametrize("name", ["../evil.py", "../evil\\a.py", "/evil.py",
                                  "C:/evil.py", "src/.. /evil.py", "src/evil.py:ads"])
def test_zip_slip(manager, tmp_path, name):
    archive = tmp_path / "bad.bbpatch"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("patch.json", json.dumps(VALID_MANIFEST))
        package.writestr("plugin.py", "raise AssertionError")
        package.writestr(name, "bad")
    with pytest.raises(ValueError, match="路径"):
        manager.install_patch(archive)
    assert not (tmp_path / "evil.py").exists()
    assert not manager.list_patches()
    assert not manager.state_file.exists()


def test_zip_symlink_and_size_limit(manager, tmp_path, monkeypatch):
    archive = tmp_path / "bad.bbpatch"
    with zipfile.ZipFile(archive, "w") as package:
        symlink = zipfile.ZipInfo("plugin.py")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        package.writestr(symlink, "../outside.py")
    with pytest.raises(ValueError, match="链接"):
        manager.install_patch(archive)
    monkeypatch.setattr(patches, "MAX_PATCH_BYTES", 16)
    package = _pack_example(tmp_path / "large.bbpatch")
    with pytest.raises(ValueError, match="大小"):
        manager.install_patch(package)


def test_install_overwrite_and_rollback(manager, tmp_path, monkeypatch):
    original = _patch(tmp_path / "original")
    update = _patch(tmp_path / "update", version="2.0")
    manager.install_patch(original)
    loaded, = manager.load_patches()
    with pytest.raises(FileExistsError):
        manager.install_patch(update, overwrite=False)

    def fail_write(_path, _data):
        raise OSError("state is read-only")

    with monkeypatch.context() as m:
        m.setattr(patches, "_write_json", fail_write)
        with pytest.raises(OSError, match="read-only"):
            manager.install_patch(update)
        with pytest.raises(OSError, match="read-only"):
            manager.uninstall_patch(loaded.manifest.id)
    assert loaded.loaded and loaded.root.is_dir()
    assert manager.discover_patches()[0].manifest.version == "1.0.0"
    manager.install_patch(update)
    replacement, = manager.load_patches()
    assert replacement.loaded and replacement.manifest.version == "2.0"


def test_install_keeps_loaded_siblings(manager, tmp_path):
    manager.install_patch(_patch(tmp_path / "first", "test.first"))
    first, = manager.load_patches()
    old_ctx = manager.get_context(first.manifest.id)
    manager.install_patch(_patch(tmp_path / "second", "test.second"))
    first_again, second = manager.list_patches()
    assert first_again is first and manager.get_context(first.manifest.id) is old_ctx
    assert first.loaded and not second.loaded


def test_concurrent_install_state(manager, tmp_path):
    sources = [_patch(tmp_path / name, f"test.{name}") for name in ("first", "second")]
    second_manager = patches.PatchManager(state_file=manager.state_file)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(manager.install_patch, sources[0])
        second = workers.submit(second_manager.install_patch, sources[1])
        ids = {first.result().id, second.result().id}
    state = json.loads(manager.state_file.read_text(encoding="utf-8"))
    assert set(state) == ids
    assert all(state[patch_id]["enabled"] for patch_id in ids)


def test_discovery_order_incompatible_and_malformed_manifest(manager, tmp_path, monkeypatch):
    env = tmp_path / "environment"
    monkeypatch.setenv("BRUSH_BRIDGE_PATCH_DIR", f"{env}{os.pathsep}{tmp_path / 'missing'}")
    _patch(env / "env-copy", version="3.0")
    _patch(tmp_path / "portable" / "portable-copy", version="2.0")
    _patch(tmp_path / "patches" / "test.patch")
    _patch(env / "future", "future.patch", min_app_version="999.0")
    invalid = _patch(env / "malformed")
    (invalid / "patch.json").write_text("{", encoding="utf-8")
    records = {r.manifest.id: r for r in manager.load_patches()}
    assert records["test.patch"].manifest.version == "3.0"
    assert records["test.patch"].source_kind == "env"
    assert records["future.patch"].status == "incompatible"
    assert records["malformed"].status == "error"


def test_register_error_isolated_and_cleaned_up(manager, tmp_path):
    good = _patch(tmp_path / "patches" / "b-good", "test.good", """
        from .helper import NAME
        from brush_bridge.core.patches import UiCardSpec, UiTabSpec, ColorBridgeSpec

        def register(ctx):
            ctx.register_utility_card(UiCardSpec("sibling", NAME, "", lambda parent: parent))
            ctx.register_tab(UiTabSpec("sibling", NAME, "", lambda parent: parent))
            ctx.register_color_bridge(ColorBridgeSpec("sibling", NAME, "", lambda parent: parent, app_id="csp"))

        def unregister(ctx):
            raise RuntimeError("unregister failed")
    """)
    (good / "helper.py").write_text("NAME = 'local helper'", encoding="utf-8")
    _patch(tmp_path / "patches" / "a-bad", "test.bad", """
        from brush_bridge.core.patches import UiCardSpec
        from brush_bridge.core.plugin import AppAdapter

        class BadAdapter(AppAdapter):
            id = "broken-patch-adapter"

            def detect(self):
                return []

        def register(ctx):
            ctx.register_ipc_handler("bad.method", lambda params: None)
            ctx.register_utility_card(UiCardSpec("sibling", "partial", "", lambda parent: parent))
            ctx.register_app_adapter(BadAdapter())
            raise RuntimeError("register failed")
    """)
    _patch(tmp_path / "patches" / "c-import", "test.import", "raise RuntimeError('import failed')")
    bad, sibling, failed_import = manager.load_patches()
    assert bad.status == "error" and "register failed" in bad.error
    assert failed_import.status == "error" and "import failed" in failed_import.error
    assert not bad.registered_items and not bad.loaded
    assert sibling.loaded and manager.list_utility_cards()[0].name == "local helper"
    assert manager.list_tabs()[0].patch_id == "test.good"
    assert manager.list_color_bridges()[0].app_id == "csp"
    assert manager.ensure_ipc_server() is None
    with pytest.raises(KeyError):
        plugin.app("broken-patch-adapter")
    assert "brush_bridge_patch_test_bad" not in sys.modules
    assert "brush_bridge_patch_test_import" not in sys.modules
    manager.unload_patch("test.good")
    assert sibling.status == "error" and "unregister failed" in sibling.error
    assert not manager.list_utility_cards() and not manager.list_tabs() and not manager.list_color_bridges()
    assert "brush_bridge_patch_test_good.helper" not in sys.modules


def test_safe_mode(manager, tmp_path, monkeypatch):
    _patch(tmp_path / "patches" / "test.patch", code="raise AssertionError('must not execute')")
    monkeypatch.setattr(plugin, "_loaded", False)
    patches.set_safe_mode(True)
    plugin.load_plugins()
    record, = manager.load_patches()
    assert record.enabled and record.status == "safe_mode" and not record.loaded
    assert not record.error
    patches.set_safe_mode(False)
    monkeypatch.setenv("BRUSH_BRIDGE_SAFE_MODE", "yes")
    assert patches.safe_mode_enabled()
    assert manager.load_patches()[0].status == "safe_mode"
    assert plugin.codec("brushpkg").id == "brushpkg"


def test_dynamic_codec_and_adapter_through_plugin_startup(manager, tmp_path, monkeypatch):
    _patch(tmp_path / "patches" / "test.patch", code="""
        from brush_bridge.core.model import Brush
        from brush_bridge.core.plugin import AppAdapter, FileInfo, FormatCodec, codec

        class SampleCodec(FormatCodec):
            id = "test-codec"
            name = "测试格式"
            extensions = (".bb-test",)
            can_write = True

            def sniff(self, path):
                if path.suffix == self.extensions[0]:
                    return FileInfo(path, self.id, self.name)

            def read(self, path):
                brush = Brush(name=path.stem)
                brush.source.native = {"old": True}
                return [brush]

            def write(self, brushes, out_path, **options):
                assert brushes[0].source.native == {}
                out_path.write_text(brushes[0].name, encoding="utf-8")
                return [out_path]

        class SampleAdapter(AppAdapter):
            id = "test-app"
            native_format = "test-codec"

            def detect(self):
                return []

        def register(ctx):
            assert codec("brushpkg")
            ctx.register_codec(SampleCodec())
            ctx.register_app_adapter(SampleAdapter())
    """)
    monkeypatch.setattr(plugin, "_loaded", False)
    path = tmp_path / "example.bb-test"
    assert plugin.sniff(path).format_id == "test-codec"
    codec = plugin.codec("test-codec")
    assert plugin.app("test-app").native_format == codec.id
    brush, = codec.read(path)
    assert brush.source.fingerprint and brush.source.native == {"old": True}
    brush.size_px = 123
    assert codec.write([brush], path) == [path]
    assert brush.source.native == {"old": True}
    assert manager.list_patches()[0].status == "loaded"
    manager.unload_patch("test.patch")
    assert plugin.sniff(path) is None
    with pytest.raises(KeyError):
        plugin.codec("test-codec")
    with pytest.raises(KeyError):
        plugin.app("test-app")


def test_export_hook_reports_failure_and_skips_brushpkg(manager, tmp_path):
    _patch(tmp_path / "patches" / "a-bad", "bad.transform", """
        from brush_bridge.core.patches import BrushTransform

        def fail(brush, options):
            brush.name = "应被丢弃的修改"
            raise RuntimeError("转换失败")

        def register(ctx):
            ctx.register_brush_transform(BrushTransform(
                "broken", "", "错误示例", "", "pre_export", ("mypaint",), fail))
    """)
    manager.install_patch(EXAMPLE)
    manager.load_patches()
    manager.get_context(EXAMPLE_ID).save_config({"max_size_px": 42})
    brush = Brush(name="原笔刷", size_px=160)
    result = export_detailed([brush], "mypaint", tmp_path / "example.myb")
    assert result.ok
    assert any("bad.transform" in note and "转换失败" in note for note in result.entries[0]["warnings"])
    assert any("42 px" in note for note in result.entries[0]["warnings"])
    assert brush.size_px == 160 and brush.name == "原笔刷"
    assert plugin.codec("mypaint").read(result.files[0])[0].name != "应被丢弃的修改"
    packaged = export_detailed([brush], "brushpkg", tmp_path / "untouched.brushpkg")
    assert packaged.ok and not packaged.entries[0]["warnings"]
    assert plugin.codec("brushpkg").read(packaged.files[0])[0].size_px == 160


def test_cli(manager, tmp_path):
    package = _pack_example(tmp_path / "template.bbpatch")
    runner = """
import sys
from pathlib import Path
from brush_bridge.core import patches
from brush_bridge.cli import main

patches.portable_patches_dir = lambda: Path(sys.argv[1])
sys.exit(main(sys.argv[2:]))
"""

    def cli(*args, expected=0):
        result = subprocess.run([sys.executable, "-c", runner, str(tmp_path / "portable"), *args],
                                capture_output=True, encoding="utf-8", timeout=35)
        assert result.returncode == expected, (result.stdout, result.stderr)
        return result.stdout

    assert EXAMPLE_ID in cli("patches", "install", str(package))
    assert "(loaded)" in cli("patches", "list")
    assert "example.csp" in cli("patches", "bridges")
    assert "(safe_mode)" in cli("--safe-mode", "patches", "list")
    assert "example.csp" not in cli("--safe-mode", "patches", "bridges")
    assert "已禁用" in cli("patches", "disable", EXAMPLE_ID)
    assert "(disabled)" in cli("patches", "list")
    assert "已启用" in cli("patches", "enable", EXAMPLE_ID)
    assert "(loaded)" in cli("patches", "list")
    assert "已移除" in cli("patches", "remove", EXAMPLE_ID)
    assert EXAMPLE_ID not in cli("patches", "list")
    assert "未找到" in cli("patches", "remove", EXAMPLE_ID, expected=1)


@pytest.fixture
def gui_manager(manager, tmp_path, monkeypatch):
    isolated = patches.PatchManager(
        state_file=manager.state_file, runtime_dir=manager.runtime_dir,
        search_dirs=[("env", tmp_path / "env"), ("portable", tmp_path / "portable"),
                     ("user", tmp_path / "patches")],
    )
    monkeypatch.setattr(patches, "_manager", isolated)
    yield isolated
    isolated.unload_all_patches()


@pytest.fixture
def qt_gui(gui_manager, tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    from brush_bridge.gui import app as gui

    application = widgets.QApplication.instance() or widgets.QApplication([])
    monkeypatch.setattr(gui, "QSettings", lambda *_: QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    yield gui, application
    application.processEvents()


def _select_patch(dialog, patch_id):
    for row in range(dialog.patches_list.count()):
        if f"({patch_id})" in dialog.patches_list.item(row).text():
            dialog.patches_list.setCurrentRow(row)
            return
    pytest.fail(f"Missing GUI patch entry {patch_id}")


def test_gui_mounts_example_and_refreshes_tab_card_and_codec(qt_gui, gui_manager, tmp_path):
    gui, app = qt_gui
    gui_manager.install_patch(EXAMPLE)
    _patch(tmp_path / "patches" / "test.patch", code="""
        from PySide6.QtWidgets import QLabel
        from brush_bridge.core.patches import UiTabSpec
        from brush_bridge.core.plugin import FormatCodec

        class GuiCodec(FormatCodec):
            id = 'test-gui-codec'
            name = '扩展格式'
            extensions = ('.bb-gui',)
            can_write = True
            def sniff(self, path): return None
            def read(self, path): return []

        def register(ctx):
            ctx.register_tab(UiTabSpec('test.tab', '扩展标签', '', lambda parent: QLabel('扩展内容', parent)))
            ctx.register_codec(GuiCodec())
    """)
    gui_manager.load_patches()
    window = gui.MainWindow()
    expected_core = ["01  笔刷转换", "02  修复导入问题", "03  便捷工具"]
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [*expected_core, "扩展标签"]
    assert window.tabs.widget(3).findChild(gui.QLabel).text() == "扩展内容"
    window.tabs.setCurrentWidget(window.tools)
    window.show()
    app.processEvents()
    card = window.tools.patch_cards_layout.itemAt(0).widget()
    assert [label.text() for label in card.findChildren(gui.QLabel)] == ["CSP 桥接示例", "CSP 桥接示例 · example.ping"]
    assert card in [panel for panel, _edge in window._visible_glass_panels()]
    assert window.transfer.target.findText("导出为 扩展格式") >= 0

    window.patches_button.click()
    dialog = window.findChild(gui.PatchManagerDialog)
    assert dialog.isVisible()
    _select_patch(dialog, "test.patch")
    dialog.toggle_button.click()
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == expected_core
    assert window.tabs.currentWidget() is window.tools
    assert window.transfer.target.findText("导出为 扩展格式") == -1
    dialog.toggle_button.click()
    assert window.tabs.tabText(3) == "扩展标签"
    assert window.transfer.target.findText("导出为 扩展格式") >= 0
    _select_patch(dialog, EXAMPLE_ID)
    dialog.toggle_button.click()
    assert not window.tools.patch_cards_layout.count()
    assert card not in window.tools._glass_cards and not card.isVisible()
    dialog.close()
    window.close()


def test_gui_isolates_broken_card_and_tab_factories(qt_gui, gui_manager, tmp_path):
    gui, _ = qt_gui
    _patch(tmp_path / "patches" / "test.patch", code="""
        from PySide6.QtWidgets import QLabel
        from brush_bridge.core.patches import UiCardSpec, UiTabSpec

        def broken(parent):
            QLabel('部分创建的控件', parent)
            raise RuntimeError('factory boom')

        def register(ctx):
            ctx.register_utility_card(UiCardSpec('broken.card', '坏卡片', '', broken))
            ctx.register_utility_card(UiCardSpec('invalid.card', '无效控件', '', lambda parent: None))
            ctx.register_tab(UiTabSpec('broken.tab', '坏标签', '', broken))
    """)
    gui_manager.install_patch(EXAMPLE)
    gui_manager.load_patches()
    window = gui.MainWindow()
    assert window.tabs.count() == 4 and window.tabs.tabText(3) == "坏标签"
    assert any("无法加载扩展界面：factory boom" == label.text()
               for label in window.tabs.widget(3).findChildren(gui.QLabel))
    labels = [label.text() for label in window.tools.findChildren(gui.QLabel)]
    assert "无法加载扩展界面：factory boom" in labels
    assert "无法加载扩展界面：补丁工厂必须返回可嵌入的 QWidget" in labels
    assert "CSP 桥接示例 · example.ping" in labels
    window.close()


def test_patch_manager_dialog_install_toggle_and_uninstall(qt_gui, gui_manager, tmp_path, monkeypatch):
    gui, _ = qt_gui
    from brush_bridge.gui import patch_dialog

    _patch(tmp_path / "env" / "future", "future.patch", min_app_version="999.0")
    _patch(tmp_path / "portable" / "broken", "broken.patch", 'raise RuntimeError("line 1\\nline 2")')
    gui_manager.load_patches()
    changes = []
    dialog = gui.PatchManagerDialog(None, manager=gui_manager, on_changed=lambda: changes.append(True))
    assert dialog.mode_label.text() == "补丁接口 API v1 · 已加载 0 / 共发现 2 个补丁"
    assert dialog.patches_list.item(0).text().startswith("[不兼容]")
    assert "999.0" in dialog.patch_details.toPlainText()
    assert not dialog.uninstall_button.isEnabled()
    _select_patch(dialog, "broken.patch")
    assert dialog.patches_list.currentItem().text().startswith("[错误]")
    assert "RuntimeError: line 1\nline 2" in dialog.patch_details.toPlainText()

    opened = []
    monkeypatch.setattr(patch_dialog, "open_in_explorer", opened.append)
    home = tmp_path / "patches"
    assert not home.exists()
    dialog.open_directory_button.click()
    assert home.is_dir() and opened == [home]

    archive = _pack_example(tmp_path / "template.bbpatch")
    monkeypatch.setattr(gui.QFileDialog, "getOpenFileName", lambda *_: (str(archive), ""))
    dialog.install_archive_button.click()
    assert len(changes) == 1 and dialog.patches_list.count() == 3
    assert dialog.patches_list.currentItem().text() == f"[已加载] Brush Bridge 补丁模板 v1.0.0 ({EXAMPLE_ID}) · 用户目录"
    details = dialog.patch_details.toPlainText()
    for value in ("Brush Bridge contributors", "MIT", "csp", "brush_transform", "patch_storage",
                  "example.card", str(home / EXAMPLE_ID)):
        assert value in details
    assert dialog.bridges_list.count() == 1 and dialog.uninstall_button.isEnabled()
    dialog.toggle_button.click()
    assert len(changes) == 2 and dialog.patches_list.currentItem().text().startswith("[已禁用]")
    assert not gui_manager.get_context(EXAMPLE_ID) and dialog.bridges_list.count() == 0
    dialog.toggle_button.click()
    assert len(changes) == 3 and dialog.patches_list.currentItem().text().startswith("[已加载]")
    assert gui_manager.get_context(EXAMPLE_ID) and dialog.bridges_list.count() == 1
    dialog.reload_button.click()
    assert len(changes) == 4 and EXAMPLE_ID in dialog.patches_list.currentItem().text()
    monkeypatch.setattr(gui.QMessageBox, "question", lambda *_: gui.QMessageBox.No)
    dialog.uninstall_button.click()
    assert len(changes) == 4 and dialog.patches_list.count() == 3
    dialog.uninstall_selected(confirm=False)
    assert len(changes) == 5 and dialog.patches_list.count() == 2
    assert not gui_manager.get_context(EXAMPLE_ID) and not (home / EXAMPLE_ID).exists()

    warnings = []
    monkeypatch.setattr(gui.QMessageBox, "warning", lambda _parent, title, detail: warnings.append((title, detail)))
    dialog.install_patch(tmp_path / "missing.bbpatch")
    assert warnings[0][0] == "安装补丁失败" and len(changes) == 5
    monkeypatch.setattr(gui.QFileDialog, "getExistingDirectory", lambda *_: str(EXAMPLE))
    patches.set_safe_mode(True)
    dialog.install_directory_button.click()
    assert len(changes) == 6 and dialog.mode_label.text() == "安全模式：已跳过全部第三方补丁"
    assert dialog.patches_list.currentItem().text().startswith("[安全模式]")
    assert dialog.bridges_list.count() == 0
    dialog.close()


def test_patch_manager_dialog_example_bridge_lifecycle(qt_gui, gui_manager):
    gui, _ = qt_gui
    gui_manager.install_patch(EXAMPLE)
    gui_manager.load_patches()
    dialog = gui.PatchManagerDialog(None, manager=gui_manager)
    dialog.tabs.setCurrentIndex(1)
    assert dialog.bridges_list.item(0).text() == "[csp / native_plugin] CSP 桥接示例 (v1.0.0)"
    dialog.bridge_detect_button.click()
    assert "未部署 / 未运行" in dialog.bridge_details.toPlainText()
    dialog.bridge_deploy_button.click()
    assert "已写入示例部署标记" in dialog.bridge_status.text()
    details = dialog.bridge_details.toPlainText()
    assert "已部署 / 未运行" in details and "example-csp.installed" in details
    dialog.bridge_start_button.click()
    assert "示例 IPC 已启动" in dialog.bridge_status.text()
    assert (gui_manager.runtime_dir / "bridge.json").is_file()
    dialog.bridge_stop_button.click()
    assert "此桥接无需停止服务" in dialog.bridge_status.text()
    dialog.bridge_undeploy_button.click()
    assert "已移除示例部署标记" in dialog.bridge_status.text()
    dialog.bridge_detect_button.click()
    assert "未部署 / 未运行" in dialog.bridge_details.toPlainText()
    dialog.close()


def test_bridge_configuration_actions_and_detection_are_isolated(qt_gui, gui_manager, monkeypatch):
    gui, _ = qt_gui
    gui_manager.install_patch(EXAMPLE)
    gui_manager.load_patches()
    bridge, = gui_manager.list_app_bridges()

    def broken(_argument):
        raise RuntimeError("bridge boom")

    monkeypatch.setattr(bridge, "configure_widget", broken)
    monkeypatch.setattr(bridge, "detect_status", broken)
    monkeypatch.setattr(bridge, "deploy", broken)
    dialog = gui.PatchManagerDialog(None, manager=gui_manager)
    assert "检测桥接状态失败：bridge boom" in dialog.bridge_details.toPlainText()
    assert "无法加载桥接设置：bridge boom" in dialog.bridge_config_layout.itemAt(0).widget().text()
    dialog.bridge_deploy_button.click()
    assert "桥接操作失败：bridge boom" in dialog.bridge_status.text()

    monkeypatch.setattr(bridge, "configure_widget", lambda parent: gui.QLabel("桥接配置", parent))
    monkeypatch.setattr(bridge, "detect_status", lambda _: patches.BridgeStatus(
        True, True, target_app_running=True, summary="已连接", details={"模式": "测试"},
    ))
    monkeypatch.setattr(bridge, "deploy", lambda _: patches.BridgeActionResult(True, "已更新", needs_app_restart=True))
    dialog.refresh()
    config = dialog.bridge_config_layout.itemAt(0).widget()
    assert config.findChild(gui.QLabel).text() == "桥接配置"
    dialog.bridge_deploy_button.click()
    assert "已更新" in dialog.bridge_status.text() and "重新启动绘画软件" in dialog.bridge_status.text()
    for text in ("已部署 / 运行中", "已连接", "模式：测试"):
        assert text in dialog.bridge_details.toPlainText()
    assert dialog.bridge_config_layout.itemAt(0).widget() is config
    dialog.close()


def test_picker_mounts_color_bridge_only_when_available(qt_gui, gui_manager, tmp_path):
    gui, _ = qt_gui
    empty = gui.ColorPickerDialog()
    assert empty.color_bridge_button is None
    _patch(tmp_path / "patches" / "test.patch", code="""
        from PySide6.QtWidgets import QLabel
        from brush_bridge.core.patches import ColorBridgeSpec

        def broken(parent):
            raise RuntimeError('color bridge boom')

        def register(ctx):
            ctx.register_color_bridge(ColorBridgeSpec('test.color', '测试颜色桥接', '',
                lambda parent: QLabel('颜色桥接内容', parent), app_id='csp'))
            ctx.register_color_bridge(ColorBridgeSpec('broken.color', '坏颜色桥接', '', broken))
    """)
    gui_manager.load_patches()
    picker = gui.ColorPickerDialog()
    assert picker.color_bridge_button.text() == "颜色桥接"
    picker.color_bridge_button.click()
    popup = picker._color_bridge_dialog
    tabs = popup.findChild(gui.QTabWidget)
    assert tabs.count() == 2 and tabs.tabText(0) == "测试颜色桥接"
    assert tabs.widget(0).findChild(gui.QLabel).text() == "颜色桥接内容"
    assert tabs.widget(1).findChild(gui.QLabel).text() == "无法加载扩展界面：color bridge boom"
    gui_manager.set_patch_enabled("test.patch", False)
    picker.refresh_color_bridges()
    assert picker.color_bridge_button is None and picker._color_bridge_dialog is None
    assert picker.sizeHint() == empty.sizeHint()
    picker.close()
    empty.close()


@pytest.mark.parametrize("safe_mode", [False, True])
def test_gui_main_safe_mode_and_normal_shutdown(gui_manager, tmp_path, safe_mode):
    pytest.importorskip("PySide6.QtWidgets")
    gui_manager.install_patch(EXAMPLE)
    (tmp_path / "sample.brushpkg").touch()
    (tmp_path / "--safe-mode").touch()
    runner = """
import sys
from pathlib import Path
from PySide6.QtCore import QSettings, QTimer
from brush_bridge.core import patches
from brush_bridge.gui import app as gui

root = Path.cwd()
safe = sys.argv[1] == 'safe'
manager = patches.PatchManager(state_file=root / 'state' / 'patches_state.json',
                               runtime_dir=root / 'runtime', search_dirs=[('user', root / 'patches')])
patches._manager = manager
gui._setup_logging = lambda: None
gui.QSettings = lambda *_: QSettings(str(root / 'settings.ini'), QSettings.IniFormat)
descriptor = manager.runtime_dir / 'bridge.json'
opened = []

class Window(gui.MainWindow):
    def show(self):
        assert patches.safe_mode_enabled() is safe
        record, = manager.list_patches()
        assert record.status == ('safe_mode' if safe else 'loaded')
        if not safe:
            assert manager.ensure_ipc_server() is not None and descriptor.is_file()
        self.transfer.add_files = opened.extend
        super().show()
        QTimer.singleShot(550, gui.QApplication.instance().quit)

gui.MainWindow = Window
argv = ['BrushBridge.exe', 'sample.brushpkg']
if safe:
    argv.insert(1, '--safe-mode')
assert gui.main(argv) == 0
assert opened == [Path('sample.brushpkg')]
assert not manager.list_app_bridges() and not descriptor.exists()
"""
    repo = str(EXAMPLE.parents[1])
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": os.pathsep.join(filter(None, (repo, os.environ.get("PYTHONPATH"))))}
    result = subprocess.run([sys.executable, "-c", runner, "safe" if safe_mode else "normal"],
                            cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", timeout=20)
    assert result.returncode == 0, (result.stdout, result.stderr)
