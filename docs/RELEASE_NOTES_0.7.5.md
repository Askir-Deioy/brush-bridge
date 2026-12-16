# Brush Bridge 0.7.5 (热修版)

发布日期：2026-12-16

0.7.5 为针对部分 Windows 10 用户点击「开始转换」无响应的专项热修版（`BB-034`），完整包含 0.7.4 的全部修复与新功能。

## 修复内容

- **修复部分 Windows 10 环境点击「开始转换」无响应（`BB-034`）**：
  - `export_dir()` 改为带真实写入探测的多级回退（`BRUSH_BRIDGE_EXPORT_DIR` → 系统「文档」 → 用户「文档」 → 桌面 → 下载 → 便携程序同级目录 → 系统临时目录），彻底避免「受控文件夹访问」/ 杀毒软件文档保护 / 失效 OneDrive 重定向导致在弹出保存框前崩溃。
  - 新增 `_pick_save_file()`：当系统原生保存对话框（`IFileSaveDialog`）因第三方外壳扩展冲突抛出异常或 `<50ms` 瞬退时，自动回退至 Qt 内置保存框。
  - 给导出入口与主程序增加全局 `sys.excepthook` 异常弹窗与 `brush-bridge.log` 落盘，并对 `PermissionError` / `WinError 5` 给出明确的文档保护排查提示，杜绝静默无反应。

## 验证
- **全量自动化测试**：`pytest` 全量回归通过（`348 passed, 6 skipped`，零失败）。
