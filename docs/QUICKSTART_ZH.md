# Brush Bridge 0.7 快速开始

## 普通使用

原作者：CanderFlower · 二次开发与维护：askir。本软件完全免费开源，严禁收费倒卖。
特别鸣谢测试人员：怎见青山、红辣椒大王、小亚、77、茉莉白团、Elowen_e、希治阁，以及所有参与跨软件实机测试与反馈建议的朋友。

1. 从 [GitHub Releases](https://github.com/Askir-Deioy/brush-bridge/releases/latest) 下载用户版 MSI 并双击安装（安装目录根部有 `BrushBridge.exe`），或直接解压便携 ZIP 后运行根部的 `BrushBridge.exe`。
2. **01 选择笔刷文件**：点击“+ 打开笔刷文件...”，或把 ABR、SUT、Procreate、画世界 Pro `.bru`、SAI2 工具目录或 `.brushpkg` 主存档拖进窗口。
3. **02 勾选笔刷**：支持名称搜索、分组树筛选、全选或反选。
4. **03 选择目标格式**：选择目标格式或 `.brushpkg` 主存档，点 **开始转换** 并选择导出位置。
5. **03 便捷工具 -> 独立取色器**：支持「吸色」屏幕放大镜取色、单次精确同步及「全程同步 CSP」**主色 + 副色双色板双向实时同步**（点击双色块可切换主/副槽位、点 `⇄` 互换并同步到 CSP；右键点击「吸色」可分别手动定位主/副色块或自定义切换快捷键）。
6. **03 便捷工具 -> CSP 笔刷防卡顿轻量化（.sut 文件级）**：一键诊断 `.sut` 高密间距、超大贴图与高负载水彩边/混色参数，导出独立轻量化 `.sut` 副本（均衡模式 100% 保留 CSP 原生加密材质，绝不覆盖原文件）。
7. 在右上角打开 **「补丁 / 扩展」**，安装、管理补丁或部署绘画软件桥接。
8. 在右上角打开 **「关于 / 反馈与赞助」**，查看双作者与测试鸣谢、复制反馈邮箱、阅读第三方开源许可证（MIT / LGPL-3.0）与免责声明。

建议先导出一次“独立笔刷主存档”，以后从这份文件分别导出各软件版本。主存档不依赖源文件原来的位置，保留来源和素材，方便以后重新转换。

目标列表包含 Photoshop ABR、CSP SUT、优动漫 SUT、Procreate brushset、画世界 Pro BRU、SAI2 工具资源目录。CSP 和优动漫共用 SUT 编解码器，但软件实机验收分开记录。

“查看所选笔刷数据”展示第一支所选笔刷的参数、动态和素材描述。导出前会显示目标能力概要，结果目录同时生成 `.report.json`：逐支查看成功、失败、近似，以及尚未验证的实机状态；机器读取时可使用每支记录的 `losses` 字段筛选缺资源、目标不支持、忽略和近似。

缺少关键笔尖时请补充原图；缺少可选颗粒可勾选“允许忽略缺失颗粒”，结果报告会记录。取消在笔刷之间生效，当前正在编码的单支先完成；已经完成的结果会保留。同名输出自动换名。

Procreate 输出传到 iPad 导入；SAI2 输出目录附带安装说明。文件回读通过不代表绘画软件中已经验证，当前实际兼容情况见验收记录。

Procreate 只引用内置素材而文件本身没有图像时，程序会先查找 `BRUSHHUB_PROCREATE_ASSETS`、`BRUSH_BRIDGE_PROCREATE_LIBRARY`，以及程序旁边已有的 BrushHub 素材目录；仍找不到时，只要公共模型有可用笔尖/纹理就继续输出，并把近似写入报告。原始引用仍保存在 `.brushpkg`。

画世界 Pro 的 `.bru` 可以直接拖入读取，也可以作为目标格式导出。它主要运行在手机/平板，电脑端不会因为找不到安装位置而阻止转换；把生成的 `.bru` 传到设备后，在画世界 Pro 中选择“导入画笔”。复杂纹理、双重笔刷和混色会在报告中说明，完整来源数据仍保存在 `.brushpkg`。

## 补丁与绘画软件桥接

- 在「补丁 / 扩展 → 已安装补丁」选择「安装补丁包」或「安装补丁目录」。请仅安装可信来源的 `.bbpatch`、`.zip` 或含 `patch.json` 的目录。选中补丁可查看权限、加载状态和错误，也可禁用、启用或卸载用户目录中的补丁。
- 在「绘画软件内嵌桥接」选择已注册的桥接，检测状态、部署到绘画软件、启动或停止服务，或卸载还原。操作后查看结果和重启提示。补丁也可以在「03 便捷工具」、主窗口标签栏或独立取色器的「颜色桥接」入口提供界面。
- 遇到第三方补丁导致的启动问题，可在 EXE 所在目录运行 `.\BrushBridge.exe --safe-mode`。安全模式跳过第三方补丁的加载，可在补丁管理器中禁用问题补丁。常规启动时去掉该参数。

扩展作者可查阅 [补丁 API v1](PATCH_API_ZH.md)。

## 命令行

发布包使用 `BrushBridgeCLI/BrushBridgeCLI.exe`，开发环境使用 `.venv-win\Scripts\brush-bridge-cli.exe`：

```powershell
.\BrushBridgeCLI\BrushBridgeCLI.exe formats
.\BrushBridgeCLI\BrushBridgeCLI.exe list "我的笔刷.brushpkg"
.\BrushBridgeCLI\BrushBridgeCLI.exe convert "源笔刷.brushset" --to brushpkg -o "主存档.brushpkg"
.\BrushBridgeCLI\BrushBridgeCLI.exe convert "主存档.brushpkg" --to photoshop -o "PS版.abr"
.\BrushBridgeCLI\BrushBridgeCLI.exe convert "主存档.brushpkg" --to udongman -o "优动漫版.sut"
.\BrushBridgeCLI\BrushBridgeCLI.exe convert "主存档.brushpkg" --to procreate -o "iPad版.brushset"
.\BrushBridgeCLI\BrushBridgeCLI.exe convert "主存档.brushpkg" --to sai2 -o "SAI2版.saitdat"
.\BrushBridgeCLI\BrushBridgeCLI.exe convert "主存档.brushpkg" --to huashijie -o "画世界Pro版.bru"
```

SAI2 生成的是同名目录和工具/素材文件；不是一个所有信息都内嵌的 `.saitdat`。可用 `--only 0,2-4` 选择笔刷，`--ignore-missing-optional` 显式忽略缺少的可选颗粒。退出码：0 全部成功，2 部分成功，1 全部失败或输入错误。

## 开发、验证和构建

使用独立 Python 3.11，创建项目虚拟环境并安装 `.[dev]`。Qt 只需要 `PySide6-Essentials`；无需 WebEngine 等大型附加组件。

```powershell
py -3.11 -m venv .venv-win
.\.venv-win\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv-win\Scripts\python.exe -m brush_bridge.gui.app
.\.venv-win\Scripts\python.exe -m pytest -q
.\.venv-win\Scripts\python.exe scripts\verify_routes.py --out examples\verification
.\.venv-win\Scripts\python.exe scripts\build_exe.py
```

构建产物为 `dist/BrushBridge/` 与 `dist/BrushBridgeCLI/` 两个可直接运行的目录；同时会同步出本机预览目录 `build/BrushBridge/` 与 `build/BrushBridgeCLI/`，可以在正式组装发布包前直接打开其中的 EXE。不依赖 PyInstaller 临时解压。原创示例和文件级兼容记录在 `examples/verification`，文件规范在 `docs/BRUSHPKG.md`。

实机回填表在 `examples/experiments/实机回填表.xlsx` 和 `实机回填表.csv`，填写说明在同目录的 `实机回填表说明.md`。
