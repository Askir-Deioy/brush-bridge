"""Command line interface (for power users and automation; artists should use the GUI)."""
from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

from .core import convert
from .core.plugin import codecs, load_plugins


def _out(s: str = "") -> None:
    try:
        print(s)
    except UnicodeEncodeError:
        print(s.encode(sys.stdout.encoding or "utf-8", "replace").decode(sys.stdout.encoding or "utf-8"))


def cmd_formats(_a) -> int:
    for c in codecs():
        rw = ("R" if c.can_read else "-") + ("W" if c.can_write else "-")
        _out(f"{c.id:10} {rw}  {' '.join(c.extensions):28} {c.name}")
    return 0


def cmd_list(a) -> int:
    o = convert.open_file(Path(a.file))
    if o.error:
        _out(o.error)
        return 1
    _out(f"{o.info.format_name}  v{o.info.version}  ({len(o.refs)} brushes)")
    for i, r in enumerate(o.refs):
        _out(f"{i:4}  {r.group + ' / ' if r.group else ''}{r.name}  {r.detail}")
    return 0


def cmd_diagnose(a) -> int:
    info = convert.diagnose(Path(a.file))
    if info is None:
        _out("无法识别的文件")
        return 1
    _out(f"{info.format_name}  版本 {info.version}")
    for k, v in info.details.items():
        _out(f"  {k}: {v}")
    for p in info.problems:
        _out(f"  ! {p}")
    for i, f in enumerate(info.fixes):
        _out(f"  fix {i}: {f.title} — {f.description}")
    if a.fix is not None:
        files = info.fixes[a.fix].apply(Path(a.file), Path(a.out or Path(a.file).parent))
        for f in files:
            _out(f"→ {f}")
    return 0


def _parse_indices(spec: str, n: int) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out += range(int(a), int(b) + 1)
        elif part:
            out.append(int(part))
    return [i for i in out if 0 <= i < n]


def cmd_convert(a) -> int:
    o = convert.open_file(Path(a.file))
    if o.error:
        _out(o.error)
        return 1
    refs = o.refs if not a.only else [o.refs[i] for i in _parse_indices(a.only, len(o.refs))]
    brushes, errors = convert.load_brushes(refs)
    for e in errors:
        _out(e)
    result = convert.export_detailed(brushes, a.to, Path(a.out),
                                     ignore_missing_optional=a.ignore_missing_optional, load_errors=errors,
                                     invert_texture=a.invert_texture,
                                     max_size_px=a.max_size_px, max_tip_px=a.max_tip_px)
    for row in result.entries:
        for note in row["warnings"]:
            _out(f"  [{row['name']}] {note}")
        if row["error"]:
            _out(f"  [{row['name']}] 失败：{row['error']}")
    for f in result.files:
        _out(f"→ {f}")
    _out(result.summary())
    _out(f"报告：{result.report_path}")
    return 0 if result.ok and not errors else (2 if result.succeeded else 1)


def cmd_patches(a) -> int:
    from .core.patches import patch_manager, safe_mode_enabled

    manager = patch_manager()
    try:
        if a.action == "list":
            statuses = {"loaded": "已加载", "disabled": "已禁用", "error": "加载失败",
                        "incompatible": "版本不兼容", "safe_mode": "安全模式", "discovered": "待加载"}
            records = manager.list_patches()
            if not records:
                _out("未发现补丁。")
            for record in records:
                manifest = record.manifest
                _out(f"{manifest.id}  {manifest.version}  {statuses[record.status]} ({record.status})  {manifest.name}")
                if record.error:
                    _out(f"  {record.error}")
        elif a.action == "bridges":
            bridges = manager.list_app_bridges()
            if not bridges:
                _out("安全模式下未加载桥接。" if safe_mode_enabled() else "未发现已注册的绘画软件桥接。")
            for bridge in bridges:
                _out(f"{bridge.id}  {bridge.app_id}  {bridge.bridge_kind}  {bridge.name}  ({bridge.patch_id})")
        elif a.action == "install":
            manifest = manager.install_patch(Path(a.path))
            _out(f"已安装并启用补丁 {manifest.id} {manifest.version}")
        elif a.action == "remove":
            manager.uninstall_patch(a.id)
            _out(f"已移除补丁 {a.id}")
        else:
            enabled = a.action == "enable"
            manager.set_patch_enabled(a.id, enabled)
            _out(f"已{'启用' if enabled else '禁用'}补丁 {a.id}")
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        _out(f"补丁操作失败：{exc}")
        return 1
    return 0


def main(argv=None) -> int:
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="brush-bridge-cli", description="Convert brushes between painting apps.")
    p.add_argument("--safe-mode", action="store_true", help="安全模式：跳过外部补丁")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("formats", help="list supported formats").set_defaults(fn=cmd_formats)
    s = sub.add_parser("list", help="list brushes in a file")
    s.add_argument("file")
    s.set_defaults(fn=cmd_list)
    s = sub.add_parser("diagnose", help="check a file for import problems")
    s.add_argument("file")
    s.add_argument("--fix", type=int, help="apply fix number N")
    s.add_argument("--out", help="output folder for --fix")
    s.set_defaults(fn=cmd_diagnose)
    s = sub.add_parser("convert", help="convert a brush file to another format")
    s.add_argument("file")
    s.add_argument("--to", required=True, help="target format id (see 'formats')")
    s.add_argument("-o", "--out", required=True, help="output file")
    s.add_argument("--only", help="brush indices, e.g. 0,3,5-8")
    s.add_argument("--ignore-missing-optional", action="store_true", help="明确忽略缺少的可选颗粒并记录报告")
    s.add_argument("--max-size-px", type=float, default=None, help="笔刷大小上限（px，默认不限制）")
    s.add_argument("--max-tip-px", type=int, default=None, help="笔尖图片最长边上限（px，默认不限制）")
    s.add_argument("--invert-texture", action="store_true", help="导出时对纹理执行黑白反相")
    s.set_defaults(fn=cmd_convert)
    s = sub.add_parser("patches", help="管理外部补丁和绘画软件桥接")
    s.set_defaults(fn=cmd_patches)
    actions = s.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="列出已发现的补丁和状态")
    actions.add_parser("install", help="从目录或压缩包安装补丁").add_argument("path")
    actions.add_parser("enable", help="启用补丁").add_argument("id")
    actions.add_parser("disable", help="禁用补丁").add_argument("id")
    actions.add_parser("remove", help="移除用户目录中的补丁").add_argument("id")
    actions.add_parser("bridges", help="列出已注册的绘画软件桥接")
    a = p.parse_args(argv)
    if a.safe_mode:
        from .core.patches import set_safe_mode
        set_safe_mode(True)
    if a.cmd != "patches" or a.action in {"list", "bridges"}:
        load_plugins()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
