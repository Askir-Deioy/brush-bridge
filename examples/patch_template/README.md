# Brush Bridge 补丁模板（API v1）

这个 MIT 示例提供四个注册项：导出尺寸限制、CSP 桥接生命周期、`example.ping` 回环 IPC 和延迟创建的工具卡片。CSP 部署示例在补丁自己的存储目录写入标记文件，运行验证只需要 Brush Bridge 和 Python 3.11。

## 安装与打包

从仓库根目录执行。安装源目录或压缩包，任选其一。

```powershell
python -m brush_bridge.cli patches install examples/patch_template

python -m zipfile -c example.zip examples/patch_template/patch.json examples/patch_template/plugin.py examples/patch_template/README.md examples/patch_template/LICENSE
Move-Item -LiteralPath example.zip -Destination example.bbpatch
python -m brush_bridge.cli patches install example.bbpatch

python -m brush_bridge.cli patches list
python -m brush_bridge.cli patches bridges
python -m brush_bridge.cli --safe-mode patches list
```

`patch.json` 和入口 `plugin.py` 应位于 ZIP 根目录。工具卡片的工厂在调用时才加载 PySide6，CLI 列表和补丁加载无需 Qt。

## 验证尺寸限制和 IPC

安装后另开一个 Python 进程，或在交互式解释器运行以下代码。配置会保存在补丁存储目录，给导出笔刷设置 64 px 上限。

```python
import json
import socket

from brush_bridge.core.model import Brush
from brush_bridge.core.patches import patch_manager

manager = patch_manager()
manager.load_patches()
ctx = manager.get_context("com.brushbridge.example-template")
assert ctx is not None
ctx.save_config({"max_size_px": 64})
result = manager.apply_brush_transforms(Brush(name="示例", size_px=120), "pre_export", "csp")
print(result.size_px, result.notes)

try:
    server = manager.ensure_ipc_server()
    assert server is not None
    bridge = json.loads(server.descriptor_path.read_text(encoding="utf-8"))
    request = {"jsonrpc": "2.0", "id": 1, "method": "example.ping",
               "params": {"message": "你好"}, "token": bridge["token"]}
    with socket.create_connection((bridge["host"], bridge["port"]), timeout=3) as conn:
        conn.sendall((json.dumps(request) + "\n").encode("utf-8"))
        with conn.makefile("rb") as reader:
            print(json.loads(reader.readline())["result"])
finally:
    manager.unload_all_patches()
```

验证成功时尺寸变为 `64.0`，IPC 响应包含 `pong: true`。之后可以用 `patches disable com.brushbridge.example-template` 禁用示例，或用 `patches remove com.brushbridge.example-template` 移除安装文件。完整接口见 [补丁 API v1 中文指南](../../docs/PATCH_API_ZH.md)。
