"""Plugin interfaces: format codecs (files) and app adapters (installed software)."""
from __future__ import annotations

import importlib
import logging
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from functools import partial, wraps
from pathlib import Path
from typing import Callable, Optional

from .model import Brush, BrushRef

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------------------------
# File formats
# ---------------------------------------------------------------------------------------------
@dataclass
class Fix:
    """An automatic repair for a file that a target app refuses to import."""

    title: str  # short, shown on a button
    description: str
    apply: Callable[[Path, Path], list[Path]]  # (src, out_dir) -> produced files


@dataclass
class FileInfo:
    path: Path
    format_id: str
    format_name: str
    version: str = ""
    brush_count: int = -1
    details: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)


class FormatCodec(ABC):
    id: str = ""
    name: str = ""  # user facing, e.g. "Photoshop 笔刷 (.abr)"
    extensions: tuple[str, ...] = ()
    can_read: bool = True
    can_write: bool = False

    @abstractmethod
    def sniff(self, path: Path) -> Optional[FileInfo]:
        """Return FileInfo when ``path`` is this format (cheap: header only), else None."""

    def list_refs(self, path: Path) -> list[BrushRef]:
        """List brushes inside a file. Default implementation decodes everything."""
        brushes = self.read(path)
        return [BrushRef(name=b.name, key=str(i), group=b.group, loader=(lambda b=b: b),
                         thumbnail=(lambda b=b: b.preview or b.main_tip())) for i, b in enumerate(brushes)]

    @abstractmethod
    def read(self, path: Path) -> list[Brush]:
        ...

    def write(self, brushes: list[Brush], out_path: Path, **options) -> list[Path]:
        """Write brushes; ``out_path`` is a file path with this codec's first extension."""
        raise NotImplementedError(f"{self.id} cannot be written")

    def compatibility(self, info: FileInfo, app_id: str, app_version: str) -> Optional[str]:
        """Return a problem description if ``app_id``/``app_version`` cannot import this file."""
        return None


# ---------------------------------------------------------------------------------------------
# Installed applications
# ---------------------------------------------------------------------------------------------
@dataclass
class AppInstall:
    app_id: str
    name: str  # e.g. "Adobe Photoshop 2021"
    version: str
    exe: Optional[Path] = None
    data_dir: Optional[Path] = None  # where the app keeps user brushes
    running: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}".strip()


@dataclass
class InstallResult:
    ok: bool
    message: str  # user facing, Chinese
    files: list[Path] = field(default_factory=list)  # produced files (for manual import fallback)
    needs_app_closed: bool = False
    backup: Optional[Path] = None


class AppAdapter(ABC):
    id: str = ""
    name: str = ""
    native_format: str = ""  # codec id the app imports best
    import_formats: tuple[str, ...] = ()  # codec ids the app can import itself
    desktop: bool = True  # False for Procreate (iPad only)

    @abstractmethod
    def detect(self) -> list[AppInstall]:
        ...

    def list_brushes(self, inst: AppInstall) -> list[BrushRef]:
        return []

    def install(self, inst: AppInstall, brushes: list[Brush], **options) -> InstallResult:
        raise NotImplementedError

    def install_files(self, inst: AppInstall, files: list[Path]) -> InstallResult:
        """Install already-encoded native files (lossless path)."""
        raise NotImplementedError

    def is_running(self, inst: AppInstall) -> bool:
        from .system import process_running

        return bool(inst.exe) and process_running(inst.exe)


# ---------------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------------
_CODECS: dict[str, FormatCodec] = {}
_APPS: dict[str, AppAdapter] = {}
_loaded = False
_builtins_loaded = False
_registry_lock = threading.RLock()

PLUGIN_MODULES = [
    "brush_bridge.formats.brushpkg",
    "brush_bridge.formats.abr",
    "brush_bridge.formats.procreate",
    "brush_bridge.formats.huashijie",
    "brush_bridge.formats.csp",
    "brush_bridge.formats.udongman",
    "brush_bridge.formats.sai2",
    "brush_bridge.formats.krita",
    "brush_bridge.formats.gimp",
    "brush_bridge.formats.mypaint",
    "brush_bridge.formats.images",
    "brush_bridge.apps.photoshop",
    "brush_bridge.apps.csp",
    "brush_bridge.apps.sai2",
    "brush_bridge.apps.krita",
    "brush_bridge.apps.gimp",
    "brush_bridge.apps.mypaint",
    "brush_bridge.apps.procreate",
    "brush_bridge.apps.huashijie",
]


def _read_preserved(read, path):
    from .storage import seal_source
    cache: dict[str, bytes | None] = {}
    return [seal_source(b, snapshot_cache=cache) for b in read(path)]


def _write_preserved(write, brushes, out_path, **options):
    from .storage import fingerprint, prepare_export
    prepared = [prepare_export(b) if b.source.fingerprint and b.source.fingerprint != fingerprint(b) else b
                for b in brushes]
    return write(prepared, out_path, **options)


def register_codec(cls):
    original_read = cls.read

    @wraps(original_read)
    def read_preserved(self, path):
        return _read_preserved(partial(original_read, self), path)

    read_preserved._source_preserved = True
    cls.read = read_preserved
    if cls.can_write and cls.id != "brushpkg":
        original_write = cls.write

        @wraps(original_write)
        def write_preserved(self, brushes, out_path, **options):
            return _write_preserved(partial(original_write, self), brushes, out_path, **options)

        write_preserved._source_preserved = True
        cls.write = write_preserved
    register_codec_instance(cls(), replace=True)
    return cls


def register_app(cls):
    register_app_instance(cls(), replace=True)
    return cls


def register_codec_instance(inst: FormatCodec, *, replace: bool = False) -> None:
    with _registry_lock:
        if not inst.id:
            raise ValueError("格式编解码器缺少 ID")
        if not replace and inst.id in _CODECS:
            raise ValueError(f"格式编解码器已存在：{inst.id}")
        if not getattr(inst.read, "_source_preserved", False):
            inst.read = wraps(inst.read)(partial(_read_preserved, inst.read))
            inst.read._source_preserved = True
        if inst.can_write and inst.id != "brushpkg" and not getattr(inst.write, "_source_preserved", False):
            inst.write = wraps(inst.write)(partial(_write_preserved, inst.write))
            inst.write._source_preserved = True
        _CODECS[inst.id] = inst


def unregister_codec(codec_id: str) -> None:
    with _registry_lock:
        _CODECS.pop(codec_id, None)


def _unregister_codec_instance(codec_id: str, inst: FormatCodec) -> None:
    with _registry_lock:
        if _CODECS.get(codec_id) is inst:
            unregister_codec(codec_id)


def register_app_instance(inst: AppAdapter, *, replace: bool = False) -> None:
    with _registry_lock:
        if not inst.id:
            raise ValueError("绘画软件适配器缺少 ID")
        if not replace and inst.id in _APPS:
            raise ValueError(f"绘画软件适配器已存在：{inst.id}")
        _APPS[inst.id] = inst


def unregister_app(app_id: str) -> None:
    with _registry_lock:
        _APPS.pop(app_id, None)


def _unregister_app_instance(app_id: str, inst: AppAdapter) -> None:
    with _registry_lock:
        if _APPS.get(app_id) is inst:
            unregister_app(app_id)


def _load_builtin_plugins() -> None:
    global _builtins_loaded
    with _registry_lock:
        if _builtins_loaded:
            return
        _builtins_loaded = True
        for mod in PLUGIN_MODULES:
            try:
                importlib.import_module(mod)
            except ModuleNotFoundError as exc:
                if exc.name != mod:
                    log.exception("plugin %s failed", mod)
            except Exception:
                log.exception("plugin %s failed", mod)


def load_plugins() -> None:
    global _loaded
    if _loaded:
        return
    with _registry_lock:
        if _loaded:
            return
        _loaded = True
        _load_builtin_plugins()

    from .patches import load_patches, safe_mode_enabled

    if not safe_mode_enabled():
        load_patches()


def codecs() -> list[FormatCodec]:
    load_plugins()
    return list(_CODECS.values())


def codec(cid: str) -> FormatCodec:
    load_plugins()
    return _CODECS[cid]


def apps() -> list[AppAdapter]:
    load_plugins()
    return list(_APPS.values())


def app(aid: str) -> AppAdapter:
    load_plugins()
    return _APPS[aid]


def sniff(path: Path) -> Optional[FileInfo]:
    path = Path(path)
    ordered = sorted(codecs(), key=lambda c: path.suffix.lower() not in c.extensions)
    for c in ordered:
        try:
            info = c.sniff(path)
        except Exception:
            log.exception("sniff %s with %s", path, c.id)
            continue
        if info:
            return info
    return None
