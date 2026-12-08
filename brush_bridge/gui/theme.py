"""Constructivist Dark-Blue Starlight & Frosted Glass theme for Brush Bridge (PySide6).

Visual design:
* Luminance anchored around ``#0D0D18`` (abyssal dark blue-black) with subtle cobalt-blue poster
  accents and crisp architectural 0-2px geometry (no bright neon blobs or emoji clutter).
* ``Starfield``: cached ``#0D0D18``-range cosmos + subtle poster composition grid hairlines,
  interactive foreground stars (parallax, gentle magnetic drift, faint constellation threads),
  and restrained, dim stardust trail / click particles.
* ``paint_frosted_glass``: Gaussian-blurred starfield backdrop + diffused cursor light + dark-blue
  frosted tint + crisp 1px architectural hairline and Constructivist accent bar / corner ticks.
* ``AnimatedTabBar`` & ``fade_in_widget``: smooth, non-jarring Constructivist tab glide and
  transparent opacity crossfade (no screenshot grabs or layout pops).
"""
from __future__ import annotations

import logging
import math
import os
import random
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from PIL import Image, ImageFilter
from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPalette, QPen,
    QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QTabBar, QWidget

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------------------------
# palette (anchored around #0D0D18 dark-blue cosmos + Constructivist cobalt & ivory)
# ---------------------------------------------------------------------------------------------
BG_0 = "#070710"          # deepest corner shadow (7, 7, 16)
BG_1 = "#0B0B16"          # mid cosmos (11, 11, 22)
BG_2 = "#0F1020"          # subtle dark-blue lift (15, 16, 32)
SURFACE = "#0D0D18"       # canonical base surface (13, 13, 24)
SURFACE_HI = "#141628"    # raised menus & popups

STARDUST_RGBA = (150, 175, 230, 38)
STARDUST_HI_RGBA = (170, 200, 255, 92)

ACCENT = "#3F78FF"        # Constructivist cobalt blue
ACCENT_2 = "#2958D6"      # deep cobalt
ACCENT_SOFT = "#8BB2FF"

TEXT = "#E8ECF8"          # crisp cool ivory
TEXT_2 = "#8E9AB8"
TEXT_3 = "#596582"
TEXT_DISABLED = "#3F4760"

NEUTRAL_CANVAS = "#1E2028"  # colour picker: neutral grey (zero blue cast)
NEUTRAL_EDGE = "#2C2F3A"


def is_offscreen() -> bool:
    return (
        os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen"
        or (QGuiApplication.platformName() or "").lower() == "offscreen"
    )


def qcolor(rgba_: tuple) -> QColor:
    return QColor(*rgba_)


def rgba(r: int, g: int, b: int, a: float) -> str:
    alpha = int(round(a * 255)) if isinstance(a, float) and a <= 1.0 else int(a)
    return f"rgba({r}, {g}, {b}, {max(0, min(255, alpha))})"


STARDUST = rgba(*STARDUST_RGBA)
STARDUST_HI = rgba(*STARDUST_HI_RGBA)
ACCENT_GRAD = f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT}, stop:1 {ACCENT_2})"
ACCENT_GRAD_HOVER = "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #558AFF, stop:1 #3A6CE8)"
ACCENT_GRAD_PRESSED = "qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #2E64E0, stop:1 #1F48BA)"
SELECT_GRAD = (f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {rgba(63, 120, 255, 0.30)}, "
               f"stop:1 {rgba(41, 88, 214, 0.14)})")


# ---------------------------------------------------------------------------------------------
# check indicator image
# ---------------------------------------------------------------------------------------------
def _check_icon() -> Optional[str]:
    if QGuiApplication.instance() is None:
        return None
    path = Path(tempfile.gettempdir()) / "brush-bridge-theme" / "check-v2.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        pm = QPixmap(32, 32)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        tick = QPainterPath(QPointF(8.0, 16.5))
        tick.lineTo(13.5, 22.0)
        tick.lineTo(24.0, 10.0)
        p.setPen(QPen(QColor("#FFFFFF"), 3.6, Qt.SolidLine, Qt.SquareCap, Qt.MiterJoin))
        p.drawPath(tick)
        p.end()
        pm.save(str(path), "PNG")
    return path.as_posix()


# ---------------------------------------------------------------------------------------------
# style sheets (Constructivist 2px architectural geometry)
# ---------------------------------------------------------------------------------------------
def _common_controls(check_icon: Optional[str]) -> str:
    check = f"image: url({check_icon});" if check_icon else ""
    return f"""
QToolTip {{
    background: {SURFACE_HI}; color: {TEXT}; border: 1px solid {STARDUST_HI};
    border-radius: 2px; padding: 6px 10px;
}}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 2px 2px 0; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0 2px 2px 2px; }}
QScrollBar::handle:vertical {{ background: {rgba(150, 175, 230, 0.20)}; border-radius: 1px; min-height: 36px; }}
QScrollBar::handle:horizontal {{ background: {rgba(150, 175, 230, 0.20)}; border-radius: 1px; min-width: 36px; }}
QScrollBar::handle:hover {{ background: {rgba(150, 185, 255, 0.42)}; }}
QScrollBar::handle:pressed {{ background: {rgba(63, 120, 255, 0.65)}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: transparent; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QCheckBox {{ spacing: 8px; color: {TEXT}; background: transparent; }}
QCheckBox:disabled {{ color: {TEXT_DISABLED}; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border-radius: 2px;
    border: 1px solid {rgba(150, 175, 230, 0.40)}; background: {rgba(13, 13, 24, 0.65)};
}}
QCheckBox::indicator:hover {{ border-color: {ACCENT_SOFT}; background: {rgba(63, 120, 255, 0.14)}; }}
QCheckBox::indicator:checked {{ border: 1px solid {ACCENT_SOFT}; background: {ACCENT}; {check} }}
QCheckBox::indicator:disabled {{ border-color: {rgba(150, 175, 230, 0.12)}; background: transparent; }}

QMenu {{
    background: {SURFACE_HI}; color: {TEXT}; border: 1px solid {STARDUST_HI};
    padding: 4px; border-radius: 2px;
}}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 1px; }}
QMenu::item:selected {{ background: {SELECT_GRAD}; }}
QMenu::item:disabled {{ color: {TEXT_DISABLED}; }}
QMenu::separator {{ height: 1px; background: {STARDUST}; margin: 4px 6px; }}
"""


def build_app_qss() -> str:
    """Global application style sheet: Constructivist planar blocks over #0D0D18 frosted glass."""
    return f"""
QWidget {{ font-size: 13px; color: {TEXT}; }}
QMainWindow {{ background: transparent; }}
QDialog, QMessageBox, QInputDialog, QFileDialog {{ background: {SURFACE}; }}
QDialog QTextBrowser {{
    background: {rgba(13, 14, 27, 0.92)};
    border: 1px solid {STARDUST}; border-radius: 2px;
}}
QLabel {{ background: transparent; }}
QLabel#mastheadTitle {{ font-size: 15px; font-weight: bold; letter-spacing: 2px; color: {TEXT}; }}
QLabel#mastheadMeta {{ font-size: 11px; color: {TEXT_3}; letter-spacing: 1px; }}
QLabel#sectionIndex {{
    background: {ACCENT}; color: #FFFFFF; font-family: "Consolas", "Microsoft YaHei UI";
    font-size: 11px; font-weight: bold; padding: 2px 6px; border-radius: 1px;
}}
QLabel#title {{ font-size: 14px; font-weight: bold; color: {TEXT}; letter-spacing: 0.5px; }}
QLabel#hint {{ color: {TEXT_2}; }}
QLabel#count {{ color: {ACCENT_SOFT}; font-weight: bold; font-family: "Consolas", "Microsoft YaHei UI"; padding: 0 6px; }}
{_common_controls(_check_icon())}
/* ---- tabs (Constructivist architectural strip) --------------------------------------- */
QTabWidget::pane {{ border: none; background: transparent; }}
QTabBar {{ background: transparent; qproperty-drawBase: 0; }}
QTabBar::tab {{
    background: transparent; color: {TEXT_2}; font-size: 13px; letter-spacing: 0.5px;
    padding: 8px 18px; margin: 0 2px 0 0;
    border: 1px solid transparent; border-bottom: none; border-radius: 1px;
}}
QTabBar::tab:hover {{
    color: {TEXT}; background: {rgba(150, 175, 230, 0.08)};
}}
QTabBar::tab:selected {{
    color: #FFFFFF; font-weight: bold;
    background: {rgba(63, 120, 255, 0.14)};
    border-color: {rgba(150, 175, 230, 0.18)};
}}

/* ---- status bar ---------------------------------------------------------------------- */
QStatusBar {{
    background: {rgba(7, 7, 16, 0.82)}; color: {TEXT_3};
    border-top: 1px solid {rgba(150, 175, 230, 0.14)}; font-size: 12px;
}}
QStatusBar QLabel {{ color: {TEXT_3}; }}
QStatusBar::item {{ border: none; }}

/* ---- splitter ------------------------------------------------------------------------ */
QSplitter {{ background: transparent; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 8px; }}
QSplitter::handle:vertical {{ height: 8px; }}
QSplitter::handle:hover {{ background: {rgba(63, 120, 255, 0.24)}; }}

/* ---- frosted glass structural panels ------------------------------------------------- */
QListWidget#sources, QTreeWidget#groups, QListView#grid, QTextBrowser {{
    background: {rgba(13, 13, 24, 0.18)}; color: {TEXT};
    border: 1px solid {STARDUST}; border-radius: 2px;
    outline: 0; selection-background-color: {rgba(63, 120, 255, 0.34)};
}}
QListWidget#sources:hover, QTreeWidget#groups:hover, QListView#grid:hover, QTextBrowser:hover {{
    border-color: {rgba(165, 195, 255, 0.30)};
}}
QListWidget#sources {{ padding: 6px; }}
QTreeWidget#groups {{ padding: 6px 4px; show-decoration-selected: 0; }}
QListView#grid {{ padding: 6px; }}
QTextBrowser {{ padding: 10px 14px; }}
QListWidget#sources::item {{
    padding: 8px 8px; margin: 1px 0; border-radius: 1px;
    border-left: 2px solid transparent;
}}
QListWidget#sources::item:hover {{ background: {rgba(150, 175, 230, 0.08)}; }}
QListWidget#sources::item:selected {{
    background: {SELECT_GRAD}; color: #FFFFFF; border-left: 2px solid {ACCENT};
}}
QTreeWidget#groups::item {{ padding: 5px 4px; border-radius: 1px; }}
QTreeWidget#groups::item:hover {{ background: {rgba(150, 175, 230, 0.08)}; }}
QTreeWidget#groups::item:selected {{ background: {SELECT_GRAD}; color: #FFFFFF; }}

/* ---- planar inputs ------------------------------------------------------------------- */
QLineEdit, QSpinBox, QComboBox {{
    background: {rgba(9, 10, 20, 0.78)}; color: {TEXT};
    border: 1px solid {rgba(150, 175, 230, 0.24)};
    border-radius: 2px; padding: 6px 10px; selection-background-color: {ACCENT}; selection-color: #FFFFFF;
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{ border-color: {rgba(170, 200, 255, 0.44)}; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT}; background: {rgba(11, 13, 26, 0.94)}; }}
QLineEdit:disabled, QComboBox:disabled {{ color: {TEXT_DISABLED}; border-color: {rgba(150, 175, 230, 0.10)}; }}
QComboBox {{ padding-right: 26px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 24px; border: none; }}
QComboBox QAbstractItemView {{
    background: {SURFACE_HI}; color: {TEXT}; border: 1px solid {STARDUST_HI}; border-radius: 2px;
    padding: 3px; outline: 0; selection-background-color: {rgba(63, 120, 255, 0.38)}; selection-color: #FFFFFF;
}}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 0 8px; }}

/* ---- planar Constructivist buttons --------------------------------------------------- */
QPushButton {{
    background: {rgba(20, 24, 46, 0.56)}; color: {TEXT};
    border: 1px solid {rgba(150, 175, 230, 0.24)};
    border-radius: 2px; padding: 7px 15px;
}}
QPushButton:hover {{
    background: {rgba(63, 120, 255, 0.16)}; border-color: {rgba(155, 192, 255, 0.56)}; color: #FFFFFF;
}}
QPushButton:pressed {{ background: {rgba(63, 120, 255, 0.28)}; }}
QPushButton:focus {{ border-color: {ACCENT_SOFT}; }}
QPushButton:checked {{ background: {rgba(63, 120, 255, 0.28)}; border-color: {ACCENT}; }}
QPushButton:disabled {{
    background: {rgba(255, 255, 255, 0.02)}; color: {TEXT_DISABLED};
    border-color: {rgba(150, 175, 230, 0.10)};
}}
QPushButton#primary {{
    background: {ACCENT_GRAD}; color: #FFFFFF; border: 1px solid {ACCENT_SOFT};
    border-radius: 2px; font-size: 14px; font-weight: bold; letter-spacing: 1px; padding: 10px 26px;
}}
QPushButton#primary:hover {{ background: {ACCENT_GRAD_HOVER}; border-color: #C2D8FF; }}
QPushButton#primary:pressed {{ background: {ACCENT_GRAD_PRESSED}; }}
QPushButton#primary:disabled {{
    background: {rgba(63, 120, 255, 0.16)}; color: {rgba(232, 236, 248, 0.40)};
    border-color: {rgba(120, 155, 235, 0.18)};
}}

/* ---- transfer page: 03 action bar ---------------------------------------------------- */
QFrame#actionBar {{
    background: {rgba(13, 14, 27, 0.20)};
    border: 1px solid {rgba(150, 175, 230, 0.24)}; border-radius: 2px;
}}

/* ---- diagnose page: poster drop zone ------------------------------------------------- */
QFrame#drop {{
    border: 1px dashed {rgba(135, 172, 245, 0.46)}; border-radius: 2px;
    background: {rgba(13, 15, 30, 0.28)};
}}
QFrame#drop:hover {{ border-color: {rgba(165, 200, 255, 0.72)}; }}
QFrame#drop[active="true"] {{
    border: 2px solid {ACCENT_SOFT};
    background: {rgba(32, 62, 138, 0.30)};
}}
QFrame#drop QLabel {{ color: #CAD8F6; }}

/* ---- utility page: Constructivist poster spread -------------------------------------- */
QWidget#utilityPage {{ background: transparent; }}
QLabel#utilityTitle {{ font-size: 20px; font-weight: bold; letter-spacing: 1px; color: {TEXT}; }}
QFrame[utilityCard="true"] {{
    background: {rgba(13, 13, 24, 0.18)};
    border: 1px solid {STARDUST}; border-radius: 2px;
}}
QFrame[utilityCard="true"]:hover {{ border-color: {rgba(165, 195, 255, 0.34)}; }}
QFrame#utilityPicker {{
    background: {rgba(18, 26, 56, 0.26)};
    border-color: {rgba(120, 165, 248, 0.34)};
}}
QLabel[cardTitle="true"] {{ font-size: 15px; font-weight: bold; letter-spacing: 0.5px; color: {TEXT}; }}
QLabel[cardHint="true"] {{ color: {TEXT_2}; }}
QFrame#utilityHue {{ border-radius: 23px;
    background: qconicalgradient(cx: 0.5, cy: 0.5, angle: 120, stop: 0 #e5687e,
                  stop: 0.17 #a17ae7, stop: 0.34 #6189e5, stop: 0.51 #4bb5bd,
                  stop: 0.68 #77b777, stop: 0.85 #edbc60, stop: 1 #e5687e); }}
QFrame#utilityHueCenter {{ background: #0D0F1E; border-radius: 15px; }}
QWidget#utilityList {{
    background: {rgba(7, 8, 17, 0.48)}; border: 1px solid {rgba(150, 175, 230, 0.16)}; border-radius: 2px;
}}
QPushButton#utilityOpenPicker {{
    background: {ACCENT_GRAD}; color: #FFFFFF;
    border: 1px solid {ACCENT_SOFT}; font-weight: bold;
}}
QPushButton#utilityOpenPicker:hover {{ background: {ACCENT_GRAD_HOVER}; }}
QPushButton#utilityOpenPicker:pressed {{ background: {ACCENT_GRAD_PRESSED}; }}
"""


def build_picker_qss() -> str:
    """Compact Constructivist style for the V-HSV picker; wheel canvas stays neutral grey."""
    return f"""
QDialog {{
    background: {SURFACE}; color: {TEXT}; font-size: 12px;
}}
QWidget {{ color: {TEXT}; font-size: 12px; }}
QLabel {{ background: transparent; }}
QLabel#hint {{ color: #C2CCE4; font-family: "Consolas", "Microsoft YaHei UI"; font-size: 12px; }}
QLabel#status {{ color: {TEXT_2}; font-size: 11px; }}
{_common_controls(_check_icon())}
QPushButton {{
    background: {rgba(20, 24, 46, 0.65)}; color: {TEXT};
    border: 1px solid {rgba(150, 175, 230, 0.22)};
    border-radius: 2px; padding: 3px 7px; font-size: 12px;
}}
QPushButton:hover {{
    background: {rgba(63, 120, 255, 0.18)}; border-color: {rgba(155, 192, 255, 0.56)}; color: #FFFFFF;
}}
QPushButton:pressed {{ background: {rgba(63, 120, 255, 0.30)}; }}
QPushButton:checked {{ background: {rgba(63, 120, 255, 0.32)}; border-color: {ACCENT}; color: #FFFFFF; }}
QPushButton:disabled {{ color: {TEXT_DISABLED}; border-color: {rgba(150, 175, 230, 0.10)}; background: transparent; }}
QPushButton#accent {{
    background: {ACCENT_GRAD}; color: #FFFFFF;
    border: 1px solid {ACCENT_SOFT}; font-weight: bold;
}}
QPushButton#accent:hover {{ background: {ACCENT_GRAD_HOVER}; }}
QPushButton#accent:pressed {{ background: {ACCENT_GRAD_PRESSED}; }}
QComboBox, QLineEdit, QSpinBox {{
    background: #080912; color: {TEXT};
    border: 1px solid {rgba(150, 175, 230, 0.24)};
    border-radius: 2px; padding: 2px 6px; font-size: 12px; selection-background-color: {ACCENT};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover {{ border-color: {rgba(170, 200, 255, 0.42)}; }}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus {{ border-color: {ACCENT}; }}
QComboBox {{ padding: 2px 4px 2px 6px; }}
QComboBox::drop-down {{ border: none; width: 16px; }}
QComboBox QAbstractItemView {{
    background: {SURFACE_HI}; color: {TEXT}; border: 1px solid {STARDUST_HI}; outline: 0;
    selection-background-color: {rgba(63, 120, 255, 0.42)};
}}
QCheckBox {{ spacing: 4px; font-size: 12px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border-radius: 2px; }}
"""


def app_qss() -> str:
    return build_app_qss()


def picker_qss() -> str:
    return build_picker_qss()


# ---------------------------------------------------------------------------------------------
# palette / application setup
# ---------------------------------------------------------------------------------------------
def build_palette() -> QPalette:
    p = QPalette()
    roles = {
        QPalette.Window: SURFACE, QPalette.WindowText: TEXT, QPalette.Base: SURFACE, QPalette.AlternateBase: "#101222",
        QPalette.Text: TEXT, QPalette.Button: "#12152A", QPalette.ButtonText: TEXT,
        QPalette.Highlight: ACCENT, QPalette.HighlightedText: "#FFFFFF", QPalette.ToolTipBase: SURFACE_HI,
        QPalette.ToolTipText: TEXT, QPalette.PlaceholderText: TEXT_3, QPalette.BrightText: "#FFFFFF",
        QPalette.Link: ACCENT_SOFT, QPalette.LinkVisited: "#7BA2FF",
        QPalette.Light: "#222A48", QPalette.Midlight: "#192038", QPalette.Mid: "#121528",
        QPalette.Dark: "#070710", QPalette.Shadow: "#030308",
    }
    for role, color in roles.items():
        p.setColor(role, QColor(color))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(TEXT_DISABLED))
    p.setColor(QPalette.Disabled, QPalette.Highlight, QColor("#223462"))
    return p


def apply_app_theme(app) -> None:
    app.setStyle("Fusion")
    app.setPalette(build_palette())
    app.setStyleSheet(build_app_qss())


# ---------------------------------------------------------------------------------------------
# quiet #0D0D18 interactive dark-blue starfield + Constructivist backdrop grid
# ---------------------------------------------------------------------------------------------
class Starfield:
    """Deep #0D0D18 dark-blue cosmos with quiet interactive starfield, restrained stardust
    particles, and subtle Constructivist poster composition lines."""

    SEED = 0x5EED_57A2
    MAX_BG_STARS = 900
    AREA_PER_STAR = 3200
    INTERACTIVE_COUNT = 78
    MAX_PARTICLES = 20

    _STAR_COLORS = (
        (195, 206, 234),
        (170, 188, 224),
        (145, 168, 212),
        (130, 155, 204),
    )

    def __init__(self, seed: int = SEED):
        rng = random.Random(seed)
        self._bg_stars = []
        for _ in range(self.MAX_BG_STARS):
            radius = 0.35 + (rng.random() ** 3.0) * 0.70
            alpha = 18 + int((rng.random() ** 2.2) * 46)
            color = self._STAR_COLORS[rng.randrange(len(self._STAR_COLORS))]
            self._bg_stars.append((rng.random(), rng.random(), radius, alpha, color))

        # [nx, ny, radius, base_alpha, color, depth, phase, speed, sparkle, ox, oy, vx, vy]
        self._fg_stars: list[list] = []
        for _ in range(self.INTERACTIVE_COUNT):
            radius = 0.72 + (rng.random() ** 1.9) * 1.00
            alpha = 36 + int((rng.random() ** 1.6) * 62)
            color = self._STAR_COLORS[rng.randrange(len(self._STAR_COLORS))]
            depth = 0.35 + rng.random() * 0.65
            phase = rng.random() * math.tau
            speed = 0.6 + rng.random() * 1.2
            sparkle = radius > 1.22 and rng.random() < 0.14
            self._fg_stars.append([
                rng.random(), rng.random(), radius, alpha, color, depth, phase, speed, sparkle,
                0.0, 0.0, 0.0, 0.0,
            ])

        self._rng = random.Random(seed ^ 0xA5A5)
        self._cache: Optional[QPixmap] = None
        self._blur_cache: Optional[QPixmap] = None
        self._key = None
        self._blur_key = None

        self._pointer: Optional[QPointF] = None
        self._pointer_target: Optional[QPointF] = None
        self._pointer_energy: float = 0.0
        self._last_pointer_move: float = 0.0
        self._last_trail_pos: Optional[QPointF] = None
        self._time: float = 0.0
        # Particles: [x, y, vx, vy, radius, life, max_life, (r, g, b)]
        self._particles: list[list] = []

    def invalidate(self) -> None:
        self._cache, self._key = None, None
        self._blur_cache, self._blur_key = None, None

    @property
    def pointer(self) -> Optional[QPointF]:
        return self._pointer if self._pointer_energy > 0.02 else None

    def set_pointer(self, pos: QPointF, size: QSize, burst: bool = False) -> None:
        self._pointer_target = QPointF(pos)
        if self._pointer is None:
            self._pointer = QPointF(pos)
        self._last_pointer_move = time.monotonic()
        self._pointer_energy = min(1.0, self._pointer_energy + (0.36 if burst else 0.18))

        if burst:
            # Restrained, quiet click embers (4 small dim sparks)
            for _ in range(4):
                if len(self._particles) >= self.MAX_PARTICLES:
                    self._particles.pop(0)
                angle = self._rng.random() * math.tau
                spd = 16.0 + self._rng.random() * 24.0
                life = 0.48 + self._rng.random() * 0.28
                col = self._STAR_COLORS[self._rng.randrange(len(self._STAR_COLORS))]
                self._particles.append([
                    pos.x(), pos.y(),
                    math.cos(angle) * spd, math.sin(angle) * spd,
                    0.70 + self._rng.random() * 0.45,
                    life, life, col,
                ])
            return

        if self._last_trail_pos is None:
            self._last_trail_pos = QPointF(pos)
            return
        dx = pos.x() - self._last_trail_pos.x()
        dy = pos.y() - self._last_trail_pos.y()
        if math.hypot(dx, dy) >= 28.0:
            self._last_trail_pos = QPointF(pos)
            if len(self._particles) >= self.MAX_PARTICLES:
                self._particles.pop(0)
            angle = self._rng.random() * math.tau
            spd = 5.0 + self._rng.random() * 14.0
            life = 0.42 + self._rng.random() * 0.28
            col = self._STAR_COLORS[self._rng.randrange(len(self._STAR_COLORS))]
            self._particles.append([
                pos.x() + self._rng.uniform(-3.0, 3.0),
                pos.y() + self._rng.uniform(-3.0, 3.0),
                dx * 0.25 + math.cos(angle) * spd,
                dy * 0.25 + math.sin(angle) * spd - 3.0,
                0.65 + self._rng.random() * 0.45,
                life, life, col,
            ])

    def clear_pointer(self) -> None:
        self._pointer_target = None

    def step(self, dt: float, size: QSize) -> bool:
        dt = max(0.005, min(0.08, dt))
        self._time += dt
        w, h = max(1.0, float(size.width())), max(1.0, float(size.height()))

        if self._pointer_target is not None and self._pointer is not None:
            lerp = min(1.0, dt * 13.0)
            self._pointer = QPointF(
                self._pointer.x() + (self._pointer_target.x() - self._pointer.x()) * lerp,
                self._pointer.y() + (self._pointer_target.y() - self._pointer.y()) * lerp,
            )
            idle = time.monotonic() - self._last_pointer_move
            if idle < 0.28:
                self._pointer_energy = min(1.0, self._pointer_energy + dt * 2.5)
            else:
                self._pointer_energy = max(0.0, self._pointer_energy - dt * 4.6)
                if self._pointer_energy <= 0.01:
                    self._pointer = None
                    self._pointer_target = None
        else:
            self._pointer_energy = max(0.0, self._pointer_energy - dt * 4.6)
            if self._pointer_energy <= 0.01:
                self._pointer = None

        px = self._pointer.x() if self._pointer is not None else -9999.0
        py = self._pointer.y() if self._pointer is not None else -9999.0
        cx, cy = w * 0.5, h * 0.5
        par_x = ((px - cx) / w) * -12.0 if self._pointer is not None else 0.0
        par_y = ((py - cy) / h) * -12.0 if self._pointer is not None else 0.0

        max_disp = 0.0
        interact_r = 155.0
        for s in self._fg_stars:
            nx, ny, _rad, _alpha, _col, depth, _ph, _sp, _spark, ox, oy, vx, vy = s
            target_ox = par_x * depth * self._pointer_energy
            target_oy = par_y * depth * self._pointer_energy

            if self._pointer is not None and self._pointer_energy > 0.02:
                sx = nx * w + ox
                sy = ny * h + oy
                dx = px - sx
                dy = py - sy
                dist = math.hypot(dx, dy)
                if 1.0 < dist < interact_r:
                    t = (1.0 - dist / interact_r) ** 1.6
                    pull = 14.0 * t * depth * self._pointer_energy
                    ux, uy = dx / dist, dy / dist
                    target_ox += (ux * 0.78 - uy * 0.35) * pull
                    target_oy += (uy * 0.78 + ux * 0.35) * pull

            ax = (target_ox - ox) * 18.0 - vx * 6.5
            ay = (target_oy - oy) * 18.0 - vy * 6.5
            vx += ax * dt
            vy += ay * dt
            ox += vx * dt
            oy += vy * dt
            s[9], s[10], s[11], s[12] = ox, oy, vx, vy
            max_disp = max(max_disp, abs(vx) + abs(vy), abs(ox - target_ox) + abs(oy - target_oy))

        alive = []
        for pt in self._particles:
            pt[5] -= dt
            if pt[5] > 0.0:
                pt[0] += pt[2] * dt
                pt[1] += pt[3] * dt
                pt[2] *= (1.0 - 2.6 * dt)
                pt[3] = pt[3] * (1.0 - 2.6 * dt) - 2.0 * dt
                alive.append(pt)
        self._particles = alive

        recent_move = (time.monotonic() - self._last_pointer_move) < 0.45
        return bool(self._particles) or recent_move or max_disp > 0.25

    def pixmap(self, size: QSize, dpr: float = 1.0) -> QPixmap:
        key = (size.width(), size.height(), round(dpr, 2))
        if self._cache is None or self._key != key:
            self._cache, self._key = self.render(size.width(), size.height(), dpr), key
        return self._cache

    def blurred_pixmap(self, size: QSize, dpr: float = 1.0, allow_stale_scale: bool = False) -> QPixmap:
        key = (size.width(), size.height(), round(dpr, 2))
        if self._blur_cache is not None and self._blur_key == key:
            return self._blur_cache
        if allow_stale_scale and self._blur_cache is not None and self._blur_key is not None:
            return self._blur_cache
        base = self.pixmap(size, 1.0)
        w, h = max(1, size.width()), max(1, size.height())
        sw, sh = max(1, w // 2), max(1, h // 2)
        qimg = QImage(sw, sh, QImage.Format_RGBA8888)
        qimg.fill(QColor(SURFACE))
        p = QPainter(qimg)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawPixmap(QRectF(0, 0, sw, sh), base, QRectF(0, 0, base.width(), base.height()))
        p.setPen(Qt.NoPen)
        for nx, ny, r, a, (cr, cg, cb), *_ in self._fg_stars:
            p.setBrush(QColor(cr, cg, cb, min(185, int(a * 1.45))))
            p.drawEllipse(QPointF(nx * sw, ny * sh), r * 1.9, r * 1.9)
        p.end()

        pil_img = Image.frombytes("RGBA", (sw, sh), bytes(qimg.constBits()), "raw", "RGBA")
        blurred = pil_img.filter(ImageFilter.GaussianBlur(radius=8))
        out_qimg = QImage(blurred.tobytes("raw", "RGBA"), sw, sh, QImage.Format_RGBA8888).copy()
        scaled = out_qimg.scaled(
            max(1, int(w * dpr)), max(1, int(h * dpr)),
            Qt.IgnoreAspectRatio, Qt.SmoothTransformation,
        )
        pm = QPixmap.fromImage(scaled)
        pm.setDevicePixelRatio(dpr)
        self._blur_cache, self._blur_key = pm, key
        return pm

    def render(self, width: int, height: int, dpr: float = 1.0) -> QPixmap:
        width, height = max(1, width), max(1, height)
        pm = QPixmap(max(1, int(width * dpr)), max(1, int(height * dpr)))
        pm.setDevicePixelRatio(dpr)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(width), float(height)
        span = max(w, h)

        # Deep #0D0D18-range gradient base
        base = QLinearGradient(0, 0, w * 0.9, h)
        base.setColorAt(0.0, QColor(BG_0))
        base.setColorAt(0.50, QColor(BG_1))
        base.setColorAt(1.0, QColor(BG_2))
        p.fillRect(QRectF(0, 0, w, h), base)

        # Quiet dark-blue atmospheric depth (never bright)
        for cx, cy, radius, rgba_ in (
            (0.84, 0.14, 0.56, (22, 36, 86, 22)),
            (0.16, 0.86, 0.52, (16, 28, 68, 18)),
        ):
            g = QRadialGradient(QPointF(w * cx, h * cy), span * radius)
            g.setColorAt(0.0, QColor(*rgba_))
            g.setColorAt(1.0, QColor(rgba_[0], rgba_[1], rgba_[2], 0))
            p.fillRect(QRectF(0, 0, w, h), g)

        # Constructivist poster composition grid lines & geometric axes
        p.setPen(QPen(QColor(150, 175, 230, 10), 1.0))
        for x_ratio in (0.235, 0.62):
            gx = round(w * x_ratio) + 0.5
            p.drawLine(QPointF(gx, 0.0), QPointF(gx, h))
        p.drawLine(QPointF(0.0, 60.5), QPointF(w, 60.5))
        p.drawLine(QPointF(0.0, round(h * 0.78) + 0.5), QPointF(w, round(h * 0.78) + 0.5))

        # Quiet background star dust
        count = min(self.MAX_BG_STARS, int(w * h / self.AREA_PER_STAR))
        p.setPen(Qt.NoPen)
        for nx, ny, r, a, (cr, cg, cb) in self._bg_stars[:count]:
            p.setBrush(QColor(cr, cg, cb, a))
            p.drawEllipse(QPointF(nx * w, ny * h), r, r)

        vignette = QRadialGradient(QPointF(w * 0.5, h * 0.45), span * 0.78)
        vignette.setColorAt(0.0, QColor(0, 0, 0, 0))
        vignette.setColorAt(1.0, QColor(3, 3, 10, 88))
        p.fillRect(QRectF(0, 0, w, h), vignette)
        p.end()
        return pm

    def paint(self, painter: QPainter, size: QSize, dpr: float = 1.0, allow_stale_scale: bool = False) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        key = (size.width(), size.height(), round(dpr, 2))
        if allow_stale_scale and self._cache is not None and self._key is not None and self._key != key:
            src = QRectF(0, 0, self._cache.width(), self._cache.height())
            painter.drawPixmap(QRectF(0, 0, size.width(), size.height()), self._cache, src)
        else:
            painter.drawPixmap(0, 0, self.pixmap(size, dpr))

        w, h = float(max(1, size.width())), float(max(1, size.height()))
        ptr = self._pointer if self._pointer_energy > 0.02 else None

        if ptr is not None:
            aura = QRadialGradient(ptr, 130.0)
            aura.setColorAt(0.0, QColor(52, 92, 195, int(14 * self._pointer_energy)))
            aura.setColorAt(1.0, QColor(16, 30, 80, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(aura)
            painter.drawEllipse(ptr, 130.0, 130.0)

        near_cursor: list[tuple[float, float, float]] = []
        pts: list[tuple[float, float, float, int, tuple[int, int, int], bool, float]] = []
        for nx, ny, r, base_a, col, _depth, phase, speed, sparkle, ox, oy, _vx, _vy in self._fg_stars:
            x = nx * w + ox
            y = ny * h + oy
            twinkle = 0.80 + 0.20 * math.sin(self._time * speed + phase)
            boost = 0.0
            if ptr is not None:
                d = math.hypot(x - ptr.x(), y - ptr.y())
                if d < 140.0:
                    boost = (1.0 - d / 140.0) * self._pointer_energy
                    near_cursor.append((x, y, d))
            alpha = min(135, int(base_a * twinkle + 52.0 * boost))
            pts.append((x, y, r * (1.0 + 0.20 * boost), alpha, col, sparkle, boost))

        # Delicate constellation filaments near cursor
        if ptr is not None and near_cursor:
            px, py = ptr.x(), ptr.y()
            for i, (x1, y1, d1) in enumerate(near_cursor):
                if d1 < 110.0:
                    line_a = int(24 * (1.0 - d1 / 110.0) * self._pointer_energy)
                    if line_a > 2:
                        painter.setPen(QPen(QColor(115, 148, 218, line_a), 0.65))
                        painter.drawLine(QPointF(px, py), QPointF(x1, y1))
                for x2, y2, _d2 in near_cursor[i + 1:]:
                    sd = math.hypot(x1 - x2, y1 - y2)
                    if sd < 84.0:
                        sa = int(22 * (1.0 - sd / 84.0) * (1.0 - d1 / 140.0) * self._pointer_energy)
                        if sa > 2:
                            painter.setPen(QPen(QColor(125, 158, 224, sa), 0.6))
                            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        # Interactive foreground stars (dim, calm, crisp)
        painter.setPen(Qt.NoPen)
        for x, y, r, alpha, (cr, cg, cb), sparkle, boost in pts:
            if boost > 0.25:
                painter.setBrush(QColor(cr, cg, cb, int(14 * boost)))
                painter.drawEllipse(QPointF(x, y), r * 2.4, r * 2.4)
            painter.setBrush(QColor(cr, cg, cb, alpha))
            painter.drawEllipse(QPointF(x, y), r, r)
            if sparkle:
                length = 2.6 + r * 2.4
                ray_a = min(58, int(alpha * 0.58))
                for dx, dy in ((length, 0.0), (0.0, length)):
                    grad = QLinearGradient(x - dx, y - dy, x + dx, y + dy)
                    grad.setColorAt(0.0, QColor(cr, cg, cb, 0))
                    grad.setColorAt(0.5, QColor(cr, cg, cb, ray_a))
                    grad.setColorAt(1.0, QColor(cr, cg, cb, 0))
                    painter.setPen(QPen(grad, 0.7))
                    painter.drawLine(QPointF(x - dx, y - dy), QPointF(x + dx, y + dy))
                painter.setPen(Qt.NoPen)

        # Quiet restrained particles
        for px, py, _vx, _vy, r, life, max_life, (cr, cg, cb) in self._particles:
            ratio = max(0.0, min(1.0, life / max(0.01, max_life)))
            fade = math.sin(ratio * math.pi) if ratio > 0.7 else (ratio / 0.7)
            pa = int(84 * max(0.0, min(1.0, fade)))
            if pa <= 2:
                continue
            pr = r * (0.6 + 0.4 * ratio)
            painter.setBrush(QColor(95, 140, 225, pa // 5))
            painter.drawEllipse(QPointF(px, py), pr * 1.9, pr * 1.9)
            painter.setBrush(QColor(cr, cg, cb, pa))
            painter.drawEllipse(QPointF(px, py), pr, pr)

        painter.restore()


# ---------------------------------------------------------------------------------------------
# Constructivist frosted glass panel painter
# ---------------------------------------------------------------------------------------------
_FROST_GRAIN: Optional[QPixmap] = None


def _frost_grain_tile() -> QPixmap:
    """Deterministic 64x64 subtle frost grain tile for authentic frosted glass texture."""
    global _FROST_GRAIN
    if _FROST_GRAIN is None:
        rng = random.Random(0xF8057)
        img = QImage(64, 64, QImage.Format_RGBA8888)
        for y in range(64):
            for x in range(64):
                v = 190 if rng.random() > 0.5 else 30
                img.setPixelColor(x, y, QColor(v, v, 235, rng.randrange(3, 10)))
        _FROST_GRAIN = QPixmap.fromImage(img)
    return _FROST_GRAIN


def paint_frosted_glass(
    painter: QPainter,
    panel_rect: QRectF,
    blurred_bg: QPixmap,
    pointer: Optional[QPointF] = None,
    *,
    radius: float = 2.0,
    opacity: float = 1.0,
    accent_edge: Optional[str] = None,
    window_size: Optional[QSize] = None,
) -> None:
    """Paint dark #0D0D18 frosted glass with crisp 1px architectural hairline & poster ticks."""
    if panel_rect.width() <= 2 or panel_rect.height() <= 2 or opacity <= 0.01:
        return
    painter.save()
    painter.setOpacity(max(0.0, min(1.0, opacity)))
    painter.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(panel_rect, radius, radius)
    painter.setClipPath(path)

    dpr = blurred_bg.devicePixelRatioF() or 1.0
    if window_size is not None:
        blurred_logical_w = blurred_bg.width() / dpr
        blurred_logical_h = blurred_bg.height() / dpr
        sx = blurred_logical_w / max(1.0, float(window_size.width()))
        sy = blurred_logical_h / max(1.0, float(window_size.height()))
    else:
        sx = sy = 1.0
    src = QRectF(
        panel_rect.left() * sx * dpr,
        panel_rect.top() * sy * dpr,
        panel_rect.width() * sx * dpr,
        panel_rect.height() * sy * dpr,
    )
    painter.drawPixmap(panel_rect, blurred_bg, src)

    if pointer is not None:
        glow = QRadialGradient(pointer, 200.0)
        glow.setColorAt(0.0, QColor(68, 118, 224, 24))
        glow.setColorAt(1.0, QColor(13, 13, 24, 0))
        painter.fillRect(panel_rect, glow)

    # Dark frosted glass body tint around #0D0D18 (translucent enough to show blurred star glow)
    body = QLinearGradient(panel_rect.topLeft(), panel_rect.bottomRight())
    body.setColorAt(0.0, QColor(18, 21, 38, 128))
    body.setColorAt(0.5, QColor(13, 13, 24, 146))
    body.setColorAt(1.0, QColor(9, 10, 19, 162))
    painter.fillRect(panel_rect, body)

    # Micro-frost surface grain
    painter.drawTiledPixmap(panel_rect, _frost_grain_tile())

    # Subtle top frost sheen
    sheen_h = min(30.0, panel_rect.height() * 0.28)
    sheen = QLinearGradient(panel_rect.left(), panel_rect.top(), panel_rect.left(), panel_rect.top() + sheen_h)
    sheen.setColorAt(0.0, QColor(190, 212, 255, 22))
    sheen.setColorAt(1.0, QColor(190, 212, 255, 0))
    painter.fillRect(QRectF(panel_rect.left(), panel_rect.top(), panel_rect.width(), sheen_h), sheen)

    painter.setClipping(False)
    # 1px crisp top catchlight + architectural hairline
    inner = panel_rect.adjusted(0.6, 0.6, -0.6, -0.6)
    rim = QLinearGradient(inner.left(), inner.top(), inner.left(), inner.bottom())
    rim.setColorAt(0.0, QColor(195, 216, 255, 58))
    rim.setColorAt(0.25, QColor(135, 165, 225, 22))
    rim.setColorAt(1.0, QColor(120, 148, 210, 28))
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(rim, 1.0))
    painter.drawRoundedRect(inner, radius, radius)

    # Constructivist accent stripe & precision corner crop marks on focal poster blocks
    if accent_edge == "left":
        painter.fillRect(QRectF(panel_rect.left() + 1, panel_rect.top() + 1, 3.0, panel_rect.height() - 2), QColor(ACCENT))
    elif accent_edge == "top":
        painter.fillRect(QRectF(panel_rect.left() + 1, panel_rect.top() + 1, panel_rect.width() - 2, 2.0), QColor(ACCENT))

    if accent_edge:
        tick = 7.0
        l, t, r, b = panel_rect.left(), panel_rect.top(), panel_rect.right(), panel_rect.bottom()
        painter.setPen(QPen(QColor(180, 208, 255, 130), 1.2))
        painter.drawLine(QPointF(r - tick, t), QPointF(r, t))
        painter.drawLine(QPointF(r, t), QPointF(r, t + tick))
        painter.drawLine(QPointF(l, b - tick), QPointF(l, b))
        painter.drawLine(QPointF(l, b), QPointF(l + tick, b))

    painter.restore()


# ---------------------------------------------------------------------------------------------
# Constructivist masthead geometric emblem + smooth transitions
# ---------------------------------------------------------------------------------------------
def paint_poster_emblem(painter: QPainter, rect: QRectF) -> None:
    """Minimal Constructivist geometric emblem (nested square, cobalt triangle & circle)."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    x, y, s = rect.left(), rect.top(), min(rect.width(), rect.height())
    painter.setPen(QPen(QColor(TEXT), 1.4))
    painter.setBrush(QColor(13, 14, 27))
    painter.drawRect(QRectF(x + 1, y + 1, s - 2, s - 2))
    tri = QPainterPath(QPointF(x + 4, y + s - 4))
    tri.lineTo(x + s - 4, y + 4)
    tri.lineTo(x + s - 4, y + s - 4)
    tri.closeSubpath()
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(ACCENT))
    painter.drawPath(tri)
    painter.setBrush(QColor(TEXT))
    painter.drawEllipse(QPointF(x + s * 0.34, y + s * 0.34), s * 0.14, s * 0.14)
    painter.restore()


class AnimatedTabBar(QTabBar):
    """Constructivist architectural tab bar with smooth gliding indicator bar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._indicator = QRectF()
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(240)
        self._anim.setEasingCurve(QEasingCurve.OutQuart)
        self._anim.valueChanged.connect(self._on_anim)
        self.currentChanged.connect(self._start_glide)

    def _target_rect(self, index: int) -> QRectF:
        if index < 0 or index >= self.count():
            return QRectF()
        r = self.tabRect(index)
        return QRectF(r.left() + 1, r.bottom() - 2.5, max(16, r.width() - 4), 2.5)

    def _on_anim(self, value):
        if isinstance(value, QRectF):
            self._indicator = value
            self.update()

    def _start_glide(self, index: int):
        target = self._target_rect(index)
        if is_offscreen() or not self.isVisible() or self._indicator.isEmpty():
            self._indicator = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._indicator)
        self._anim.setEndValue(target)
        self._anim.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._indicator = self._target_rect(self.currentIndex())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._anim.state() != QVariantAnimation.Running:
            self._indicator = self._target_rect(self.currentIndex())

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        # Subtle vertical architectural dividers between tabs
        p.setPen(QPen(QColor(150, 175, 230, 32), 1.0))
        for i in range(self.count() - 1):
            r = self.tabRect(i)
            x = r.right() + 0.5
            p.drawLine(QPointF(x, r.top() + 8), QPointF(x, r.bottom() - 8))

        if self._indicator.isEmpty():
            self._indicator = self._target_rect(self.currentIndex())
        if not self._indicator.isEmpty():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ACCENT))
            p.drawRect(self._indicator)
            # Crisp bright tip highlight
            p.setBrush(QColor("#A8C8FF"))
            p.drawRect(QRectF(self._indicator.left(), self._indicator.top(), min(18.0, self._indicator.width() * 0.25), self._indicator.height()))
        p.end()


def fade_in_widget(widget: QWidget, duration_ms: int = 180, start_opacity: float = 0.0) -> Optional[QVariantAnimation]:
    """Smoothly fade a transparent widget in without screenshot flashes or layout shifts."""
    if is_offscreen() or not widget.isVisible():
        return None
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(start_opacity)
    widget.setGraphicsEffect(effect)

    anim = QVariantAnimation(widget)
    anim.setDuration(duration_ms)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    anim.setStartValue(float(start_opacity))
    anim.setEndValue(1.0)
    anim.valueChanged.connect(lambda v: effect.setOpacity(float(v)) if widget.graphicsEffect() is effect else None)

    def cleanup():
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    anim.finished.connect(cleanup)
    anim.start(QVariantAnimation.DeleteWhenStopped)
    return anim


# ---------------------------------------------------------------------------------------------
# Windows dark title bar
# ---------------------------------------------------------------------------------------------
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35


def _colorref(hex_color: str) -> int:
    c = QColor(hex_color)
    return (c.blue() << 16) | (c.green() << 8) | c.red()


def apply_dark_title_bar(widget, caption: str = BG_0) -> bool:
    if sys.platform != "win32" or is_offscreen():
        return False
    if (QGuiApplication.platformName() or "").lower() != "windows":
        return False
    import ctypes
    from ctypes import wintypes

    dwm = ctypes.windll.dwmapi
    fn = dwm.DwmSetWindowAttribute
    fn.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    fn.restype = ctypes.c_long
    hwnd = wintypes.HWND(int(widget.winId()))
    on = ctypes.c_int(1)
    ok = False
    for attr in (_DWMWA_USE_IMMERSIVE_DARK_MODE, _DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
        if fn(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)) == 0:
            ok = True
            break
    for attr, color in ((_DWMWA_CAPTION_COLOR, caption), (_DWMWA_BORDER_COLOR, "#1B2340")):
        value = ctypes.c_uint(_colorref(color))
        fn(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
    return ok
