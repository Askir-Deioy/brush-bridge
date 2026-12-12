"""MIT-licensed example of the Brush Bridge patch API."""
from __future__ import annotations

import math
from typing import Any

from brush_bridge.core.model import Brush
from brush_bridge.core.patches import AppBridge, BridgeActionResult, BridgeStatus, BrushTransform, PatchContext, UiCardSpec


class ExampleCspBridge(AppBridge):
    id = "example.csp"
    app_id = "csp"
    name = "CSP 桥接示例"
    description = "用补丁存储目录中的标记文件演示部署生命周期。"
    bridge_kind = "native_plugin"

    def detect_status(self, ctx: PatchContext) -> BridgeStatus:
        marker = ctx.storage_dir / "example-csp.installed"
        installed = marker.is_file()
        return BridgeStatus(installed=installed, active=False, install_path=marker if installed else None,
                            summary="示例标记已部署" if installed else "示例标记待部署")

    def deploy(self, ctx: PatchContext, **options: Any) -> BridgeActionResult:
        marker = ctx.storage_dir / "example-csp.installed"
        marker.write_text(f"{self.id}\n", encoding="utf-8")
        return BridgeActionResult(True, "已写入示例部署标记", paths=[marker])

    def undeploy(self, ctx: PatchContext) -> BridgeActionResult:
        marker = ctx.storage_dir / "example-csp.installed"
        marker.unlink(missing_ok=True)
        return BridgeActionResult(True, "已移除示例部署标记")

    def start_bridge(self, ctx: PatchContext) -> BridgeActionResult:
        server = ctx.ensure_ipc_server()
        if server is None:
            return BridgeActionResult(False, "当前会话无法启动示例 IPC")
        return BridgeActionResult(True, "示例 IPC 已启动", paths=[server.descriptor_path])


def _ping(params: dict[str, Any] | list[Any]) -> dict[str, Any]:
    return {"pong": True, "echo": params}


def _card(parent: Any) -> Any:
    from PySide6.QtWidgets import QLabel

    return QLabel("CSP 桥接示例 · example.ping", parent)


def register(ctx: PatchContext) -> None:
    def clamp_size(brush: Brush, _options: dict[str, Any]) -> None:
        limit = ctx.get_config().get("max_size_px")
        if (type(limit) in (int, float) and math.isfinite(limit)
                and 0 < limit < brush.size_px):
            brush.size_px = float(limit)
            brush.warn(f"示例补丁已将笔刷尺寸截断至 {limit:g} px。")

    ctx.register_brush_transform(BrushTransform(
        id="example.clamp-size", patch_id=ctx.patch_id, name="限制导出尺寸",
        description="读取 max_size_px 并限制导出尺寸。", stage="pre_export", targets=None, fn=clamp_size,
    ))
    ctx.register_app_bridge(ExampleCspBridge())
    ctx.register_ipc_handler("example.ping", _ping)
    ctx.register_utility_card(UiCardSpec("example.card", "CSP 桥接示例", "示例工具卡片", _card))
    ctx.logger.info("示例补丁已注册")


def unregister(ctx: PatchContext) -> None:
    ctx.logger.info("示例补丁已卸载")
