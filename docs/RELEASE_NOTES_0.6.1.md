# Brush Bridge 0.6.1

发布日期：2026-12-01

0.6.1 在 0.6.0（构成主义海报排版 + `#0D0D18` 深海暗蓝互动星空 + 毛玻璃界面、V-HSV 取色器双向联动、Procreate → Krita 湿混与动态纹理修复）的基础上，修复笔刷名称含尾空格、尾点、特殊字符或 Windows 保留设备名导致导出失败的通病（`BB-019`）。

## 修复内容（`BB-019`）

- **修复笔刷名称含尾空格导致 SAI2 导出报错 `[Errno 2] No such file or directory`**：
  - 根因：单笔刷导出默认文件名未经过 `safe_filename()` 清洗，当笔刷内部名称末尾带空格（如 `"嘉玛   画笔 "`）或句点时，SAI2 剥离 `.saitdat` 后将其直接用作输出文件夹名；Windows 创建目录时会静默去掉末尾空格/句点，导致随后写入子文件失败或目录文件匹配丢失。
  - 同时排查出同一根因会影响**全部目标格式**：笔刷名含 `:`、`*`、`?`、`/`、`\` 或 Windows 保留设备名（`NUL`/`CON`/`AUX`/`PRN`/`COM1-9`/`LPT1-9`）时，导出任意格式均可能触发路径拆分或 `WinError 123` / `WinError 3` 崩溃。
- **全链路路径清洗加固**：
  - `brush_bridge/core/system.py`：加固 `safe_filename()`（120 字符截断后再次清理尾空格/句点、过滤 `\x7f`、转义 Windows 保留设备名），新增 `safe_output_path()` 统一清洗导出路径末端名称。
  - `brush_bridge/gui/app.py`：主导出保存对话框默认文件名接入 `safe_filename()`。
  - `brush_bridge/core/reporting.py` & `brush_bridge/core/convert.py`：GUI / CLI / API 导出入口统一清洗输出路径与报告文件名，并用规范化路径收集目录产物。
  - `brush_bridge/formats/sai2.py` & `brush_bridge/formats/images.py`：目录型编码器直接写入时亦对目标目录名执行安全清洗。

## 验证

- **样本复现验证**：使用报错样本 `jiama.abr` 及 8 组边界名称（尾空格、尾点、`/`、`:*`、`CON`、`NUL`、超长截断尾空格、含版本号小数点）对全部 11 种可写格式完成导出与结构回读验证，全部通过。
- **单元测试**：`pytest` 全量回归通过（含新增的 3 项路径清洗、全格式导出与 GUI 保存框回归测试）。
