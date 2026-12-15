"""PaintTool SAI Ver.2: detection, brush listing and installation.

Installing copies shapes/textures into the settings folder (safe while SAI2 runs, picked up on the
next start) and registers custom tools in ``custool\\nrm`` (only while SAI2 is closed, because SAI2
rewrites custool when it exits).
"""
from __future__ import annotations

import copy
import datetime
import logging
import os
import re
import struct
from dataclasses import replace
from pathlib import Path
from typing import Optional

from ..core.imaging import apply_brush_limits
from ..core.model import Brush, BrushRef
from ..core.plugin import AppAdapter, AppInstall, InstallResult, codec, codecs, register_app, sniff
from ..core.system import IS_WINDOWS, file_version, find_programs
from ..formats import sai2 as fmt

EXE = "sai2.exe"
DEFAULT_GROUP = "导入笔刷"
log = logging.getLogger(__name__)

_INTERNAL_DIRS = {
    "custool", "brushfom", "scatter", "brushtex", "papertex", "brshape", "blotmap", "bristle",
    "bak", "brush-bridge-backups",
}

_WHERE = {
    "scatter": "选择“散布”工具，在“散布形状”下拉列表里选择（画笔的“笔刷形态”下拉列表里也能选）",
    "brshape": "在画笔/水彩笔等工具的“笔刷形态”下拉列表里选择",
    "blotmap": "在“笔刷形态”下拉列表的渗化类里选择",
    "bristle": "在“笔刷形态”下拉列表的鬃毛类里选择",
    "brushtex": "在工具的“笔刷纹理”下拉列表里选择",
    "papertex": "在图层属性的“纸张质感”里选择",
}


def history_build(install_dir: Path) -> Optional[str]:
    """Newest build date listed in history.txt (``YYYY-MM-DD版`` headers, newest first)."""
    f = Path(install_dir) / "history.txt"
    try:
        text = fmt.decode_text(f.read_bytes()[:400_000])
    except OSError:
        return None
    dates = re.findall(r"^\s*(20\d\d-\d\d-\d\d)[a-z]?\s*版", text, re.M)
    if not dates:
        dates = re.findall(r"^\s*(20\d\d-\d\d-\d\d)", text, re.M)
    return max(dates) if dates else None


def pe_build(exe: Path) -> Optional[str]:
    """Link date from the PE header (matches the history.txt build date for official builds)."""
    try:
        with open(exe, "rb") as fh:
            head = fh.read(4096)
        pe = struct.unpack_from("<I", head, 0x3C)[0]
        if head[pe:pe + 4] != b"PE\0\0":
            return None
        ts = struct.unpack_from("<I", head, pe + 8)[0]
        d = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
        return d.strftime("%Y-%m-%d") if 2010 <= d.year <= 2100 else None
    except (OSError, struct.error, ValueError, OverflowError):
        return None


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = [p.location for p in find_programs(r"SAI") if p.location]
    roots = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")]
    roots += [f"{letter}:\\" for letter in "CDEF"]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        try:
            for child in Path(root).iterdir():
                if re.search(r"sai", child.name, re.I) and child.is_dir():
                    dirs.append(child)
        except OSError:
            continue
    out, seen = [], set()
    for d in dirs:
        key = str(d).lower().rstrip("\\")
        if key in seen:
            continue
        seen.add(key)
        if (Path(d) / EXE).is_file():
            out.append(Path(d))
    return out


def data_dir_for(install_dir: Path, build: Optional[str]) -> tuple[Path, bool]:
    """(settings folder, legacy layout?) for an install."""
    d = Path(install_dir)
    if fmt.is_settings_root(d / "settings", 2):  # portable packs that keep settings next to the exe
        return d / "settings", False
    legacy = build < fmt.SETTINGS_LAYOUT_BUILD if build else not (d / "init").is_dir()
    if legacy:
        return d, True
    return fmt.default_settings_dir(), False


def app_install_from_exe(exe: Path) -> Optional[AppInstall]:
    """Build an SAI2 install record from a user-selected executable."""
    exe = Path(exe).expanduser()
    if not exe.is_file():
        return None
    install_dir = exe.parent
    hist = history_build(install_dir)
    build = hist or pe_build(exe)
    data_dir, legacy = data_dir_for(install_dir, build)
    saier = "saier" in install_dir.name.lower() or (install_dir / "汉化说明.txt").exists()
    name = Sai2Adapter.name + ("（Saier 汉化版）" if saier else "")
    return AppInstall(
        app_id="sai2", name=name, version=build or file_version(exe), exe=exe,
        data_dir=data_dir,
        extra={"build": build or "", "build_source": "history.txt" if hist else "exe",
               "legacy_layout": legacy, "localized": "saier" if saier else "",
               "init_dir": str(install_dir / "init") if (install_dir / "init").is_dir() else "",
               "settings_exists": fmt.is_settings_root(data_dir)},
    )


@register_app
class Sai2Adapter(AppAdapter):
    id = "sai2"
    name = "PaintTool SAI Ver.2"
    native_format = "sai2"
    import_formats = ("sai2",)

    def detect(self) -> list[AppInstall]:
        if not IS_WINDOWS:
            return []
        regs = {str(p.location).lower().rstrip("\\"): p for p in find_programs(r"SAI") if p.location}
        res = []
        for d in _candidate_dirs():
            exe = d / EXE
            hist = history_build(d)
            build = hist or pe_build(exe)
            reg = regs.get(str(d).lower().rstrip("\\"))
            display = reg.version if reg else ""
            saier = "saier" in d.name.lower() or (d / "汉化说明.txt").exists()
            data_dir, legacy = data_dir_for(d, build)
            name = self.name + ("（Saier 汉化版）" if saier else "")
            res.append(AppInstall(
                app_id=self.id, name=name, version=build or display or file_version(exe), exe=exe,
                data_dir=data_dir, running=self.is_running(AppInstall(self.id, name, "", exe)),
                extra={"build": build or "", "build_source": "history.txt" if hist else "exe",
                       "display_version": display, "legacy_layout": legacy, "localized": "saier" if saier else "",
                       "init_dir": str(d / "init") if (d / "init").is_dir() else "",
                       "settings_exists": fmt.is_settings_root(data_dir)}))
        return res

    def list_brushes(self, inst: AppInstall) -> list[BrushRef]:
        if not inst.data_dir or not Path(inst.data_dir).is_dir():
            return []
        return fmt.list_settings(Path(inst.data_dir))

    def list_groups(self, inst: AppInstall) -> list[str]:
        """Return existing SAI2 normal-layer tool group tab names in tab order."""
        if not inst.data_dir:
            return []
        cat_dir = Path(inst.data_dir) / "custool" / "nrm"
        if not cat_dir.is_dir():
            return []
        return [name for _gid, name, _slots in fmt.tool_groups(cat_dir) if name]

    def install(self, inst: AppInstall, brushes: list[Brush], *,
                max_size_px=None, max_tip_px=None, **options) -> InstallResult:
        if not brushes:
            return InstallResult(False, "没有要安装的笔刷。")
        root = Path(inst.data_dir) if inst.data_dir else None
        if (max_size_px or 0) > 0 or (max_tip_px or 0) > 0:
            brushes = [copy.deepcopy(b) for b in brushes]
            for b in brushes:
                # Standalone textures and bristle assets have no tool size to cap.
                if not (b.source.format == "sai2" and b.source.native.get("sai2_asset_only")):
                    apply_brush_limits(b, max_size_px=max_size_px, max_tip_px=max_tip_px)
        else:
            # Export adds warnings. Keep them local without copying large native assets.
            brushes = [replace(b, notes=list(b.notes)) for b in brushes]
        legacy = bool(inst.extra.get("legacy_layout"))
        wants_tools = options.get("create_tools", True) and any(
            not (b.source.format == "sai2" and b.source.native.get("sai2_asset_only")) for b in brushes)
        cat_dir = root / "custool" / "nrm" if root is not None else None
        missing_cat = not legacy and wants_tools and (cat_dir is None or not cat_dir.is_dir())
        missing_cat_warning = "未找到 custool\\nrm 工具目录。请先启动并关闭一次 SAI2，让它创建此目录后再导入。"
        if root is None or not root.is_dir() or (not legacy and not fmt.is_settings_root(root)):
            message = ("没有找到 SAI2 的设置文件夹（文档\\SYSTEMAX Software Development\\SAIv2\\settings）。"
                       "请先启动并关闭一次 SAI2，让它创建设置文件夹后再安装。")
            return InstallResult(False, f"{message}\n{missing_cat_warning}" if missing_cat else message)
        assert cat_dir is not None
        running = self.is_running(inst)
        blocked = running and wants_tools and not legacy
        make_tools = wants_tools and not legacy and not missing_cat and not running
        raw_group = (options.get("group_name") or DEFAULT_GROUP).strip() or DEFAULT_GROUP
        group = fmt.normalize_group_name(raw_group) or DEFAULT_GROUP
        try:
            res = fmt.export_brushes(brushes, root, tools_dir=cat_dir if make_tools else None,
                                     first_id=None, prefer_native=options.get("prefer_native", True),
                                     legacy=legacy, dedup_group=group)
        except (OSError, ValueError) as e:
            return InstallResult(False, f"写入 SAI2 设置文件夹失败：{e}")
        reg_res = None
        tool_error = ""
        if res.tools:
            try:
                running = self.is_running(inst)
                blocked = running
                if not blocked:
                    reg_res = fmt.register_tools_detailed(cat_dir, [t[0] for t in res.tools], group)
            except Exception as e:
                tool_error = str(e)
            if reg_res is None:
                rolled_back = {tid for tid, _path, _name in res.tools}
                tool_paths = {path for _tid, path, _name in res.tools}
                for path in tool_paths:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        log.exception("Failed to roll back SAI2 tool %s", path)
                        tool_error += f"\n无法删除未登记的工具文件：{path}。"
                res.files = [path for path in res.files if path not in tool_paths]
                res.existing = [(tid, name) for tid, name in res.existing if tid not in rolled_back]
                res.tools.clear()

        files = list(res.files)
        backups = reg_res.backups if reg_res else []
        lines: list[str] = []
        if blocked:
            lines.append("注意：SAI2 当前正在运行，自定义工具尚未写入（仅复制了形状/纹理素材）！"
                         "SAI2 退出时会覆盖工具配置，请完全关闭 SAI2 后再次点击导入，才能在工具面板里看到新笔刷。")
        if missing_cat:
            lines.append(missing_cat_warning)
        if reg_res is not None:
            tool_files = [path for _tid, path, _name in res.tools]
            files = list(dict.fromkeys([*tool_files, *reg_res.changed, *files]))
            names = "、".join(n for _i, _p, n in res.tools[:8]) + ("等" if len(res.tools) > 8 else "")
            first_slot, last_slot = reg_res.slots[0][0], reg_res.slots[-1][0]
            row1, col1 = divmod(first_slot, fmt.TOOL_GRID_COLUMNS)
            row2, col2 = divmod(last_slot, fmt.TOOL_GRID_COLUMNS)
            location = f"第 {row1 + 1} 行第 {col1 + 1} 格起"
            if first_slot != last_slot:
                location += f"，至第 {row2 + 1} 行第 {col2 + 1} 格"
            lines.append(f"已在 SAI2 普通图层工具面板的工具组「{group}」里添加了 "
                         f"{len(res.tools)} 个自定义工具：{names}。位置：{location}。")
            if row2 + 1 >= 5:
                lines.append("若当前面板底部未显示，请在工具组内向下滚动工具面板。")
        if group != raw_group:
            lines.append(f"SAI2 工具组标签名称最多支持 {fmt.MAX_GROUP_NAME_CHARS} 个字符，已使用「{group}」。")
        if res.existing:
            labels = [f"{name}（已在「{group}」组）" for _tid, name in res.existing[:8]]
            names = "、".join(labels) + ("等" if len(res.existing) > 8 else "")
            lines.append(f"这些工具之前已经安装过，没有重复添加：{names}。")
        by_kind: dict[str, list[str]] = {}
        for kind, name in res.assets:
            if name not in by_kind.setdefault(kind, []):
                by_kind[kind].append(name)
        for kind, names in by_kind.items():
            shown = "、".join(names[:8]) + ("等" if len(names) > 8 else "")
            lines.append(f"{fmt.ASSET_LABELS[kind]}：{shown} —— {_WHERE[kind]}。")
        if legacy:
            lines.append("这个版本的 SAI2 早于 2020-01-07，不支持自定义工具文件，只安装了形状和纹理，"
                         "请在工具设置里手动选择它们。")
        if any(fmt.DENSE_TIP_WARNING in b.notes for b in brushes):
            lines.append(fmt.DENSE_TIP_WARNING)
        if tool_error:
            lines.append(f"创建自定义工具失败：{tool_error}")
        if backups:
            lines.append(f"修改前的工具组文件已备份到：{backups[0].parent}")
        build = inst.extra.get("build", "")
        feats = set()
        if "scatter" in by_kind:
            feats.add("scatter_shape")
        if "brshape" in by_kind:
            feats.add("scatter_tool")
        if res.tools:
            feats.add("custool")
        need = fmt.required_build(feats)
        if build and need and build < need:
            lines.append(f"注意：当前 SAI2 版本（{build}）太旧，需要 {need} 或更新的版本才能使用这些形状，请升级 SAI2。")
        for s in res.skipped:
            lines.append(f"跳过：{s}")
        ok = bool(files or res.assets or res.existing)
        if blocked:
            lines.append("再次导入后，请重新启动 SAI2。")
        elif ok:
            lines.append("请重新启动 SAI2 以加载导入的素材。" if running else "启动 SAI2 后即可使用。")
        return InstallResult(ok, "\n".join(lines) or "没有安装任何内容。", files=files, needs_app_closed=blocked,
                             backup=backups[0] if backups else None)

    def install_files(self, inst: AppInstall, files: list[Path], *,
                      max_size_px=None, max_tip_px=None, **options) -> InstallResult:
        """Install a SAI2 package folder, .saitdat, shape BMP(+INI), or any supported brush file."""
        brushes: list[Brush] = []
        errors: list[str] = []
        packages: dict[Path, None] = {}
        candidates: dict[Path, None] = {}
        visited_depth: dict[Path, int] = {}
        seen_files: set[Path] = set()
        explicit_files = set()

        def scan(folder: Path, depth: int) -> None:
            if visited_depth.get(folder, -1) >= depth:
                return
            visited_depth[folder] = depth
            if fmt.is_settings_root(folder):
                packages[folder] = None
            try:
                for child in sorted(folder.iterdir()):
                    if child.is_file():
                        candidates[child.resolve()] = None
                    elif depth and child.name.lower() not in _INTERNAL_DIRS and child.is_dir():
                        scan(child.resolve(), depth - 1)
            except OSError as exc:
                errors.append(f"{folder}：{exc}")

        for path in map(Path, files):
            try:
                path = path.resolve()
                if path.is_dir():
                    scan(path, 2)
                elif path.is_file():
                    candidates[path] = None
                    explicit_files.add(path)
                else:
                    errors.append(f"{path}：找不到文件。")
            except (OSError, RuntimeError) as exc:
                errors.append(f"{path}：{exc}")

        for package in packages:
            try:
                brushes.extend(fmt.read_settings(package, categories=("nrm",), errors=errors, seen_files=seen_files))
            except OSError as exc:
                errors.append(f"{package}：{exc}")

        loose: dict[Path, None] = {}
        brush_extensions = {ext for c in codecs() if c.can_read and c.id not in {"sai2", "images"}
                            for ext in c.extensions}
        for path in candidates:
            if path in seen_files:
                continue
            try:
                ext = path.suffix.lower()
                if ext == ".saitdat":
                    brush = fmt.brush_from_tool(path, strict=True)
                    if brush is not None:
                        brushes.append(brush)
                elif ext == ".bmp":
                    loose[path] = None
                elif ext == ".ini":
                    bmp = path.with_suffix(".bmp")
                    if bmp.is_file():
                        loose[bmp.resolve()] = None
                    elif path in explicit_files:
                        errors.append(f"{path}：找不到同名的 BMP 素材。")
                else:
                    info = sniff(path)
                    if info is not None and info.format_id not in {"sai2", "images"}:
                        brushes.extend(codec(info.format_id).read(path))
                    elif info is None and ext in brush_extensions:
                        errors.append(f"{path}：无法识别笔刷文件格式。")
            except Exception as exc:
                errors.append(f"{path}：{exc}")

        used = {(fmt.settings_root_of(Path(b.source.path)), a.kind, a.name)
                for b in brushes for a in b.source.native.get("sai2_assets", {}).values()}
        for path in loose:
            if path in seen_files:
                continue
            try:
                kind = fmt.asset_kind_of(path)
                if kind and (fmt.settings_root_of(path), kind, path.stem) not in used:
                    brushes.append(fmt.brush_from_asset(path, kind))
            except Exception as exc:
                errors.append(f"{path}：{exc}")

        if not brushes:
            res = InstallResult(False, "这些文件里没有可以安装到 SAI2 的笔刷。")
        else:
            res = self.install(inst, brushes, max_size_px=max_size_px, max_tip_px=max_tip_px, **options)
        if errors:
            res.message += "\n以下文件读取失败（未安装）：\n" + "\n".join(errors)
        return res
