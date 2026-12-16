"""Windows/system helpers: installed-program lookup, process checks, backups."""
from __future__ import annotations

import csv
import ntpath
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

IS_WINDOWS = sys.platform == "win32"


@dataclass
class InstalledProgram:
    name: str
    version: str
    location: Optional[Path]


def installed_programs() -> list[InstalledProgram]:
    """Read the Windows "Programs and Features" uninstall registry keys."""
    if not IS_WINDOWS:
        return []
    import winreg

    out: list[InstalledProgram] = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, key in roots:
        try:
            k = winreg.OpenKey(hive, key)
        except OSError:
            continue
        with k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                try:
                    sub = winreg.OpenKey(k, winreg.EnumKey(k, i))
                except OSError:
                    continue
                with sub:
                    def val(n):
                        try:
                            return winreg.QueryValueEx(sub, n)[0]
                        except OSError:
                            return ""

                    name = val("DisplayName")
                    if not name:
                        continue
                    loc = val("InstallLocation") or ""
                    if not loc:
                        icon = str(val("DisplayIcon") or "").split(",")[0].strip('"')
                        loc = str(Path(icon).parent) if icon else ""
                    out.append(InstalledProgram(str(name), str(val("DisplayVersion") or ""),
                                                Path(loc) if loc else None))
    return out


def find_programs(pattern: str) -> list[InstalledProgram]:
    rx = re.compile(pattern, re.I)
    seen, res = set(), []
    for p in installed_programs():
        if rx.search(p.name) and (p.name, p.version) not in seen:
            seen.add((p.name, p.version))
            res.append(p)
    return res


def file_version(exe: Path) -> str:
    """Product version of a Windows executable ('' if unavailable)."""
    if not IS_WINDOWS or not exe or not Path(exe).exists():
        return ""
    import ctypes
    from ctypes import wintypes

    ver = ctypes.windll.version
    size = ver.GetFileVersionInfoSizeW(str(exe), None)
    if not size:
        return ""
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(str(exe), 0, size, buf):
        return ""
    p = ctypes.c_void_p()
    n = wintypes.UINT()
    if not ver.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(n)):
        return ""

    class VS_FIXEDFILEINFO(ctypes.Structure):
        _fields_ = [(f, wintypes.DWORD) for f in (
            "sig", "struc", "fvMS", "fvLS", "pvMS", "pvLS", "mask", "flags", "os", "type", "sub", "dMS", "dLS")]

    fi = ctypes.cast(p, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
    return f"{fi.pvMS >> 16}.{fi.pvMS & 0xFFFF}.{fi.pvLS >> 16}"


def _snapshot_process_names() -> list[str]:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel32.CreateToolhelp32Snapshot
    snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    snapshot.restype = wintypes.HANDLE
    first = kernel32.Process32FirstW
    advance = kernel32.Process32NextW
    first.argtypes = advance.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    first.restype = advance.restype = wintypes.BOOL
    close = kernel32.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    TH32CS_SNAPPROCESS = 0x00000002
    ERROR_NO_MORE_FILES = 18
    handle = snapshot(TH32CS_SNAPPROCESS, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        names = []
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        found = first(handle, ctypes.byref(entry))
        while found:
            names.append(entry.szExeFile.lower())
            found = advance(handle, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error != ERROR_NO_MORE_FILES:
            raise ctypes.WinError(error)
        return names
    finally:
        close(handle)


def _process_names() -> list[str]:
    if not IS_WINDOWS:
        return []
    try:
        return _snapshot_process_names()
    except (AttributeError, OSError):
        pass
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace",
            check=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        return [row[0].lower() for row in csv.reader(out.stdout.splitlines()) if len(row) >= 2]
    except (OSError, subprocess.SubprocessError, csv.Error):
        return []


def _process_paths() -> list[str]:
    """Compatibility helper that now returns executable basenames."""
    return _process_names()


def process_running(exe: Path | str) -> bool:
    return ntpath.basename(str(exe)).lower() in _process_names()


def backup(path: Path, keep: int = 10) -> Path:
    """Copy ``path`` into a sibling ``brush-bridge-backups`` folder; return the backup path."""
    path = Path(path)
    bdir = path.parent / "brush-bridge-backups"
    bdir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = bdir / f"{path.stem}.{stamp}{path.suffix}"
    index = 2
    while dst.exists():
        dst = bdir / f"{path.stem}.{stamp}-{index}{path.suffix}"
        index += 1
    if path.is_dir():
        shutil.copytree(path, dst)
    else:
        shutil.copy2(path, dst)
    def backup_order(p: Path) -> tuple[str, int]:
        timestamp = p.stem[len(path.stem) + 1:]
        suffix = timestamp[16:]
        return timestamp[:15], int(suffix) if suffix.isascii() and suffix.isdigit() else 1

    olds = sorted(bdir.glob(f"{path.stem}.*{path.suffix}"), key=backup_order)
    for old in olds[:-keep]:
        try:
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        except OSError:
            pass
    return dst


_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def safe_filename(name: str, fallback: str = "brush") -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", str(name or "")).strip(" .")
    s = s[:120].strip(" .")
    if not s:
        return fallback
    if s.split(".", 1)[0].strip().upper() in _WIN_RESERVED_NAMES:
        s = f"_{s}"
    return s


def safe_output_path(path: Path, *, known_suffixes: Iterable[str] = (), fallback: str = "brush") -> Path:
    """Sanitize the final filename/folder component of an export path for Windows safety."""
    p = Path(path)
    name = p.name
    if not name:
        return p
    suffix = p.suffix
    allowed = {e.lower() for e in known_suffixes if e}
    if (
        len(suffix) > 1
        and (not allowed or suffix.lower() in allowed)
        and suffix.rstrip(" .") == suffix
        and not re.search(r'[\\/:*?"<>|\x00-\x1f\x7f]', suffix)
    ):
        stem = name[:-len(suffix)]
        return p.with_name(f"{safe_filename(stem, fallback)}{suffix}")
    return p.with_name(safe_filename(name, fallback))


def unique_path(path: Path) -> Path:
    path = Path(path)
    if not path.exists():
        return path
    i = 2
    while True:
        p = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not p.exists():
            return p
        i += 1


def documents_dir() -> Path:
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value.strip():
            return Path(buf.value)
    return Path.home() / "Documents"


def appdata() -> Path:
    return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))


def _is_writable_dir(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir():
            return False
        with tempfile.NamedTemporaryFile(dir=directory) as probe:
            probe.write(b"1")
        return True
    except OSError:
        return False


def export_dir(sub: str = "") -> Path:
    """Prefer Documents, but allow for redirected or write-protected folders."""
    override = os.environ.get("BRUSH_BRIDGE_EXPORT_DIR")
    candidates = [lambda: Path(override)] if override else []
    candidates.extend([
        lambda: documents_dir() / "BrushBridge",
        lambda: Path.home() / "Documents" / "BrushBridge",
        lambda: Path.home() / "Desktop" / "BrushBridge",
        lambda: Path.home() / "Downloads" / "BrushBridge",
    ])
    if getattr(sys, "frozen", False):
        candidates.append(lambda: Path(sys.executable).resolve().parent / "BrushBridge输出")
    candidates.append(lambda: Path(tempfile.gettempdir()) / "BrushBridge")
    seen = set()
    for candidate in candidates:
        try:
            base = candidate()
        except OSError:
            continue
        if base in seen:
            continue
        seen.add(base)
        directory = base / safe_filename(sub) if sub else base
        if _is_writable_dir(directory):
            return directory
    return Path(tempfile.gettempdir())


def first_existing(paths: Iterable[Path]) -> Optional[Path]:
    for p in paths:
        if p and Path(p).exists():
            return Path(p)
    return None


def open_in_explorer(path: Path) -> None:
    if IS_WINDOWS:
        subprocess.Popen(["explorer", "/select,", str(path)])
