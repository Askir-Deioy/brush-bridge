"""Patch management and native app bridge controls for the desktop GUI."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QGroupBox, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSplitter, QTabWidget,
    QTextBrowser, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ..core import patches
from ..core.system import open_in_explorer
from . import theme

log = logging.getLogger(__name__)

PATCH_STATUSES = {
    "discovered": "已发现",
    "loaded": "已加载",
    "disabled": "已禁用",
    "safe_mode": "安全模式",
    "incompatible": "不兼容",
    "error": "错误",
}
PATCH_SOURCES = {"env": "环境变量", "portable": "便携目录", "user": "用户目录"}


def extension_error_label(message: str, parent: QWidget) -> QLabel:
    label = QLabel(message, parent)
    label.setTextFormat(Qt.PlainText)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    label.setWordWrap(True)
    label.setObjectName("hint")
    return label


def _validate_extension_widget(widget: object, parent: QWidget) -> QWidget:
    if (not isinstance(widget, QWidget) or not isValid(widget)
            or widget is parent or widget.isAncestorOf(parent)):
        raise TypeError("补丁工厂必须返回可嵌入的 QWidget")
    return widget


def create_extension_widget(spec: patches.UiCardSpec, parent: QWidget) -> QWidget:
    children = set(parent.children())
    try:
        return _validate_extension_widget(spec.factory(parent), parent)
    except (Exception, SystemExit) as exc:
        log.exception("无法加载补丁界面：%s / %s", spec.patch_id, spec.id)
        for child in parent.children():
            if child not in children:
                if isinstance(child, QWidget):
                    child.hide()
                child.deleteLater()
        return extension_error_label(f"无法加载扩展界面：{exc}", parent)


class PatchManagerDialog(QDialog):
    """Manage trusted local patches and operate their registered app bridges."""

    def __init__(self, parent: QWidget | None, *, manager: patches.PatchManager | None = None,
                 on_changed: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        self.manager = manager if manager is not None else patches.patch_manager()
        self.on_changed = on_changed
        self.setWindowTitle("补丁 / 扩展")
        self.resize(890, 570)
        self.setStyleSheet(theme.build_app_qss() + f"""
            QLabel#patchMode {{
                background: {theme.BG_0}; color: {theme.ACCENT_SOFT};
                border: 1px solid {theme.STARDUST}; border-left: 3px solid {theme.ACCENT};
                font-size: 15px; font-weight: bold; padding: 9px 12px;
            }}
            QListWidget#patches_list, QListWidget#bridges_list {{
                background: {theme.BG_0}; border: 1px solid {theme.STARDUST};
                border-radius: 2px; color: {theme.TEXT};
            }}
            QListWidget#patches_list::item, QListWidget#bridges_list::item {{ padding: 6px; }}
            QListWidget#patches_list::item:selected, QListWidget#bridges_list::item:selected {{
                background: {theme.SELECT_GRAD}; color: {theme.TEXT};
            }}
            QGroupBox#bridgeConfiguration {{ color: {theme.TEXT_2}; margin-top: 6px; }}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        self.mode_label = QLabel()
        self.mode_label.setObjectName("patchMode")
        root.addWidget(self.mode_label)
        trust = QLabel("补丁以当前用户本地权限运行，请仅安装来自可信来源的 .bbpatch 或目录。")
        trust.setObjectName("hint")
        trust.setWordWrap(True)
        root.addWidget(trust)

        self.tabs = QTabWidget()
        self.tabs.setTabBar(theme.AnimatedTabBar(self.tabs))
        self.tabs.addTab(self._build_patches_tab(), "已安装补丁")
        self.tabs.addTab(self._build_bridges_tab(), "绘画软件内嵌桥接")
        root.addWidget(self.tabs, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("关闭")
        close.rejected.connect(self.reject)
        root.addWidget(close)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        theme.apply_dark_title_bar(self, caption=theme.SURFACE)

    def _build_patches_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.patches_list = QListWidget()
        self.patches_list.setObjectName("patches_list")
        self.patches_list.setAccessibleName("已发现的补丁")
        self.patches_list.currentItemChanged.connect(self._show_patch_details)
        split.addWidget(self.patches_list)
        self.patch_details = QTextBrowser()
        self.patch_details.setAccessibleName("补丁详情")
        split.addWidget(self.patch_details)
        split.setSizes([345, 480])
        layout.addWidget(split, 1)

        actions = QHBoxLayout()
        self.install_archive_button = QPushButton("安装补丁包 (.bbpatch/.zip)…")
        self.install_archive_button.clicked.connect(self._choose_archive)
        self.install_directory_button = QPushButton("安装补丁目录…")
        self.install_directory_button.clicked.connect(self._choose_directory)
        self.toggle_button = QPushButton("启用 / 禁用")
        self.toggle_button.clicked.connect(self.toggle_selected)
        self.uninstall_button = QPushButton("卸载补丁")
        self.uninstall_button.clicked.connect(lambda: self.uninstall_selected())
        self.reload_button = QPushButton("重新扫描")
        self.reload_button.clicked.connect(self.reload_patches)
        self.open_directory_button = QPushButton("打开补丁目录")
        self.open_directory_button.clicked.connect(self._open_directory)
        for button in (self.install_archive_button, self.install_directory_button, self.toggle_button,
                       self.uninstall_button, self.reload_button, self.open_directory_button):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.patch_status = QLabel()
        self.patch_status.setTextFormat(Qt.PlainText)
        self.patch_status.setObjectName("hint")
        self.patch_status.setWordWrap(True)
        layout.addWidget(self.patch_status)
        return page

    def _build_bridges_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        self.bridges_list = QListWidget()
        self.bridges_list.setObjectName("bridges_list")
        self.bridges_list.setAccessibleName("已注册的绘画软件桥接")
        self.bridges_list.currentItemChanged.connect(self._bridge_selected)
        split.addWidget(self.bridges_list)
        panel = QWidget()
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        self.bridge_details = QTextBrowser()
        self.bridge_details.setAccessibleName("桥接状态详情")
        panel_layout.addWidget(self.bridge_details, 1)
        self.bridge_config_layout = QVBoxLayout()
        panel_layout.addLayout(self.bridge_config_layout)
        split.addWidget(panel)
        split.setSizes([345, 480])
        layout.addWidget(split, 1)

        actions = QHBoxLayout()
        self.bridge_detect_button = QPushButton("检测状态")
        self.bridge_detect_button.clicked.connect(self.detect_bridge_status)
        self.bridge_deploy_button = QPushButton("部署到绘画软件")
        self.bridge_undeploy_button = QPushButton("卸载还原")
        self.bridge_start_button = QPushButton("启动桥接服务")
        self.bridge_stop_button = QPushButton("停止服务")
        self._bridge_actions = (
            (self.bridge_deploy_button, "deploy"), (self.bridge_undeploy_button, "undeploy"),
            (self.bridge_start_button, "start_bridge"), (self.bridge_stop_button, "stop_bridge"),
        )
        actions.addWidget(self.bridge_detect_button)
        for button, method in self._bridge_actions:
            button.clicked.connect(lambda _checked=False, method=method: self._run_bridge_action(method))
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.bridge_status = QLabel()
        self.bridge_status.setTextFormat(Qt.PlainText)
        self.bridge_status.setObjectName("hint")
        self.bridge_status.setWordWrap(True)
        layout.addWidget(self.bridge_status)
        return page

    def _selected_patch(self) -> patches.PatchRecord | None:
        item = self.patches_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _selected_bridge(self) -> patches.AppBridge | None:
        item = self.bridges_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def refresh(self) -> None:
        records = self.manager.list_patches()
        if patches.safe_mode_enabled():
            self.mode_label.setText("安全模式：已跳过全部第三方补丁")
        else:
            loaded = sum(record.loaded for record in records)
            self.mode_label.setText(
                f"补丁接口 API v{patches.PATCH_API_VERSION} · 已加载 {loaded} / 共发现 {len(records)} 个补丁"
            )

        selected = self._selected_patch()
        row = 0
        with QSignalBlocker(self.patches_list):
            self.patches_list.clear()
            for index, record in enumerate(records):
                manifest = record.manifest
                status = PATCH_STATUSES.get(record.status, record.status)
                source = PATCH_SOURCES.get(record.source_kind, record.source_kind)
                version = f" v{manifest.version}" if manifest.version else ""
                item = QListWidgetItem(f"[{status}] {manifest.name}{version} ({manifest.id}) · {source}")
                item.setData(Qt.UserRole, record)
                item.setToolTip(str(record.root))
                if record.loaded:
                    item.setForeground(QColor(theme.ACCENT_SOFT))
                self.patches_list.addItem(item)
                if selected is not None and selected.root == record.root:
                    row = index
            self.patches_list.setCurrentRow(row)
        self._show_patch_details()

        selected_bridge = self._selected_bridge()
        row = 0
        with QSignalBlocker(self.bridges_list):
            self.bridges_list.clear()
            for index, bridge in enumerate(self.manager.list_app_bridges()):
                item = QListWidgetItem(f"[{bridge.app_id} / {bridge.bridge_kind}] {bridge.name} (v{bridge.version})")
                item.setData(Qt.UserRole, bridge)
                self.bridges_list.addItem(item)
                if selected_bridge is not None and selected_bridge.id == bridge.id:
                    row = index
            self.bridges_list.setCurrentRow(row)
        self._bridge_selected()

    @staticmethod
    def _can_uninstall(record: patches.PatchRecord) -> bool:
        directory = patches.default_user_patches_dir().absolute()
        return record.root.parent == directory and record.root.name == record.manifest.id

    def _show_patch_details(self, *_args) -> None:
        record = self._selected_patch()
        self.toggle_button.setEnabled(record is not None)
        self.uninstall_button.setEnabled(record is not None and self._can_uninstall(record))
        if record is None:
            self.toggle_button.setText("启用 / 禁用")
            self.patch_details.setPlainText("尚未发现补丁。可安装补丁包或目录。")
            return
        self.toggle_button.setText("禁用" if record.enabled else "启用")
        manifest = record.manifest
        registered = "\n".join(f"  {kind}：{', '.join(items)}" for kind, items in record.registered_items.items())
        text = (
            f"{manifest.name}\n\n"
            f"补丁 ID：{manifest.id}\n版本：{manifest.version or '—'}\n"
            f"作者：{manifest.author or '—'}\n许可证：{manifest.license or '—'}\n"
            f"目标应用：{', '.join(manifest.target_apps) or '—'}\n"
            f"功能：{', '.join(manifest.capabilities) or '—'}\n"
            f"权限：{', '.join(manifest.permissions) or '—'}\n"
            f"补丁路径：{record.root}\n\n已注册项目\n{registered or '  —'}"
        )
        if record.status in {"error", "incompatible"}:
            text += f"\n\n错误详情\n{record.error}"
        self.patch_details.setPlainText(text)

    def _choose_archive(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择补丁包", "", "补丁包 (*.bbpatch *.zip)")
        if path:
            self.install_patch(Path(path))

    def _choose_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择包含 patch.json 的补丁目录")
        if path:
            self.install_patch(Path(path))

    def install_patch(self, path: Path) -> None:
        manifest = self._change_patches("安装补丁", lambda: self.manager.install_patch(path), load=True)
        if not isinstance(manifest, patches.PatchManifest):
            return
        root = patches.default_user_patches_dir().absolute() / manifest.id
        for row in range(self.patches_list.count()):
            record = self.patches_list.item(row).data(Qt.UserRole)
            if record.root == root:
                self.patches_list.setCurrentRow(row)
                if record.status in {"error", "incompatible"}:
                    self.patch_status.setText("补丁已安装，但未能加载。请查看错误详情。")
                break

    def toggle_selected(self) -> None:
        record = self._selected_patch()
        if record is not None:
            enable = not record.enabled
            self._change_patches("启用补丁" if enable else "禁用补丁",
                                 lambda: self.manager.set_patch_enabled(record.manifest.id, enable), load=enable)

    def uninstall_selected(self, *, confirm: bool = True) -> None:
        record = self._selected_patch()
        if record is None or not self._can_uninstall(record):
            return
        if confirm and QMessageBox.question(
            self, "卸载补丁", f"确定卸载「{record.manifest.name}」？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._change_patches("卸载补丁", lambda: self.manager.uninstall_patch(record.manifest.id))

    def reload_patches(self) -> None:
        self._change_patches("重新扫描", self.manager.load_patches)

    def _change_patches(self, action: str, operation: Callable[[], object], *, load: bool = False) -> object:
        self.patch_status.clear()
        try:
            result = operation()
        except Exception as exc:
            QMessageBox.warning(self, f"{action}失败", str(exc))
            return None
        try:
            if load:
                self.manager.load_patches()
            self.patch_status.setText(f"{action}完成。")
        except Exception as exc:
            QMessageBox.warning(self, "扫描补丁失败", str(exc))
        finally:
            self.refresh()
            if self.on_changed is not None:
                self.on_changed()
        return result

    def _open_directory(self) -> None:
        try:
            directory = patches.default_user_patches_dir()
            directory.mkdir(parents=True, exist_ok=True)
            open_in_explorer(directory)
        except OSError as exc:
            QMessageBox.warning(self, "无法打开补丁目录", str(exc))

    def _bridge_selected(self, *_args) -> None:
        self.bridge_status.clear()
        previous = self.bridge_config_layout.takeAt(0)
        if previous is not None:
            previous.widget().hide()
            previous.widget().deleteLater()

        bridge = self._selected_bridge()
        self.bridge_detect_button.setEnabled(bridge is not None)
        for button, _ in self._bridge_actions:
            button.setEnabled(bridge is not None)
        self.detect_bridge_status()
        if bridge is None:
            return

        group = QGroupBox("桥接设置")
        group.setObjectName("bridgeConfiguration")
        try:
            widget = bridge.configure_widget(group)
            if widget is None:
                group.deleteLater()
                return
            widget = _validate_extension_widget(widget, group)
        except (Exception, SystemExit) as exc:
            log.exception("无法加载桥接设置：%s", bridge.id)
            group.deleteLater()
            self.bridge_config_layout.addWidget(extension_error_label(f"无法加载桥接设置：{exc}", self))
            return
        QVBoxLayout(group).addWidget(widget)
        self.bridge_config_layout.addWidget(group)

    def _bridge_context(self, bridge: patches.AppBridge) -> patches.PatchContext:
        ctx = self.manager.get_context(bridge.patch_id)
        if ctx is None:
            raise RuntimeError("桥接所属的补丁未加载。")
        return ctx

    def detect_bridge_status(self) -> None:
        bridge = self._selected_bridge()
        if bridge is None:
            self.bridge_details.setPlainText("尚未注册绘画软件桥接。")
            return
        try:
            status = bridge.detect_status(self._bridge_context(bridge))
            if not isinstance(status, patches.BridgeStatus):
                raise TypeError("桥接必须返回 BridgeStatus")
            deployment = "已部署" if status.installed else "未部署"
            activity = "运行中" if status.active else "未运行"
            target = "运行中" if status.target_app_running else "未运行"
            text = (f"{bridge.name}\n{bridge.description}\n\n"
                    f"{deployment} / {activity}\n绘画软件：{target}\n安装路径：{status.install_path or '—'}")
            if status.summary:
                text += f"\n\n{status.summary}"
            if status.details:
                text += "\n\n" + "\n".join(f"{key}：{value}" for key, value in status.details.items())
            self.bridge_details.setPlainText(text)
        except (Exception, SystemExit) as exc:
            log.exception("桥接状态检测失败：%s", bridge.id)
            self.bridge_details.setPlainText(f"检测桥接状态失败：{exc}")

    def _run_bridge_action(self, method: str) -> None:
        bridge = self._selected_bridge()
        if bridge is None:
            return
        try:
            result = getattr(bridge, method)(self._bridge_context(bridge))
            if not isinstance(result, patches.BridgeActionResult):
                raise TypeError("桥接必须返回 BridgeActionResult")
            message = result.message
            if result.needs_app_restart:
                message += "\n请重新启动绘画软件以使更改生效。"
            self.bridge_status.setText(message)
        except (Exception, SystemExit) as exc:
            log.exception("桥接操作失败：%s / %s", bridge.id, method)
            self.bridge_status.setText(f"桥接操作失败：{exc}")
        finally:
            self.detect_bridge_status()
