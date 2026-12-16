"""Brush Bridge desktop GUI (PySide6). Artist-first: pick brushes, pick a target, click once."""
from __future__ import annotations

import json
import logging
import math
import os
import sys
import tempfile
import time
import traceback
import threading
import json
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image
from PySide6.QtCore import (
    QEasingCurve, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QRunnable, QSettings, QSize, QSizeF, Qt,
    QThreadPool, QTimer, QUrl, QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QBrush, QColor, QConicalGradient, QCursor, QDesktopServices, QFont, QFontDatabase, QGuiApplication, QIcon, QImage,
    QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QDialogButtonBox, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QRadioButton, QScrollArea, QSizePolicy, QSplitter, QStackedLayout, QCheckBox, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget, QSpinBox,
)

from .. import __version__, meta as app_meta
from ..formats.csp_optimize import analyze_sut, optimize_sut_file
from ..apps.csp_sync import (
    capture_screen_rect_rgb,
    capture_virtual_screen,
    client_to_physical_screen,
    find_csp_window,
    format_shortcut,
    get_physical_cursor_pos,
    get_window_rect,
    is_foreground_window,
    is_mouse_button_down,
    is_point_on_window,
    locate_csp_sub_swatch_near_main,
    locate_csp_swatch_passive_change,
    make_anchor_from_point,
    parse_shortcut_text,
    read_csp_screen_picker_shortcut,
    read_csp_swap_colors_shortcut,
    read_screen_pixel,
    read_uniform_patch_rgb,
    resolve_anchor_point,
    send_shortcut_to_csp,
    sync_color_to_csp,
    sync_color_to_photoshop,
)
from ..apps.sai2 import app_install_from_exe
from ..core import convert, patches
from ..core.color_models import rgb8_to_vhsv, vhsv_to_rgb8
from ..core.convert import DetectedApp, OpenedFile
from ..core.model import BrushRef
from ..core.plugin import FileInfo, app as plugin_app, codecs, load_plugins
from ..core.system import export_dir, open_in_explorer, safe_filename
from ..core.updater import (
    UpdateInfo,
    check_for_updates,
    set_auto_check,
    set_skipped_version,
    should_auto_check,
    skipped_version,
)
from ..formats.sai2 import MAX_GROUP_NAME_CHARS, normalize_group_name
from .brush_grid import (THUMB, BrushGridView, BrushListModel, GroupTree, PixmapCache, ThumbnailLoader,
                         pil_to_qimage)
from . import theme
from .patch_dialog import PatchManagerDialog, create_extension_widget

log = logging.getLogger(__name__)

ROLE_SRC = Qt.UserRole + 2


def _pick_save_file(parent, title, initial_path, file_filter):
    args = (parent, title, initial_path, file_filter)
    started = time.monotonic()
    try:
        path, selected_filter = QFileDialog.getSaveFileName(*args)
    except Exception:
        log.warning("原生保存对话框异常，改用 Qt 对话框", exc_info=True)
    else:
        if path or theme.is_offscreen() or time.monotonic() - started >= 0.05:
            return path, selected_filter
        log.warning("原生保存对话框立即退出，改用 Qt 对话框")
    return QFileDialog.getSaveFileName(*args, options=QFileDialog.Option.DontUseNativeDialog)


def _dialog_start_dir(sub: str) -> str:
    try:
        return str(export_dir(sub))
    except Exception:
        log.exception("无法确定导出目录：%s", sub)
        return ""


def _with_permission_hint(message: str) -> str:
    if any(marker in message for marker in ("PermissionError", "WinError 5", "拒绝访问", "Permission denied")):
        message += "\n\nWindows「受控文件夹访问」或杀毒软件的文档保护可能阻止了写入。请尝试保存到桌面或其他磁盘（如 D:/、E:/）。"
    return message


# Friendlier names for export targets (codec names come from the format plugins).
CODEC_LABELS = {
    "csp": "Clip Studio Paint 笔刷 (.sut)",
    "brushpkg": "通用笔刷分享包 / 中间格式 (.brushpkg)",
    "huashijie": "画世界 Pro 笔刷 (.bru)",
}


# Exported files may be opened on another computer with an older app; let the user pick its version.
EXPORT_VERSIONS = {
    "csp": ("Clip Studio Paint", "target_version",
            [("自动（兼容 2.0 及以上，推荐）", ""), ("1.x 旧版", "1.13"), ("2.x – 4.x", "2.0"), ("5.x 及以上", "5.0")]),
    "krita": ("Krita", "krita_version", [("Krita 5（推荐）", ""), ("Krita 4", "4")]),
    "mypaint": ("MyPaint / GIMP / Krita", "mypaint_version",
                [("新版 v3（MyPaint 1.1+、GIMP 2.10+、Krita 5，推荐）", 3), ("旧版 v2（MyPaint 1.0 及更早）", 2)]),
}


def codec_label(c) -> str:
    return CODEC_LABELS.get(c.id, c.name)

# All styling lives in ``theme.py`` (palette, QSS, star field, dark title bar).


# ---------------------------------------------------------------------------------------------
# background work
# ---------------------------------------------------------------------------------------------
class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()

    def run(self):
        try:
            try:
                res = self.fn()
            except Exception as e:
                log.exception("background job failed")
                self.signals.failed.emit(f"{e}\n\n{traceback.format_exc(limit=3)}")
            else:
                self.signals.done.emit(res)
        except RuntimeError:  # receiver already gone (app shutting down)
            log.debug("background job finished after shutdown")


_jobs: set = set()


def run_bg(fn: Callable[[], Any], on_done: Callable[[Any], None], on_fail: Optional[Callable[[str], None]] = None):
    job = _Job(fn)
    _jobs.add(job.signals)

    def finish(*_):
        _jobs.discard(job.signals)

    job.signals.done.connect(on_done)
    job.signals.done.connect(finish)
    job.signals.failed.connect(on_fail or (lambda msg: QMessageBox.warning(None, "出错了", msg)))
    job.signals.failed.connect(finish)
    QThreadPool.globalInstance().start(job)


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------
def pil_to_pixmap(img: Image.Image, size: int = THUMB) -> QPixmap:
    """GUI thread only; workers use ``pil_to_qimage``."""
    return QPixmap.fromImage(pil_to_qimage(img, size))


def result_dialog(parent, ok: bool, message: str, files: list[Path]):
    # QMessageBox puts long text into one growing label and may let the native
    # dialog push the buttons below the screen.  Use a small modeless dialog
    # with a dedicated scrollable report and a fixed button row instead.
    box = QDialog(parent)
    box.setWindowTitle("完成" if ok else "没有完全成功")
    box.setWindowModality(Qt.NonModal)
    box.setAttribute(Qt.WA_DeleteOnClose)
    box.setMinimumSize(560, 360)
    box.resize(760, 560)

    layout = QVBoxLayout(box)
    report = QTextBrowser(box)
    report.setReadOnly(True)
    report.setPlainText(message)
    report.setLineWrapMode(QTextBrowser.WidgetWidth)
    layout.addWidget(report, 1)

    if files:
        files_box = QTextBrowser(box)
        files_box.setReadOnly(True)
        files_box.setMaximumHeight(110)
        files_box.setPlainText("生成文件：\n" + "\n".join(str(f) for f in files))
        layout.addWidget(files_box)

    buttons = QDialogButtonBox(box)
    if files:
        open_button = buttons.addButton("打开文件所在位置", QDialogButtonBox.ActionRole)
        open_button.clicked.connect(lambda: open_in_explorer(Path(files[0])))
    buttons.addButton("好的", QDialogButtonBox.AcceptRole)
    buttons.accepted.connect(box.accept)
    layout.addWidget(buttons, 0)

    # Keep a Python reference until the non-modal box finishes.  Without this,
    # a large batch result can leave a native dialog alive without a usable
    # Python wrapper on Windows.
    parent._active_result_dialog = box

    def on_finished(*_):
        if getattr(parent, "_active_result_dialog", None) is box:
            parent._active_result_dialog = None

    box.finished.connect(on_finished)
    box.open()
    theme.apply_dark_title_bar(box)


def _section_header(index_code: str, title_text: str) -> tuple[QHBoxLayout, QLabel]:
    row = QHBoxLayout()
    row.setSpacing(8)
    badge = QLabel(index_code)
    badge.setObjectName("sectionIndex")
    row.addWidget(badge)
    title = QLabel(title_text)
    title.setObjectName("title")
    row.addWidget(title)
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet(f"background: {theme.STARDUST}; max-height: 1px; border: none;")
    row.addWidget(line, 1)
    return row, title


class PosterEmblem(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 26)

    def paintEvent(self, _event):
        p = QPainter(self)
        theme.paint_poster_emblem(p, QRectF(self.rect()))
        p.end()


# ---------------------------------------------------------------------------------------------
# Page 1: move brushes
# ---------------------------------------------------------------------------------------------
def _brush_limit_controls(layout, *, sai2=False):
    row = QHBoxLayout()
    size = QSpinBox()
    size.setRange(0, 5000)
    size.setSingleStep(5)
    size.setSpecialValueText("不限制")
    size.setSuffix(" px")
    size.setToolTip("限制导出笔刷的默认尺寸上限（0 表示不限制）；适合控制 SAI2 / PS 笔刷初始大小。")
    tip = QComboBox()
    tip.addItem("不限制", 0)
    tip.addItem("512 px（流畅推荐）", 512)
    tip.addItem("256 px（极速防卡顿）", 256)
    tip.addItem("1024 px", 1024)
    tip.setToolTip("绘制卡顿时推荐限制笔尖分辨率为 512 px，仍卡顿可选 256 px。" if sai2 else
                   "缩小超大笔尖图片分辨率以显著减轻 SAI2 / PS 放大绘制时的卡顿。")
    for title, control in (("笔刷大小上限", size), ("笔尖分辨率", tip)):
        label = QLabel(title)
        label.setBuddy(control)
        row.addWidget(label)
        row.addWidget(control)
    row.addStretch()
    layout.addLayout(row)
    return size, tip


def _brush_limit_options(size, tip):
    return {key: value for key, value in (("max_size_px", size.value()), ("max_tip_px", tip.currentData()))
            if value > 0}


class TransferPage(QWidget):
    export_progress = Signal(int, int)

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.detected: list[DetectedApp] = []
        self.files: list[OpenedFile] = []
        self.source_token = 0
        self.thumb_loader = ThumbnailLoader(pil_to_qimage, max_threads=2, parent=self)
        self.thumb_cache = PixmapCache(2000)
        self.model = BrushListModel(self.thumb_loader, self.thumb_cache, self)
        self.model.checkedChanged.connect(self._update_count)

        root = QHBoxLayout(self)
        root.setContentsMargins(2, 8, 2, 2)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        root.addWidget(split)

        # --- left: sources
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 4, 0)
        lv.setSpacing(10)
        s1_row, _ = _section_header("01", "选择笔刷文件")
        lv.addLayout(s1_row)
        self.sources = QListWidget()
        self.sources.setObjectName("sources")
        self.sources.viewport().setAutoFillBackground(False)
        self.sources.currentItemChanged.connect(self._source_changed)
        lv.addWidget(self.sources, 1)
        add = QPushButton("+ 打开笔刷文件...")
        add.clicked.connect(self._open_dialog)
        lv.addWidget(add)
        h = QLabel("提示：可直接把笔刷文件或文件夹拖入窗口（如 iPad 传来的 Procreate 笔刷），无需安装目标软件即可转换。")
        h.setObjectName("hint")
        h.setWordWrap(True)
        lv.addWidget(h)
        split.addWidget(left)

        # --- right: brushes + target
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(4, 0, 0, 0)
        rv.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        badge2 = QLabel("02")
        badge2.setObjectName("sectionIndex")
        head.addWidget(badge2)
        self.title = QLabel("勾选要转换的笔刷")
        self.title.setObjectName("title")
        head.addWidget(self.title, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("按名称筛选笔刷...")
        self.search.textChanged.connect(self._filter)
        self.search.setMaximumWidth(220)
        head.addWidget(self.search)
        rv.addLayout(head)

        thumbnail_label = QLabel("卡片显示原笔刷缩略图，请在目标软件中试画以确认转换效果。")
        thumbnail_label.setObjectName("hint")
        rv.addWidget(thumbnail_label)

        self.grid = BrushGridView(self.model, parent=self)
        self.grid.setObjectName("grid")
        self.grid.viewport().setAutoFillBackground(False)
        self.grid.checkAllRequested.connect(lambda: self._check_all(True))
        self.proxy = self.grid.proxy
        self.group = GroupTree()
        self.group.viewport().setAutoFillBackground(False)
        self.group.groupChanged.connect(self._filter_with_transition)
        self.group.setVisible(False)
        body = QSplitter(Qt.Horizontal)
        body.setChildrenCollapsible(False)
        body.addWidget(self.group)
        body.addWidget(self.grid)
        body.setStretchFactor(1, 1)
        body.setSizes([210, 700])
        rv.addWidget(body, 1)
        self.status = QLabel("")
        self.status.setObjectName("hint")
        rv.addWidget(self.status)
        self.export_progress.connect(lambda done, total: self.status.setText(f"已处理 {done}/{total} 支笔刷..."))

        sel = QHBoxLayout()
        for text, fn, tip in (("全选", lambda: self._check_all(True), "勾选当前显示的全部笔刷"),
                              ("全不选", lambda: self._check_all(False), "取消勾选当前显示的全部笔刷"),
                              ("反选", self._invert, "把当前显示的笔刷勾选状态反过来")):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            sel.addWidget(b)
        sel.addStretch(1)
        inspect = QPushButton("查看所选笔刷数据")
        inspect.clicked.connect(self._inspect_brush)
        sel.addWidget(inspect)
        self.count = QLabel("已选 0 个")
        self.count.setObjectName("count")
        sel.addWidget(self.count)
        rv.addLayout(sel)

        # 03 lives in its own Constructivist focal block
        action = QFrame()
        action.setObjectName("actionBar")
        self.action_bar = action
        av = QVBoxLayout(action)
        av.setContentsMargins(16, 12, 16, 12)
        av.setSpacing(8)
        tgt = QHBoxLayout()
        tgt.setSpacing(10)
        badge3 = QLabel("03")
        badge3.setObjectName("sectionIndex")
        tgt.addWidget(badge3)
        t3 = QLabel("选择目标格式")
        t3.setObjectName("title")
        tgt.addWidget(t3)
        self.target = QComboBox()
        self.target.setMinimumWidth(320)
        self.target.setMinimumHeight(38)
        tgt.addWidget(self.target, 1)
        self.go = QPushButton("开始转换")
        self.go.setObjectName("primary")
        self.go.setMinimumWidth(180)
        self.go.setCursor(Qt.PointingHandCursor)
        self.go.clicked.connect(self._go)
        tgt.addWidget(self.go)
        self.cancel_event = threading.Event()
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setEnabled(False)
        self.cancel_button.setMinimumHeight(38)
        self.cancel_button.clicked.connect(self.cancel_event.set)
        tgt.addWidget(self.cancel_button)
        av.addLayout(tgt)
        self.capabilities = QLabel("")
        self.capabilities.setWordWrap(True)
        self.capabilities.setObjectName("hint")
        av.addWidget(self.capabilities)
        self.ignore_optional = QCheckBox("允许忽略缺失颗粒（在报告中记录）")
        self.invert_texture = QCheckBox("纹理反相（黑白反转）")
        self.invert_texture.setToolTip(
            "导出时将纹理/纸纹图像黑白反相，适配 CSP（白底黑纹）与 Procreate / 画世界 Pro 等底色相反的笔刷纹理。")
        options = QHBoxLayout()
        options.addWidget(self.ignore_optional)
        options.addWidget(self.invert_texture)
        options.addStretch()
        av.addLayout(options)
        self.max_size_px, self.max_tip_px = _brush_limit_controls(av)
        rv.addWidget(action)
        self.target.currentIndexChanged.connect(self._target_changed)
        split.addWidget(right)
        split.setSizes([260, 900])

    # sources ---------------------------------------------------------------------------------
    def set_detected(self, detected: list[DetectedApp]):
        self.detected = detected
        self._rebuild_sources()
        self._rebuild_targets()

    def _header(self, text: str):
        it = QListWidgetItem(text)
        it.setFlags(Qt.NoItemFlags)
        f = it.font()
        f.setBold(True)
        it.setFont(f)
        it.setForeground(QColor(theme.TEXT_3))
        self.sources.addItem(it)

    def _rebuild_sources(self):
        cur = self.sources.currentItem().data(ROLE_SRC) if self.sources.currentItem() else None
        self.sources.blockSignals(True)
        self.sources.clear()
        self._header("已打开的笔刷文件")
        if self.files:
            for f in self.files:
                n = f.info.brush_count if f.info else 0
                it = QListWidgetItem(f"{f.path.name}" + (f"  [{n}]" if n >= 0 else ""))
                it.setData(ROLE_SRC, ("file", f))
                it.setToolTip(str(f.path))
                self.sources.addItem(it)
        for i in range(self.sources.count()):
            if cur is not None and self.sources.item(i).data(ROLE_SRC) is not None and \
                    self.sources.item(i).data(ROLE_SRC)[1] is cur[1]:
                self.sources.setCurrentRow(i)
                break
        self.sources.blockSignals(False)

    @staticmethod
    def _target_key(data) -> Optional[tuple]:
        if not data:
            return None
        kind, obj = data
        if kind == "codec":
            return kind, obj.id
        if kind == "app_export":
            app_target, export_codec = obj
            return kind, app_target.adapter.id, export_codec.id
        return kind, obj.adapter.id, obj.label

    def _rebuild_targets(self):
        prev = self._target_key(self.target.currentData())
        self.target.blockSignals(True)
        self.target.clear()
        for c in codecs():
            if c.can_write:
                self.target.addItem(f"导出为 {codec_label(c)}", ("codec", c))
        if prev is not None:  # keep the artist's choice if the format list is rebuilt
            for i in range(self.target.count()):
                if self._target_key(self.target.itemData(i)) == prev:
                    self.target.setCurrentIndex(i)
                    break
        self.target.blockSignals(False)
        self._target_changed()

    def _target_changed(self, *_):
        data = self.target.currentData()
        if data and data[0] == "codec":
            self.capabilities.setText(convert.capability_text(data[1].id))
        else:
            self.capabilities.setText("选择目标格式并导出文件；也可以选择 .brushpkg 作为通用分享/中间格式。")

    def _inspect_brush(self):
        refs = self.checked_refs()
        if not refs:
            QMessageBox.information(self, "选择笔刷", "请先勾选一支笔刷。")
            return
        def work():
            from ..core.storage import encode
            b = refs[0].load()
            # Display the persistent public model without printing raw source bytes.
            values = {k: getattr(b, k) for k in ("name", "group", "size_px", "spacing", "opacity", "flow",
                      "tips", "texture", "dual", "size_dynamic", "opacity_dynamic", "flow_dynamic", "wet", "resources", "notes")}
            return json.dumps(encode(values, lambda data, suffix: f"已保存资源（{len(data)} 字节，{suffix}）"),
                              ensure_ascii=False, indent=2)
        def done(text):
            box = QMessageBox(self)
            box.setWindowTitle("笔刷数据")
            box.setText("公共参数、素材与动态规则；预览不代表目标软件的实际笔迹。")
            box.setDetailedText(text)
            box.exec()
        run_bg(work, done)

    def add_files(self, paths: list[Path]):
        paths = convert.expand_paths(paths)
        if not paths:
            return
        self.win.busy(f"正在读取 {len(paths)} 个文件…")

        def work():
            return [convert.open_file(p) for p in paths]

        def done(opened: list[OpenedFile]):
            self.win.idle()
            bad = [o for o in opened if o.error]
            good = [o for o in opened if not o.error]
            known = {str(f.path) for f in self.files}
            self.files += [g for g in good if str(g.path) not in known]
            self._rebuild_sources()
            if good:
                for i in range(self.sources.count()):
                    src = self.sources.item(i).data(ROLE_SRC)
                    if src and src[0] == "file" and src[1].path == good[-1].path:
                        self.sources.setCurrentRow(i)
            if bad:
                QMessageBox.warning(self, "有文件无法打开", "\n".join(f"{b.path.name}：{b.error}" for b in bad))

        run_bg(work, done, lambda m: (self.win.idle(), QMessageBox.warning(self, "出错了", m)))

    def _open_dialog(self):
        exts = " ".join(f"*{e}" for c in codecs() for e in c.extensions)
        files, _ = QFileDialog.getOpenFileNames(self, "选择笔刷文件", str(Path.home() / "Downloads"),
                                                f"笔刷文件 ({exts});;所有文件 (*)")
        if files:
            self.add_files([Path(f) for f in files])

    def _source_changed(self, cur: QListWidgetItem, _prev=None):
        if cur is None or cur.data(ROLE_SRC) is None:
            return
        kind, obj = cur.data(ROLE_SRC)
        self.source_token += 1
        token = self.source_token
        self.model.set_refs([], None)
        self.title.setText(f"勾选要转换的笔刷 // {cur.text()}")
        self.status.setText("正在读取笔刷列表…")

        def work():
            if kind == "app":
                return obj.adapter.list_brushes(obj.install)
            return obj.refs

        def done(refs):
            if token != self.source_token:
                return
            self._show_refs(refs, kind, obj)

        run_bg(work, done, lambda m: self.status.setText("读取失败：" + m.splitlines()[0]))

    @property
    def refs(self) -> list[BrushRef]:
        return self.model.refs

    @staticmethod
    def _source_ns(kind: str, obj) -> tuple:
        """Stable identity of a brush source, so thumbnails stay cached when switching back."""
        if kind == "app" and obj is not None:
            inst = obj.install
            return ("app", obj.adapter.id, inst.label if inst else "", str(inst.data_dir) if inst else "")
        if kind == "file" and obj is not None:
            try:
                mtime = obj.path.stat().st_mtime_ns
            except OSError:
                mtime = 0
            return ("file", str(obj.path), mtime)
        return ("other", id(obj))

    def _show_refs(self, refs: list[BrushRef], kind: str, obj):
        ns = self._source_ns(kind, obj) if obj is not None else None
        self.model.set_refs(refs, ns)
        log.info("showing %d brushes from %s", len(refs), ns)
        self.group.set_groups(r.group for r in refs)
        self.group.setVisible(self.group.has_groups)
        self.empty_msg = "没有找到笔刷。"
        if not refs and kind == "app" and obj is not None and obj.adapter.id == "procreate":
            self.empty_msg = "Procreate 只在 iPad 上运行：请在 iPad 上分享笔刷，把 .brushset / .brush 文件传到电脑后拖进来。"
        self._update_count()
        self._filter()
        self.grid.scrollToTop()

    def _filter_with_transition(self, *_):
        self._filter()

    # selection -------------------------------------------------------------------------------
    def _filter(self, *_):
        self.proxy.set_filter(self.search.text(), self.group.current_group())
        total, shown = len(self.refs), self.proxy.rowCount()
        if not total:
            self.status.setText(getattr(self, "empty_msg", "没有找到笔刷。"))
        else:
            head = f"共 {total} 个笔刷" + (f"，当前显示 {shown} 个" if shown != total else "")
            self.status.setText(f"{head}。单击笔刷即可勾选 / 取消，按住 Shift 单击可连续勾选一串。")
        self.grid.schedule_visible()

    def _check_all(self, on: bool):
        self.model.set_checked(self.proxy.source_rows(), on)

    def _invert(self):
        self.model.invert(self.proxy.source_rows())

    def checked_refs(self) -> list[BrushRef]:
        return self.model.checked_refs()

    def _update_count(self, *_):
        n = len(self.model.checked)
        self.count.setText(f"已选 {n} 个")
        self.go.setText(f"开始转换（{n}）" if n else "开始转换")

    # go --------------------------------------------------------------------------------------
    def _go(self):
        try:
            self._start_transfer()
        except Exception as exc:
            log.exception("无法打开导出对话框")
            QMessageBox.warning(self, "无法打开导出对话框", f"{exc}\n\n日志文件：{log_file_path()}")

    def _start_transfer(self):
        refs = self.checked_refs()
        if not refs:
            QMessageBox.information(self, "还没选笔刷", "请先在中间勾选要转换的笔刷。")
            return
        data = self.target.currentData()
        if not data:
            return
        kind, obj = data
        if kind == "codec":
            ext = obj.extensions[0] if obj.extensions else ""
            default_name = safe_filename(refs[0].name) if len(refs) == 1 else f"BrushBridge_{len(refs)}笔刷"
            default = export_dir("导出") / default_name
            path, _ = _pick_save_file(self, "选择导出位置", str(default) + ext, f"{codec_label(obj)} (*{ext})")
            if not path:
                return
            opts = _brush_limit_options(self.max_size_px, self.max_tip_px)
            opts["invert_texture"] = self.invert_texture.isChecked()
            opts["ignore_missing_optional"] = self.ignore_optional.isChecked()
            if obj.id in EXPORT_VERSIONS:
                app_name, key, choices = EXPORT_VERSIONS[obj.id]
                label, ok = QInputDialog.getItem(self, "目标软件版本", f"要在哪个版本的 {app_name} 里使用？",
                                                 [c[0] for c in choices], 0, False)
                if not ok:
                    return
                value = dict(choices)[label]
                if value:
                    opts[key] = value
            self._run_transfer(refs, lambda brushes, errors: self._export(obj, brushes, Path(path), load_errors=errors, **opts),
                               report_empty=True)

    def _export(self, c, brushes, path: Path, **opts):
        result = convert.export_detailed(brushes, c.id, path, cancel_event=self.cancel_event,
                                         progress=self.export_progress.emit, **opts)
        notes = sorted({n for row in result.entries for n in row["warnings"]})
        msg = result.summary()
        for row in result.entries:
            if row["error"]:
                msg += f"\n{row['name']}：{row['error']}"
        if notes:
            msg += "\n\n转换提示：\n· " + "\n· ".join(notes)
        files = result.files + ([result.report_path] if result.report_path else [])
        return result.ok, _with_permission_hint(msg), files, False

    def _install(self, target: DetectedApp, brushes, **opts):
        res = convert.install(target, brushes, **opts)
        return res.ok, res.message, res.files, res.needs_app_closed

    def _run_transfer(self, refs, action, report_empty=False):
        self.win.busy(f"正在转换 {len(refs)} 个笔刷…")
        self.go.setEnabled(False)
        self.cancel_event.clear()
        self.cancel_button.setEnabled(True)

        def work():
            brushes, errors = convert.load_brushes(refs)
            if not brushes and not report_empty:
                return False, "所选笔刷都读取失败：\n" + "\n".join(errors), [], False
            ok, msg, files, needs_closed = action(brushes, errors)
            if errors:
                msg += "\n\n以下笔刷读取失败：\n" + "\n".join(errors)
            return ok, msg, files, needs_closed

        def done(res):
            self.win.idle()
            self.go.setEnabled(True)
            self.cancel_button.setEnabled(False)
            ok, msg, files, needs_closed = res
            if needs_closed:
                QMessageBox.information(self, "请先关闭软件", msg)
                return
            result_dialog(self, ok, msg, [Path(f) for f in files])

        def fail(m):
            self.win.idle()
            self.go.setEnabled(True)
            self.cancel_button.setEnabled(False)
            QMessageBox.warning(self, "出错了", _with_permission_hint(m))

        run_bg(work, done, fail)


# ---------------------------------------------------------------------------------------------
# Page 2: diagnose & fix
# ---------------------------------------------------------------------------------------------
class DropZone(QFrame):
    dropped = Signal(list)

    def __init__(self, text: str):
        super().__init__()
        self.setObjectName("drop")
        self.setAcceptDrops(True)
        self.setMinimumHeight(150)
        self.setProperty("active", False)
        lay = QVBoxLayout(self)
        lab = QLabel(text)
        lab.setAlignment(Qt.AlignCenter)
        f = lab.font()
        f.setPointSize(13)
        lab.setFont(f)
        lay.addWidget(lab)

    def _set_active(self, on: bool):
        if bool(self.property("active")) != on:
            self.setProperty("active", on)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._set_active(True)

    def dragLeaveEvent(self, e):
        self._set_active(False)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        self._set_active(False)
        self.dropped.emit([Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()])
        e.acceptProposedAction()


class DiagnosePage(QWidget):
    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.info: Optional[FileInfo] = None
        v = QVBoxLayout(self)
        v.setContentsMargins(2, 8, 2, 2)
        v.setSpacing(12)
        s_diag, _ = _section_header("02", "笔刷导入诊断与修复")
        v.addLayout(s_diag)
        self.zone = DropZone("把导入失败的笔刷文件拖到这里\n或点击下方按钮选择文件")
        self.zone.dropped.connect(lambda ps: ps and self.check(ps[0]))
        v.addWidget(self.zone)
        pick = QPushButton("选择文件…")
        pick.clicked.connect(self._pick)
        v.addWidget(pick, 0, Qt.AlignLeft)
        self.report = QTextBrowser()
        self.report.viewport().setAutoFillBackground(False)
        v.addWidget(self.report, 1)
        self.fixes = QHBoxLayout()
        v.addLayout(self.fixes)

    def _pick(self):
        f, _ = QFileDialog.getOpenFileName(self, "选择笔刷文件", str(Path.home() / "Downloads"))
        if f:
            self.check(Path(f))

    def check(self, path: Path):
        self.report.setHtml(f"<p>正在检查 {path.name} …</p>")
        detected = self.win.detected

        def work():
            return convert.diagnose(path, detected)

        run_bg(work, lambda info: self._show(path, info))

    def _show(self, path: Path, info: Optional[FileInfo]):
        while self.fixes.count():
            w = self.fixes.takeAt(0).widget()
            if w:
                w.deleteLater()
        if info is None:
            self.report.setHtml(f"<h3 style='color:{theme.TEXT}'>{path.name}</h3>"
                                f"<p style='color:#FCA5A5'>[无法识别] <span style='color:{theme.TEXT_2}'>支持的格式：</span></p>"
                                f"<ul style='color:{theme.TEXT}'>" +
                                "".join(f"<li>{c.name}</li>" for c in codecs()) + "</ul>")
            return
        rows = "".join(f"<tr><td style='color:{theme.TEXT_2};padding:3px 14px 3px 0'>{k}</td>"
                       f"<td style='color:{theme.TEXT};padding:3px 0'>{v}</td></tr>" for k, v in
                       [("格式", info.format_name), ("版本", info.version or "—"),
                        ("笔刷数量", str(info.brush_count) if info.brush_count >= 0 else "—"), *info.details.items()])
        html = f"<h3 style='color:{theme.TEXT}'>{path.name}</h3><table>{rows}</table>"
        if info.problems:
            html += (f"<h4 style='color:#FBBF77'>[!] 发现的问题</h4><ul style='color:{theme.TEXT}'>"
                     + "".join(f"<li>{p}</li>" for p in info.problems) + "</ul>")
        else:
            html += (f"<p style='color:#86EFAC'>[OK] 没有发现兼容性问题。<span style='color:{theme.TEXT_2}'>"
                     "如果仍然导入失败，请确认是拖到了正确的面板（例如 CSP 要拖到「辅助工具」面板）。</span></p>")
        if info.fixes:
            html += f"<p style='color:{theme.TEXT_2}'>可以点击下面的按钮自动修复：</p>"
        self.report.setHtml(html)
        for fx in info.fixes:
            b = QPushButton(f"修复: {fx.title}")
            b.setToolTip(fx.description)
            b.clicked.connect(lambda _=False, fx=fx: self._apply(path, fx))
            self.fixes.addWidget(b)
        self.fixes.addStretch(1)

    def _apply(self, path: Path, fx):
        out = export_dir("修复后的笔刷")
        self.win.busy("正在修复…")

        def done(files):
            self.win.idle()
            result_dialog(self, True, f"已生成修复后的文件，请导入这个新文件：\n{files[0].name}" if files else "完成", files)

        run_bg(lambda: fx.apply(path, out), done, lambda m: (self.win.idle(), QMessageBox.warning(self, "修复失败", m)))


# ---------------------------------------------------------------------------------------------
# Page 3: convenience tools
# ---------------------------------------------------------------------------------------------


class UtilityPage(QWidget):
    """Small, explicit helpers that need a user-selected local application."""

    def __init__(self, win: "MainWindow"):
        super().__init__()
        self.win = win
        self.install = None
        self.refs: list[BrushRef] = []
        self.settings = QSettings("BrushBridge", "BrushBridge")
        self.setObjectName("utilityPage")
        self.setAttribute(Qt.WA_StyledBackground, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 10, 4, 4)
        root.setSpacing(14)
        title_row, _ = _section_header("03", "便捷工具 // LOCAL ADAPTERS & COLOR INSTRUMENT")
        root.addLayout(title_row)

        cards = QGridLayout()
        cards.setSpacing(14)
        cards.setColumnStretch(0, 2)
        cards.setColumnStretch(1, 1)
        cards.setRowStretch(1, 1)
        root.addLayout(cards, 1)

        setup, setup_body = self._card("01 / SAI2 连接")
        cards.addWidget(setup, 0, 0)
        self.exe_path = QLineEdit(str(self.settings.value("sai2/exe", "")))
        self.exe_path.setPlaceholderText("sai2.exe 的路径")
        self.exe_path.setAccessibleName("SAI2 程序路径")
        self.exe_path.returnPressed.connect(self._load_sai2)
        setup_body.addWidget(self.exe_path)

        path_row = QHBoxLayout()
        self.browse_button = QPushButton("浏览...")
        self.browse_button.clicked.connect(self._browse_exe)
        path_row.addWidget(self.browse_button)
        self.detect_button = QPushButton("自动检测")
        self.detect_button.clicked.connect(self._detect_sai2)
        path_row.addWidget(self.detect_button)
        self.load_button = QPushButton("读取本地笔刷")
        self.load_button.clicked.connect(lambda: self._load_sai2())
        path_row.addWidget(self.load_button)
        path_row.addStretch(1)
        setup_body.addLayout(path_row)

        self.status = QLabel("选择本机的 sai2.exe 以读取笔刷。")
        self.status.setProperty("cardHint", True)
        self.status.setWordWrap(True)
        setup_body.addWidget(self.status)

        picker, picker_body = self._card("02 / 独立取色器")
        picker.setObjectName("utilityPicker")
        cards.addWidget(picker, 0, 1)
        picker_hint = QLabel("V-HSV 色环选色、屏幕吸色与 CSP 双向联动。")
        picker_hint.setProperty("cardHint", True)
        picker_hint.setWordWrap(True)
        picker_intro = QHBoxLayout()
        picker_intro.addWidget(picker_hint, 1, Qt.AlignTop)
        hue = QFrame()
        hue.setObjectName("utilityHue")
        hue.setFixedSize(46, 46)
        hue_center = QFrame(hue)
        hue_center.setObjectName("utilityHueCenter")
        hue_center.setGeometry(8, 8, 30, 30)
        picker_intro.addWidget(hue, 0, Qt.AlignRight)
        picker_body.addLayout(picker_intro)
        picker_body.addStretch(1)
        open_picker = QPushButton("打开取色器")
        open_picker.setObjectName("utilityOpenPicker")
        open_picker.setCursor(Qt.PointingHandCursor)
        open_picker.clicked.connect(self._open_picker)
        picker_body.addWidget(open_picker, 0, Qt.AlignLeft)

        library, library_body = self._card("03 / SAI2 笔刷管理")
        cards.addWidget(library, 1, 0, 1, 2)
        list_panel = QWidget()
        list_panel.setObjectName("utilityList")
        self.brush_views = QStackedLayout(list_panel)
        self.brush_views.setContentsMargins(1, 1, 1, 1)
        empty = QLabel("从 SAI2 读取的笔刷会显示在这里。")
        empty.setProperty("cardHint", True)
        empty.setAlignment(Qt.AlignCenter)
        self.brush_views.addWidget(empty)

        self.brushes = QListWidget()
        self.brushes.setObjectName("sources")
        self.brushes.viewport().setAutoFillBackground(False)
        self.brushes.setAccessibleName("SAI2 本地笔刷")
        self.brushes.setMinimumHeight(104)
        self.brush_views.addWidget(self.brushes)
        library_body.addWidget(list_panel, 1)

        group_row = QHBoxLayout()
        group_label = QLabel("安装工具组")
        self.group_combo = QComboBox()
        self.group_combo.addItems(["导入笔刷", "基本"])
        self.group_combo.setMinimumWidth(110)
        self.group_combo.currentTextChanged.connect(self._pick_group_preset)
        self.group_name = QLineEdit("导入笔刷")
        self.group_name.setPlaceholderText("输入已有工具组名或新建分组名")
        self.group_name.setMaxLength(MAX_GROUP_NAME_CHARS)
        self.group_name.setToolTip("输入已有工具组名或新建分组名（SAI2 最多支持 15 个字符）")
        group_label.setBuddy(self.group_name)
        group_row.addWidget(group_label)
        group_row.addWidget(self.group_combo)
        group_row.addWidget(self.group_name, 1)
        library_body.addLayout(group_row)
        self.sai2_max_size_px, self.sai2_max_tip_px = _brush_limit_controls(library_body, sai2=True)

        action_row = QHBoxLayout()
        self.import_folder_button = QPushButton("导入笔刷包(文件夹)…")
        self.import_folder_button.setToolTip("选择 Brush Bridge 导出的 SAI2 笔刷文件夹（如「妈妈勾线笔」），关闭 SAI2 后一键导入工具与素材")
        self.import_folder_button.clicked.connect(self._import_external_folder)
        self.import_folder_button.setEnabled(False)
        action_row.addWidget(self.import_folder_button)
        self.import_files_button = QPushButton("导入笔刷文件…")
        self.import_files_button.setToolTip("直接选择 .saitdat / .bmp 或 .sut / .abr / .brushset / .bru 等笔刷文件安装到 SAI2")
        self.import_files_button.clicked.connect(self._import_external_files)
        self.import_files_button.setEnabled(False)
        action_row.addWidget(self.import_files_button)
        self.export_button = QPushButton("导出选中笔刷…")
        self.export_button.clicked.connect(self._export_selected)
        self.export_button.setEnabled(False)
        action_row.addWidget(self.export_button)
        self.install_button = QPushButton("复制到目标组")
        self.install_button.setToolTip("将上方列表中选中的本地 SAI2 素材/笔刷安装到目标工具组")
        self.install_button.clicked.connect(self._install_selected)
        self.install_button.setEnabled(False)
        action_row.addWidget(self.install_button)
        library_body.addLayout(action_row)

        self.csp_optimize_card = CspBrushOptimizeCard(self)
        cards.addWidget(self.csp_optimize_card, 2, 0, 1, 2)
        self._glass_cards = [setup, picker, library, self.csp_optimize_card]
        self.patch_cards_layout = QVBoxLayout()
        self.patch_cards_layout.setSpacing(14)
        cards.addLayout(self.patch_cards_layout, 3, 0, 1, 2)

    def refresh_patch_cards(self, manager: patches.PatchManager | None = None) -> None:
        manager = manager if manager is not None else patches.patch_manager()
        while self.patch_cards_layout.count():
            card = self.patch_cards_layout.takeAt(0).widget()
            self._glass_cards.remove(card)
            card.hide()
            card.deleteLater()
        for spec in manager.list_utility_cards():
            card, body = self._card(spec.name)
            card.setToolTip(spec.description)
            body.addWidget(create_extension_widget(spec, card))
            self.patch_cards_layout.addWidget(card)
            self._glass_cards.append(card)

    @staticmethod
    def _card(title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setProperty("utilityCard", True)
        body = QVBoxLayout(frame)
        body.setContentsMargins(16, 14, 16, 14)
        body.setSpacing(9)
        heading = QLabel(title)
        heading.setProperty("cardTitle", True)
        body.addWidget(heading)
        return frame, body

    def _open_picker(self):
        dialog = getattr(self, "_picker_dialog", None)
        if dialog is None:
            dialog = ColorPickerDialog(None)
            self._picker_dialog = dialog
            dialog.finished.connect(lambda *_: setattr(self, "_picker_dialog", None))
        dialog.setWindowFlag(Qt.WindowStaysOnTopHint, dialog.top_check.isChecked())
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _pick_group_preset(self, text: str):
        if text.strip():
            self.group_name.setText(text.strip())

    def _detect_sai2(self):
        found = plugin_app("sai2").detect()
        if not found or not found[0].exe:
            self.status.setText("未自动检测到 sai2.exe，请点击「浏览...」手动选择。")
            return
        self.exe_path.setText(str(found[0].exe))
        self._load_sai2()

    def _browse_exe(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 SAI2.exe", self.exe_path.text() or str(Path.home()), "SAI2 (sai2.exe)")
        if path:
            self.exe_path.setText(path)
            self._load_sai2()

    def _set_sai2_busy(self, busy: bool):
        for widget in (self.exe_path, self.browse_button, self.detect_button, self.load_button):
            widget.setEnabled(not busy)
        for button in (self.import_folder_button, self.import_files_button):
            button.setEnabled(not busy and self.install is not None)
        for button in (self.export_button, self.install_button):
            button.setEnabled(not busy and bool(self.refs))

    def _load_sai2(self, select_group: Optional[str] = None):
        path = Path(self.exe_path.text().strip())
        self.install = app_install_from_exe(path)
        self.refs = []
        self.brushes.clear()
        self.brush_views.setCurrentIndex(0)
        self.install_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.import_folder_button.setEnabled(False)
        self.import_files_button.setEnabled(False)
        self.status.setToolTip("")
        if self.install is None:
            self.status.setText("找不到可用的 sai2.exe。")
            return
        self.settings.setValue("sai2/exe", str(path))
        self.import_folder_button.setEnabled(True)
        self.import_files_button.setEnabled(True)
        adapter = plugin_app("sai2")
        try:
            self.refs = adapter.list_brushes(self.install)
            groups = adapter.list_groups(self.install) if hasattr(adapter, "list_groups") else []
        except Exception as exc:
            self.status.setText(f"读取 SAI2 设置失败：{exc}")
            return
        selected_group = normalize_group_name(select_group) if select_group is not None else ""
        cur_group = selected_group or self.group_name.text().strip() or "导入笔刷"
        choices = []
        for g in ["导入笔刷", *groups]:
            if g and g not in choices:
                choices.append(g)
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItems(choices)
        if cur_group in choices:
            self.group_combo.setCurrentText(cur_group)
        self.group_combo.blockSignals(False)
        selected_item = None
        for ref in self.refs:
            short_group = ref.group.split(" / ")[-1] if ref.group else ""
            label = f"[{short_group}] {ref.name}" if short_group else ref.name
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, ref)
            item.setToolTip(f"{ref.group}\n{ref.detail}" if ref.group else (ref.detail or ref.name))
            self.brushes.addItem(item)
            if selected_group and ref.group.endswith(f" / {selected_group}"):
                selected_item = item
        self.status.setText(f"{self.install.label} · 本地笔刷 {len(self.refs)} 支（关闭 SAI2 后可一键导入）")
        self.status.setToolTip(str(self.install.data_dir))
        enabled = bool(self.refs)
        if enabled:
            self.brush_views.setCurrentWidget(self.brushes)
            self.brushes.setCurrentItem(selected_item or self.brushes.item(0))
            if selected_item is not None:
                self.brushes.scrollToItem(selected_item)
        self.install_button.setEnabled(enabled)
        self.export_button.setEnabled(enabled)

    def _import_external_folder(self):
        if self.install is None:
            return
        start_dir = _dialog_start_dir("导出")
        folder = QFileDialog.getExistingDirectory(self, "选择导出的 SAI2 笔刷包文件夹", start_dir)
        if not folder:
            return
        self._import_sai2_paths([Path(folder)])

    def _import_external_files(self):
        if self.install is None:
            return
        exts = " ".join(f"*{e}" for c in codecs() for e in c.extensions)
        start_dir = _dialog_start_dir("导出")
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择要导入 SAI2 的笔刷文件", start_dir,
            f"笔刷文件 ({exts});;SAI2 工具与素材 (*.saitdat *.bmp *.ini);;所有文件 (*)",
        )
        if not files:
            return
        self._import_sai2_paths([Path(p) for p in files])

    def _import_sai2_paths(self, paths: list[Path]):
        inst = self.install
        if not paths or inst is None:
            return
        group = self.group_name.text().strip() or "导入笔刷"
        limits = _brush_limit_options(self.sai2_max_size_px, self.sai2_max_tip_px)

        def work():
            return plugin_app("sai2").install_files(inst, paths, group_name=group, **limits)

        self._run_sai2_install(work, group, "正在导入笔刷到 SAI2…", "SAI2 导入失败")

    def _selected_ref(self) -> Optional[BrushRef]:
        item = self.brushes.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _install_selected(self):
        ref = self._selected_ref()
        inst = self.install
        if ref is None or inst is None:
            return
        group = self.group_name.text().strip() or "导入笔刷"
        limits = _brush_limit_options(self.sai2_max_size_px, self.sai2_max_tip_px)

        def work():
            brush = ref.load()
            return plugin_app("sai2").install(inst, [brush], group_name=group, prefer_native=True, **limits)

        self._run_sai2_install(work, group, "正在安装 SAI2 笔刷…", "SAI2 安装失败")

    def _run_sai2_install(self, work: Callable[[], Any], group: str, busy_text: str, failure_title: str):
        self.win.busy(busy_text)
        self._set_sai2_busy(True)

        def done(result):
            self.win.idle()
            self._set_sai2_busy(False)
            if result.needs_app_closed:
                if result.ok:
                    self._load_sai2()
                QMessageBox.warning(self, "请先关闭 SAI2（自定义工具尚未写入）", result.message)
            elif result.ok:
                self._load_sai2(select_group=group)
                result_dialog(self, True, result.message, result.files)
            else:
                QMessageBox.warning(self, failure_title, result.message)

        def failed(message):
            self.win.idle()
            self._set_sai2_busy(False)
            QMessageBox.warning(self, failure_title, message)

        run_bg(work, done, failed)

    def _export_selected(self):
        ref = self._selected_ref()
        if ref is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "选择 SAI2 导出目录", str(Path.home() / "Downloads"))
        if not folder:
            return
        self.win.busy("正在导出 SAI2 笔刷…")
        self._set_sai2_busy(True)

        def work():
            brush = ref.load()
            destination = Path(folder) / safe_filename(ref.name)
            return convert.export([brush], "sai2", destination, prefer_native=True)

        def done(files):
            self.win.idle()
            self._set_sai2_busy(False)
            result_dialog(self, True, "已导出选中的 SAI2 笔刷。", files)

        run_bg(work, done, lambda msg: (self.win.idle(), self._set_sai2_busy(False),
                                        QMessageBox.warning(self, "SAI2 导出失败", msg)))


class CspBrushOptimizeCard(QFrame):
    """Compliant file-level .sut performance diagnostic & lightweight copy exporter."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setProperty("utilityCard", True)
        self.paths: list[Path] = []
        self._reports = []

        body = QVBoxLayout(self)
        body.setContentsMargins(16, 12, 16, 12)
        body.setSpacing(8)

        heading = QLabel("04 / CSP 笔刷防卡顿轻量化（.sut 文件级）")
        heading.setProperty("cardTitle", True)
        body.addWidget(heading)

        hint = QLabel("自动检测 .sut 高密度间距、超大贴图与重负载水彩边/混色参数，导出独立轻量化副本（绝不覆盖原文件）。")
        hint.setProperty("cardHint", True)
        hint.setWordWrap(True)
        body.addWidget(hint)

        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.pick_button = QPushButton("选择 .sut 笔刷...")
        self.pick_button.clicked.connect(self._pick)
        controls.addWidget(self.pick_button)

        self.mode_balanced = QRadioButton("均衡防卡顿（保留原生材质）")
        self.mode_balanced.setChecked(True)
        controls.addWidget(self.mode_balanced)

        self.mode_aggressive = QRadioButton("强力防卡顿（含贴图缩减 <=512px）")
        controls.addWidget(self.mode_aggressive)
        controls.addStretch(1)

        self.export_button = QPushButton("导出轻量化副本...")
        self.export_button.clicked.connect(self._export)
        self.export_button.setEnabled(False)
        controls.addWidget(self.export_button)
        body.addLayout(controls)

        self.files = QListWidget()
        self.files.setObjectName("sources")
        self.files.viewport().setAutoFillBackground(False)
        self.files.setMinimumHeight(58)
        self.files.setMaximumHeight(86)
        body.addWidget(self.files)

        self.status = QLabel("尚未选择 .sut 笔刷文件。")
        self.status.setProperty("cardHint", True)
        self.status.setWordWrap(True)
        body.addWidget(self.status)

    def load_paths(self, paths: list[Path]) -> None:
        self.paths = [Path(p) for p in paths]
        self.files.clear()
        self._reports.clear()
        for path in self.paths:
            report = analyze_sut(path)
            self._reports.append(report)
            issues_str = " / ".join(report.issues) if report.issues else "参数流畅，无需大幅改动"
            self.files.addItem(f"[{report.level}] {report.brush_name} ({path.name}) — {issues_str}")
        if self._reports:
            high_cnt = sum(1 for r in self._reports if r.level in ("可优化", "易卡顿"))
            self.status.setText(f"已诊断 {len(self._reports)} 支 CSP 笔刷，其中 {high_cnt} 支存在明显大尺寸/高密卡顿风险。")
        else:
            self.status.setText("尚未选择 .sut 笔刷文件。")
        self.export_button.setEnabled(bool(self.paths))

    def _pick(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择 CSP .sut 笔刷", str(Path.home()), "CSP Sub Tool (*.sut)"
        )
        if paths:
            self.load_paths([Path(p) for p in paths])

    def _export(self) -> None:
        if not self.paths:
            return
        folder = QFileDialog.getExistingDirectory(
            self, "选择轻量化 .sut 导出目录", _dialog_start_dir("CSP轻量化")
        )
        if not folder:
            return
        aggressive = self.mode_aggressive.isChecked()
        mode = "aggressive" if aggressive else "balanced"
        outputs: list[str] = []
        try:
            for path in self.paths:
                dst, changes = optimize_sut_file(
                    path,
                    Path(folder),
                    mode=mode,
                    reencode_large_materials=aggressive,
                )
                outputs.append(f"{dst.name}（{', '.join(changes) or '已原样复制校验'}）")
        except Exception as exc:
            QMessageBox.critical(self, "CSP 轻量化导出失败", str(exc))
            return
        self.status.setText(f"已导出 {len(outputs)} 支轻量化副本至 {folder}：" + "；".join(outputs[:4]))


class UpdateNoticeDialog(QDialog):
    """Dismissible release announcement & update prompt."""

    def __init__(
        self,
        info: UpdateInfo,
        current_version: str = __version__,
        settings: Optional[QSettings] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.info = info
        self.current_version = current_version
        self.settings = settings or QSettings("BrushBridge", "BrushBridge")
        self.setWindowTitle(f"发现新版本 Brush Bridge v{info.version}")
        self.resize(560, 400)
        self.setStyleSheet(
            f"""
            QDialog {{ background: {theme.SURFACE}; color: {theme.TEXT}; }}
            QLabel {{ color: {theme.TEXT}; background: transparent; }}
            QTextBrowser {{
                background: {theme.BG_0};
                color: {theme.TEXT};
                border: 1px solid {theme.STARDUST};
                border-radius: 2px;
                padding: 10px;
            }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        heading = QLabel(f"发现可用更新 // v{info.version}")
        heading.setStyleSheet(f"font-size: 18px; font-weight: 800; color: {theme.TEXT};")
        root.addWidget(heading)

        meta_parts = [f"当前版本：v{current_version}", f"最新版本：v{info.version}"]
        if info.date:
            meta_parts.append(f"发布日期：{info.date}")
        sub = QLabel("  ·  ".join(meta_parts))
        sub.setStyleSheet(f"font-size: 12px; color: {theme.ACCENT_SOFT}; font-weight: 700;")
        root.addWidget(sub)

        self.announcement = QTextBrowser()
        self.announcement.setReadOnly(True)
        self.announcement.setPlainText(info.announcement_text())
        root.addWidget(self.announcement, 1)

        hint = QLabel("提示：如需关闭或重新开启启动更新提醒，可随时在右上角「关于 / 反馈与赞助」中切换。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12px;")
        root.addWidget(hint)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.disable_btn = QPushButton("不再提醒")
        self.disable_btn.setToolTip("关闭启动时自动检查更新（后续可在「关于 / 反馈与赞助」中重新开启）")
        self.disable_btn.clicked.connect(self._disable_updates)
        btn_row.addWidget(self.disable_btn)

        self.skip_btn = QPushButton("跳过此版本")
        self.skip_btn.setToolTip("仅忽略当前推送的版本，待下次发布更新版本时再提示")
        self.skip_btn.clicked.connect(self._skip_version)
        btn_row.addWidget(self.skip_btn)

        btn_row.addStretch(1)

        self.later_btn = QPushButton("稍后再说")
        self.later_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.later_btn)

        self.mirror_btn: Optional[QPushButton] = None
        if info.mirror_url:
            self.mirror_btn = QPushButton("国内网盘分流")
            self.mirror_btn.setToolTip(info.mirror_label or info.mirror_url)
            self.mirror_btn.clicked.connect(self._open_mirror)
            btn_row.addWidget(self.mirror_btn)

        self.update_btn = QPushButton("前往官网更新")
        self.update_btn.setObjectName("primary")
        self.update_btn.clicked.connect(self._open_website)
        btn_row.addWidget(self.update_btn)

        root.addLayout(btn_row)

    def showEvent(self, event):
        super().showEvent(event)
        theme.apply_dark_title_bar(self)

    def _open_website(self) -> None:
        url = self.info.website_url or self.info.release_url or app_meta.WEBSITE_URL
        QDesktopServices.openUrl(QUrl(url))
        self.accept()

    def _open_mirror(self) -> None:
        if self.info.mirror_url:
            QDesktopServices.openUrl(QUrl(self.info.mirror_url))
        self.accept()

    def _skip_version(self) -> None:
        set_skipped_version(self.settings, self.info.version)
        self.reject()

    def _disable_updates(self) -> None:
        set_auto_check(self.settings, False)
        self.reject()


class AboutSponsorDialog(QDialog):
    """Constructivist About, Credits, Feedback Email, Disclaimer & Voluntary Sponsor dialog."""

    def __init__(
        self,
        version: str = __version__,
        parent: Optional[QWidget] = None,
        *,
        settings: Optional[QSettings] = None,
        update_checker: Optional[Callable[[], Optional[UpdateInfo]]] = None,
    ) -> None:
        super().__init__(parent)
        self._version = version
        self.settings = settings or QSettings("BrushBridge", "BrushBridge")
        self._update_checker = update_checker
        self._update_dialog: Optional[UpdateNoticeDialog] = None
        self.setWindowTitle(f"关于 Brush Bridge {version} · 反馈与开源声明")
        self.resize(680, 660)
        self.setStyleSheet(
            f"""
            QDialog {{ background: {theme.SURFACE}; color: {theme.TEXT}; }}
            QLabel {{ color: {theme.TEXT}; background: transparent; }}
            QGroupBox {{
                border: 1px solid {theme.STARDUST};
                border-radius: 2px;
                margin-top: 10px;
                padding: 12px 10px 10px 10px;
                color: {theme.ACCENT_SOFT};
                font-weight: 700;
            }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 4px; }}
            QScrollArea {{ border: 1px solid {theme.STARDUST}; background: {theme.BG_0}; }}
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        heading = QLabel(f"BRUSH BRIDGE // v{version}")
        heading.setStyleSheet(f"font-size: 20px; font-weight: 800; letter-spacing: 1px; color: {theme.TEXT};")
        root.addWidget(heading)

        credits = QLabel(app_meta.CREDITS_LINE)
        credits.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {theme.ACCENT_SOFT};")
        root.addWidget(credits)

        thanks = QLabel(app_meta.TESTER_THANKS)
        thanks.setStyleSheet(f"color: {theme.TEXT_2};")
        thanks.setWordWrap(True)
        root.addWidget(thanks)

        anti_resale = QLabel("本软件完全免费开源（MIT），严禁在闲鱼、淘宝等任何平台收费倒卖或捆绑销售。")
        anti_resale.setStyleSheet(
            f"background: rgba(63, 120, 255, 0.14); border-left: 3px solid {theme.ACCENT}; "
            f"padding: 7px 10px; font-weight: 700; color: {theme.TEXT};"
        )
        anti_resale.setWordWrap(True)
        root.addWidget(anti_resale)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.email_label = QLabel(f"问题反馈邮箱：{app_meta.FEEDBACK_EMAIL}")
        self.email_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        actions.addWidget(self.email_label, 1)

        self.copy_email_btn = QPushButton("复制邮箱")
        self.copy_email_btn.clicked.connect(self._copy_email)
        actions.addWidget(self.copy_email_btn)

        self.repo_btn = QPushButton("GitHub 仓库")
        self.repo_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(app_meta.REPO_URL)))
        actions.addWidget(self.repo_btn)

        self.upstream_btn = QPushButton("上游原项目")
        self.upstream_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(app_meta.UPSTREAM_URL)))
        actions.addWidget(self.upstream_btn)
        root.addLayout(actions)

        update_row = QHBoxLayout()
        update_row.setSpacing(8)
        self.auto_update_check = QCheckBox("启动时自动检查更新并推送公告")
        self.auto_update_check.setChecked(should_auto_check(self.settings))
        self.auto_update_check.toggled.connect(self._toggle_auto_update)
        update_row.addWidget(self.auto_update_check)
        update_row.addStretch(1)
        self.update_status = QLabel("")
        self.update_status.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12px;")
        update_row.addWidget(self.update_status)
        self.check_update_btn = QPushButton("立即检查更新")
        self.check_update_btn.clicked.connect(self._check_updates_now)
        update_row.addWidget(self.check_update_btn)
        root.addLayout(update_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        panel = QWidget()
        panel.setStyleSheet(f"background: {theme.BG_0};")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(12, 10, 12, 10)
        legal_text = QLabel(app_meta.DISCLAIMER_ZH + "\n\n" + app_meta.OPEN_SOURCE_SUMMARY_ZH)
        legal_text.setWordWrap(True)
        legal_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        legal_text.setStyleSheet(f"color: {theme.TEXT}; line-height: 1.45;")
        panel_layout.addWidget(legal_text)
        scroll.setWidget(panel)
        root.addWidget(scroll, 1)

        sponsor = QGroupBox("自愿赞助支持")
        sponsor_layout = QHBoxLayout(sponsor)
        sponsor_layout.setSpacing(14)

        qr_candidates = [
            Path(__file__).with_name(app_meta.SPONSOR_QR_FILENAME),
            Path(sys.executable).resolve().parent / app_meta.SPONSOR_QR_FILENAME,
            Path(__file__).resolve().parents[2] / app_meta.SPONSOR_QR_FILENAME,
        ]
        qr_path = next((p for p in qr_candidates if p.is_file()), None)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setFixedSize(148, 148)
        if qr_path is not None:
            pix = QPixmap(str(qr_path))
            if not pix.isNull():
                self.qr_label.setPixmap(pix.scaled(140, 140, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                qr_path = None
        if qr_path is None:
            self.qr_label.setText("赞助码占位区\n放入 sponsor_qr.png\n即可自动显示")
            self.qr_label.setStyleSheet(
                f"border: 1px dashed {theme.STARDUST}; color: {theme.TEXT_2}; font-size: 11px; padding: 8px;"
            )
        sponsor_layout.addWidget(self.qr_label)

        sponsor_desc_box = QVBoxLayout()
        sponsor_note = QLabel(
            "本软件所有功能永久免费开源，无任何付费墙或功能限制。\n"
            "如果 Brush Bridge 帮您节省了跨软件整理笔刷的时间，欢迎自愿请维护者喝杯咖啡。"
        )
        sponsor_note.setWordWrap(True)
        sponsor_note.setStyleSheet(f"color: {theme.TEXT_2}; font-weight: 400;")
        sponsor_desc_box.addWidget(sponsor_note)
        if app_meta.SPONSOR_LINK:
            sponsor_btn = QPushButton("打开赞助主页")
            sponsor_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(app_meta.SPONSOR_LINK)))
            sponsor_desc_box.addWidget(sponsor_btn, 0, Qt.AlignLeft)
        sponsor_desc_box.addStretch(1)
        sponsor_layout.addLayout(sponsor_desc_box, 1)
        root.addWidget(sponsor)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        root.addLayout(close_row)

    def showEvent(self, event):
        super().showEvent(event)
        theme.apply_dark_title_bar(self)

    def _copy_email(self) -> None:
        QApplication.clipboard().setText(app_meta.FEEDBACK_EMAIL)
        self.copy_email_btn.setText("已复制")

    def _toggle_auto_update(self, checked: bool) -> None:
        set_auto_check(self.settings, checked)
        self.update_status.setText("已开启启动更新推送" if checked else "已关闭启动更新推送")

    def _check_updates_now(self) -> None:
        self.check_update_btn.setEnabled(False)
        self.update_status.setText("正在检查更新…")
        checker = self._update_checker or (lambda: check_for_updates(self._version))

        def done(info: Optional[UpdateInfo]) -> None:
            try:
                self.check_update_btn.setEnabled(True)
                if info is None:
                    self.update_status.setText(f"当前已是最新版本 (v{self._version})")
                    return
                self.update_status.setText(f"发现新版本 v{info.version}")
                dlg = UpdateNoticeDialog(info, self._version, self.settings, self)
                dlg.finished.connect(
                    lambda *_: self.auto_update_check.setChecked(should_auto_check(self.settings))
                )
                self._update_dialog = dlg
                dlg.open()
            except RuntimeError:
                return

        def fail(msg: str) -> None:
            try:
                self.check_update_btn.setEnabled(True)
                first_line = (msg or "").splitlines()[0] if msg else "网络不可达"
                self.update_status.setText(f"检查失败：{first_line}")
            except RuntimeError:
                return

        run_bg(checker, done, fail)




class HueRingWidget(QWidget):
    changed = Signal(float)
    committed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hue = 0.0
        self._dragging = False
        self.setMinimumSize(160, 160)

    @staticmethod
    def ring_geometry(side: int) -> tuple[float, float, float]:
        """Return ``(outer_diameter, ring_thickness, inner_diameter)`` for ``side``."""
        outer_diameter = max(40.0, float(side) - 12.0)
        ring_thickness = max(16.0, min(26.0, float(side) * 0.10))
        inner_diameter = max(20.0, outer_diameter - 2.0 * ring_thickness)
        return outer_diameter, ring_thickness, inner_diameter

    def paintEvent(self, _event):
        import math

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = min(self.width(), self.height())
        outer_d, ring_w, inner_d = self.ring_geometry(side)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        outer_r = outer_d / 2.0
        inner_r = inner_d / 2.0

        # CSP/SAI orientation: red at upper-left (150 deg CCW from +x), green at
        # upper-right, blue across the lower half.
        gradient = QConicalGradient(cx, cy, 150)
        for pos, color in ((0.0, "#ff0000"), (1/6, "#ff00ff"), (2/6, "#0000ff"),
                           (3/6, "#00ffff"), (4/6, "#00ff00"), (5/6, "#ffff00"), (1.0, "#ff0000")):
            gradient.setColorAt(pos, QColor(color))
        p.setBrush(QBrush(gradient))
        p.setPen(QPen(QColor("#14151A"), 1))
        p.drawEllipse(cx - outer_r, cy - outer_r, outer_d, outer_d)

        p.setBrush(QColor(theme.NEUTRAL_CANVAS))
        p.setPen(QPen(QColor("#14151A"), 1))
        p.drawEllipse(cx - inner_r, cy - inner_r, inner_d, inner_d)

        angle = math.radians(self.hue - 150.0)
        mid_r = (outer_r + inner_r) / 2.0
        cur_r = max(5.0, min(8.0, ring_w * 0.36))
        x = cx + mid_r * math.cos(angle)
        y = cy + mid_r * math.sin(angle)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 230), 2.6))
        p.drawEllipse(x - cur_r - 1.0, y - cur_r - 1.0, (cur_r + 1.0) * 2.0, (cur_r + 1.0) * 2.0)
        p.setPen(QPen(QColor(255, 255, 255, 245), 1.8))
        p.drawEllipse(x - cur_r, y - cur_r, cur_r * 2.0, cur_r * 2.0)

    def _is_on_ring(self, x: float, y: float) -> bool:
        import math

        side = min(self.width(), self.height())
        outer_d, _, inner_d = self.ring_geometry(side)
        dx, dy = x - self.width() / 2.0, y - self.height() / 2.0
        dist = math.hypot(dx, dy)
        return (inner_d / 2.0 - 5.0) <= dist <= (outer_d / 2.0 + 6.0)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._is_on_ring(event.position().x(), event.position().y()):
            self._dragging = True
            self._set_from_pos(event.position().x(), event.position().y())
            event.accept()

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.LeftButton):
            self._set_from_pos(event.position().x(), event.position().y())
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self._set_from_pos(event.position().x(), event.position().y())
            event.accept()
            self.committed.emit()

    def _set_from_pos(self, x, y):
        import math
        dx, dy = x - self.width() / 2.0, y - self.height() / 2.0
        self.hue = (math.degrees(math.atan2(dy, dx)) + 150.0) % 360.0
        self.changed.emit(self.hue)
        self.update()


class SaturationValueWidget(QWidget):
    changed = Signal(float, float)
    committed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hue, self.saturation, self.value = 0.0, 1.0, 1.0
        self._rendered_key = None
        self._rendered_image = None
        self._dragging = False
        self.setMinimumSize(64, 64)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        width, height = max(1, self.width()), max(1, self.height())
        key = (width, height, round(self.hue, 3))
        if self._rendered_key != key:
            import colorsys
            import numpy as np

            saturation = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
            value = np.linspace(1.0, 0.0, height, dtype=np.float32)[:, None]
            pure = np.asarray(colorsys.hsv_to_rgb((self.hue % 360.0) / 360.0, 1.0, 1.0), dtype=np.float32)
            chroma = saturation * (1.0 - 0.5 * saturation * (1.0 - value))
            rgb = value[:, :, None] - chroma[:, :, None] * (1.0 - pure[None, None, :])
            pixels = np.rint(np.clip(rgb, 0.0, 1.0) * 255.0).astype(np.uint8)
            image = QImage(pixels.data, width, height, width * 3, QImage.Format_RGB888).copy()
            self._rendered_key, self._rendered_image = key, image
        p.setClipRect(self.rect())
        p.drawImage(0, 0, self._rendered_image)
        p.setBrush(Qt.NoBrush)
        x, y = self.saturation * self.width(), (1.0 - self.value) * self.height()
        p.setPen(QPen(QColor(0, 0, 0, 220), 2.2))
        p.drawEllipse(x - 6.5, y - 6.5, 13.0, 13.0)
        p.setPen(QPen(QColor(255, 255, 255, 245), 1.6))
        p.drawEllipse(x - 5.5, y - 5.5, 11.0, 11.0)
        p.setPen(QPen(QColor("#141414"), 1.5))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def set_hue(self, hue):
        self.hue = hue
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self._set_from_pos(event.position().x(), event.position().y())
            event.accept()

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.LeftButton):
            self._set_from_pos(event.position().x(), event.position().y())
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self._set_from_pos(event.position().x(), event.position().y())
            event.accept()
            self.committed.emit()

    def _set_from_pos(self, x, y):
        self.saturation = max(0.0, min(1.0, x / max(1, self.width())))
        self.value = max(0.0, min(1.0, 1.0 - y / max(1, self.height())))
        self.changed.emit(self.saturation, self.value)
        self.update()


class ColorWheelWidget(QWidget):
    """CSP/SAI-style nested hue ring and V-HSV square that scales with the window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ring = HueRingWidget(self)
        self.square = SaturationValueWidget(self)
        self.setMinimumSize(160, 160)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def sizeHint(self) -> QSize:
        return QSize(260, 260)

    def paintEvent(self, _event):
        # Low-saturation neutral grey canvas: no blue cast around the colours being judged.
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(theme.NEUTRAL_EDGE), 1))
        p.setBrush(QColor(theme.NEUTRAL_CANVAS))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 2, 2)

    def resizeEvent(self, event):
        side = min(self.width(), self.height())
        x0 = (self.width() - side) // 2
        y0 = (self.height() - side) // 2
        self.ring.setGeometry(x0, y0, side, side)
        # The square's diagonal must strictly fit inside the circular hole of
        # the hue ring with a small dark gap around all four corners.
        _, _, inner_diameter = HueRingWidget.ring_geometry(side)
        square_side = max(64, int((inner_diameter - 6.0) / 1.41421356237))
        self.square.setGeometry(
            x0 + (side - square_side) // 2,
            y0 + (side - square_side) // 2,
            square_side,
            square_side,
        )
        super().resizeEvent(event)


class DualSwatch(QWidget):
    """CSP/SAI-style Main/Sub color slots that store two colors independently."""

    clicked = Signal()
    slotChanged = Signal(int)
    swapped = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.slot_colors = [QColor("#FF0000"), QColor("#FFFFFF")]
        self.active_slot = 0
        self.setFixedSize(62, 42)
        self.setToolTip("左键点击主色/副色切换编辑槽位；点击右上角主副切换；双击打开数值输入")

    @property
    def current(self) -> QColor:
        return self.slot_colors[self.active_slot]

    @current.setter
    def current(self, color: QColor):
        self.slot_colors[self.active_slot] = QColor(color)

    @property
    def previous(self) -> QColor:
        return self.slot_colors[1 - self.active_slot]

    @previous.setter
    def previous(self, color: QColor):
        self.slot_colors[1 - self.active_slot] = QColor(color)

    def set_active_color(self, color: QColor):
        self.slot_colors[self.active_slot] = QColor(color)
        self.update()

    def set_slot_color(self, slot: int, color: QColor):
        slot = max(0, min(1, int(slot)))
        self.slot_colors[slot] = QColor(color)
        self.update()

    def set_colors(self, current: QColor, previous: QColor):
        self.slot_colors[self.active_slot] = QColor(current)
        self.slot_colors[1 - self.active_slot] = QColor(previous)
        self.update()

    @staticmethod
    def slot_rect(index: int) -> QRect:
        return QRect(3, 3, 28, 28) if index == 0 else QRect(23, 12, 28, 28)

    @staticmethod
    def swap_rect() -> QRect:
        return QRect(34, 1, 20, 11)

    def active_global_center(self) -> QPoint:
        """Return the screen coordinate of the active slot's unobstructed center."""
        rect = self.slot_rect(self.active_slot)
        return self.mapToGlobal(rect.center())

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if self.swap_rect().contains(pos):
                self.slot_colors[0], self.slot_colors[1] = self.slot_colors[1], self.slot_colors[0]
                self.swapped.emit()
                self.update()
                return
            inactive = 1 - self.active_slot
            active_r = self.slot_rect(self.active_slot)
            inactive_r = self.slot_rect(inactive)
            # Active slot is drawn on top; clicking the visible part of the
            # inactive slot switches to it without overwriting either slot.
            if inactive_r.contains(pos) and not active_r.contains(pos):
                self.active_slot = inactive
                self.slotChanged.emit(self.active_slot)
                self.update()
                return
            if active_r.contains(pos):
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        inactive = 1 - self.active_slot

        # Draw inactive slot behind
        r_in = self.slot_rect(inactive)
        p.setPen(QPen(QColor("#606060"), 1))
        p.setBrush(self.slot_colors[inactive])
        p.drawRoundedRect(r_in, 4, 4)

        # Draw active slot on top so its entire 28x28 area is solid & unobstructed
        r_act = self.slot_rect(self.active_slot)
        p.setPen(QPen(QColor("#121212"), 2.5))
        p.setBrush(self.slot_colors[self.active_slot])
        p.drawRoundedRect(r_act, 4, 4)
        p.setPen(QPen(QColor("#ffffff"), 1.3))
        p.drawRoundedRect(r_act.adjusted(1, 1, -1, -1), 3, 3)

        # Tiny swap arrows in top-right corner (drawn with QPainter so it never
        # depends on Unicode symbol font fallback).
        sr = self.swap_rect()
        cx, cy = sr.center().x(), sr.center().y()
        p.setPen(QPen(QColor("#b8b8b8"), 1.3))
        p.drawLine(cx - 5, cy - 2, cx + 4, cy - 2)
        p.drawLine(cx + 2, cy - 4, cx + 4, cy - 2)
        p.drawLine(cx + 2, cy, cx + 4, cy - 2)
        p.drawLine(cx - 4, cy + 2, cx + 5, cy + 2)
        p.drawLine(cx - 2, cy, cx - 4, cy + 2)
        p.drawLine(cx - 2, cy + 4, cx - 4, cy + 2)


class SwatchPaletteBar(QWidget):
    """8 independent saved color slots so the artist can store and recall colors separately."""

    colorSelected = Signal(float, float, float)

    def __init__(self, parent=None, count: int = 8):
        super().__init__(parent)
        self.count = count
        self.slots: list[Optional[tuple[float, float, float]]] = [None] * count
        self.selected_index = 0
        self.setFixedHeight(22)
        self.setMinimumWidth(160)
        self.setToolTip("独立存色格：左键点击已存色格读取颜色；点击空格、右键点击任意格或点右侧「+ 存色」将当前颜色存入该格")

    def load_from_list(self, items: list):
        for i in range(min(self.count, len(items))):
            val = items[i]
            if isinstance(val, (list, tuple)) and len(val) == 3:
                try:
                    self.slots[i] = (float(val[0]), float(val[1]), float(val[2]))
                except (TypeError, ValueError):
                    self.slots[i] = None
        self.update()

    def to_list(self) -> list:
        return [list(s) if s is not None else None for s in self.slots]

    def save_to_slot(self, hsv: tuple[float, float, float], index: Optional[int] = None) -> int:
        if index is None:
            # Prefer the first empty slot; if all are full, store into selected_index
            empty = next((i for i, s in enumerate(self.slots) if s is None), None)
            index = empty if empty is not None else self.selected_index
        index = max(0, min(self.count - 1, int(index)))
        self.slots[index] = (float(hsv[0]), float(hsv[1]), float(hsv[2]))
        self.selected_index = index
        self.update()
        return index

    def _cell_rect(self, index: int) -> QRect:
        gap = 4
        w = max(16, (self.width() - gap * (self.count - 1)) // self.count)
        return QRect(index * (w + gap), 1, w, self.height() - 2)

    def _index_at(self, pos: QPoint) -> Optional[int]:
        for i in range(self.count):
            if self._cell_rect(i).contains(pos):
                return i
        return None

    def mousePressEvent(self, event):
        idx = self._index_at(event.position().toPoint())
        if idx is None:
            return
        self.selected_index = idx
        if event.button() == Qt.RightButton:
            self.parent()._save_current_to_palette(idx)
            return
        if event.button() == Qt.LeftButton:
            if self.slots[idx] is not None:
                h, s, v = self.slots[idx]
                self.colorSelected.emit(h, s, v)
                self.update()
            else:
                self.parent()._save_current_to_palette(idx)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i in range(self.count):
            r = self._cell_rect(i)
            hsv = self.slots[i]
            if hsv is not None:
                rgb = vhsv_to_rgb8(*hsv)
                p.setBrush(QColor(*rgb))
            else:
                p.setBrush(QColor(theme.NEUTRAL_CANVAS))
            if i == self.selected_index:
                p.setPen(QPen(QColor("#E6EBF5"), 1.6))
            else:
                p.setPen(QPen(QColor("#3A3D48"), 1.0))
            p.drawRoundedRect(r, 3, 3)


def _parse_hex_color(text: str) -> QColor:
    raw = text.strip().lstrip("#")
    if len(raw) in (3, 6) and all(ch in "0123456789abcdefABCDEF" for ch in raw):
        return QColor("#" + raw)
    return QColor(text.strip())


def _format_csp_hex(color: QColor) -> str:
    """Return 6-digit uppercase HEX without leading ``#`` for CSP's HEX input box."""
    return color.name().lstrip("#").upper()


class ColorInputDialog(QDialog):
    """Small, explicit RGB/HEX editor opened from the dual swatch."""

    def __init__(self, parent=None, rgb=(255, 0, 0)):
        super().__init__(parent)
        self.setWindowTitle("输入颜色")
        self.setStyleSheet(theme.picker_qss())
        self.setMinimumWidth(280)
        root = QVBoxLayout(self)
        grid = QGridLayout()
        self.spins = {}
        for row, (label, key) in enumerate((("R", "r"), ("G", "g"), ("B", "b"))):
            grid.addWidget(QLabel(label), row, 0)
            spin = QSpinBox()
            spin.setRange(0, 255)
            spin.setValue(rgb["rgb".index(key)])
            self.spins[key] = spin
            grid.addWidget(spin, row, 1)
        grid.addWidget(QLabel("HEX"), 0, 2)
        self.hex_edit = QLineEdit(_format_csp_hex(QColor(*rgb)))
        grid.addWidget(self.hex_edit, 0, 3, 1, 2)
        root.addLayout(grid)
        self.preview = QLabel()
        self.preview.setMinimumHeight(28)
        root.addWidget(self.preview)
        for spin in self.spins.values():
            spin.editingFinished.connect(self._sync_hex)
        self.hex_edit.editingFinished.connect(self._sync_rgb)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.setMinimumHeight(34)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._sync_hex()

    def _on_accept(self):
        self._sync_hex()
        self.accept()

    def _sync_hex(self):
        color = QColor(self.spins["r"].value(), self.spins["g"].value(), self.spins["b"].value())
        self.hex_edit.setText(_format_csp_hex(color))
        self.preview.setStyleSheet(f"background:{color.name()}; border:1px solid {theme.NEUTRAL_EDGE}; border-radius:5px;")

    def _sync_rgb(self):
        color = _parse_hex_color(self.hex_edit.text())
        if color.isValid():
            for key, value in zip("rgb", (color.red(), color.green(), color.blue())):
                self.spins[key].setValue(value)
            self._sync_hex()

    def rgb(self):
        return tuple(self.spins[key].value() for key in "rgb")


class ScreenEyedropperOverlay(QWidget):
    """Full-desktop click-catcher with 9x9 zoomed pixel loupe for reverse screen color picking."""

    colorHovered = Signal(int, int, int)
    colorPicked = Signal(int, int, int, int, int)  # r, g, b, phys_x, phys_y
    cancelled = Signal()

    def __init__(self, hint_text: str = "左键吸取颜色 · 右键或 Esc 取消"):
        super().__init__(None)
        self._hint_text = hint_text
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)

        # Capture the clean physical desktop BEFORE showing the overlay
        self._phys_capture = capture_virtual_screen()
        screen = QGuiApplication.primaryScreen()
        vgeo = screen.virtualGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        self.setGeometry(vgeo)
        self._qt_fallback = (
            screen.grabWindow(0).toImage() if (self._phys_capture is None and screen is not None) else None
        )

        self._cursor_local = self.mapFromGlobal(QCursor.pos())
        self._current_phys = get_physical_cursor_pos() or (QCursor.pos().x(), QCursor.pos().y())
        self._current_rgb = self._sample_rgb(*self._current_phys)

    def _sample_rgb(self, phys_x: int, phys_y: int) -> tuple[int, int, int]:
        if self._phys_capture is not None:
            (x0, y0, w, h), arr = self._phys_capture
            ix = max(0, min(w - 1, int(phys_x - x0)))
            iy = max(0, min(h - 1, int(phys_y - y0)))
            c = arr[iy, ix]
            return int(c[0]), int(c[1]), int(c[2])
        if self._qt_fallback is not None and not self._qt_fallback.isNull():
            ix = max(0, min(self._qt_fallback.width() - 1, int(phys_x)))
            iy = max(0, min(self._qt_fallback.height() - 1, int(phys_y)))
            col = self._qt_fallback.pixelColor(ix, iy)
            return col.red(), col.green(), col.blue()
        got = read_screen_pixel(phys_x, phys_y)
        return got if got is not None else (0, 0, 0)

    def _sample_patch(self, phys_x: int, phys_y: int, half: int = 4) -> list[list[tuple[int, int, int]]]:
        rows = []
        for dy in range(-half, half + 1):
            row = []
            for dx in range(-half, half + 1):
                row.append(self._sample_rgb(phys_x + dx, phys_y + dy))
            rows.append(row)
        return rows

    def mouseMoveEvent(self, event):
        self._cursor_local = event.position().toPoint()
        phys = get_physical_cursor_pos()
        if phys is None:
            gp = event.globalPosition().toPoint()
            phys = (gp.x(), gp.y())
        self._current_phys = phys
        rgb = self._sample_rgb(*phys)
        if rgb != self._current_rgb:
            self._current_rgb = rgb
            self.colorHovered.emit(*rgb)
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            phys = get_physical_cursor_pos() or self._current_phys
            rgb = self._sample_rgb(*phys)
            self.hide()
            self.colorPicked.emit(rgb[0], rgb[1], rgb[2], int(phys[0]), int(phys[1]))
            self.close()
            event.accept()
            return
        if event.button() == Qt.RightButton:
            self.hide()
            self.cancelled.emit()
            self.close()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
            self.cancelled.emit()
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # Alpha=1 intercepts mouse clicks on Windows without tinting the live screen visibly
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))

        # Magnifier loupe card near cursor
        cell = 11
        half = 4
        grid_px = (half * 2 + 1) * cell  # 99px
        card_w, card_h = grid_px + 18, grid_px + 54
        cx, cy = self._cursor_local.x(), self._cursor_local.y()
        lx = cx + 22 if cx + 22 + card_w < self.width() - 8 else cx - 22 - card_w
        ly = cy + 22 if cy + 22 + card_h < self.height() - 8 else cy - 22 - card_h
        card = QRectF(lx, ly, card_w, card_h)

        p.setPen(QPen(QColor(155, 205, 255, 130), 1.2))
        p.setBrush(QColor(6, 14, 30, 232))
        p.drawRoundedRect(card, 12, 12)

        patch = self._sample_patch(*self._current_phys, half=half)
        gx0 = int(card.left()) + 9
        gy0 = int(card.top()) + 9
        p.setPen(QPen(QColor(255, 255, 255, 22), 0.6))
        for ry, row in enumerate(patch):
            for rx, (cr, cg, cb) in enumerate(row):
                p.setBrush(QColor(cr, cg, cb))
                p.drawRect(gx0 + rx * cell, gy0 + ry * cell, cell, cell)

        # Highlight center target pixel
        center_r = QRect(gx0 + half * cell, gy0 + half * cell, cell, cell)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 220), 2.2))
        p.drawRect(center_r.adjusted(-1, -1, 1, 1))
        p.setPen(QPen(QColor(255, 255, 255, 245), 1.4))
        p.drawRect(center_r)

        # Swatch dot + HEX readout + short hint
        r, g, b = self._current_rgb
        hex_str = f"#{r:02X}{g:02X}{b:02X}"
        sw = QRectF(card.left() + 10, gy0 + grid_px + 8, 16, 16)
        p.setPen(QPen(QColor(255, 255, 255, 160), 1.0))
        p.setBrush(QColor(r, g, b))
        p.drawRoundedRect(sw, 4, 4)

        f = QFont("Consolas", 10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(sw.right() + 6, sw.top() - 1, card_w - 36, 18), Qt.AlignVCenter | Qt.AlignLeft, hex_str)

        f2 = QFont("Microsoft YaHei UI", 8)
        p.setFont(f2)
        p.setPen(QColor(theme.TEXT_2))
        p.drawText(
            QRectF(card.left() + 6, sw.bottom() + 2, card_w - 12, 18),
            Qt.AlignCenter,
            self._hint_text,
        )
        p.end()


class ColorPickerDialog(QDialog):
    """Independent SAI-like V-HSV picker with reverse screen eyedropper & bidirectional CSP sync."""

    SYNC_MODES = (
        "自动同步 CSP",
        "全程同步 CSP",
        "自动同步 Photoshop",
        "手动同步",
        "仅复制",
    )
    MODE_AUTO_CSP = 0
    MODE_LIVE_CSP = 1
    MODE_AUTO_PS = 2
    MODE_MANUAL = 3
    MODE_COPY_ONLY = 4

    def __init__(self, parent=None, embedded=False):
        super().__init__(parent)
        self.embedded = embedded
        self.settings = QSettings("BrushBridge", "BrushBridge")
        self.setWindowTitle("V-HSV 色轮 · CSP 联动")
        self.setStyleSheet(theme.picker_qss())
        if not embedded:
            self.setWindowFlag(Qt.Tool, True)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setMinimumSize(268, 346)
        self.resize(386, 438)

        # Two independent V-HSV slots for Main Color (0) and Sub Color (1)
        self._slot_hsv: list[list[float]] = [[0.0, 1.0, 1.0], [0.0, 0.0, 1.0]]
        self.hue, self.saturation, self.value = 0.0, 1.0, 1.0
        self._last_color = QColor("#FF0000")
        self.previous_color = QColor("#FFFFFF")
        self._input_dialog = None
        self._eyedropper_overlay: Optional[ScreenEyedropperOverlay] = None
        self._updating = False
        self._pending_fields = {}
        self._field_commit_scheduled = False

        # Coalesced single-shot sync timer + re-entrancy guard
        self._syncing = False
        self._last_auto_synced: Optional[tuple[int, int, tuple[int, int, int]]] = None
        self._last_auto_sync_ts = 0.0
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(30)
        self._sync_timer.timeout.connect(self._run_auto_sync)

        # Bidirectional ("全程同步 CSP") dual-swatch state (persistent across temporary occlusion/hover)
        self._csp_anchor: Optional[dict] = self._load_saved_csp_anchor("picker/csp_fg_anchor")
        self._csp_sub_anchor: Optional[dict] = self._load_saved_csp_anchor("picker/csp_sub_anchor")
        self._poll_pause_until = 0.0
        self._csp_candidate_rgb: Optional[tuple[int, int, int]] = None
        self._csp_sub_candidate_rgb: Optional[tuple[int, int, int]] = None
        self._prev_csp_frame = None
        self._last_passive_scan_ts = 0.0
        self._csp_poll_timer = QTimer(self)
        self._csp_poll_timer.setInterval(240)
        self._csp_poll_timer.timeout.connect(self._poll_csp_foreground_color)

        saved_sc = str(self.settings.value("picker/csp_shortcut", "")).strip()
        self.csp_shortcut = parse_shortcut_text(saved_sc) if saved_sc else read_csp_screen_picker_shortcut()
        saved_swap = str(self.settings.value("picker/csp_swap_shortcut", "")).strip()
        self.csp_swap_shortcut = (
            parse_shortcut_text(saved_swap) if saved_swap else read_csp_swap_colors_shortcut()
        ) or ("X", 0)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self.wheel = ColorWheelWidget(self)
        self.ring = self.wheel.ring
        self.square = self.wheel.square
        self.ring.changed.connect(self._hue_changed)
        self.square.changed.connect(self._sv_changed)
        self.ring.committed.connect(self._on_pick_committed)
        self.square.committed.connect(self._on_pick_committed)
        root.addWidget(self.wheel, 1)

        # Row 1: Dual swatch (Main / Sub) + HSV summary + inline HEX + screen eyedropper + numeric toggle
        summary = QHBoxLayout()
        summary.setSpacing(6)
        self.swatch = DualSwatch(self)
        self.swatch.clicked.connect(self._open_color_input)
        self.swatch.slotChanged.connect(self._on_slot_switched)
        self.swatch.swapped.connect(self._on_slots_swapped)
        summary.addWidget(self.swatch)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)
        self.hsv_summary = QLabel("H 000   S 100   V 100")
        self.hsv_summary.setObjectName("hint")
        info_col.addWidget(self.hsv_summary)

        hex_row = QHBoxLayout()
        hex_row.setSpacing(4)
        hex_prefix = QLabel("#")
        hex_prefix.setObjectName("hint")
        hex_row.addWidget(hex_prefix)
        self.hex_edit = QLineEdit("FF0000")
        self.hex_edit.setFixedWidth(64)
        self.hex_edit.setToolTip("不含 # 的 6 位 HEX，可直接粘贴到 CSP 颜色设置 HEX 框（输入框同时兼容带/不带 #）")
        self.hex_edit.editingFinished.connect(self._hex_changed)
        hex_row.addWidget(self.hex_edit)
        self.copy_button = QPushButton("复制")
        self.copy_button.setToolTip("复制 6 位纯 HEX（不含 #，可直接粘贴进 CSP 颜色设置）")
        self.copy_button.clicked.connect(self._copy_hex)
        hex_row.addWidget(self.copy_button)

        self.screen_pick_button = QPushButton("吸色")
        self.screen_pick_button.setToolTip(
            "反向取色：点击后可在屏幕任意位置吸取颜色（右键可手动定位 CSP 前景色块用于全程同步）"
        )
        self.screen_pick_button.clicked.connect(self.start_screen_eyedropper)
        self.screen_pick_button.setContextMenuPolicy(Qt.CustomContextMenu)
        self.screen_pick_button.customContextMenuRequested.connect(self._show_eyedropper_menu)
        hex_row.addWidget(self.screen_pick_button)

        self.toggle_fields_button = QPushButton("数值")
        self.toggle_fields_button.setCheckable(True)
        self.toggle_fields_button.setToolTip("展开或收起 R/G/B/H/S/V 精确输入框")
        hex_row.addWidget(self.toggle_fields_button)
        hex_row.addStretch(1)
        info_col.addLayout(hex_row)
        summary.addLayout(info_col, 1)
        root.addLayout(summary)

        # Row 2: 8-slot independent color palette bar + store button
        pal_row = QHBoxLayout()
        pal_row.setSpacing(4)
        self.palette_bar = SwatchPaletteBar(self, count=8)
        saved_pal = self.settings.value("picker/palette_slots", [])
        if isinstance(saved_pal, list):
            self.palette_bar.load_from_list(saved_pal)
        self.palette_bar.colorSelected.connect(self._on_palette_color_selected)
        pal_row.addWidget(self.palette_bar, 1)
        self.save_swatch_button = QPushButton("+ 存色")
        self.save_swatch_button.setToolTip("将当前颜色存入下方选中/空白的色板格（也可右键点击任意色格覆盖保存）")
        self.save_swatch_button.clicked.connect(lambda: self._save_current_to_palette(None))
        pal_row.addWidget(self.save_swatch_button)
        root.addLayout(pal_row)

        # Collapsible inline numeric grid (R/G/B/H/S/V)
        grid = QGridLayout()
        grid.setContentsMargins(0, 2, 0, 2)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(4)
        self.fields = {}
        for row, (label, key, maximum) in enumerate((("R", "r", 255), ("G", "g", 255), ("B", "b", 255),
                                                       ("H", "h", 359), ("S", "s", 100), ("V", "v", 100))):
            spin = QSpinBox()
            spin.setRange(0, maximum)
            spin.editingFinished.connect(lambda key=key: self._field_changed(key))
            grid.addWidget(QLabel(label), row // 3, (row % 3) * 2)
            grid.addWidget(spin, row // 3, (row % 3) * 2 + 1)
            self.fields[key] = spin
        self.grid_container = QWidget(self)
        self.grid_container.setLayout(grid)
        self.grid_container.setVisible(False)
        self.toggle_fields_button.toggled.connect(self._toggle_numeric_fields)
        root.addWidget(self.grid_container)

        # Row 3: CSP synchronization & window controls
        controls = QHBoxLayout()
        controls.setSpacing(4)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(list(self.SYNC_MODES))
        self.mode_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.mode_combo.setMinimumContentsLength(6)
        saved_mode_text = str(self.settings.value("picker/sync_mode_text", "")).strip()
        if saved_mode_text in self.SYNC_MODES:
            self.mode_combo.setCurrentIndex(self.SYNC_MODES.index(saved_mode_text))
        else:
            legacy_idx = int(self.settings.value("picker/sync_mode", 0) or 0)
            legacy_map = {0: self.MODE_AUTO_CSP, 1: self.MODE_AUTO_PS, 2: self.MODE_MANUAL, 3: self.MODE_COPY_ONLY}
            self.mode_combo.setCurrentIndex(legacy_map.get(legacy_idx, self.MODE_AUTO_CSP))
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        controls.addWidget(self.mode_combo, 1)

        self.sync_button = QPushButton("同步")
        self.sync_button.setObjectName("accent")
        self.sync_button.setToolTip("立即将当前颜色传给选中的 CSP 或 Photoshop")
        self.sync_button.clicked.connect(lambda: self.sync_to_target(force=True))
        controls.addWidget(self.sync_button)

        self.shortcut_button = QPushButton(f"键:{format_shortcut(self.csp_shortcut)}")
        self.shortcut_button.setToolTip(
            "CSP「编辑 → 获得屏幕颜色」快捷键（已自动从 CSP 配置读取，点击可手动修改）"
        )
        self.shortcut_button.clicked.connect(self._configure_csp_shortcut)
        controls.addWidget(self.shortcut_button)

        controls.addWidget(QLabel("冻结"))
        self.freeze_combo = QComboBox()
        self.freeze_combo.addItems(["关闭", "0.3 秒", "0.6 秒", "1.0 秒", "2.0 秒"])
        saved_freeze = int(self.settings.value("picker/freeze_index", 2) or 2)
        self.freeze_combo.setCurrentIndex(max(0, min(saved_freeze, self.freeze_combo.count() - 1)))
        self.freeze_combo.setToolTip("同步取色时把鼠标/数位笔指针锁在色块上，避免手抖导致取到别处")
        self.freeze_combo.currentIndexChanged.connect(
            lambda idx: self.settings.setValue("picker/freeze_index", idx)
        )
        controls.addWidget(self.freeze_combo)

        self.top_check = QCheckBox("置顶")
        self.top_check.setChecked(True)
        self.top_check.toggled.connect(self._set_topmost)
        controls.addWidget(self.top_check)
        root.addLayout(controls)

        self.status_label = QLabel(
            f"CSP 屏幕取色键：{format_shortcut(self.csp_shortcut)}（自动同步时会短暂冻结指针）"
        )
        self.status_label.setObjectName("status")
        root.addWidget(self.status_label)
        self.color_bridge_button: QPushButton | None = None
        self._color_bridge_dialog: QDialog | None = None
        self.refresh_color_bridges()
        self._update_sync_target_ui(self.mode_combo.currentIndex())

        self._sync_from_hsv()

    def refresh_color_bridges(self, manager: patches.PatchManager | None = None) -> None:
        self._color_bridges = (patches.list_color_bridges() if manager is None else manager.list_color_bridges())
        if self._color_bridge_dialog is not None:
            self._color_bridge_dialog.close()
        if self._color_bridges and self.color_bridge_button is None:
            self.color_bridge_button = QPushButton("颜色桥接", self)
            self.color_bridge_button.clicked.connect(self._open_color_bridges)
            footer = self.layout()
            footer.insertWidget(footer.indexOf(self.status_label), self.color_bridge_button, 0, Qt.AlignLeft)
        elif not self._color_bridges and self.color_bridge_button is not None:
            self.layout().removeWidget(self.color_bridge_button)
            self.color_bridge_button.hide()
            self.color_bridge_button.deleteLater()
            self.color_bridge_button = None

    def _open_color_bridges(self) -> None:
        if not self._color_bridges or self._color_bridge_dialog is not None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("颜色桥接")
        dialog.setStyleSheet(theme.build_app_qss())
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.resize(420, 270)
        layout = QVBoxLayout(dialog)
        tabs = QTabWidget()
        for spec in self._color_bridges:
            page = QWidget()
            QVBoxLayout(page).addWidget(create_extension_widget(spec, page))
            index = tabs.addTab(page, spec.name)
            tabs.setTabToolTip(index, spec.description)
        layout.addWidget(tabs, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("关闭")
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        self._color_bridge_dialog = dialog
        dialog.finished.connect(lambda: setattr(self, "_color_bridge_dialog", None))
        dialog.open()
        theme.apply_dark_title_bar(dialog, caption=theme.SURFACE)

    def _load_saved_csp_anchor(self, key: str = "picker/csp_fg_anchor") -> Optional[dict]:
        raw = str(self.settings.value(key, "")).strip()
        if not raw:
            return None
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("corner") in ("tl", "tr", "bl", "br"):
                return {"corner": data["corner"], "dx": int(data["dx"]), "dy": int(data["dy"])}
        except Exception:
            pass
        return None

    def _save_csp_anchor(self, anchor: Optional[dict], slot: int = 0) -> None:
        key = "picker/csp_fg_anchor" if int(slot) == 0 else "picker/csp_sub_anchor"
        if int(slot) == 0:
            self._csp_anchor = anchor
        else:
            self._csp_sub_anchor = anchor
        self.settings.setValue(
            key,
            json.dumps(anchor, ensure_ascii=False) if anchor else "",
        )

    def _on_mode_changed(self, idx: int):
        if 0 <= idx < len(self.SYNC_MODES):
            self.settings.setValue("picker/sync_mode_text", self.SYNC_MODES[idx])
        self._update_sync_target_ui(idx)

    def showEvent(self, event):
        super().showEvent(event)
        theme.apply_dark_title_bar(self, caption=theme.SURFACE)
        self._update_live_poll_timer()

    def hideEvent(self, event):
        self._csp_poll_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._sync_timer.stop()
        self._csp_poll_timer.stop()
        if self._color_bridge_dialog is not None:
            self._color_bridge_dialog.close()
        if self._eyedropper_overlay is not None:
            self._eyedropper_overlay.close()
            self._eyedropper_overlay = None
        super().closeEvent(event)

    def _toggle_numeric_fields(self, checked: bool):
        self.grid_container.setVisible(checked)
        self.toggle_fields_button.setText("收起" if checked else "数值")
        delta = 64
        if checked:
            self.setMinimumHeight(410)
            self.resize(self.width(), self.height() + delta)
        else:
            self.setMinimumHeight(346)
            self.resize(self.width(), max(346, self.height() - delta))

    def _set_topmost(self, checked: bool):
        self.setWindowFlag(Qt.WindowStaysOnTopHint, checked)
        self.show()

    def _copy_hex(self):
        raw_hex = self.hex_edit.text().strip().lstrip("#").upper()
        QApplication.clipboard().setText(raw_hex)
        self.status_label.setText(f"已复制 {raw_hex}（可直接粘贴到 CSP）")

    # Reverse screen eyedropper & manual CSP swatch anchor calibration ------------------------
    def _show_eyedropper_menu(self, pos: QPoint):
        menu = QMenu(self)
        act_pick = menu.addAction("吸取屏幕任意颜色")
        act_cal_main = menu.addAction("手动定位 CSP 主色块（用于全程同步）")
        act_cal_sub = menu.addAction("手动定位 CSP 副色块（用于双色板同步）")
        act_swap_key = menu.addAction(f"设置 CSP 主/副色切换键（当前: {format_shortcut(self.csp_swap_shortcut)}）")
        act_reset = menu.addAction("重置已保存的 CSP 主/副色块位置")
        act_reset.setEnabled(self._csp_anchor is not None or self._csp_sub_anchor is not None)
        chosen = menu.exec(self.screen_pick_button.mapToGlobal(pos))
        if chosen is act_pick:
            self.start_screen_eyedropper()
        elif chosen is act_cal_main:
            self.start_csp_anchor_calibration(slot=0)
        elif chosen is act_cal_sub:
            self.start_csp_anchor_calibration(slot=1)
        elif chosen is act_swap_key:
            self._configure_csp_swap_shortcut()
        elif chosen is act_reset:
            self._save_csp_anchor(None, slot=0)
            self._save_csp_anchor(None, slot=1)
            self.status_label.setText("已清除 CSP 主/副色块坐标，下次调色将自动重新定位")

    def apply_picked_rgb(self, r: int, g: int, b: int, *, commit: bool = True) -> None:
        """Apply an RGB8 color sampled from the screen to the active picker slot."""
        r, g, b = max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b)))
        self.hue, self.saturation, self.value = rgb8_to_vhsv(r, g, b, preferred_hue=self.hue)
        self._sync_from_hsv()
        # Preserve exact sampled RGB bytes on swatch and HEX box
        self._updating = True
        exact = QColor(r, g, b)
        self._last_color = QColor(exact)
        self.swatch.set_active_color(exact)
        for key, val in zip("rgb", (r, g, b)):
            self.fields[key].setValue(val)
        self.hex_edit.setText(_format_csp_hex(exact))
        self.hex_edit.setModified(False)
        self._updating = False
        if commit:
            self.status_label.setText(f"已吸取屏幕颜色 #{_format_csp_hex(exact)}")
            self._on_pick_committed()

    def start_screen_eyedropper(self) -> None:
        """Open the full-desktop magnifier eyedropper to sample any pixel on screen."""
        if theme.is_offscreen():
            return
        if self._eyedropper_overlay is not None:
            self._eyedropper_overlay.close()
            self._eyedropper_overlay = None

        saved_hsv = (self.hue, self.saturation, self.value)
        saved_rgb = (self._last_color.red(), self._last_color.green(), self._last_color.blue())
        overlay = ScreenEyedropperOverlay("左键吸取屏幕颜色 · 右键或 Esc 取消")
        self._eyedropper_overlay = overlay

        def on_hover(r: int, g: int, b: int):
            self.apply_picked_rgb(r, g, b, commit=False)
            self.status_label.setText(f"正在吸色：#{r:02X}{g:02X}{b:02X}（左键确认，Esc 取消）")

        def on_picked(r: int, g: int, b: int, _px: int, _py: int):
            self._eyedropper_overlay = None
            self.apply_picked_rgb(r, g, b, commit=True)

        def on_cancel():
            self._eyedropper_overlay = None
            self.hue, self.saturation, self.value = saved_hsv
            self._sync_from_hsv()
            self.apply_picked_rgb(*saved_rgb, commit=False)
            self.status_label.setText("已取消屏幕吸色")

        overlay.colorHovered.connect(on_hover)
        overlay.colorPicked.connect(on_picked)
        overlay.cancelled.connect(on_cancel)
        overlay.show()
        overlay.raise_()
        overlay.activateWindow()

    def start_csp_anchor_calibration(self, slot: int = 0) -> None:
        """Let the user click CSP's main (slot 0) or sub (slot 1) color box once to lock bidirectional sync."""
        if theme.is_offscreen():
            return
        csp_hwnd = find_csp_window(exclude_hwnd=int(self.winId()) if self.isVisible() else 0)
        csp_rect = get_window_rect(csp_hwnd) if csp_hwnd else None
        if not csp_hwnd or csp_rect is None:
            self.status_label.setText("未检测到运行中的 CSP 窗口，请先打开并显示 CSP")
            return
        slot_name = "主色块" if int(slot) == 0 else "副色块"
        overlay = ScreenEyedropperOverlay(f"请点击 CSP 界面上的「{slot_name}」完成定位 · Esc 取消")
        self._eyedropper_overlay = overlay

        def on_picked(r: int, g: int, b: int, px: int, py: int):
            self._eyedropper_overlay = None
            rect_now = get_window_rect(csp_hwnd) or csp_rect
            anchor = make_anchor_from_point(rect_now, px, py)
            self._save_csp_anchor(anchor, slot=int(slot))
            self._apply_observed_csp_slot_rgb(int(slot), r, g, b)
            self.status_label.setText(f"已定位 CSP {slot_name}并同步 #{r:02X}{g:02X}{b:02X}")

        def on_cancel():
            self._eyedropper_overlay = None
            self.status_label.setText(f"已取消 CSP {slot_name}定位")

        overlay.colorPicked.connect(on_picked)
        overlay.cancelled.connect(on_cancel)
        overlay.show()
        overlay.raise_()
        overlay.activateWindow()

    # Palette & slots -------------------------------------------------------------------------
    def _save_current_to_palette(self, index: Optional[int] = None):
        slot = self.palette_bar.save_to_slot((self.hue, self.saturation, self.value), index)
        self.settings.setValue("picker/palette_slots", self.palette_bar.to_list())
        self.status_label.setText(f"已存入色格 #{slot + 1}（{self.hex_edit.text()}）")

    def _on_palette_color_selected(self, hue: float, saturation: float, value: float):
        self.hue, self.saturation, self.value = hue, saturation, value
        self._sync_from_hsv()
        self._on_pick_committed()

    def _rgb_for_slot(self, slot: int) -> tuple[int, int, int]:
        c = self.swatch.slot_colors[max(0, min(1, int(slot)))]
        return (c.red(), c.green(), c.blue())

    def _on_slot_switched(self, slot_index: int):
        h, s, v = self._slot_hsv[slot_index]
        self.hue, self.saturation, self.value = h, s, v
        self._sync_from_hsv()
        self.status_label.setText(f"已切换到{'主色' if slot_index == 0 else '副色'}槽位（调色后将同步到对应槽位）")

    def _on_slots_swapped(self):
        self._slot_hsv[0], self._slot_hsv[1] = self._slot_hsv[1], self._slot_hsv[0]
        h, s, v = self._slot_hsv[self.swatch.active_slot]
        self.hue, self.saturation, self.value = h, s, v
        self._sync_from_hsv()
        self.status_label.setText("已互换主色与副色")
        mode_idx = self.mode_combo.currentIndex()
        if mode_idx in (self.MODE_AUTO_CSP, self.MODE_LIVE_CSP):
            self._poll_pause_until = time.monotonic() + 0.45
            self._csp_candidate_rgb = None
            self._csp_sub_candidate_rgb = None
            send_shortcut_to_csp(self.csp_swap_shortcut, exclude_hwnd=int(self.winId()) if self.isVisible() else 0)
        elif mode_idx == self.MODE_AUTO_PS:
            self._on_pick_committed()

    def _configure_csp_swap_shortcut(self):
        cur = format_shortcut(self.csp_swap_shortcut)
        text, ok = QInputDialog.getText(
            self,
            "设置 CSP 主/副色切换快捷键",
            "请输入 CSP「切换主颜色和辅助颜色」快捷键（默认 X）：",
            text="" if cur == "未设置" else cur,
        )
        if not ok:
            return
        parsed = parse_shortcut_text(text) or read_csp_swap_colors_shortcut() or ("X", 0)
        self.csp_swap_shortcut = parsed
        self.settings.setValue("picker/csp_swap_shortcut", format_shortcut(parsed))
        self.status_label.setText(f"CSP 主/副色切换键已更新为：{format_shortcut(parsed)}")

    def _configure_csp_shortcut(self):
        cur = format_shortcut(self.csp_shortcut)
        text, ok = QInputDialog.getText(
            self,
            "设置 CSP 屏幕取色快捷键",
            "请输入 CSP「编辑 → 获得屏幕颜色」对应的快捷键（例如 Ctrl+F）：",
            text="" if cur == "未设置" else cur,
        )
        if not ok:
            return
        parsed = parse_shortcut_text(text) or read_csp_screen_picker_shortcut()
        self.csp_shortcut = parsed
        self.settings.setValue("picker/csp_shortcut", format_shortcut(parsed) if parsed else "")
        self.shortcut_button.setText(f"键:{format_shortcut(self.csp_shortcut)}")
        self.status_label.setText(f"CSP 屏幕取色键已更新为：{format_shortcut(self.csp_shortcut)}")

    def _update_live_poll_timer(self):
        should_poll = (
            self.mode_combo.currentIndex() == self.MODE_LIVE_CSP
            and self.isVisible()
            and not theme.is_offscreen()
        )
        if should_poll:
            if not self._csp_poll_timer.isActive():
                self._csp_candidate_rgb = None
                self._csp_sub_candidate_rgb = None
                self._prev_csp_frame = None
                self._csp_poll_timer.start()
        else:
            self._csp_poll_timer.stop()

    def _update_sync_target_ui(self, index: int):
        photoshop = index == self.MODE_AUTO_PS
        self.shortcut_button.setEnabled(not photoshop)
        self.shortcut_button.setText("PS:I" if photoshop else f"键:{format_shortcut(self.csp_shortcut)}")
        self.shortcut_button.setToolTip(
            "Photoshop 使用 I 工具取色，完成后自动切回画笔"
            if photoshop else
            "CSP「编辑 → 获得屏幕颜色」快捷键（已自动从 CSP 配置读取，点击可手动修改）"
        )
        self._update_live_poll_timer()
        if photoshop:
            self.status_label.setText("Photoshop I 工具取色（同步时会短暂冻结指针）")
        elif index == self.MODE_LIVE_CSP:
            if self._csp_anchor and self._csp_sub_anchor:
                cal = "已锁定主/副双色块"
            elif self._csp_anchor:
                cal = "已定位主色块（右键「吸色」可补定位副色块）"
            else:
                cal = "首次调色自动定位 CSP 主/副色块（也可右键「吸色」手动定位）"
            self.status_label.setText(f"全程双向同步 CSP（{cal}）")
        else:
            self.status_label.setText(
                f"CSP 屏幕取色键：{format_shortcut(self.csp_shortcut)}（同步时会短暂冻结指针）"
            )

    # Outgoing sync (coalesced timer + re-entrancy guard) ------------------------------------
    def _on_pick_committed(self):
        if self._syncing:
            return
        raw_hex = self.hex_edit.text().strip().lstrip("#").upper()
        QApplication.clipboard().setText(raw_hex)
        if self.mode_combo.currentIndex() in (self.MODE_AUTO_CSP, self.MODE_LIVE_CSP, self.MODE_AUTO_PS):
            self._sync_timer.start(30)

    def _run_auto_sync(self):
        if self._syncing:
            return
        cur = self.swatch.current
        key = (self.mode_combo.currentIndex(), self.swatch.active_slot, (cur.red(), cur.green(), cur.blue()))
        if self._last_auto_synced == key and (time.monotonic() - self._last_auto_sync_ts) < 0.70:
            return
        self.sync_to_target(force=False)

    def _freeze_seconds(self) -> float:
        return (0.0, 0.3, 0.6, 1.0, 2.0)[self.freeze_combo.currentIndex()]

    def sync_to_target(self, force: bool = False) -> bool:
        if self._syncing:
            return False
        self._sync_timer.stop()
        raw_hex = self.hex_edit.text().strip().lstrip("#").upper()
        QApplication.clipboard().setText(raw_hex)
        mode_idx = self.mode_combo.currentIndex()
        if not force and mode_idx in (self.MODE_MANUAL, self.MODE_COPY_ONLY):
            if mode_idx == self.MODE_COPY_ONLY:
                self.status_label.setText(f"已复制 {raw_hex}")
            return False
        if not self.isVisible():
            return False

        active_slot = self.swatch.active_slot
        cur = self.swatch.current
        cur_rgb = (cur.red(), cur.green(), cur.blue())
        key = (mode_idx, active_slot, cur_rgb)
        if not force:
            if self._last_auto_synced == key and (time.monotonic() - self._last_auto_sync_ts) < 0.70:
                return False

        self._syncing = True
        self._poll_pause_until = time.monotonic() + 0.50
        try:
            self.hex_edit.setModified(False)
            self.swatch.repaint()
            local_pt = self.swatch.mapTo(self, self.swatch.slot_rect(active_slot).center())
            phys_x, phys_y = client_to_physical_screen(
                int(self.winId()),
                local_pt.x(),
                local_pt.y(),
                self.devicePixelRatioF(),
            )
            kwargs = dict(
                exclude_hwnd=int(self.winId()),
                expected_rgb=cur_rgb,
                freeze_seconds=self._freeze_seconds(),
            )
            if mode_idx == self.MODE_AUTO_PS:
                ok, msg = sync_color_to_photoshop(phys_x, phys_y, **kwargs)
            else:
                anchor_box: Optional[dict] = (
                    {"expected_sub_rgb": self._rgb_for_slot(1)}
                    if (mode_idx == self.MODE_LIVE_CSP and active_slot == 0)
                    else None
                )
                extra_csp_kw = (
                    {"target_slot": active_slot, "swap_shortcut": self.csp_swap_shortcut}
                    if active_slot != 0
                    else {}
                )
                ok, msg = sync_color_to_csp(
                    phys_x,
                    phys_y,
                    shortcut=self.csp_shortcut,
                    capture_anchor_out=anchor_box,
                    **extra_csp_kw,
                    **kwargs,
                )
                if anchor_box:
                    if "anchor" in anchor_box:
                        self._save_csp_anchor(anchor_box["anchor"], slot=0)
                    if "sub_anchor" in anchor_box:
                        self._save_csp_anchor(anchor_box["sub_anchor"], slot=1)
            now_done = time.monotonic()
            self._poll_pause_until = now_done + 0.45
            if ok:
                self._last_auto_synced = key
                self._last_auto_sync_ts = now_done
                self._csp_candidate_rgb = None
                self._csp_sub_candidate_rgb = None
            self.status_label.setText(msg)
            return ok
        finally:
            self._syncing = False

    def sync_to_csp(self, force: bool = False) -> bool:
        """Compatibility wrapper for callers that explicitly target CSP."""
        current = self.mode_combo.currentIndex()
        self.mode_combo.setCurrentIndex(self.MODE_AUTO_CSP)
        try:
            return self.sync_to_target(force=force)
        finally:
            self.mode_combo.setCurrentIndex(current)

    # Incoming sync: CSP -> Picker ("全程同步 CSP") -------------------------------------------
    def _apply_observed_csp_slot_rgb(self, slot: int, r: int, g: int, b: int) -> None:
        """Silently mirror CSP's main (slot 0) or sub (slot 1) color into the picker without echoing back."""
        slot = max(0, min(1, int(slot)))
        r, g, b = max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b)))
        hsv = rgb8_to_vhsv(r, g, b, preferred_hue=self._slot_hsv[slot][0])
        self._slot_hsv[slot] = [hsv[0], hsv[1], hsv[2]]
        exact = QColor(r, g, b)
        self.swatch.set_slot_color(slot, exact)
        self.previous_color = QColor(self.swatch.previous)

        if slot == self.swatch.active_slot:
            self.hue, self.saturation, self.value = hsv
            self._sync_from_hsv()
            self._updating = True
            self._last_color = QColor(exact)
            self.swatch.set_slot_color(slot, exact)
            for key, val in zip("rgb", (r, g, b)):
                self.fields[key].setValue(val)
            hex_str = _format_csp_hex(exact)
            self.hex_edit.setText(hex_str)
            self.hex_edit.setModified(False)
            self._updating = False
            QApplication.clipboard().setText(hex_str)
        else:
            hex_str = _format_csp_hex(exact)

        now = time.monotonic()
        self._last_auto_synced = (self.mode_combo.currentIndex(), slot, (r, g, b))
        self._last_auto_sync_ts = now
        if slot == 0:
            self._csp_candidate_rgb = None
        else:
            self._csp_sub_candidate_rgb = None
        self.status_label.setText(f"已从 CSP 同步{'主色' if slot == 0 else '副色'} #{hex_str}")

    def _apply_observed_csp_rgb(self, r: int, g: int, b: int) -> None:
        self._apply_observed_csp_slot_rgb(0, r, g, b)

    def _poll_csp_foreground_color(self) -> None:
        if (
            self._syncing
            or self.ring._dragging
            or self.square._dragging
            or self._eyedropper_overlay is not None
            or self.mode_combo.currentIndex() != self.MODE_LIVE_CSP
        ):
            return
        now = time.monotonic()
        if now < self._poll_pause_until or is_mouse_button_down():
            return

        excl_hwnd = int(self.winId()) if self.isVisible() else 0
        csp_hwnd = find_csp_window(exclude_hwnd=excl_hwnd)
        if not csp_hwnd:
            return
        csp_rect = get_window_rect(csp_hwnd)
        if csp_rect is None:
            return

        # Path 1: Fast 7x7 uniform patch check at calibrated CSP Main & Sub swatch anchors.
        # Saved anchors are NEVER wiped on temporary occlusion, cursor hover, or transparent checkerboard!
        if self._csp_anchor is not None:
            pt = resolve_anchor_point(csp_rect, self._csp_anchor)
            main_rgb = None
            if pt is not None and is_point_on_window(csp_hwnd, pt[0], pt[1]):
                main_rgb = read_uniform_patch_rgb(pt[0], pt[1], radius=3, max_spread=3)
                if main_rgb is not None:
                    slot0_rgb = self._rgb_for_slot(0)
                    if max(abs(a - b) for a, b in zip(main_rgb, slot0_rgb)) <= 3:
                        self._csp_candidate_rgb = None
                    elif (
                        self._csp_candidate_rgb is not None
                        and max(abs(a - b) for a, b in zip(main_rgb, self._csp_candidate_rgb)) <= 2
                    ):
                        self._apply_observed_csp_slot_rgb(0, *main_rgb)
                    else:
                        self._csp_candidate_rgb = main_rgb

            if self._csp_sub_anchor is not None:
                spt = resolve_anchor_point(csp_rect, self._csp_sub_anchor)
                if spt is not None and is_point_on_window(csp_hwnd, spt[0], spt[1]):
                    sub_rgb = read_uniform_patch_rgb(spt[0], spt[1], radius=3, max_spread=3)
                    if sub_rgb is not None:
                        slot1_rgb = self._rgb_for_slot(1)
                        if max(abs(a - b) for a, b in zip(sub_rgb, slot1_rgb)) <= 3:
                            self._csp_sub_candidate_rgb = None
                        elif (
                            self._csp_sub_candidate_rgb is not None
                            and max(abs(a - b) for a, b in zip(sub_rgb, self._csp_sub_candidate_rgb)) <= 2
                        ):
                            self._apply_observed_csp_slot_rgb(1, *sub_rgb)
                        else:
                            self._csp_sub_candidate_rgb = sub_rgb
            elif main_rgb is not None and is_foreground_window(csp_hwnd) and (now - self._last_passive_scan_ts) >= 1.2:
                # Auto-discover adjacent Sub Color swatch once Main swatch is known
                self._last_passive_scan_ts = now
                l0, t0, r0, b0 = csp_rect
                frame = capture_screen_rect_rgb(l0, t0, r0 - l0, b0 - t0)
                if frame is not None:
                    sub_anc = locate_csp_sub_swatch_near_main(
                        frame, csp_rect, self._csp_anchor, main_rgb, expected_sub_rgb=self._rgb_for_slot(1)
                    )
                    if sub_anc is not None:
                        self._save_csp_anchor(sub_anc, slot=1)
            return

        # Path 2: Uncalibrated passive discovery when user changes color in CSP first
        if not is_foreground_window(csp_hwnd) or (now - self._last_passive_scan_ts) < 0.55:
            return
        self._last_passive_scan_ts = now
        l0, t0, r0, b0 = csp_rect
        curr_frame = capture_screen_rect_rgb(l0, t0, r0 - l0, b0 - t0)
        if curr_frame is None:
            return
        if self._prev_csp_frame is not None and self._prev_csp_frame.shape == curr_frame.shape:
            picker_rect = get_window_rect(excl_hwnd) if excl_hwnd else None
            excl = (picker_rect,) if picker_rect else ()
            found = locate_csp_swatch_passive_change(self._prev_csp_frame, curr_frame, csp_rect, excl)
            if found is not None:
                anchor, new_rgb = found
                self._save_csp_anchor(anchor, slot=0)
                sub_anc = locate_csp_sub_swatch_near_main(
                    curr_frame, csp_rect, anchor, new_rgb, expected_sub_rgb=self._rgb_for_slot(1)
                )
                if sub_anc is not None:
                    self._save_csp_anchor(sub_anc, slot=1)
                if max(abs(a - b) for a, b in zip(new_rgb, self._rgb_for_slot(0))) > 3:
                    self._apply_observed_csp_slot_rgb(0, *new_rgb)
        self._prev_csp_frame = curr_frame

    # Local HSV / numeric / HEX sync ----------------------------------------------------------
    def _hue_changed(self, hue):
        self.hue = hue
        self._sync_from_hsv()

    def _sv_changed(self, saturation, value):
        self.saturation, self.value = saturation, value
        self._sync_from_hsv()

    def _sync_from_hsv(self):
        if self._updating:
            return
        self._updating = True
        self._slot_hsv[self.swatch.active_slot] = [self.hue, self.saturation, self.value]
        r, g, b = vhsv_to_rgb8(self.hue, self.saturation, self.value)
        color = QColor(r, g, b)
        self._last_color = QColor(color)
        self.swatch.set_active_color(color)
        self.previous_color = QColor(self.swatch.previous)
        self.fields["r"].setValue(r)
        self.fields["g"].setValue(g)
        self.fields["b"].setValue(b)
        self.fields["h"].setValue(round(self.hue) % 360)
        self.fields["s"].setValue(round(self.saturation * 100))
        self.fields["v"].setValue(round(self.value * 100))
        self.hex_edit.setText(_format_csp_hex(color))
        self.hex_edit.setModified(False)
        self.hsv_summary.setText(
            f"H {round(self.hue) % 360:03d}   S {round(self.saturation * 100):03d}   V {round(self.value * 100):03d}"
        )
        self.square.set_hue(self.hue)
        self.square.saturation, self.square.value = self.saturation, self.value
        self.square.update()
        self.ring.hue = self.hue
        self.ring.update()
        self._updating = False

    def _open_color_input(self):
        color = self._last_color or QColor("#FF0000")
        dialog = ColorInputDialog(None, (color.red(), color.green(), color.blue()))
        dialog.setWindowFlag(Qt.Tool, True)
        dialog.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self._input_dialog = dialog
        dialog.winId()
        theme.apply_dark_title_bar(dialog, caption=theme.SURFACE)

        def finished(result):
            if result == QDialog.Accepted:
                self.apply_picked_rgb(*dialog.rgb(), commit=True)
            if self._input_dialog is dialog:
                self._input_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def _field_changed(self, key):
        if self._updating or self._syncing:
            return
        text = self.fields[key].lineEdit().text().strip()
        try:
            typed = int(text)
        except ValueError:
            typed = self.fields[key].value()
        self._pending_fields[key] = typed
        self._schedule_field_commit()

    def _schedule_field_commit(self):
        if self._field_commit_scheduled:
            return
        self._field_commit_scheduled = True
        QTimer.singleShot(0, self._commit_pending_fields)

    def _commit_pending_fields(self):
        self._field_commit_scheduled = False
        if not self._pending_fields:
            return
        if self._syncing:
            self._pending_fields.clear()
            return
        if any(spin.lineEdit().hasFocus() for spin in self.fields.values()):
            QTimer.singleShot(40, self._commit_pending_fields)
            return
        pending = self._pending_fields
        self._pending_fields = {}
        committed_rgb = None
        if any(key in pending for key in "rgb"):
            rgb = tuple(pending.get(key, int(self.fields[key].lineEdit().text() or 0)) for key in "rgb")
            committed_rgb = rgb
            self.hue, self.saturation, self.value = rgb8_to_vhsv(*rgb, preferred_hue=self.hue)
        else:
            self.hue = pending.get("h", int(self.fields["h"].lineEdit().text() or 0))
            self.saturation = pending.get("s", int(self.fields["s"].lineEdit().text() or 0)) / 100
            self.value = pending.get("v", int(self.fields["v"].lineEdit().text() or 0)) / 100
        self._sync_from_hsv()
        if committed_rgb is not None:
            self._updating = True
            for key, value in zip("rgb", committed_rgb):
                self.fields[key].setValue(value)
            color = QColor(*committed_rgb)
            self._last_color = QColor(color)
            self.hex_edit.setText(_format_csp_hex(color))
            self.hex_edit.setModified(False)
            self.swatch.set_active_color(color)
            self._updating = False
        self._on_pick_committed()

    def _hex_changed(self):
        if self._updating or self._syncing:
            return
        color = _parse_hex_color(self.hex_edit.text())
        if not color.isValid():
            self._sync_from_hsv()
            return
        prev_rgb = (self._last_color.red(), self._last_color.green(), self._last_color.blue())
        new_rgb = (color.red(), color.green(), color.blue())
        if new_rgb == prev_rgb and not self.hex_edit.isModified():
            return
        self.apply_picked_rgb(*new_rgb, commit=True)


# ---------------------------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Brush Bridge 笔刷格式转换 {__version__}")
        self.resize(1200, 760)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.detected: list[DetectedApp] = []
        self.settings = QSettings("BrushBridge", "BrushBridge")
        self._update_dialog: Optional[UpdateNoticeDialog] = None
        self._update_checker: Optional[Callable[[], Optional[UpdateInfo]]] = None
        self._dark_titlebar = False
        self._last_mouse_pos: Optional[QPointF] = None
        self._last_mouse_move_time = 0.0

        self.tabs = QTabWidget()
        self.tabs.setTabBar(theme.AnimatedTabBar(self.tabs))
        self.tabs.setDocumentMode(True)

        # Constructivist poster masthead placed inline on top-left of the tab bar
        masthead = QWidget()
        mh = QHBoxLayout(masthead)
        mh.setContentsMargins(0, 0, 22, 4)
        mh.setSpacing(10)
        mh.addWidget(PosterEmblem(masthead))
        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(0)
        brand = QLabel("BRUSH BRIDGE")
        brand.setObjectName("mastheadTitle")
        meta = QLabel(f"CROSS-FORMAT ENGINE // {__version__}")
        meta.setObjectName("mastheadMeta")
        title_box.addWidget(brand)
        title_box.addWidget(meta)
        mh.addLayout(title_box)
        self.tabs.setCornerWidget(masthead, Qt.TopLeftCorner)

        right_corner = QWidget()
        rc = QHBoxLayout(right_corner)
        rc.setContentsMargins(8, 0, 0, 4)
        rc.setSpacing(6)
        self.patches_button = QPushButton("补丁 / 扩展")
        self.patches_button.setCursor(Qt.PointingHandCursor)
        self.patches_button.clicked.connect(self.open_patch_manager)
        rc.addWidget(self.patches_button)
        self.about_button = QPushButton("关于 / 反馈与赞助")
        self.about_button.setObjectName("aboutCornerButton")
        self.about_button.setCursor(Qt.PointingHandCursor)
        self.about_button.clicked.connect(self.open_about_dialog)
        rc.addWidget(self.about_button)
        self.tabs.setCornerWidget(right_corner, Qt.TopRightCorner)

        self.transfer = TransferPage(self)
        self.diag = DiagnosePage(self)
        self.tools = UtilityPage(self)
        self.tabs.addTab(self.transfer, "01  笔刷转换")
        self.tabs.addTab(self.diag, "02  修复导入问题")
        self.tabs.addTab(self.tools, "03  便捷工具")
        self._patch_tabs: dict[str, QWidget] = {}

        # Synchronized smooth page + frosted glass crossfade (no screenshot flash)
        self._glass_fade = 1.0
        self._fading_page: Optional[QWidget] = None
        self._tab_anim = QVariantAnimation(self)
        self._tab_anim.setDuration(200)
        self._tab_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._tab_anim.valueChanged.connect(self._on_tab_fade_tick)
        self._tab_anim.finished.connect(self._on_tab_fade_done)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # Quiet #0D0D18 interactive dark-blue starfield + restrained particle system
        self._starfield = theme.Starfield()
        self._last_star_tick = time.monotonic()
        self._star_timer = QTimer(self)
        self._star_timer.setInterval(40)
        self._star_timer.timeout.connect(self._on_star_tick)

        self._resize_blur_timer = QTimer(self)
        self._resize_blur_timer.setSingleShot(True)
        self._resize_blur_timer.setInterval(140)
        self._resize_blur_timer.timeout.connect(self._on_resize_blur_timeout)

        app = QApplication.instance()
        if app is not None and not theme.is_offscreen():
            app.installEventFilter(self)

        central = QWidget()
        central.setObjectName("central")
        cl = QVBoxLayout(central)
        cl.setContentsMargins(16, 12, 16, 8)
        cl.addWidget(self.tabs)
        self.setCentralWidget(central)
        self.statusBar().showMessage(
            f"就绪 · 拖入笔刷文件即可开始转换 | {app_meta.CREDITS_LINE} · 免费开源 | v{__version__}"
        )
        if not theme.is_offscreen() and "PYTEST_CURRENT_TEST" not in os.environ:
            QTimer.singleShot(1500, self._maybe_check_updates)
        self.refresh_extensions()

    def refresh_extensions(self, manager: patches.PatchManager | None = None) -> None:
        manager = manager if manager is not None else patches.patch_manager()
        self.transfer.set_detected(self.detected)
        active = self.tabs.currentWidget()
        active_patch = None
        for patch_tab_id, page in self._patch_tabs.items():
            if page is active:
                active_patch = patch_tab_id
            self.tabs.removeTab(self.tabs.indexOf(page))
            page.hide()
            page.deleteLater()
        self._patch_tabs.clear()
        for spec in manager.list_tabs():
            page = QWidget()
            QVBoxLayout(page).addWidget(create_extension_widget(spec, page))
            index = self.tabs.addTab(page, spec.name)
            self.tabs.setTabToolTip(index, spec.description)
            self._patch_tabs[spec.id] = page
        if active_patch in self._patch_tabs:
            self.tabs.setCurrentWidget(self._patch_tabs[active_patch])
        self.tools.refresh_patch_cards(manager)
        picker = getattr(self.tools, "_picker_dialog", None)
        if picker is not None:
            picker.refresh_color_bridges(manager)

    def open_patch_manager(self) -> PatchManagerDialog:
        existing = getattr(self, "_patch_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.refresh()
                    existing.raise_()
                    existing.activateWindow()
                    return existing
            except RuntimeError:
                self._patch_dialog = None
        dialog = PatchManagerDialog(self, on_changed=self.refresh_extensions)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self._patch_dialog = dialog

        def _clear_patch_dialog(*_):
            if getattr(self, "_patch_dialog", None) is dialog:
                self._patch_dialog = None

        dialog.finished.connect(_clear_patch_dialog)
        dialog.open()
        return dialog

    def _maybe_check_updates(self) -> None:
        if not should_auto_check(self.settings):
            return
        checker = self._update_checker or (lambda: check_for_updates(__version__))
        run_bg(checker, self._on_auto_update_result, lambda _err: None)

    def _on_auto_update_result(self, info: Optional[UpdateInfo]) -> None:
        if info is None:
            return
        try:
            if skipped_version(self.settings) == info.version:
                return
            if self._update_dialog is not None and self._update_dialog.isVisible():
                return
            dlg = UpdateNoticeDialog(info, __version__, self.settings, self)
            self._update_dialog = dlg
            dlg.open()
        except RuntimeError:
            return

    def open_about_dialog(self) -> AboutSponsorDialog:
        dlg = AboutSponsorDialog(__version__, self, settings=self.settings, update_checker=self._update_checker)
        dlg.open()
        self._about_dialog = dlg
        return dlg

    def _on_tab_changed(self, _index: int):
        self._tab_anim.stop()
        self._glass_fade = 1.0
        if self._fading_page is not None and self._fading_page.graphicsEffect() is not None:
            self._fading_page.setGraphicsEffect(None)
        self._fading_page = None
        self.update()

    def _on_tab_fade_tick(self, value):
        self._glass_fade = float(value)
        self.update()

    def _on_tab_fade_done(self):
        self._glass_fade = 1.0
        if self._fading_page is not None and self._fading_page.graphicsEffect() is not None:
            self._fading_page.setGraphicsEffect(None)
        self._fading_page = None
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        etype = event.type()
        if etype in (QEvent.MouseMove, QEvent.MouseButtonPress) and self.isVisible() and not self.isMinimized():
            if isinstance(watched, QWidget) and watched.window() is self:
                gp = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else QCursor.pos()
                local = QPointF(self.mapFromGlobal(gp))
                if QRectF(self.rect()).contains(local):
                    if etype == QEvent.MouseMove:
                        now = time.monotonic()
                        if (
                            self._last_mouse_pos is not None
                            and math.hypot(local.x() - self._last_mouse_pos.x(), local.y() - self._last_mouse_pos.y()) < 4.0
                        ):
                            return super().eventFilter(watched, event)
                        if now - self._last_mouse_move_time < 0.028:
                            return super().eventFilter(watched, event)
                        self._last_mouse_pos = local
                        self._last_mouse_move_time = now
                    burst = etype == QEvent.MouseButtonPress and event.button() == Qt.LeftButton
                    self._starfield.set_pointer(local, self.size(), burst=burst)
                    if not self.transfer.thumb_loader.busy() and (
                        etype == QEvent.MouseButtonPress or event.buttons() == Qt.NoButton
                    ):
                        self._wake_star_timer()
        elif etype == QEvent.Leave and watched is self:
            self._starfield.clear_pointer()
        return super().eventFilter(watched, event)

    def _wake_star_timer(self):
        if theme.is_offscreen() or not self.isVisible() or self.isMinimized() or self.transfer.thumb_loader.busy():
            return
        if self._star_timer.interval() != 40:
            self._star_timer.setInterval(40)
        if not self._star_timer.isActive():
            self._last_star_tick = time.monotonic()
            self._star_timer.start()

    def _on_star_tick(self):
        if theme.is_offscreen() or not self.isVisible() or self.isMinimized():
            self._star_timer.stop()
            return
        if self.transfer.thumb_loader.busy():
            self._star_timer.stop()
            return
        now = time.monotonic()
        dt = now - self._last_star_tick
        self._last_star_tick = now
        active = self._starfield.step(dt, self.size())
        self.update()
        if not active:
            self._star_timer.stop()
            return
        if self._star_timer.interval() != 40:
            self._star_timer.setInterval(40)

    def _on_resize_blur_timeout(self):
        self._starfield.invalidate()
        self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._resize_blur_timer.start(140)

    def _visible_glass_panels(self) -> list[tuple[QWidget, Optional[str]]]:
        page = self.tabs.currentWidget()
        items: list[tuple[QWidget, Optional[str]]] = []
        if page is self.transfer:
            for w, edge in (
                (self.transfer.sources, None),
                (self.transfer.group, None),
                (self.transfer.grid, None),
                (self.transfer.action_bar, "left"),
            ):
                if w.isVisible():
                    items.append((w, edge))
        elif page is self.diag:
            for w, edge in ((self.diag.zone, "top"), (self.diag.report, None)):
                if w.isVisible():
                    items.append((w, edge))
        elif page is self.tools:
            cards = self.tools._glass_cards
            for idx, w in enumerate(cards):
                if w.isVisible():
                    items.append((w, "left" if idx == 1 else None))
        return items

    def paintEvent(self, _e):
        p = QPainter(self)
        dpr = self.devicePixelRatioF()
        allow_stale_scale = self._resize_blur_timer.isActive()
        self._starfield.paint(p, self.size(), dpr, allow_stale_scale=allow_stale_scale)
        blurred = self._starfield.blurred_pixmap(self.size(), dpr, allow_stale_scale=allow_stale_scale)
        ptr = self._starfield.pointer
        fade = self._glass_fade
        for w, edge in self._visible_glass_panels():
            tl = w.mapTo(self, QPoint(0, 0))
            rect = QRectF(QPointF(tl), QSizeF(w.size()))
            theme.paint_frosted_glass(
                p, rect, blurred, ptr, radius=2.0, opacity=fade, accent_edge=edge, window_size=self.size()
            )
        p.end()

    def showEvent(self, e):
        super().showEvent(e)
        if not self._dark_titlebar:
            self._dark_titlebar = theme.apply_dark_title_bar(self) or True
        if not theme.is_offscreen():
            self._wake_star_timer()

    def busy(self, text: str):
        self.statusBar().showMessage(text)
        QApplication.setOverrideCursor(Qt.BusyCursor)

    def idle(self, text: str = "就绪"):
        self.statusBar().showMessage(text)
        while QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()

    def closeEvent(self, e):
        self._star_timer.stop()
        self._resize_blur_timer.stop()
        self._tab_anim.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.transfer.cancel_event.set()
        self.transfer.thumb_loader.shutdown()
        picker = getattr(self.tools, "_picker_dialog", None)
        if picker is not None:
            picker.close()
        super().closeEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if not paths:
            return
        if self.tabs.currentWidget() is self.diag:
            self.diag.check(paths[0])
        else:
            self.tabs.setCurrentWidget(self.transfer)
            self.transfer.add_files(paths)
        e.acceptProposedAction()


_log_path = None


def log_file_path() -> Path:
    return _log_path or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "BrushBridge" / "brush-bridge.log"


def _setup_logging():
    global _log_path
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    for location in (log_file_path, lambda: Path(tempfile.gettempdir()) / "BrushBridge" / "brush-bridge.log"):
        try:
            path = location()
            path.parent.mkdir(parents=True, exist_ok=True)
            logging.basicConfig(filename=path, level=logging.INFO, encoding="utf-8", format=fmt)
        except OSError:
            continue
        _log_path = path
        return
    logging.basicConfig(level=logging.INFO, format=fmt)


def _handle_exception(exc_type, exc, tb):
    if not issubclass(exc_type, Exception):
        sys.__excepthook__(exc_type, exc, tb)
        return
    log.error("未处理的异常", exc_info=(exc_type, exc, tb))
    if QApplication.instance() is not None and not theme.is_offscreen():
        QMessageBox.critical(None, "发生未处理的错误", f"{exc_type.__name__}: {exc}\n\n日志文件：{log_file_path()}")


def main(argv: Optional[list[str]] = None) -> int:
    _setup_logging()
    sys.excepthook = _handle_exception
    # Brush decoders used for thumbnails are mostly pure Python and run on worker threads; a short
    # GIL switch interval keeps painting/scrolling responsive while they work (default is 5 ms).
    sys.setswitchinterval(0.0005)
    argv = sys.argv if argv is None else argv
    if "--safe-mode" in argv:
        patches.set_safe_mode(True)
        program = sys.argv[0] if argv[0] == "--safe-mode" else argv[0]
        argv = [program, *(arg for arg in argv[1:] if arg != "--safe-mode")]
    app = QApplication(argv)
    app.aboutToQuit.connect(patches.unload_all_patches)
    app.setApplicationName("Brush Bridge")
    f = QFont("Microsoft YaHei UI")
    f.setPointSize(10)
    app.setFont(f)
    theme.apply_app_theme(app)
    icon = Path(__file__).with_name("icon.png")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    load_plugins()
    w = MainWindow()
    w.show()
    files = [Path(a) for a in argv[1:] if Path(a).exists()]
    if files:
        QTimer.singleShot(300, lambda: w.transfer.add_files(files))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
