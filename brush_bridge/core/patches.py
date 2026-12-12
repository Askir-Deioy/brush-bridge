"""Brush Bridge API v1 for external, in-process patches and native app bridges."""
from __future__ import annotations

import atexit
import copy
import hashlib
import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import socket
import socketserver
import stat
import sys
import tempfile
import threading
import zipfile
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path, PureWindowsPath
from types import ModuleType
from typing import Any, BinaryIO, Callable, Iterator, Optional, TypeVar

from .. import __version__
from . import plugin
from .model import Brush
from .updater import is_newer_version, parse_version

PATCH_API_VERSION = "1"
MAX_PATCH_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_RPC_BYTES = 1024 * 1024
_PATCH_ID = re.compile(r"[a-z0-9][a-z0-9._-]{1,63}")
_INVALID_PATH_CHARS = re.compile(r'[\\:*?"<>|\x00-\x1f\x7f]')
_STAGES = ("post_read", "pre_export")
_safe_mode = False
log = logging.getLogger(__name__)

IpcHandler = Callable[[dict[str, Any] | list[Any]], Any]
_Item = TypeVar("_Item")


def _validate_id(patch_id: str) -> None:
    if not _PATCH_ID.fullmatch(patch_id):
        raise ValueError(f"补丁 ID 无效：{patch_id!r}")


def _relative_path(name: str) -> Path:
    parts = name.split("/")
    if any(part in ("", ".", "..") or part.endswith((" ", "."))
           or _INVALID_PATH_CHARS.search(part) or PureWindowsPath(part).is_reserved()
           for part in parts):
        raise ValueError(f"补丁路径无效：{name!r}")
    return Path(*parts)


@dataclass(frozen=True)
class PatchManifest:
    id: str
    name: str
    version: str
    api_version: str
    entry: str
    min_app_version: str = ""
    author: str = ""
    license: str = ""
    description: str = ""
    target_apps: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    homepage: str = ""
    permissions: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Any) -> PatchManifest:
        if not isinstance(data, dict):
            raise ValueError("patch.json 必须是 JSON 对象")
        required = ("id", "name", "version", "api_version", "entry")
        strings = ("min_app_version", "author", "license", "description", "homepage")
        arrays = ("target_apps", "capabilities", "permissions")
        values: dict[str, Any] = {}
        for key in (*required, *strings):
            value = data.get(key, "")
            if not isinstance(value, str) or (key in required and not value.strip()):
                raise ValueError(f"patch.json 的 {key} 必须是有效的字符串")
            values[key] = value
        for key in arrays:
            value = data.get(key, [])
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ValueError(f"patch.json 的 {key} 必须是字符串数组")
            values[key] = tuple(value)
        manifest = cls(**values)
        _validate_id(manifest.id)
        if _relative_path(manifest.entry).suffix.lower() != ".py":
            raise ValueError("补丁入口必须是 .py 文件")
        if manifest.min_app_version and not parse_version(manifest.min_app_version):
            raise ValueError("min_app_version 必须以数字版本开头")
        if manifest.api_version != PATCH_API_VERSION:
            raise PatchCompatibilityError(manifest, f"补丁 API {manifest.api_version} 不兼容，主程序支持 API {PATCH_API_VERSION}")
        if is_newer_version(manifest.min_app_version, __version__):
            raise PatchCompatibilityError(manifest, f"补丁需要 Brush Bridge {manifest.min_app_version} 或更高版本")
        return manifest


class PatchCompatibilityError(ValueError):
    def __init__(self, manifest: PatchManifest, message: str) -> None:
        super().__init__(message)
        self.manifest = manifest


@dataclass
class PatchRecord:
    manifest: PatchManifest
    root: Path
    source_kind: str
    enabled: bool = True
    loaded: bool = False
    status: str = "discovered"
    error: str = ""
    sha256: str = ""
    registered_items: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class BridgeStatus:
    installed: bool
    active: bool
    target_app_running: bool = False
    install_path: Optional[Path] = None
    summary: str = ""
    details: dict[str, str] = field(default_factory=dict)


@dataclass
class BridgeActionResult:
    ok: bool
    message: str
    paths: list[Path] = field(default_factory=list)
    backup: Optional[Path] = None
    needs_app_restart: bool = False


class AppBridge(ABC):
    id: str
    app_id: str
    name: str
    description: str
    bridge_kind: str
    version: str = "1.0.0"
    patch_id: str = ""

    @abstractmethod
    def detect_status(self, ctx: PatchContext) -> BridgeStatus:
        ...

    @abstractmethod
    def deploy(self, ctx: PatchContext, **options: Any) -> BridgeActionResult:
        ...

    @abstractmethod
    def undeploy(self, ctx: PatchContext) -> BridgeActionResult:
        ...

    def start_bridge(self, ctx: PatchContext) -> BridgeActionResult:
        return BridgeActionResult(True, "此桥接无需启动服务")

    def stop_bridge(self, ctx: PatchContext) -> BridgeActionResult:
        return BridgeActionResult(True, "此桥接无需停止服务")

    def configure_widget(self, parent: Any) -> Any:
        return None


@dataclass(frozen=True)
class BrushTransform:
    id: str
    patch_id: str
    name: str
    description: str
    stage: str
    targets: Optional[tuple[str, ...]]
    fn: Callable[[Brush, dict[str, Any]], Optional[Brush]]


@dataclass(frozen=True)
class UiCardSpec:
    id: str
    name: str
    description: str
    factory: Callable[[Any], Any]
    patch_id: str = ""


@dataclass(frozen=True)
class UiTabSpec(UiCardSpec):
    pass


@dataclass(frozen=True)
class ColorBridgeSpec(UiCardSpec):
    app_id: str = ""


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(file.name)
    try:
        with file:
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} 必须是 JSON 对象")
    return data


class _RpcHandler(socketserver.StreamRequestHandler):
    timeout = 5
    server: _RpcTcpServer

    def handle(self) -> None:
        try:
            while not self.server.stopping.is_set():
                line = self.rfile.readline(MAX_RPC_BYTES + 1)
                if not line or len(line) > MAX_RPC_BYTES or not line.endswith(b"\n"):
                    return
                self.wfile.write(self.server.dispatch(line))
        except OSError:
            pass  # Peer disconnected or timed out.


class _RpcTcpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, dispatch: Callable[[bytes], bytes]) -> None:
        self.dispatch = dispatch
        self.stopping = threading.Event()
        self.connections: set[socket.socket] = set()
        self.connections_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _RpcHandler)

    def process_request(self, request: socket.socket, client_address: Any) -> None:
        with self.connections_lock:
            self.connections.add(request)
        if self.stopping.is_set():
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            with self.connections_lock:
                self.connections.discard(request)
            raise

    def shutdown_request(self, request: socket.socket) -> None:
        with self.connections_lock:
            self.connections.discard(request)
        super().shutdown_request(request)

    def disconnect_clients(self) -> None:
        self.stopping.set()
        with self.connections_lock:
            for connection in self.connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class LocalIpcServer:
    """Loopback-only JSON-RPC transport with a session bearer token."""

    def __init__(self, runtime_dir: Path, handlers: dict[str, IpcHandler]) -> None:
        self.descriptor_path = runtime_dir / "bridge.json"
        self._handlers = handlers
        self._server: _RpcTcpServer | None = None
        self._thread: threading.Thread | None = None
        self._token = ""

    def _dispatch(self, line: bytes) -> bytes:
        request_id: Any = None

        def error(code: int, message: str) -> bytes:
            return response(error={"code": code, "message": message})

        def response(**payload: Any) -> bytes:
            return (json.dumps({"jsonrpc": "2.0", "id": request_id, **payload},
                               allow_nan=False) + "\n").encode("utf-8")

        try:
            request = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            return error(-32700, "JSON 解析失败")
        if not isinstance(request, dict):
            return error(-32600, "请求必须是 JSON 对象")
        raw_id = request.get("id")
        if isinstance(raw_id, str) or type(raw_id) is int:
            request_id = raw_id
        method = request.get("method")
        if request.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return error(-32600, "需要 JSON-RPC 2.0 请求和方法名")
        token = request.get("token")
        if not isinstance(token, str) or not secrets.compare_digest(token.encode("utf-8", "surrogatepass"),
                                                                      self._token.encode("ascii")):
            return error(-32001, "无效的桥接令牌")
        handler = self._handlers.get(method)
        if handler is None:
            return error(-32601, "未注册的桥接方法")
        params = request.get("params", {})
        if not isinstance(params, (dict, list)):
            return error(-32602, "params 必须是对象或数组")
        try:
            return response(result=handler(params))
        except (Exception, SystemExit):
            log.exception("桥接方法执行失败：%s", method)
            return error(-32603, "桥接方法执行失败")

    def start(self) -> bool:
        if self._server is not None:
            return True
        if not self._handlers:
            return False
        self._token = secrets.token_hex(24)
        server = _RpcTcpServer(self._dispatch)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                  name="BrushBridge IPC", daemon=True)
        self._server = server
        try:
            thread.start()
            self._thread = thread
            self.refresh()
        except Exception:
            self.stop()
            raise
        atexit.register(self.stop)
        return True

    def refresh(self) -> None:
        if self._server is not None:
            host, port = self._server.server_address
            _write_json(self.descriptor_path, {
                "pid": os.getpid(), "host": host, "port": port, "token": self._token,
                "api_version": PATCH_API_VERSION, "methods": sorted(self._handlers.copy()),
            })

    def set_handlers(self, handlers: dict[str, IpcHandler]) -> None:
        self._handlers = handlers.copy()
        if self._handlers:
            self.refresh()
        else:
            self.stop()

    def stop(self) -> None:
        server = self._server
        if server is None:
            return
        atexit.unregister(self.stop)
        self._server = None
        try:
            server.disconnect_clients()
            if self._thread is not None:
                server.shutdown()
                self._thread.join()
        finally:
            self._thread = None
            server.server_close()
            try:
                self.descriptor_path.unlink(missing_ok=True)
            except OSError:
                log.exception("无法移除桥接描述文件：%s", self.descriptor_path)


def default_user_patches_dir() -> Path:
    if override := os.environ.get("BRUSH_BRIDGE_PATCH_HOME"):
        return Path(override).expanduser()
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return local / "BrushBridge" / "patches"
    return Path.home() / ".local" / "share" / "brush-bridge" / "patches"


def portable_patches_dir() -> Path:
    root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    return root / "patches"


def patch_search_dirs() -> list[tuple[str, Path]]:
    dirs = [("env", Path(value).expanduser()) for value in
            os.environ.get("BRUSH_BRIDGE_PATCH_DIR", "").split(os.pathsep) if value.strip()]
    return [*dirs, ("portable", portable_patches_dir()), ("user", default_user_patches_dir())]


def safe_mode_enabled() -> bool:
    return _safe_mode or os.environ.get("BRUSH_BRIDGE_SAFE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}


def set_safe_mode(enabled: bool) -> None:
    global _safe_mode
    _safe_mode = enabled
    if enabled and _manager is not None:
        _manager.unload_all_patches()


def _manifest_from_stream(stream: BinaryIO) -> PatchManifest:
    raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("patch.json 超过 1 MiB")
    return PatchManifest.from_dict(json.loads(raw.decode("utf-8-sig")))


def _is_link(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _entry_path(root: Path, relative: Path) -> Path:
    path = root
    for part in relative.parts:
        path = path / part
        if _is_link(path):
            raise ValueError(f"补丁入口不接受符号链接或重解析点：{path}")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"找不到补丁入口文件：{relative}")
    return path


def _read_manifest(root: Path) -> PatchManifest:
    with _entry_path(root, Path("patch.json")).open("rb") as stream:
        manifest = _manifest_from_stream(stream)
    _entry_path(root, _relative_path(manifest.entry))
    return manifest


def _copy_patch_directory(src: Path, dest: Path) -> PatchManifest:
    if _is_link(src):
        raise ValueError(f"补丁目录不接受符号链接或重解析点：{src}")
    manifest = _read_manifest(src)

    def copy_tree(source: Path, target: Path) -> None:
        target.mkdir()
        for path in source.iterdir():
            if _is_link(path):
                raise ValueError(f"补丁内容不接受符号链接或重解析点：{path}")
            child = target / _relative_path(path.name)
            if path.is_dir():
                if path.name != "__pycache__":
                    copy_tree(path, child)
            elif path.is_file():
                shutil.copyfile(path, child)
            else:
                raise ValueError(f"补丁包含非常规文件：{path}")

    if dest.resolve().is_relative_to(src.resolve()):
        raise ValueError("安装位置不能位于来源补丁目录内")
    copy_tree(src, dest)
    if _read_manifest(dest) != manifest:
        raise ValueError("复制过程中补丁清单发生变化")
    return manifest


def _extract_patch(src: Path, dest: Path) -> tuple[PatchManifest, str]:
    if src.suffix.lower() not in {".bbpatch", ".zip"}:
        raise ValueError("请选择补丁目录、.bbpatch 或 .zip 文件")
    with src.open("rb") as stream, zipfile.ZipFile(stream) as archive:
        members: dict[Path, zipfile.ZipInfo] = {}
        names: set[str] = set()
        size = 0
        for member in archive.infolist():
            name = member.orig_filename
            path = _relative_path(name[:-1] if member.is_dir() else name)
            key = path.as_posix().casefold()
            mode = stat.S_IFMT(member.external_attr >> 16)
            if mode not in {0, stat.S_IFREG, stat.S_IFDIR}:
                raise ValueError(f"补丁压缩包包含链接或非常规文件：{name}")
            if key in names:
                raise ValueError(f"补丁压缩包包含重复路径：{name}")
            size += member.file_size
            if size > MAX_PATCH_BYTES:
                raise ValueError("补丁压缩包解压大小超过 256 MiB")
            names.add(key)
            members[path] = member
        manifest_member = members.get(Path("patch.json"))
        if manifest_member is None or manifest_member.is_dir():
            raise ValueError("补丁压缩包根目录缺少 patch.json")
        with archive.open(manifest_member) as file:
            manifest = _manifest_from_stream(file)
        entry = members.get(_relative_path(manifest.entry))
        if entry is None or entry.is_dir():
            raise ValueError(f"补丁压缩包缺少入口文件：{manifest.entry}")
        dest.mkdir()
        for path, member in members.items():
            output = dest / path
            if member.is_dir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as file, output.open("xb") as target:
                    shutil.copyfileobj(file, target)
        stream.seek(0)
        return manifest, hashlib.file_digest(stream, "sha256").hexdigest()


class PatchContext:
    """Registration and persistent storage for a single patch."""

    host_version = __version__
    api_version = PATCH_API_VERSION

    def __init__(self, manager: PatchManager, record: PatchRecord) -> None:
        self._manager = manager
        self._record = record
        self.manifest = record.manifest
        self.root = record.root
        self.patch_id = record.manifest.id
        self.storage_dir = manager.state_file.parent / "patch_data" / _relative_path(self.patch_id)
        self.logger = logging.getLogger(f"{__name__}.{self.patch_id}")
        self._registering = True
        self._cleanups: list[Callable[[], None]] = []

    def get_config(self) -> dict[str, Any]:
        return _read_json(self.storage_dir / "config.json")

    def save_config(self, config: dict[str, Any]) -> None:
        if not isinstance(config, dict):
            raise ValueError("补丁配置必须是字典")
        _write_json(self.storage_dir / "config.json", config)

    def ensure_ipc_server(self) -> LocalIpcServer | None:
        return self._manager.ensure_ipc_server()

    def _check_registration(self, item_id: str) -> None:
        if not self._registering:
            raise RuntimeError("只能在 register(ctx) 中注册补丁功能")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("注册项必须提供有效的 ID")

    def _track(self, kind: str, item_id: str, remove: Callable[[], None]) -> None:
        self._record.registered_items.setdefault(kind, []).append(item_id)
        self._cleanups.append(remove)

    def _add(self, kind: str, item_id: str, item: _Item, registry: dict[str, _Item]) -> None:
        self._check_registration(item_id)
        if item_id in registry:
            raise ValueError(f"补丁注册项已存在：{item_id}")
        registry[item_id] = item
        self._track(kind, item_id, lambda: registry.pop(item_id, None))

    def register_codec(self, inst: plugin.FormatCodec) -> None:
        self._check_registration(inst.id)
        plugin.register_codec_instance(inst)
        codec_id = inst.id
        self._track("codecs", codec_id, lambda: plugin._unregister_codec_instance(codec_id, inst))

    def register_app_adapter(self, inst: plugin.AppAdapter) -> None:
        self._check_registration(inst.id)
        plugin.register_app_instance(inst)
        app_id = inst.id
        self._track("app_adapters", app_id, lambda: plugin._unregister_app_instance(app_id, inst))

    def register_brush_transform(self, spec: BrushTransform) -> None:
        if spec.stage not in _STAGES or not callable(spec.fn):
            raise ValueError(f"无效的笔刷转换钩子：{spec.id}")
        self._add("brush_transforms", spec.id, replace(spec, patch_id=self.patch_id), self._manager._transforms)

    def register_app_bridge(self, bridge: AppBridge) -> None:
        if bridge.bridge_kind not in {"native_plugin", "script", "ipc_daemon", "overlay"}:
            raise ValueError(f"无效的绘画软件桥接类型：{bridge.bridge_kind}")
        self._add("app_bridges", bridge.id, bridge, self._manager._bridges)
        bridge.patch_id = self.patch_id

    def register_utility_card(self, spec: UiCardSpec) -> None:
        self._add("utility_cards", spec.id, replace(spec, patch_id=self.patch_id), self._manager._cards)

    def register_tab(self, spec: UiTabSpec) -> None:
        self._add("tabs", spec.id, replace(spec, patch_id=self.patch_id), self._manager._tabs)

    def register_color_bridge(self, spec: ColorBridgeSpec) -> None:
        self._add("color_bridges", spec.id, replace(spec, patch_id=self.patch_id), self._manager._color_bridges)

    def register_ipc_handler(self, method_name: str, handler: IpcHandler) -> None:
        if not callable(handler):
            raise ValueError(f"IPC 方法必须可调用：{method_name}")
        self._add("ipc_handlers", method_name, handler, self._manager._ipc_handlers)

    def _cleanup(self) -> None:
        self._registering = False
        for remove in reversed(self._cleanups):
            remove()
        self._cleanups.clear()
        self._record.registered_items.clear()


class PatchManager:
    def __init__(self, *, state_file: Path | None = None, runtime_dir: Path | None = None,
                 search_dirs: list[tuple[str, Path]] | None = None) -> None:
        self.state_file = Path(state_file) if state_file is not None else default_user_patches_dir().parent / "patches_state.json"
        self.runtime_dir = (Path(runtime_dir) if runtime_dir is not None else
                            self.state_file.parent / "runtime" / f"{os.getpid()}-{secrets.token_hex(6)}")
        self._search_dirs = search_dirs
        self._records: list[PatchRecord] | None = None
        self._modules: dict[str, tuple[ModuleType, PatchContext]] = {}
        self._transforms: dict[str, BrushTransform] = {}
        self._bridges: dict[str, AppBridge] = {}
        self._cards: dict[str, UiCardSpec] = {}
        self._tabs: dict[str, UiTabSpec] = {}
        self._color_bridges: dict[str, ColorBridgeSpec] = {}
        self._ipc_handlers: dict[str, IpcHandler] = {}
        self._ipc_server: LocalIpcServer | None = None
        self._lock = threading.RLock()
        self._loading = False

    def _read_state(self) -> dict[str, Any]:
        try:
            return _read_json(self.state_file)
        except (ValueError, OSError, RecursionError):
            log.exception("无法读取补丁启用状态：%s", self.state_file)
            return {}

    @contextmanager
    def _lock_state(self) -> Iterator[None]:
        """Serialize install, remove and enable transactions across CLI processes."""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        path = self.state_file.with_name(self.state_file.name + ".lock")
        with path.open("a+b") as lock:
            if sys.platform == "win32":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield

    def discover_patches(self) -> list[PatchRecord]:
        with self._lock:
            return self._discover_patches()

    def _discover_patches(self) -> list[PatchRecord]:
        previous = {record.root: record for record in self._records or ()}
        previous.update((ctx.root, ctx._record) for _, ctx in self._modules.values())
        state: dict[str, Any] | None = None
        records: list[PatchRecord] = []
        seen: set[str] = set()
        dirs = patch_search_dirs() if self._search_dirs is None else self._search_dirs
        for source, directory in dirs:
            try:
                roots = sorted(Path(directory).iterdir())
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                log.exception("无法扫描补丁目录：%s", directory)
                continue
            for root in roots:
                if root.name.startswith("."):
                    continue
                root = root.absolute()
                problem = ""
                status = "discovered"
                try:
                    if not (root / "patch.json").is_file():
                        continue
                    if _is_link(root):
                        raise ValueError("补丁根目录不接受符号链接或重解析点")
                    manifest = _read_manifest(root)
                except PatchCompatibilityError as exc:
                    manifest, status, problem = exc.manifest, "incompatible", str(exc)
                    log.warning("补丁 %s 不兼容：%s", root, exc)
                except Exception as exc:
                    manifest = PatchManifest(root.name, root.name, "", "", "")
                    records.append(PatchRecord(manifest, root, source, status="error", error=str(exc)))
                    log.exception("无法读取补丁清单：%s", root)
                    continue
                if manifest.id in seen:
                    continue
                seen.add(manifest.id)
                if state is None:
                    state = self._read_state()
                saved = state.get(manifest.id, {})
                if not isinstance(saved, dict):
                    saved = {}
                enabled = saved.get("enabled") is not False
                sha256 = saved.get("sha256", "") if saved.get("root") == str(root) else ""
                old = previous.get(root)
                if status == "discovered" and old and old.manifest == manifest and old.enabled == enabled:
                    record = old
                    record.sha256 = sha256
                else:
                    record = PatchRecord(manifest, root, source, enabled, status=status, error=problem, sha256=sha256)
                records.append(record)
        for patch_id, (_, ctx) in list(self._modules.items()):
            if not any(ctx._record is record and record.enabled for record in records) or safe_mode_enabled():
                self.unload_patch(patch_id)
        for record in records:
            if record.status in {"discovered", "disabled", "safe_mode"}:
                record.status = self._idle_status(record)
        self._records = records
        return records.copy()

    @staticmethod
    def _idle_status(record: PatchRecord) -> str:
        if not record.enabled:
            return "disabled"
        return "safe_mode" if safe_mode_enabled() else "discovered"

    def list_patches(self) -> list[PatchRecord]:
        with self._lock:
            if self._records is None:
                return self.discover_patches()
            return self._records.copy()

    def load_patches(self) -> list[PatchRecord]:
        with self._lock:
            if self._loading:
                return self.list_patches()
            self._loading = True
            try:
                records = self.discover_patches()
                for record in records:
                    retry = (record.status == "error" and record.manifest.api_version == PATCH_API_VERSION
                             and self._idle_status(record) == "discovered")
                    if record.status == "discovered" or retry:
                        self._load_patch(record)
                return records
            finally:
                self._loading = False

    def _load_patch(self, record: PatchRecord) -> None:
        patch_id = record.manifest.id
        record.error = ""
        module = None
        ctx = None
        try:
            plugin._load_builtin_plugins()
            _relative_path(patch_id)
            entry = _entry_path(record.root, _relative_path(record.manifest.entry))
            name = "brush_bridge_patch_" + re.sub(r"[^a-z0-9_]", "_", patch_id)
            if name in sys.modules:
                name += "_" + secrets.token_hex(8)
            locations = list(dict.fromkeys([str(entry.parent), str(record.root)]))
            spec = importlib.util.spec_from_file_location(name, entry, submodule_search_locations=locations)
            if spec is None or spec.loader is None:
                raise ImportError(f"无法加载补丁入口：{entry}")
            module = importlib.util.module_from_spec(spec)
            ctx = PatchContext(self, record)
            ctx.storage_dir.mkdir(parents=True, exist_ok=True)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            module.register(ctx)
        except (Exception, SystemExit) as exc:
            record.status = "error"
            record.error = f"{type(exc).__name__}: {exc}"
            log.exception("补丁加载失败：%s", patch_id)
            if module is not None and ctx is not None:
                self._release(module, ctx)
            return
        ctx._registering = False
        self._modules[patch_id] = (module, ctx)
        record.loaded, record.status = True, "loaded"
        self._sync_ipc()

    def _release(self, module: ModuleType, ctx: PatchContext) -> None:
        ctx._registering = False
        try:
            if unregister := getattr(module, "unregister", None):
                unregister(ctx)
        except (Exception, SystemExit) as exc:
            record = ctx._record
            record.status = "error"
            problem = f"卸载回调失败：{type(exc).__name__}: {exc}"
            record.error = f"{record.error}；{problem}" if record.error else problem
            log.exception("补丁卸载回调失败：%s", ctx.patch_id)
        finally:
            ctx._cleanup()
            for name in tuple(sys.modules):
                if name == module.__name__ or name.startswith(module.__name__ + "."):
                    sys.modules.pop(name, None)

    def unload_patch(self, patch_id: str) -> None:
        with self._lock:
            loaded = self._modules.pop(patch_id, None)
            if loaded is None:
                return
            module, ctx = loaded
            record = ctx._record
            record.loaded, record.status = False, self._idle_status(record)
            self._release(module, ctx)
            self._sync_ipc()

    def unload_all_patches(self) -> None:
        with self._lock:
            if self._ipc_server is not None:
                self._ipc_server.stop()
                self._ipc_server = None
            for patch_id in reversed(tuple(self._modules)):
                self.unload_patch(patch_id)

    def get_context(self, patch_id: str) -> PatchContext | None:
        loaded = self._modules.get(patch_id)
        return loaded[1] if loaded else None

    def _sync_ipc(self) -> None:
        if self._ipc_server is not None:
            try:
                self._ipc_server.set_handlers(self._ipc_handlers)
            except OSError:
                log.exception("无法更新桥接描述文件")

    def ensure_ipc_server(self) -> LocalIpcServer | None:
        with self._lock:
            if safe_mode_enabled() or self._loading or not self._ipc_handlers:
                return None
            if self._ipc_server is None:
                self._ipc_server = LocalIpcServer(self.runtime_dir, self._ipc_handlers.copy())
            return self._ipc_server if self._ipc_server.start() else None

    start_ipc_server = ensure_ipc_server

    def install_patch(self, src: Path, *, dest_dir: Path | None = None, overwrite: bool = True) -> PatchManifest:
        src = Path(src)
        directory = Path(dest_dir) if dest_dir is not None else default_user_patches_dir()
        if src.is_dir() and directory.resolve().is_relative_to(src.resolve()):
            raise ValueError("安装位置不能位于来源补丁目录内")
        with self._lock:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".patch-stage-", dir=directory) as temp:
                stage = Path(temp) / "patch"
                if src.is_dir():
                    manifest, digest = _copy_patch_directory(src, stage), ""
                else:
                    manifest, digest = _extract_patch(src, stage)
                target = directory.absolute() / _relative_path(manifest.id)
                with self._lock_state():
                    self._check_target(target)
                    if target.exists() and not overwrite:
                        raise FileExistsError(f"补丁已存在：{manifest.id}")
                    state = self._read_state()
                    state[manifest.id] = {"enabled": True, "root": str(target), "sha256": digest}
                    self._publish_installation(target, stage, state)
                self._unload_target(manifest.id, target)
                self._records = None
                return manifest

    def _publish_installation(self, target: Path, stage: Path | None, state: dict[str, Any]) -> None:
        backup_dir = (Path(tempfile.mkdtemp(prefix=".patch-backup-", dir=target.parent))
                      if target.exists() else None)
        previous = backup_dir / "previous" if backup_dir is not None else None
        committed = published = False
        try:
            if previous is not None:
                target.replace(previous)
            if stage is not None:
                stage.replace(target)
                published = True
            _write_json(self.state_file, state)
            committed = True
        except BaseException:
            if published and stage is not None:
                target.replace(stage)
            if previous is not None and previous.exists():
                previous.replace(target)
            raise
        finally:
            if backup_dir is not None:
                if committed or (previous is not None and not previous.exists()):
                    try:
                        shutil.rmtree(backup_dir)
                    except OSError:
                        log.exception("无法清理补丁暂存目录：%s", backup_dir)
                else:
                    log.error("无法恢复原补丁，备份保留在：%s", previous)

    def _unload_target(self, patch_id: str, target: Path) -> None:
        ctx = self.get_context(patch_id)
        if ctx is not None and ctx.root == target.absolute():
            self.unload_patch(patch_id)

    @staticmethod
    def _check_target(target: Path) -> None:
        try:
            linked = _is_link(target)
        except FileNotFoundError:
            return
        if linked or not (target.is_dir() and (target / "patch.json").is_file()):
            raise ValueError(f"安装目标不是补丁目录：{target}")

    def uninstall_patch(self, patch_id: str, *, dest_dir: Path | None = None) -> None:
        _validate_id(patch_id)
        directory = Path(dest_dir) if dest_dir is not None else default_user_patches_dir()
        target = directory / _relative_path(patch_id)
        with self._lock:
            with self._lock_state():
                self._check_target(target)
                if not target.is_dir():
                    raise FileNotFoundError(f"未找到已安装的补丁：{patch_id}")
                state = self._read_state()
                state.pop(patch_id, None)
                self._publish_installation(target, None, state)
            self._unload_target(patch_id, target)
            self._records = None

    def set_patch_enabled(self, patch_id: str, enabled: bool) -> None:
        _validate_id(patch_id)
        with self._lock:
            records = self.discover_patches()
            with self._lock_state():
                state = self._read_state()
                if patch_id not in state and not any(record.manifest.id == patch_id for record in records):
                    raise ValueError(f"未找到补丁：{patch_id}")
                saved = state.get(patch_id, {})
                state[patch_id] = {**(saved if isinstance(saved, dict) else {}), "enabled": enabled}
                _write_json(self.state_file, state)
            for record in records:
                if record.manifest.id == patch_id:
                    record.enabled = enabled
                    if record.status != "incompatible":
                        record.status = self._idle_status(record) if not record.loaded else "loaded"
                        record.error = ""
            if not enabled:
                self.unload_patch(patch_id)

    def list_app_bridges(self) -> list[AppBridge]:
        return list(self._bridges.values())

    def list_utility_cards(self) -> list[UiCardSpec]:
        return list(self._cards.values())

    def list_tabs(self) -> list[UiTabSpec]:
        return list(self._tabs.values())

    def list_color_bridges(self) -> list[ColorBridgeSpec]:
        return list(self._color_bridges.values())

    def apply_brush_transforms(self, brush: Brush, stage: str, target: str | None = None) -> Brush:
        if not self._transforms or safe_mode_enabled():
            return brush
        for spec in tuple(self._transforms.values()):
            if spec.stage != stage or (spec.targets is not None and target not in spec.targets):
                continue
            try:
                candidate = copy.deepcopy(brush)
                result = spec.fn(candidate, {"stage": stage, "target": target, "patch_id": spec.patch_id})
                if result is not None and not isinstance(result, Brush):
                    raise TypeError("笔刷转换钩子必须返回 Brush 或 None")
                brush = candidate if result is None else result
            except (Exception, SystemExit) as exc:
                log.exception("补丁笔刷转换失败：%s / %s", spec.patch_id, spec.id)
                brush.warn(f"补丁 {spec.patch_id} 的笔刷转换 {spec.id} 失败：{type(exc).__name__}: {exc}")
        return brush


_manager: PatchManager | None = None
_manager_lock = threading.Lock()


def patch_manager() -> PatchManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = PatchManager()
        return _manager


def load_patches() -> list[PatchRecord]:
    return patch_manager().load_patches()


def unload_all_patches() -> None:
    if _manager is not None:
        _manager.unload_all_patches()


def list_patches() -> list[PatchRecord]:
    return patch_manager().list_patches()


def list_app_bridges() -> list[AppBridge]:
    return patch_manager().list_app_bridges()


def list_utility_cards() -> list[UiCardSpec]:
    return patch_manager().list_utility_cards()


def list_tabs() -> list[UiTabSpec]:
    return patch_manager().list_tabs()


def list_color_bridges() -> list[ColorBridgeSpec]:
    return patch_manager().list_color_bridges()


def apply_brush_transforms(brush: Brush, stage: str, target: str | None = None) -> Brush:
    return _manager.apply_brush_transforms(brush, stage, target) if _manager is not None else brush


def ensure_ipc_server() -> LocalIpcServer | None:
    return patch_manager().ensure_ipc_server()


start_ipc_server = ensure_ipc_server


def install_patch(src: Path, *, dest_dir: Path | None = None, overwrite: bool = True) -> PatchManifest:
    return patch_manager().install_patch(src, dest_dir=dest_dir, overwrite=overwrite)


def uninstall_patch(patch_id: str) -> None:
    patch_manager().uninstall_patch(patch_id)


def set_patch_enabled(patch_id: str, enabled: bool) -> None:
    patch_manager().set_patch_enabled(patch_id, enabled)
