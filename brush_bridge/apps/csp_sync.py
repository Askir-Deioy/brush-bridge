"""Windows helpers for synchronizing the standalone V-HSV color picker with CSP and Photoshop.

Supports:
1. Picker -> CSP / Photoshop synchronization via configured screen eyedropper shortcut
   (``Shortcut/default.khc`` ``applicationscreeneyecolorpicker`` for CSP, ``I`` -> ``B`` for PS).
2. Reverse screen eyedropper: physical multi-monitor screen capture via Win32 GDI ``BitBlt`` so
   any screen pixel can be sampled at 100% HiDPI precision.
3. Live bidirectional CSP sync ("全程同步 CSP"):
   - Automatically locates CSP's solid foreground color swatch via before/after frame diff during
     Picker -> CSP sync, OR passively detects a compact uniform swatch change in CSP's UI docks,
     OR accepts a manual 1-click anchor point.
   - Polls a 7x7 neighborhood at the anchor (verifying window ownership via ``WindowFromPoint``
     and patch uniformity) to mirror CSP color changes back into the standalone picker without
     stealing focus or causing feedback loops.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Optional

import numpy as np

log = logging.getLogger(__name__)

# CSP modifier bitmask in Shortcut/default.khc:
# 1 = Alt, 2 = Shift, 4 = Ctrl
MOD_ALT = 1
MOD_SHIFT = 2
MOD_CTRL = 4

VK_LBUTTON = 0x01
VK_MENU = 0x12     # Alt
VK_SHIFT = 0x10    # Shift
VK_CONTROL = 0x11  # Ctrl

KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0
GA_ROOT = 2

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SPECIAL_VK = {
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
    "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77,
    "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    "SPACE": 0x20, "TAB": 0x09, "RETURN": 0x0D, "ENTER": 0x0D,
    "ESCAPE": 0x1B, "ESC": 0x1B, "BACKSPACE": 0x08, "DELETE": 0x2E,
    "INSERT": 0x2D, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "[": 0xDB, "]": 0xDD, "\\": 0xDC, ";": 0xBA, "'": 0xDE,
    ",": 0xBC, ".": 0xBE, "/": 0xBF, "-": 0xBD, "=": 0xBB, "`": 0xC0,
}


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


def default_khc_path() -> Optional[Path]:
    """Locate the user's CSP Shortcut/default.khc database if present."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    root = Path(appdata) / "CELSYSUserData" / "CELSYS"
    if not root.is_dir():
        return None
    for folder in sorted(root.glob("CLIPStudioPaintVer*"), reverse=True):
        candidate = folder / "Shortcut" / "default.khc"
        if candidate.is_file():
            return candidate
    return None


def read_csp_screen_picker_shortcut(khc_path: Optional[Path] = None) -> Optional[tuple[str, int]]:
    """Read the user's configured shortcut for ``applicationscreeneyecolorpicker``."""
    path = khc_path or default_khc_path()
    if path is None or not path.is_file():
        return None
    try:
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as con:
            rows = con.execute(
                "SELECT shortcut, modifier FROM shortcutmenu "
                "WHERE menucommand IN ('applicationscreeneyecolorpicker', "
                "'applicationscreeneyecolorpickerwithminimize') "
                "ORDER BY CASE menucommand WHEN 'applicationscreeneyecolorpicker' THEN 0 ELSE 1 END"
            ).fetchall()
        for shortcut, modifier in rows:
            if shortcut and str(shortcut).upper() != "NULL":
                return str(shortcut).strip().upper(), int(modifier or 0)
    except Exception as exc:
        log.debug("failed to read CSP shortcut database %s: %s", path, exc)
    return None


def read_csp_swap_colors_shortcut(khc_path: Optional[Path] = None) -> tuple[str, int]:
    """Read CSP's swap main/sub color shortcut from ``Shortcut/default.khc`` (defaults to ``('X', 0)``)."""
    path = khc_path or default_khc_path()
    if path is None or not path.is_file():
        return ("X", 0)
    try:
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as con:
            rows = con.execute(
                "SELECT shortcut, modifier, LOWER(menucommand) FROM shortcutmenu "
                "WHERE LOWER(menucommand) IN ('colorchangeforeback', 'exchangeforeandbackcolor', 'swapmainandsubcolor') "
                "OR LOWER(menucommand) LIKE '%fore%back%' "
                "OR LOWER(menucommand) LIKE '%main%sub%' "
                "ORDER BY CASE LOWER(menucommand) "
                "WHEN 'colorchangeforeback' THEN 0 "
                "WHEN 'exchangeforeandbackcolor' THEN 1 "
                "ELSE 2 END"
            ).fetchall()
        for shortcut, modifier, _cmd in rows:
            if shortcut and str(shortcut).upper() != "NULL":
                return str(shortcut).strip().upper(), int(modifier or 0)
    except Exception as exc:
        log.debug("failed to read CSP swap shortcut %s: %s", path, exc)
    return ("X", 0)


def format_shortcut(shortcut: Optional[tuple[str, int]]) -> str:
    """Format a ``(key, modifier)`` tuple into human-readable form like ``Ctrl+F``."""
    if not shortcut:
        return "未设置"
    key, mod = shortcut
    parts = []
    if mod & MOD_CTRL:
        parts.append("Ctrl")
    if mod & MOD_SHIFT:
        parts.append("Shift")
    if mod & MOD_ALT:
        parts.append("Alt")
    parts.append(key.upper())
    return "+".join(parts)


def parse_shortcut_text(text: str) -> Optional[tuple[str, int]]:
    """Parse a user-edited shortcut string like ``Ctrl+F`` or ``Ctrl+Shift+X``."""
    cleaned = text.strip()
    if not cleaned or cleaned in ("未设置", "无", "None"):
        return None
    tokens = [t.strip().upper() for t in cleaned.replace("＋", "+").split("+") if t.strip()]
    if not tokens:
        return None
    mod = 0
    key = None
    for tok in tokens:
        if tok in ("CTRL", "CONTROL"):
            mod |= MOD_CTRL
        elif tok == "SHIFT":
            mod |= MOD_SHIFT
        elif tok == "ALT":
            mod |= MOD_ALT
        else:
            key = tok
    if not key:
        return None
    return key, mod


def _key_to_vk(key: str) -> Optional[int]:
    k = key.strip().upper()
    if k in SPECIAL_VK:
        return SPECIAL_VK[k]
    if len(k) == 1 and ("A" <= k <= "Z" or "0" <= k <= "9"):
        return ord(k)
    return None


def client_to_physical_screen(
    hwnd: int,
    logical_x: float,
    logical_y: float,
    dpr: float = 1.0,
) -> tuple[int, int]:
    """Convert a Qt client-area logical point into physical Win32 screen pixels."""
    if sys.platform != "win32" or not hwnd:
        return round(logical_x * dpr), round(logical_y * dpr)
    user32 = ctypes.windll.user32
    pt = wintypes.POINT(round(logical_x * dpr), round(logical_y * dpr))
    if user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return round(logical_x * dpr), round(logical_y * dpr)


def get_physical_cursor_pos() -> Optional[tuple[int, int]]:
    """Return physical Win32 cursor coordinates ``(x, y)``."""
    if sys.platform != "win32":
        return None
    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def is_mouse_button_down() -> bool:
    """True when the physical left mouse button / pen tip is currently pressed."""
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)


def get_window_rect(hwnd: int) -> Optional[tuple[int, int, int, int]]:
    """Return physical Win32 ``(left, top, right, bottom)`` for ``hwnd``."""
    if sys.platform != "win32" or not hwnd:
        return None
    user32 = ctypes.windll.user32
    if not user32.IsWindow(wintypes.HWND(hwnd)) or user32.IsIconic(wintypes.HWND(hwnd)):
        return None
    rc = wintypes.RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rc)):
        return None
    if rc.right <= rc.left or rc.bottom <= rc.top:
        return None
    return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)


def is_foreground_window(hwnd: int) -> bool:
    """True if ``hwnd`` (or a child/owned popup of the same root) is the active foreground window."""
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    fg = user32.GetForegroundWindow()
    if not fg:
        return False
    if int(fg) == int(hwnd):
        return True
    root = user32.GetAncestor(wintypes.HWND(fg), GA_ROOT)
    return int(root or 0) == int(hwnd)


def is_point_on_window(hwnd: int, x: int, y: int) -> bool:
    """Return True when physical screen point ``(x, y)`` is visibly owned by ``hwnd`` (not covered)."""
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    hit = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    if not hit:
        return False
    if int(hit) == int(hwnd):
        return True
    root = user32.GetAncestor(hit, GA_ROOT)
    if int(root or 0) == int(hwnd):
        return True
    # Also accept owned floating palette tool windows belonging to the same process (e.g. undocked CSP Color Wheel)
    pid_hit = wintypes.DWORD()
    pid_target = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hit, ctypes.byref(pid_hit))
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid_target))
    return bool(pid_hit.value and pid_hit.value == pid_target.value)


def capture_screen_rect_rgb(left: int, top: int, width: int, height: int) -> Optional[np.ndarray]:
    """Capture physical screen rectangle ``(left, top, width, height)`` as an ``(H, W, 3)`` uint8 RGB array."""
    if sys.platform != "win32" or width <= 0 or height <= 0:
        return None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hdc_screen = user32.GetDC(0)
    if not hdc_screen:
        return None
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    if not hdc_mem:
        user32.ReleaseDC(0, hdc_screen)
        return None
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = int(width)
    bmi.bmiHeader.biHeight = -int(height)  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    if not hbmp or not bits.value:
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)
        return None
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        if not gdi32.BitBlt(hdc_mem, 0, 0, int(width), int(height), hdc_screen, int(left), int(top), SRCCOPY):
            return None
        buf = (ctypes.c_ubyte * (width * height * 4)).from_address(bits.value)
        bgra = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 4))
        # Convert BGRA -> contiguous RGB copy before GDI objects are freed
        return bgra[:, :, 2::-1].copy()
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)


def capture_virtual_screen() -> Optional[tuple[tuple[int, int, int, int], np.ndarray]]:
    """Capture the full physical virtual desktop ``((x0, y0, w, h), rgb_array)``."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    x0 = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    y0 = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    w = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    h = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    rgb = capture_screen_rect_rgb(x0, y0, w, h)
    if rgb is None:
        return None
    return (x0, y0, w, h), rgb


def read_screen_pixel(x: int, y: int) -> Optional[tuple[int, int, int]]:
    """Read the physical screen RGB pixel at ``(x, y)`` via Win32 GDI."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hdc = user32.GetDC(0)
    if not hdc:
        return None
    try:
        colorref = gdi32.GetPixel(hdc, int(x), int(y))
        if colorref == 0xFFFFFFFF:
            return None
        return colorref & 0xFF, (colorref >> 8) & 0xFF, (colorref >> 16) & 0xFF
    finally:
        user32.ReleaseDC(0, hdc)


def read_uniform_patch_rgb(
    x: int,
    y: int,
    radius: int = 3,
    max_spread: int = 3,
) -> Optional[tuple[int, int, int]]:
    """Read a ``(2*radius+1)^2`` patch around ``(x, y)`` and return ``(r, g, b)`` only if flat/uniform."""
    side = radius * 2 + 1
    patch = capture_screen_rect_rgb(int(x) - radius, int(y) - radius, side, side)
    if patch is None or patch.shape[:2] != (side, side):
        return None
    spread = int(np.max(patch.max(axis=(0, 1)).astype(np.int16) - patch.min(axis=(0, 1)).astype(np.int16)))
    if spread > max_spread:
        return None
    c = patch[radius, radius]
    return int(c[0]), int(c[1]), int(c[2])


# ---------------------------------------------------------------------------------------------
# CSP Foreground Swatch Anchor Calibration & Diff Detection (pure NumPy, unit-testable)
# ---------------------------------------------------------------------------------------------
def make_anchor_from_point(win_rect: tuple[int, int, int, int], px: int, py: int) -> dict:
    """Store physical point ``(px, py)`` relative to the nearest corner of ``win_rect``."""
    left, top, right, bottom = win_rect
    mid_x = (left + right) / 2.0
    mid_y = (top + bottom) / 2.0
    right_side = px >= mid_x
    bottom_side = py >= mid_y
    corner = ("b" if bottom_side else "t") + ("r" if right_side else "l")
    ref_x = right if right_side else left
    ref_y = bottom if bottom_side else top
    return {"corner": corner, "dx": int(px - ref_x), "dy": int(py - ref_y)}


def resolve_anchor_point(win_rect: tuple[int, int, int, int], anchor: dict) -> Optional[tuple[int, int]]:
    """Resolve an anchor dict back into physical screen coordinates ``(px, py)``."""
    if not isinstance(anchor, dict):
        return None
    corner = str(anchor.get("corner", ""))
    if corner not in ("tl", "tr", "bl", "br"):
        return None
    try:
        dx = int(anchor["dx"])
        dy = int(anchor["dy"])
    except (KeyError, TypeError, ValueError):
        return None
    left, top, right, bottom = win_rect
    ref_x = right if corner.endswith("r") else left
    ref_y = bottom if corner.startswith("b") else top
    px, py = ref_x + dx, ref_y + dy
    if not (left + 2 <= px <= right - 3 and top + 2 <= py <= bottom - 3):
        return None
    return px, py


def _box_erode_bool(mask: np.ndarray, k: int = 9) -> np.ndarray:
    """Fast pure-NumPy 2D ``k x k`` binary erosion (True where entire ``k x k`` window is True)."""
    h, w = mask.shape
    if h < k or w < k:
        return np.zeros_like(mask, dtype=bool)
    pad_h = np.zeros((h, w + 1), dtype=np.int32)
    pad_h[:, 1:] = np.cumsum(mask.astype(np.int32), axis=1)
    row_sum = pad_h[:, k:] - pad_h[:, :-k]  # (h, w - k + 1)

    pad_v = np.zeros((h + 1, w - k + 1), dtype=np.int32)
    pad_v[1:, :] = np.cumsum(row_sum, axis=0)
    box_sum = pad_v[k:, :] - pad_v[:-k, :]  # (h - k + 1, w - k + 1)

    out = np.zeros_like(mask, dtype=bool)
    r = k // 2
    out[r:r + box_sum.shape[0], r:r + box_sum.shape[1]] = (box_sum == k * k)
    return out


def _mask_excluded_rects(
    mask: np.ndarray,
    win_rect: tuple[int, int, int, int],
    exclude_rects: list[tuple[int, int, int, int]],
    margin: int = 8,
) -> None:
    left, top, _right, _bottom = win_rect
    h, w = mask.shape
    for ex_l, ex_t, ex_r, ex_b in exclude_rects:
        x0 = max(0, ex_l - margin - left)
        y0 = max(0, ex_t - margin - top)
        x1 = min(w, ex_r + margin - left)
        y1 = min(h, ex_b + margin - top)
        if x1 > x0 and y1 > y0:
            mask[y0:y1, x0:x1] = False


def locate_csp_swatch_from_diff(
    before_rgb: np.ndarray,
    after_rgb: np.ndarray,
    win_rect: tuple[int, int, int, int],
    target_rgb: tuple[int, int, int],
    exclude_rects: tuple[tuple[int, int, int, int], ...] = (),
) -> Optional[dict]:
    """Locate CSP's foreground color swatch by finding a solid uniform square that changed to ``target_rgb``."""
    if before_rgb is None or after_rgb is None or before_rgb.shape != after_rgb.shape:
        return None
    h, w, _ = after_rgb.shape
    if h < 20 or w < 20:
        return None

    tgt = np.asarray(target_rgb, dtype=np.int16)[None, None, :]
    after16 = after_rgb.astype(np.int16)
    before16 = before_rgb.astype(np.int16)

    match_target = np.max(np.abs(after16 - tgt), axis=2) <= 4
    changed = np.max(np.abs(after16 - before16), axis=2) >= 6
    cand = match_target & changed
    if exclude_rects:
        _mask_excluded_rects(cand, win_rect, list(exclude_rects))

    # Require a 9x9 completely solid matching-and-changed interior
    core = _box_erode_bool(cand, k=9)
    if not np.any(core):
        return None

    # Also verify local neighbor smoothness (rejects noisy dithered patterns)
    flat_h = np.max(np.abs(after16[:, 1:, :] - after16[:, :-1, :]), axis=2) <= 2
    flat_v = np.max(np.abs(after16[1:, :, :] - after16[:-1, :, :]), axis=2) <= 2
    flat = np.zeros((h, w), dtype=bool)
    flat[:-1, :-1] = flat_h[:-1, :] & flat_v[:, :-1]
    core &= _box_erode_bool(flat, k=9)
    if not np.any(core):
        return None

    ys, xs = np.nonzero(core)
    # Prefer candidates in CSP's left or right UI dock strips (within 380px of window left/right edge)
    # and with compact swatch dimensions rather than a huge flooded canvas fill.
    dock_margin = min(420, max(120, int(w * 0.30)))
    in_dock = (xs < dock_margin) | (xs > (w - dock_margin))
    if np.any(in_dock):
        ys, xs = ys[in_dock], xs[in_dock]

    # Group into coarse 32px spatial bins to isolate individual swatches (e.g. Toolbar swatch vs Color Wheel swatch)
    bins: dict[tuple[int, int], list[int]] = {}
    for idx in range(len(xs)):
        key = (int(xs[idx]) // 36, int(ys[idx]) // 36)
        bins.setdefault(key, []).append(idx)

    best_center: Optional[tuple[int, int]] = None
    best_score = -1e9
    for indices in bins.values():
        bx = xs[indices]
        by = ys[indices]
        span_x = int(bx.max() - bx.min()) + 9
        span_y = int(by.max() - by.min()) + 9
        # CSP's Main Color swatch is typically 14..64 px across; reject giant canvas rectangles > 96px
        if span_x > 96 or span_y > 96:
            continue
        aspect = max(span_x, span_y) / max(1.0, min(span_x, span_y))
        if aspect > 3.2:
            continue
        cx = int(np.median(bx))
        cy = int(np.median(by))
        edge_dist = min(cx, w - 1 - cx)
        # Prefer larger clean core count (up to ~28x28) near window left/right dock
        score = min(len(indices), 450) * 2.0 - edge_dist * 0.25 - abs(span_x - span_y) * 3.0
        if score > best_score:
            best_score = score
            best_center = (cx, cy)

    if best_center is None:
        return None
    left, top, _r, _b = win_rect
    return make_anchor_from_point(win_rect, left + best_center[0], top + best_center[1])


def locate_csp_swatch_passive_change(
    prev_rgb: np.ndarray,
    curr_rgb: np.ndarray,
    win_rect: tuple[int, int, int, int],
    exclude_rects: tuple[tuple[int, int, int, int], ...] = (),
) -> Optional[tuple[dict, tuple[int, int, int]]]:
    """Passively detect CSP's foreground color swatch when the artist changes color in CSP first."""
    if prev_rgb is None or curr_rgb is None or prev_rgb.shape != curr_rgb.shape:
        return None
    h, w, _ = curr_rgb.shape
    if h < 30 or w < 30:
        return None

    prev16 = prev_rgb.astype(np.int16)
    curr16 = curr_rgb.astype(np.int16)
    changed = np.max(np.abs(curr16 - prev16), axis=2) >= 10
    if exclude_rects:
        _mask_excluded_rects(changed, win_rect, list(exclude_rects))

    # Restrict passive scan to left/right dock strips so painting strokes on the central canvas never match
    dock_w = min(400, max(90, int(w * 0.26)))
    if w > dock_w * 2 + 40:
        changed[:, dock_w:w - dock_w] = False
    # Exclude top title/menubar (top 28px)
    changed[:min(28, h), :] = False

    if not np.any(changed):
        return None

    flat_curr = np.zeros((h, w), dtype=bool)
    flat_curr[:-1, :-1] = (
        (np.max(np.abs(curr16[:-1, 1:, :] - curr16[:-1, :-1, :]), axis=2) <= 1)
        & (np.max(np.abs(curr16[1:, :-1, :] - curr16[:-1, :-1, :]), axis=2) <= 1)
    )
    flat_prev = np.zeros((h, w), dtype=bool)
    flat_prev[:-1, :-1] = (
        (np.max(np.abs(prev16[:-1, 1:, :] - prev16[:-1, :-1, :]), axis=2) <= 1)
        & (np.max(np.abs(prev16[1:, :-1, :] - prev16[:-1, :-1, :]), axis=2) <= 1)
    )

    core = _box_erode_bool(changed & flat_curr & flat_prev, k=11)
    if not np.any(core):
        return None

    ys, xs = np.nonzero(core)
    bins: dict[tuple[int, int], list[int]] = {}
    for idx in range(len(xs)):
        key = (int(xs[idx]) // 36, int(ys[idx]) // 36)
        bins.setdefault(key, []).append(idx)

    best: Optional[tuple[int, int]] = None
    best_score = -1e9
    for indices in bins.values():
        if len(indices) < 9:
            continue
        bx, by = xs[indices], ys[indices]
        span_x = int(bx.max() - bx.min()) + 11
        span_y = int(by.max() - by.min()) + 11
        if span_x > 64 or span_y > 64 or span_x < 12 or span_y < 12:
            continue
        aspect = max(span_x, span_y) / max(1.0, min(span_x, span_y))
        if aspect > 2.2:
            continue
        cx, cy = int(np.median(bx)), int(np.median(by))
        edge_dist = min(cx, w - 1 - cx)
        score = min(len(indices), 350) * 2.0 - edge_dist * 0.35 - abs(span_x - span_y) * 4.0
        if score > best_score:
            best_score = score
            best = (cx, cy)

    if best is None:
        return None
    cx, cy = best
    c = curr_rgb[cy, cx]
    rgb = (int(c[0]), int(c[1]), int(c[2]))
    left, top, _r, _b = win_rect
    return make_anchor_from_point(win_rect, left + cx, top + cy), rgb


def locate_csp_sub_swatch_near_main(
    frame_rgb: np.ndarray,
    win_rect: tuple[int, int, int, int],
    main_anchor: dict,
    main_rgb: tuple[int, int, int],
    expected_sub_rgb: Optional[tuple[int, int, int]] = None,
) -> Optional[dict]:
    """Locate CSP's adjacent/overlapping Sub Color swatch within ``±76px`` of ``main_anchor``."""
    if frame_rgb is None or frame_rgb.ndim != 3 or frame_rgb.shape[2] != 3:
        return None
    main_pt = resolve_anchor_point(win_rect, main_anchor)
    if main_pt is None:
        return None
    left, top, _r, _b = win_rect
    mx, my = int(main_pt[0] - left), int(main_pt[1] - top)
    h, w = frame_rgb.shape[:2]
    if not (0 <= mx < w and 0 <= my < h):
        return None

    x0, x1 = max(0, mx - 76), min(w, mx + 77)
    y0, y1 = max(0, my - 76), min(h, my + 77)
    roi = frame_rgb[y0:y1, x0:x1]
    rh, rw = roi.shape[:2]
    if rh < 12 or rw < 12:
        return None

    roi16 = roi.astype(np.int16)
    flat = np.zeros((rh, rw), dtype=bool)
    flat[:-1, :-1] = (
        (np.max(np.abs(roi16[:-1, 1:, :] - roi16[:-1, :-1, :]), axis=2) <= 2)
        & (np.max(np.abs(roi16[1:, :-1, :] - roi16[:-1, :-1, :]), axis=2) <= 2)
    )

    main_arr = np.asarray(main_rgb, dtype=np.int16)[None, None, :]
    exp_arr = np.asarray(expected_sub_rgb, dtype=np.int16)[None, None, :] if expected_sub_rgb is not None else None
    matches_exp = (np.max(np.abs(roi16 - exp_arr), axis=2) <= 4) if exp_arr is not None else np.zeros((rh, rw), dtype=bool)
    matches_main = np.max(np.abs(roi16 - main_arr), axis=2) <= 3

    cmin = roi16.min(axis=2)
    cmax = roi16.max(axis=2)
    is_ui_gray = (cmin >= 28) & (cmax <= 82) & ((cmax - cmin) <= 3)

    valid = flat & (~matches_main | matches_exp) & (~is_ui_gray | matches_exp)
    lmx, lmy = mx - x0, my - y0
    valid[max(0, lmy - 8):min(rh, lmy + 9), max(0, lmx - 8):min(rw, lmx + 9)] = False

    core = _box_erode_bool(valid, k=7)
    if not np.any(core):
        return None

    ys, xs = np.nonzero(core)
    bins: dict[tuple[int, int], list[int]] = {}
    for idx in range(len(xs)):
        key = (int(xs[idx]) // 24, int(ys[idx]) // 24)
        bins.setdefault(key, []).append(idx)

    best_xy: Optional[tuple[int, int]] = None
    best_score = 1e9
    for indices in bins.values():
        if len(indices) < 6:
            continue
        bx, by = xs[indices], ys[indices]
        span_x = int(bx.max() - bx.min()) + 7
        span_y = int(by.max() - by.min()) + 7
        if max(span_x, span_y) < 10 or max(span_x, span_y) > 64:
            continue
        cx, cy = int(np.median(bx)), int(np.median(by))
        dist = max(abs(cx - lmx), abs(cy - lmy))
        if dist < 10 or dist > 76:
            continue
        color = roi16[cy, cx]
        score = float(dist) + abs(span_x - span_y) * 2.0
        if exp_arr is not None:
            ed = int(np.max(np.abs(color - exp_arr[0, 0])))
            score += ed * 3.0
            if ed <= 4:
                score -= 40.0
        if score < best_score:
            best_score = score
            best_xy = (x0 + cx, y0 + cy)

    if best_xy is None:
        return None
    return make_anchor_from_point(win_rect, left + best_xy[0], top + best_xy[1])


# ---------------------------------------------------------------------------------------------
# Window discovery & active eyedropper sync
# ---------------------------------------------------------------------------------------------
def _window_area(hwnd: int) -> int:
    if sys.platform != "win32" or not hwnd:
        return 0
    rc = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(int(hwnd)), ctypes.byref(rc)):
        return 0
    return max(0, int(rc.right - rc.left)) * max(0, int(rc.bottom - rc.top))


def _process_exe_basename(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    pid = wintypes.DWORD()
    if not user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid)) or not pid.value:
        return ""
    hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not hproc:
        return ""
    try:
        buf_len = wintypes.DWORD(4096)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if not kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len)):
            return ""
        return Path(buf.value).name.lower()
    finally:
        kernel32.CloseHandle(hproc)


def find_csp_window(exclude_hwnd: int = 0) -> Optional[int]:
    """Return the main top-level HWND of a running Clip Studio Paint process on Windows."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    process_matches: list[tuple[int, int]] = []
    title_matches: list[tuple[int, int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, _lparam):
        h_int = int(hwnd)
        if h_int == int(exclude_hwnd or 0) or not user32.IsWindowVisible(hwnd):
            return True
        if hasattr(user32, "IsIconic") and user32.IsIconic(hwnd):
            return True
        area = _window_area(h_int)
        if area <= 0:
            return True
        if _process_exe_basename(h_int) == "clipstudiopaint.exe":
            process_matches.append((area, h_int))
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if "CLIP STUDIO PAINT" in buf.value.upper():
                title_matches.append((area, h_int))
        return True

    user32.EnumWindows(enum_proc, 0)
    if process_matches:
        process_matches.sort(reverse=True)
        return process_matches[0][1]
    if title_matches:
        title_matches.sort(reverse=True)
        return title_matches[0][1]
    return None


def find_photoshop_window(exclude_hwnd: int = 0) -> Optional[int]:
    """Return the top-level HWND of a running Photoshop window on Windows."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, _lparam):
        if hwnd == exclude_hwnd or not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.upper()
        if "PHOTOSHOP" in title:
            found.append(int(hwnd))
            return False
        return True

    user32.EnumWindows(enum_proc, 0)
    return found[0] if found else None


def return_focus_to_csp(exclude_hwnd: int = 0) -> bool:
    """Bring the running CSP window to foreground without clicking."""
    if sys.platform != "win32":
        return False
    hwnd = find_csp_window(exclude_hwnd=exclude_hwnd)
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(user32.SetForegroundWindow(hwnd))


def _tap_shortcut(shortcut: tuple[str, int]) -> bool:
    if sys.platform != "win32" or not shortcut:
        return False
    vk = _key_to_vk(shortcut[0])
    if vk is None:
        return False
    user32 = ctypes.windll.user32
    mod = shortcut[1]
    mods_down = []
    if mod & MOD_CTRL:
        mods_down.append(VK_CONTROL)
    if mod & MOD_SHIFT:
        mods_down.append(VK_SHIFT)
    if mod & MOD_ALT:
        mods_down.append(VK_MENU)
    for m_vk in mods_down:
        user32.keybd_event(m_vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.012)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    for m_vk in reversed(mods_down):
        user32.keybd_event(m_vk, 0, KEYEVENTF_KEYUP, 0)
    return True


def send_shortcut_to_csp(shortcut: tuple[str, int] = ("X", 0), exclude_hwnd: int = 0) -> bool:
    """Activate running CSP and tap ``shortcut`` (e.g. ``('X', 0)`` to swap Main/Sub colors)."""
    if sys.platform != "win32":
        return False
    hwnd = find_csp_window(exclude_hwnd=exclude_hwnd)
    if not hwnd:
        return False
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.03)
    return _tap_shortcut(shortcut)


def sync_color_to_csp(
    swatch_x: int,
    swatch_y: int,
    shortcut: Optional[tuple[str, int]] = None,
    exclude_hwnd: int = 0,
    expected_rgb: Optional[tuple[int, int, int]] = None,
    freeze_seconds: float = 0.6,
    capture_anchor_out: Optional[dict] = None,
    target_slot: int = 0,
    swap_shortcut: Optional[tuple[str, int]] = None,
    expected_sub_rgb: Optional[tuple[int, int, int]] = None,
) -> tuple[bool, str]:
    """Trigger CSP's screen eyedropper shortcut and sample ``(swatch_x, swatch_y)``.

    When ``target_slot == 1`` (Sub Color), swaps CSP's active color via ``swap_shortcut`` (default ``X``),
    samples the Sub Color swatch, then swaps back so CSP's Main/Sub slots both stay in sync.
    """
    if sys.platform != "win32":
        return False, "当前系统不支持 Win32 联动（已复制 HEX）"

    hwnd = find_csp_window(exclude_hwnd=exclude_hwnd)
    if not hwnd:
        return False, "未检测到运行中的 CSP（已复制 HEX）"

    sc = shortcut or read_csp_screen_picker_shortcut()
    if not sc:
        return False, "未检测到 CSP「获得屏幕颜色」快捷键（已复制 HEX）"

    vk = _key_to_vk(sc[0])
    if vk is None:
        return False, f"不支持的快捷键 {format_shortcut(sc)}（已复制 HEX）"

    target_x, target_y = int(swatch_x), int(swatch_y)
    if expected_rgb is not None:
        got = read_screen_pixel(target_x, target_y)
        if got is not None and max(abs(a - b) for a, b in zip(got, expected_rgb)) > 6:
            for dy in (-12, -6, 6, 12):
                for dx in (-12, -6, 6, 12):
                    probe = read_screen_pixel(target_x + dx, target_y + dy)
                    if probe is not None and max(abs(a - b) for a, b in zip(probe, expected_rgb)) <= 4:
                        target_x += dx
                        target_y += dy
                        break
                else:
                    continue
                break

    before_rgb = None
    csp_rect = None
    excl = ()
    if capture_anchor_out is not None and expected_rgb is not None and int(target_slot) == 0:
        csp_rect = get_window_rect(hwnd)
        picker_rect = get_window_rect(exclude_hwnd) if exclude_hwnd else None
        excl = (picker_rect,) if picker_rect else ()
        if csp_rect is not None:
            l0, t0, r0, b0 = csp_rect
            before_rgb = capture_screen_rect_rgb(l0, t0, r0 - l0, b0 - t0)

    swap_sc = swap_shortcut or ("X", 0)
    if int(target_slot) == 1:
        if not send_shortcut_to_csp(swap_sc, exclude_hwnd=exclude_hwnd):
            return False, "无法切换到 CSP 副色槽位（已复制 HEX）"
        time.sleep(0.035)

    try:
        ok, msg = _sync_screen_picker(
            hwnd, target_x, target_y, shortcut=sc, expected_rgb=expected_rgb,
            freeze_seconds=freeze_seconds, restore_key=None, label="CSP" if int(target_slot) == 0 else "CSP 副色",
        )
    finally:
        if int(target_slot) == 1:
            time.sleep(0.025)
            send_shortcut_to_csp(swap_sc, exclude_hwnd=exclude_hwnd)

    if ok and before_rgb is not None and csp_rect is not None and expected_rgb is not None:
        if freeze_seconds < 0.05:
            time.sleep(0.03)
        l0, t0, r0, b0 = csp_rect
        after_rgb = capture_screen_rect_rgb(l0, t0, r0 - l0, b0 - t0)
        if after_rgb is not None:
            anchor = locate_csp_swatch_from_diff(before_rgb, after_rgb, csp_rect, expected_rgb, excl)
            if anchor is not None:
                capture_anchor_out["anchor"] = anchor
                capture_anchor_out["hwnd"] = hwnd
                exp_sub = expected_sub_rgb or capture_anchor_out.get("expected_sub_rgb")
                sub_anchor = locate_csp_sub_swatch_near_main(
                    after_rgb, csp_rect, anchor, expected_rgb, expected_sub_rgb=exp_sub
                )
                if sub_anchor is not None:
                    capture_anchor_out["sub_anchor"] = sub_anchor

    return ok, msg


def sync_color_to_photoshop(
    swatch_x: int,
    swatch_y: int,
    exclude_hwnd: int = 0,
    expected_rgb: Optional[tuple[int, int, int]] = None,
    freeze_seconds: float = 0.6,
) -> tuple[bool, str]:
    """Use Photoshop's ``I`` eyedropper and click the active color swatch."""
    if sys.platform != "win32":
        return False, "当前系统不支持 Win32 联动（已复制 HEX）"
    hwnd = find_photoshop_window(exclude_hwnd=exclude_hwnd)
    if not hwnd:
        return False, "未检测到运行中的 Photoshop（已复制 HEX）"
    return _sync_screen_picker(
        hwnd, int(swatch_x), int(swatch_y), shortcut=("I", 0), expected_rgb=expected_rgb,
        freeze_seconds=freeze_seconds, restore_key="B", label="Photoshop",
    )


def _sync_screen_picker(
    hwnd: int,
    target_x: int,
    target_y: int,
    *,
    shortcut: tuple[str, int],
    expected_rgb: Optional[tuple[int, int, int]],
    freeze_seconds: float,
    restore_key: Optional[str],
    label: str,
) -> tuple[bool, str]:
    user32 = ctypes.windll.user32
    vk = _key_to_vk(shortcut[0])
    if vk is None:
        return False, f"不支持的快捷键 {format_shortcut(shortcut)}（已复制 HEX）"

    orig_pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(orig_pt))
    old_clip = wintypes.RECT()
    had_clip = bool(user32.GetClipCursor(ctypes.byref(old_clip)))

    user32.ReleaseCapture()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE

    user32.SetForegroundWindow(hwnd)
    time.sleep(0.03)

    mod = shortcut[1]
    mods_down = []
    if mod & MOD_CTRL:
        mods_down.append(VK_CONTROL)
    if mod & MOD_SHIFT:
        mods_down.append(VK_SHIFT)
    if mod & MOD_ALT:
        mods_down.append(VK_MENU)

    for m_vk in mods_down:
        user32.keybd_event(m_vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.012)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    for m_vk in reversed(mods_down):
        user32.keybd_event(m_vk, 0, KEYEVENTF_KEYUP, 0)

    try:
        time.sleep(0.045)
        user32.SetCursorPos(target_x, target_y)
        freeze_seconds = max(0.0, min(3.0, float(freeze_seconds)))
        if freeze_seconds:
            lock = wintypes.RECT(target_x, target_y, target_x + 1, target_y + 1)
            user32.ClipCursor(ctypes.byref(lock))
        time.sleep(0.015)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.012)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(freeze_seconds)
        if restore_key:
            restore_vk = _key_to_vk(restore_key)
            if restore_vk is not None:
                user32.keybd_event(restore_vk, 0, 0, 0)
                user32.keybd_event(restore_vk, 0, KEYEVENTF_KEYUP, 0)
    finally:
        if had_clip:
            user32.ClipCursor(ctypes.byref(old_clip))
        else:
            user32.ClipCursor(None)
        user32.SetCursorPos(orig_pt.x, orig_pt.y)
    return True, f"已同步到 {label}（冻结 {freeze_seconds:.1f} 秒）"
