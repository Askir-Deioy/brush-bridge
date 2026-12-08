"""Zero-risk file-level performance diagnosis and lightweight optimization for CSP .sut brushes.

Operates strictly on exported `.sut` files (SQLite sub-tool containers) and always writes to a
separate optimized copy without touching the original file or any running Clip Studio Paint process.
"""
from __future__ import annotations

import copy
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from ..core.system import safe_filename, unique_path
from .csp import CspCodec
from .csp_binary import material_thumbnail


@dataclass(slots=True)
class SutPerfReport:
    path: Path
    brush_name: str
    brush_size: float
    max_tip_px: int
    has_texture: bool
    texture_px: int
    spacing_value: float
    fixed_interval: bool
    use_watercolor_edge: bool
    has_dual_brush: bool
    color_mixing: bool = False
    issues: list[str] = field(default_factory=list)
    level: str = "良好"


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = con.execute(f'PRAGMA table_info("{table}")').fetchall()
    except sqlite3.Error:
        return set()
    return {str(r[1]) for r in rows}


def _num(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _truth(val: Any) -> bool:
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes", "on"}
    return bool(val)


def analyze_sut(path: Path) -> SutPerfReport:
    """Inspect a `.sut` file without modifying it and identify common lag triggers in CSP."""
    path = Path(path)
    brush_name = path.stem
    brush_size = 0.0
    max_tip_px = 0
    has_texture = False
    texture_px = 0
    spacing = 0.0
    fixed_interval = False
    watercolor = False
    has_dual = False
    color_mixing = False
    issues: list[str] = []

    try:
        brushes = CspCodec().read(path)
    except Exception as exc:
        return SutPerfReport(
            path=path,
            brush_name=brush_name,
            brush_size=0.0,
            max_tip_px=0,
            has_texture=False,
            texture_px=0,
            spacing_value=0.0,
            fixed_interval=False,
            use_watercolor_edge=False,
            has_dual_brush=False,
            color_mixing=False,
            issues=[f"无法解析 .sut 笔刷：{exc}"],
            level="无法诊断",
        )

    for b in brushes:
        if b.name:
            brush_name = b.name
        brush_size = max(brush_size, float(b.size_px or 0.0))
        if b.spacing:
            spacing = max(spacing, round(float(b.spacing) * 100.0, 2))
        for im in list(b.tips or []) + [c for c in (b.tip_colors or []) if c is not None]:
            if isinstance(im, Image.Image):
                max_tip_px = max(max_tip_px, max(im.size))
        if b.texture is not None and isinstance(b.texture.image, Image.Image):
            has_texture = True
            texture_px = max(texture_px, max(b.texture.image.size))
        if b.dual is not None and isinstance(b.dual.image, Image.Image):
            has_dual = True
            max_tip_px = max(max_tip_px, max(b.dual.image.size))
        if b.wet.enabled:
            color_mixing = True

    try:
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            node_cols = _columns(con, "Node")
            if "NodeName" in node_cols:
                row = con.execute('SELECT "NodeName" FROM "Node" LIMIT 1').fetchone()
                if row and row["NodeName"]:
                    brush_name = str(row["NodeName"])

            vcols = _columns(con, "Variant")
            if vcols:
                for row in con.execute('SELECT * FROM "Variant"').fetchall():
                    if "BrushSize" in vcols:
                        brush_size = max(brush_size, _num(row["BrushSize"]))
                    if "BrushInterval" in vcols and row["BrushInterval"] is not None:
                        spacing = _num(row["BrushInterval"], spacing)
                    if "BrushFixedInterval" in vcols:
                        fixed_interval = fixed_interval or _truth(row["BrushFixedInterval"])
                    if "BrushUseWaterColor" in vcols:
                        watercolor = watercolor or _truth(row["BrushUseWaterColor"])
                    if "BrushMixColor" in vcols:
                        color_mixing = color_mixing or _truth(row["BrushMixColor"])
                    if "TextureDensity" in vcols and _num(row["TextureDensity"]) > 0:
                        has_texture = True
                    if any(k in vcols and _truth(row[k]) for k in ("SubBrushUse", "BrushUseSub")):
                        has_dual = True

            mcols = _columns(con, "MaterialFile")
            if "FileData" in mcols:
                for row in con.execute('SELECT "FileData" FROM "MaterialFile"').fetchall():
                    blob = row["FileData"]
                    if isinstance(blob, (bytes, bytearray, memoryview)):
                        thumb = material_thumbnail(bytes(blob))
                        if thumb is not None:
                            max_tip_px = max(max_tip_px, max(thumb.size))
    except sqlite3.Error as exc:
        issues.append(f"读取 SQLite 参数受限：{exc}")

    if 0 < spacing < 6.5:
        issues.append(f"笔触间距较密（{spacing:g}%）")
    if watercolor and brush_size >= 100:
        issues.append("大尺寸下开启了高开销水彩边缘重算")
    elif watercolor:
        issues.append("开启了水彩边缘实时计算")
    if max_tip_px > 768:
        issues.append(f"笔尖贴图分辨率过大（{max_tip_px}px）")
    if texture_px > 768:
        issues.append(f"纸张/纹理贴图分辨率过大（{texture_px}px）")
    if has_dual:
        issues.append("启用双重笔刷叠加，大画笔下计算量翻倍")
    if color_mixing and brush_size >= 120:
        issues.append("大尺寸混色采样开销较高")

    if len(issues) >= 3 or max_tip_px > 1400 or texture_px > 1400 or (watercolor and brush_size >= 150):
        level = "易卡顿"
    elif issues:
        level = "可优化"
    else:
        level = "良好"

    return SutPerfReport(
        path=path,
        brush_name=brush_name,
        brush_size=brush_size,
        max_tip_px=max_tip_px,
        has_texture=has_texture,
        texture_px=texture_px,
        spacing_value=spacing,
        fixed_interval=fixed_interval,
        use_watercolor_edge=watercolor,
        has_dual_brush=has_dual,
        color_mixing=color_mixing,
        issues=issues,
        level=level,
    )


def _update_variant_sqlite(con: sqlite3.Connection, mode: str) -> list[str]:
    vcols = _columns(con, "Variant")
    if not vcols:
        return []
    aggressive = mode == "aggressive"
    spacing_floor = 9.0 if aggressive else 6.5
    changes: list[str] = []

    con.row_factory = sqlite3.Row
    rows = con.execute('SELECT rowid AS _bb_rowid, * FROM "Variant"').fetchall()
    for row in rows:
        updates: dict[str, Any] = {}
        if "BrushInterval" in vcols and row["BrushInterval"] is not None:
            cur_iv = _num(row["BrushInterval"])
            if 0 < cur_iv < spacing_floor:
                updates["BrushInterval"] = spacing_floor
        if "BrushUseWaterColor" in vcols and _truth(row["BrushUseWaterColor"]):
            bsize = _num(row["BrushSize"]) if "BrushSize" in vcols else 0.0
            if aggressive or bsize >= 100.0:
                updates["BrushUseWaterColor"] = 0
        if not updates:
            continue
        assign_sql = ", ".join(f'"{k}" = ?' for k in updates)
        params = list(updates.values()) + [row["_bb_rowid"]]
        con.execute(f'UPDATE "Variant" SET {assign_sql} WHERE rowid = ?', params)
        for k, v in updates.items():
            if k == "BrushInterval":
                changes.append(f"间距提升至 {v:g}%")
            elif k == "BrushUseWaterColor":
                changes.append("关闭高开销水彩边缘")
    return list(dict.fromkeys(changes))


def _downscale_image(im: Image.Image, max_dim: int) -> tuple[Image.Image, bool]:
    if max(im.size) <= max_dim:
        return im, False
    out = im.copy()
    out.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    return out, True


def optimize_sut_file(
    src_path: Path,
    out_dir: Path,
    *,
    mode: str = "balanced",
    reencode_large_materials: bool = False,
) -> tuple[Path, list[str]]:
    """Export a lag-optimized `.sut` copy into ``out_dir`` and verify it reads back cleanly."""
    src_path = Path(src_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = "aggressive" if mode == "aggressive" else "balanced"
    max_dim = 512 if mode == "aggressive" else 768
    spacing_floor_ratio = 0.09 if mode == "aggressive" else 0.065

    stem = safe_filename(src_path.stem) or "brush"
    dst = unique_path(out_dir / f"{stem}_流畅优化.sut")
    changes: list[str] = []

    did_reencode = False
    if reencode_large_materials:
        brushes = [copy.deepcopy(b) for b in CspCodec().read(src_path)]
        resized_count = 0
        for b in brushes:
            new_tips = []
            for im in b.tips or []:
                nim, shrunk = _downscale_image(im, max_dim)
                new_tips.append(nim)
                resized_count += int(shrunk)
            b.tips = new_tips

            if b.tip_colors:
                new_colors = []
                for cim in b.tip_colors:
                    if cim is None:
                        new_colors.append(None)
                    else:
                        ncim, shrunk = _downscale_image(cim, max_dim)
                        new_colors.append(ncim)
                        resized_count += int(shrunk)
                b.tip_colors = new_colors

            if b.texture is not None and isinstance(b.texture.image, Image.Image):
                ntex, shrunk = _downscale_image(b.texture.image, max_dim)
                if shrunk:
                    b.texture.image = ntex
                    resized_count += 1

            if b.dual is not None and isinstance(b.dual.image, Image.Image):
                ndim, shrunk = _downscale_image(b.dual.image, max_dim)
                if shrunk:
                    b.dual.image = ndim
                    resized_count += 1

            if b.spacing < spacing_floor_ratio:
                b.spacing = spacing_floor_ratio
                changes.append(f"间距提升至 {spacing_floor_ratio * 100:g}%")

            if b.edge.is_active() and (mode == "aggressive" or b.size_px >= 100.0):
                b.edge.opacity = 0.0
                b.edge.darken = 0.0
                changes.append("关闭高开销水彩边缘")

            if resized_count > 0:
                b.source.native = {}

        if resized_count > 0:
            CspCodec().write(brushes, dst)
            changes.insert(0, f"缩减 {resized_count} 张超大贴图至 ≤{max_dim}px")
            did_reencode = True

    if not did_reencode:
        shutil.copy2(src_path, dst)

    with sqlite3.connect(dst) as con:
        sql_changes = _update_variant_sqlite(con, mode)
        for ch in sql_changes:
            if ch not in changes:
                changes.append(ch)
        con.commit()

    try:
        verified = CspCodec().read(dst)
        if not verified:
            raise ValueError("优化后回读笔刷为空")
    except Exception:
        dst.unlink(missing_ok=True)
        raise

    if not changes:
        changes.append("参数已处于流畅区间（原样导出安全副本）")
    return dst, changes
