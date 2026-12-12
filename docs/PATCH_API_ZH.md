# Brush Bridge 补丁 API v1

## 平台定位

Brush Bridge 主程序采用 MIT 许可证，负责笔刷格式转换、扩展管理和本机桥接。实验性、第三方或平台专属能力可以独立发布为 `.bbpatch`，包括目标软件允许分发的插件和脚本。主仓库和官方分发包无需引入第三方 SDK、商业素材或第三方插件二进制。

桥接以绘画软件本体为中心。画师在原软件的画布、滤镜菜单、动作或 Docker 中操作和预览。Brush Bridge 负责查询安装状态、部署文件、备份、卸载和按需提供本机计算。把操作反馈、撤销和预览留给绘画软件，可以保持画师现有的操作流程。

## 补丁目录、发现和兼容性

```text
patch.json
plugin.py
helpers.py
LICENSE
README.md
native/
    ... 由作者提供且可合法分发的目标软件组件
```

补丁入口可以放在子目录，例如 `src/plugin.py`。同一补丁内用 `from . import helpers` 导入入口同级或补丁根目录的辅助模块。宿主为每个入口分配独立模块名，模块注册期间也可以查询已加载的宿主编解码器。

| `patch.json` 字段 | 类型 | 要求和用途 |
| --- | --- | --- |
| `id` | 字符串 | 必填。匹配 `^[a-z0-9][a-z0-9._-]{1,63}$`。选择可作为跨平台目录名的稳定 ID，建议反向域名形式。 |
| `name` | 字符串 | 必填。面向用户的名称。 |
| `version` | 字符串 | 必填。补丁版本，建议 `1.0.0` 形式。 |
| `api_version` | 字符串 | 必填，当前为 `"1"`。 |
| `entry` | 字符串 | 必填。补丁根目录内的 `.py` 文件，使用 `/` 分隔。禁止绝对路径、盘符、`..`、链接和目录跳转。 |
| `min_app_version` | 字符串 | 选填。最低 Brush Bridge 版本，沿用更新器的数值段比较，例如 `0.7.2`。 |
| `author` | 字符串 | 选填。作者或团队名称。 |
| `license` | 字符串 | 选填。许可标识，例如 `MIT`。随发布包附上实际许可文件。 |
| `description` | 字符串 | 选填。功能用途。 |
| `target_apps` | 字符串数组 | 选填。目标应用 ID，例如 `["csp", "krita"]`。 |
| `capabilities` | 字符串数组 | 选填。向用户说明功能，例如 `["app_bridge", "ipc"]`。 |
| `homepage` | 字符串 | 选填。项目或支持页面。 |
| `permissions` | 字符串数组 | 选填。说明实际访问需求，例如 `["patch_storage", "loopback_ipc"]`。该字段用于披露。 |

未提供的可选字符串默认为空字符串，数组在 Python 中转换为元组。API 版本不匹配或宿主版本低于最低要求时，安装会报错，发现到的目录会显示 `incompatible`。清单格式错误显示 `error`。

宿主扫描每个位置的直接子目录，查找其中的 `patch.json`。遇到同一个补丁 ID，按以下顺序选择第一个有效清单。

1. `BRUSH_BRIDGE_PATCH_DIR` 中的目录，按系统路径分隔符拆分。Windows 使用 `;`，其他常见平台使用 `:`。
2. 便携目录。打包运行时是 EXE 同级的 `patches/`，源码运行时是仓库根目录的 `patches/`。
3. 用户目录。Windows 默认是 `%LOCALAPPDATA%\BrushBridge\patches`，其他平台默认是 `~/.local/share/brush-bridge/patches`。`BRUSH_BRIDGE_PATCH_HOME` 可以指定用户补丁目录。

`.bbpatch` 或 `.zip` 通过图形界面或安装命令解包后才参与发现。启用状态按补丁 ID 记入用户目录旁的 `patches_state.json`。嵌入宿主可以用 `PatchManager(state_file=...)` 指定状态文件。补丁在没有状态记录时默认启用。

遇到启动或转换异常，可运行 `BrushBridge.exe --safe-mode` 启动图形界面，运行 `brush-bridge-cli --safe-mode patches list` 查看命令行状态，或设置 `BRUSH_BRIDGE_SAFE_MODE=1` 后启动程序。安全模式下跳过所有第三方补丁的 Python 入口，仍可查询清单和禁用问题补丁。

## 图形界面补丁管理

主窗口右上角的「补丁 / 扩展」提供两个标签页。补丁以当前用户本地权限运行，请仅安装可信来源的补丁包或目录。

- **已安装补丁**显示所有发现的补丁、来源、加载状态、清单、已注册项目和加载错误。可安装 `.bbpatch`、`.zip` 或含 `patch.json` 的目录，也可启用、禁用或重新扫描。用户补丁目录中的已安装补丁可在此卸载。「打开补丁目录」打开用户补丁目录。
- **绘画软件内嵌桥接**列出已注册的 `AppBridge`。选择一项可查看检测结果和安装路径。可部署、卸载还原、启动或停止服务，操作后会重新检测并显示结果和重启提示。补丁提供的 `configure_widget(parent)` 会显示在桥接详情中。需要移除绘画软件里的部署文件时，请先对该桥接使用「卸载还原」，再卸载补丁包。

安装、启用、禁用、卸载和重新扫描后，主窗口会刷新扩展界面和可选导出格式。正常退出时，宿主卸载补丁并关闭本机 IPC 服务，清理会话的 `bridge.json`。

## Python 扩展 API

将注册逻辑放在 `register(ctx: PatchContext)` 中。宿主卸载时会移除登记过的项目，并调用可选的 `unregister(ctx)`。补丁自己打开的文件、启动的线程、监听器或子进程由 `unregister` 释放。卸载补丁运行时注册与从目标软件移除已部署的文件是两个独立操作，后者由桥接的 `undeploy` 执行。

| `PatchContext` 成员 | 用途 |
| --- | --- |
| `manifest`、`patch_id`、`root` | 当前清单、补丁 ID 和补丁资源根目录。 |
| `host_version`、`api_version` | 宿主版本和补丁 API 版本字符串。 |
| `storage_dir` | 状态文件所在目录下的 `patch_data/<id>/`，用于写配置、日志或备份。 |
| `get_config() -> dict[str, Any]` | 从 `storage_dir/config.json` 读取配置。首次读取返回空字典。 |
| `save_config(config) -> None` | 原子替换配置对象。数据须能编码为 JSON。 |
| `logger` | 补丁专用的 Python `logging.Logger`。 |
| `register_codec(inst: FormatCodec)` | 注册文件格式编解码器实例。 |
| `register_app_adapter(inst: AppAdapter)` | 注册应用检测和导入适配器实例。 |
| `register_brush_transform(spec: BrushTransform)` | 注册笔刷模型转换钩子。 |
| `register_app_bridge(bridge: AppBridge)` | 注册绘画软件原生桥接实例。 |
| `register_ipc_handler(method_name, handler)` | 注册本地 RPC 方法。 |
| `register_utility_card(spec: UiCardSpec)` | 注册便捷工具卡片。 |
| `register_tab(spec: UiTabSpec)` | 注册独立标签页。 |
| `register_color_bridge(spec: ColorBridgeSpec)` | 注册以目标应用为中心的颜色工具入口。 |
| `ensure_ipc_server() -> LocalIpcServer \| None` | 补丁注册完成后按需启动 IPC。没有方法或处于安全模式时返回 `None`。 |

注册项应采用稳定、带前缀的 ID。已有的内置编解码器和适配器 ID 不能被补丁覆盖。宿主会把冲突记录为注册失败并撤销该补丁已经完成的注册。

### 编解码器与应用适配器

`FormatCodec.sniff(path)` 应快速判定格式，匹配时返回 `FileInfo`。填好 `extensions`，实现 `read(path)`，如支持写入再设置 `can_write = True` 并实现 `write(brushes, out_path, **options)`。读入器沿用宿主的来源封存，写入器沿用编辑后停止回放原生参数的保护。

`AppAdapter.detect()` 返回 `list[AppInstall]`，并通过 `native_format` 与 `import_formats` 描述目标软件可导入的格式。根据目标软件能力选择实现 `list_brushes`、`install` 或 `install_files`。

```python
from brush_bridge.core.model import Brush
from brush_bridge.core.patches import PatchContext
from brush_bridge.core.plugin import AppAdapter, FileInfo, FormatCodec


class BrushNameCodec(FormatCodec):
    id = "example.brush-name"
    name = "笔刷名文本"
    extensions = (".bname",)

    def sniff(self, path):
        if path.is_file() and path.suffix.lower() == ".bname":
            return FileInfo(path, self.id, self.name)
        return None

    def read(self, path):
        return [Brush(name=name.strip()) for name in path.read_text(encoding="utf-8").splitlines()
                if name.strip()]


class ExamplePainter(AppAdapter):
    id = "example.painter"
    name = "示例绘画软件"
    native_format = BrushNameCodec.id
    import_formats = (BrushNameCodec.id,)

    def detect(self):
        return []  # 在真实补丁中返回已核实的应用实例。


def register(ctx: PatchContext) -> None:
    ctx.register_codec(BrushNameCodec())
    ctx.register_app_adapter(ExamplePainter())
```

### 笔刷转换钩子

`BrushTransform(id, patch_id, name, description, stage, targets, fn)` 接受笔刷与选项字典。`targets=None` 匹配所有格式，指定元组时按 codec ID 匹配。`fn(brush, options)` 可以修改传入副本并返回 `None`，也可返回替换用的 `Brush`。选项包含 `stage`、`target`、`patch_id`。配置从闭包中的 `ctx.get_config()` 取得。

Phase 1 的 `export_detailed()` 在来源准备后、写入目标格式前运行 `pre_export`，包括 CLI 的 `convert`。`.brushpkg` 主存档保留原模型。宿主也接受 `post_read` 注册，自建读入流程可在解码后显式调用 `apply_brush_transforms(brush, "post_read", target=codec_id)`。内置读入器目前不会自动调用这一阶段。

```python
from brush_bridge.core.patches import BrushTransform


def register(ctx):
    def clamp(brush, options):
        limit = ctx.get_config().get("max_size_px", 512)
        if brush.size_px > limit:
            brush.size_px = limit
            brush.warn(f"已截断至 {limit:g} px")

    ctx.register_brush_transform(BrushTransform(
        "example.limit", ctx.patch_id, "限制笔刷尺寸", "限制 CSP 导出尺寸",
        "pre_export", ("csp",), clamp,
    ))
```

钩子发生异常时，宿主丢弃该钩子的部分修改，并把补丁 ID、钩子 ID 和错误写入逐支报告。

### 绘画软件原生桥接

`AppBridge` 负责部署与运行状态，`AppAdapter` 负责应用识别和笔刷数据导入。同一个补丁可以同时注册两类实例。

声明 `id`、`app_id`、`name`、`description`、`bridge_kind`。桥接类型为 `native_plugin`、`script`、`ipc_daemon` 或 `overlay`，其中前三种通常适合把操作留在绘画软件内。`version` 默认是 `"1.0.0"`，`patch_id` 由宿主填入。

| 方法 | 合约 |
| --- | --- |
| `detect_status(ctx) -> BridgeStatus` | 只读检测。返回 `installed`、`active`，可带 `target_app_running`、`install_path`、`summary`、`details`。已部署文件和已确认的应用内运行状态应分别报告。 |
| `deploy(ctx, **options) -> BridgeActionResult` | 按用户明确选择的目标软件实例部署。覆盖现有文件前备份，重复运行时检查版本和内容。 |
| `undeploy(ctx) -> BridgeActionResult` | 移除该桥接实际部署的文件，按需要恢复备份。保留其他插件与用户素材。 |
| `start_bridge(ctx) -> BridgeActionResult` | 可选。启动本补丁所需的服务，并将本会话的描述文件位置交给绘画端。 |
| `stop_bridge(ctx) -> BridgeActionResult` | 可选。停止本补丁自行启动的资源。 |
| `configure_widget(parent) -> Any` | 可选。返回桥接设置控件，默认返回 `None`。 |

`BridgeActionResult` 包含布尔值 `ok`、用户可读说明 `message`，以及可选的 `paths`、`backup`、`needs_app_restart`。文件备份可复用 `brush_bridge.core.system.backup`。可通过图形界面执行桥接操作，或用 `patches bridges` 在命令行列出已注册的桥接。示例展示部署、检测、启动和卸载调用。见 [ExampleCspBridge](../examples/patch_template/plugin.py)。

### 本机回环 IPC

1. 补丁在 `register(ctx)` 中调用 `ctx.register_ipc_handler("vendor.method", handler)`。`handler(params)` 接受 JSON 对象或数组，返回可序列化为 JSON 的结果。
2. 宿主或桥接在注册结束后调用 `ensure_ipc_server()` 或 `start_ipc_server()`。至少有一个已注册方法时才绑定 `127.0.0.1:0`，由操作系统选择端口。
3. 读取 `server.descriptor_path` 指向的 `bridge.json`。默认路径形如 `<state_dir>/runtime/<会话目录>/bridge.json`，也可使用 `PatchManager(runtime_dir=...)` 指定本会话专用目录。部署端和绘画插件应约定如何传递描述文件路径，例如由插件的配置选择会话描述文件。宿主正常卸载补丁时关闭服务并删除描述文件。

描述文件包含 `pid`、`host`、`port`、`token`、`api_version`、`methods`。每次启动生成新令牌。把描述文件保存在当前用户可控目录，日志和诊断报告只记录端口与方法名。

传输是 TCP 上的 UTF-8 JSON-RPC 2.0 行协议。每次请求和响应各占一行，以 LF 结束。客户端应发送字符串或整数 `id` 来匹配响应。v1 按单请求对象处理，批量请求和通知语义不在此传输协议范围内。空闲读超时为 5 秒，单个请求行最大 1 MiB。

```json
{"jsonrpc":"2.0","id":1,"method":"example.ping","params":{"message":"你好"},"token":"从 bridge.json 读取"}
```

```json
{"jsonrpc":"2.0","id":1,"result":{"pong":true,"echo":{"message":"你好"}}}
```

错误响应包含 `error.code` 和 `error.message`。无效 Token 为 `-32001`，未知方法为 `-32601`，参数类型错误为 `-32602`，处理函数异常为 `-32603`。可运行的客户端见 [示例补丁说明](../examples/patch_template/README.md)。

IPC 处理器运行在连接线程中。对多连接共享的数据加锁，并把画布提交调度到绘画软件自己的线程。预览只传必要的参数或受界定的数据块，对滑杆事件做合并并忽略过期结果。连接失败时保留绘画端可用的本地预览或原图。服务关闭会断开客户端连接，已经进入回调的工作由补丁自己取消或收尾。

### UI 扩展与持久化

`UiCardSpec` 和 `UiTabSpec` 使用 `(id, name, description, factory, patch_id="")`。`ColorBridgeSpec` 另有 `app_id`，用于指出颜色工具对应的绘画软件。通过 `factory(parent) -> QWidget` 创建界面控件。宿主可能多次调用工厂，创建时应使用传入的 `parent`。

- `UiCardSpec` 在「03 便捷工具」中添加卡片，位于 CSP 笔刷轻量化工具下方。
- `UiTabSpec` 在主窗口的三个内置标签页之后添加标签页。
- 注册 `ColorBridgeSpec` 后，独立取色器会在底部显示「颜色桥接」按钮。点击后打开窗口，按标签页展示颜色桥接控件。

```python
from brush_bridge.core.patches import ColorBridgeSpec, UiCardSpec, UiTabSpec


def make_widget(parent):
    from PySide6.QtWidgets import QLabel
    return QLabel("请在 Krita 的工具面板进行颜色调整", parent)


def register(ctx):
    ctx.register_utility_card(UiCardSpec("example.card", "桥接状态", "查看连接状态", make_widget))
    ctx.register_tab(UiTabSpec("example.tab", "桥接设置", "编辑补丁配置", make_widget))
    ctx.register_color_bridge(ColorBridgeSpec(
        "example.color", "Krita 颜色桥接", "管理 Krita 中的颜色工具", make_widget, app_id="krita"))
```

调用 `list_utility_cards()`、`list_tabs()`、`list_color_bridges()` 获取已注册的描述。宿主会在相应位置显示工厂错误，并继续挂载其他扩展。用 `get_config()` 与 `save_config()` 持久化参数，避免把配置写入补丁安装目录。覆盖安装、禁用和移除补丁包都会保留已有配置。

## 在绘画软件内实现桥接

### Clip Studio Paint EX

- **应用内功能。** 用 CELSYS 官方 C/C++ Filter Plug-in SDK 和 `TriglavPlugIn` 接口构建 Windows `.cpm`。由滤镜菜单进入，在 SDK 提供的滤镜预览流程中接收参数并刷新画布效果。可从曲线 LUT、色相饱和度、色彩平衡和选区局部滤镜入手，分别验证预览、确认和取消。该公开 SDK 面向 EX 的滤镜入口，未提供替换内置多图层液化工具或主笔刷渲染引擎的公开接口。iPad 版不支持添加这类插件。[CELSYS 插件与 SDK](https://www.clipstudio.net/ja/sdk/) · [官方 SDK 下载](https://www.clipstudio.net/ja/dl/cspsdk/)
- **由桥接管理部署。** `detect_status` 核实用户选中的桌面 EX 安装、平台、架构和插件版本。`deploy` 按该版本官方支持的安装方式准备合法取得的 `.cpm`。只有目标目录和许可都允许直接复制时才写入，并在覆盖前备份。需要商店或用户安装步骤时，返回安装说明和合法来源。`undeploy` 根据安装记录删除本补丁的文件或恢复备份。[CELSYS SDK 使用许可](https://www.clipstudio.net/ja/dl/cspsdk_term/)
- **按需协同计算。** 简单参数调整在 CSP 滤镜内即时更新，耗时的 LUT 或局部参数计算可由 `.cpm` 的后台任务用回环 RPC 委托给 Brush Bridge。返回结果后由滤镜预览流程更新画布，把超时、取消与快速连续调节纳入测试。用单图层、受限选区、有透明像素和大图四类样本验证实际预览和最终提交。

### Krita

- 将插件包和同名的 `.desktop` 元数据放入所选 Krita 用户资源目录的 `pykrita/`。可引导用户从 Krita 的资源管理入口确认该目录。部署前检查同名目录和文件，备份需要替换的版本并提示用户在 Python 插件管理器启用和按要求重启。[Krita Python 插件指南](https://docs.krita.org/en/user_manual/python_scripting/krita_python_plugin_howto.html)
- 在 Krita 中用 `Extension` 和 `DockWidgetFactory` 提供动作、Docker 或图层工具。只有 Krita 插件在 Krita 进程中使用 `krita` API。由后台线程发起 IPC，响应交回 Krita 线程后修改活动文档或更新预览。[Krita Python 插件与 Docker 示例](https://docs.krita.org/en/user_manual/python_scripting/krita_python_plugin_howto.html#creating-a-docker)

### Photoshop

- **UXP 插件。** 用 Adobe 的 UXP 开发和分发流程打包 `.ccx`，由 `deploy` 引导用户走受支持的安装流程。面板和文档操作在 Photoshop 内运行。UXP 的网络接口是 HTTP 和 WebSocket 客户端。若需要连接 API v1 的原始 TCP 行协议，应由补丁另行提供兼容的本地辅助进程或传输适配，并在 UXP 清单声明对应网络权限。[Adobe UXP 分发](https://developer.adobe.com/developer-console/docs/guides/plugins/plugin-distribution) · [Adobe UXP 网络接口](https://developer.adobe.com/photoshop/uxp/guides/uxp_guide/uxp-misc/network-io/)
- **脚本和二进制滤镜。** `.jsx` 适合应用内动作和自动化，可通过「文件 → 脚本 → 浏览」选择脚本，或按目标版本支持的方式安装。Windows 的 `.8bf` 滤镜使用兼容架构的原生插件和 Adobe 支持的 Plug-ins 目录。记录每个由补丁写入的文件、备份和重启需求。[Adobe Photoshop 脚本](https://helpx.adobe.com/photoshop/desktop/automate-tasks/automation-settings-and-presets/automate-photoshop-with-scripts.html) · [Adobe Photoshop 插件目录](https://helpx.adobe.com/photoshop/desktop/troubleshoot/tool-feature-issues/photoshop-plug-in-folder-locations.html)

### PaintTool SAI 2

将这类桥接定位为工具和素材部署器。先检测实际的 SAI2 用户数据目录，根据本机版本与用户选择确定工具组、`brushfom` 和 `brushtex` 位置。关闭目标程序后，备份将改动的工具、配置及同名素材，再部署成套文件并记录映射。在 SAI2 重新打开后，从它自己的工具面板检查名称、笔尖、纹理和笔迹。卸载时依据记录处理本次部署的文件和备份。[SYSTEMAX 的 SAI2 安装与用户数据说明](https://www.systemax.jp/en/sai/devdept.html)

## 打包、调试与发布

```powershell
python -m zipfile -c example.zip examples/patch_template/patch.json examples/patch_template/plugin.py examples/patch_template/README.md examples/patch_template/LICENSE
Move-Item -LiteralPath example.zip -Destination example.bbpatch
python -m brush_bridge.cli patches install example.bbpatch
python -m brush_bridge.cli patches list
python -m brush_bridge.cli patches bridges
python -m brush_bridge.cli patches disable com.brushbridge.example-template
python -m brush_bridge.cli --safe-mode patches list
python -m brush_bridge.cli patches enable com.brushbridge.example-template
python -m brush_bridge.cli patches remove com.brushbridge.example-template
```

将清单置于 ZIP 根目录。首次调试可直接安装未打包的目录，也可以把它放进任一发现路径。归档安装会先验证清单、路径与总解压大小（上限 256 MiB），在目标所在卷暂存整个目录后再发布。链接、盘符、绝对路径、上级目录和冲突路径会被拒绝。CLI `remove` 操作用户安装目录，环境变量或便携目录中的补丁可先禁用再从原位置移走。

`patches list` 会显示 `discovered`、`loaded`、`disabled`、`safe_mode`、`incompatible` 或 `error` 状态。入口导入、注册与卸载回调的错误会写入日志和相应记录，宿主会清理部分注册。排查时先用安全模式确认内置功能，再逐个启用补丁并观察日志。扩展作者应分别验证归档安装和文件回读、目标软件安装和原位 UI，以及画布预览和最终笔迹。

补丁是以当前用户权限执行的 Python 代码。会话 Token 保护回环服务的请求，`permissions` 帮助用户审查补丁行为。只安装来源可信的补丁，发布时附上源代码位置、用途、访问路径、依赖和许可。绘画软件 SDK、原生组件、商标和素材按各自条款使用。向主仓库提交宿主代码或通用示例时保留 MIT 许可，厂商 SDK 和受限制的二进制应按厂商协议独立取得与分发。
