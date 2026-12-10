# 2026-12-10 综合反馈排查与修复记录

## 反馈摘要
1. Windows `.msi` 安装包疑似因无数字签名被 Windows Defender / SmartScreen 拦截导致无法安装（`BB-023`）。
2. SAI2 笔刷导出后用内置导入功能导入不进去，且出现奇怪分组（样本 `妈妈勾线笔.sut`）（`BB-024`）。
3. 画世界 Pro 自制素材 `.bru` 无法识别（样本 `77自调水彩.bru`）（`BB-025`）。
4. Procreate `.brushset` 直转 CSP `.sut` 存在异常，先转 `.abr` 再导入 CSP 反而正常（`BB-026`）。
5. 希望新增可自由开关/关闭提醒的启动更新检查与更新公告推送功能。

## 根因定位与修复内容

### 1. 画世界 Pro v8 自制素材 `.bru`（`brush_bridge/formats/huashijie.py`）
- 逐字节剖析 `77自调水彩.bru`（`0x3a09bc` 字节）发现：v8 每条记录均以 50 字节前缀起头，其中 `+8` 为 `metadata_len`、`+12/+16/+20` 为三段嵌入式 PNG 长度、`+24` 为 `rec_end`。
- 原 `_records()` 忽略 PNG 段并假设 `metadata_end + 50` 为下一条记录，同时 `list_refs()` 对无预览图记录调用 `_image(b"")` 直接抛异常。
- 修复：按 50 字节前缀精确步进至 `rec_end`；结合 field 6（`pt\d+` 内置形状）、field 7（`ps\d+` 内置纸纹）与 PNG 尺寸分类提取自定义笔尖/纸纹（黑墨透明 PNG 合成白底灰度纸纹），保留 `roundness`（field 24），并修复 `list_refs()` 缩略图安全回退。`77自调水彩.bru` 11/11 支笔刷全部正常识别，提取到 `77流动水彩`/`77水润双色` 的 `2048×1429` 自制纸纹。

### 2. SAI2 导出分组与内置导入工具（`formats/sai2.py`、`apps/sai2.py`、`gui/app.py`）
- 核对本机 SAI2（2020-06-17）实机设置，导出的 `1.saitdat` 与原生格式逐键一致。
- 根因：
  1. `03 便捷工具` 原先只有操作“已装本地笔刷”的按钮，缺少导入外部导出的 SAI2 笔刷包文件夹/文件的入口；
  2. `list_settings()` 对无 `_*.saitgrp` 的独立导出包强行拼出 `自定义工具 / 普通` 假分组；
  3. `register_tools()` 仅扫当前目录，未排查 `bak/` 和 `_0.saitset` 已有组号。
- 修复：
  - `03 / SAI2 笔刷管理` 新增「自动检测」、「导入笔刷包(文件夹)…」、「导入笔刷文件…」（支持 `.saitdat`/`.bmp` 及 `.sut`/`.abr`/`.brushset`/`.bru` 直导）与自动读取本机已有工具组名的下拉框；
  - 独立导出包不伪造分组，`register_tools()` 避开 `bak/` 与 `_0.saitset` 已用组号并设置 `newgid=0`；
  - 更新 `安装说明.txt` 指引。

### 3. Procreate `.brushset` 直转 CSP `.sut`（`formats/csp.py`、`formats/csp_material.py`）
- 对比本机 `EditImageTool.todb` 中 CSP 原生导入 `.abr` 的 `Variant` 参数（`Sampled Brush 4 3` / `Sampled Brush 37 3` 等）与 `海怪基础笔刷.brushset`、`不不-低压感-HB上上铅.brush` 定位 4 处实质缺陷：
  1. **散布粒子压感/随机大小缺失**：`BrushUseSpray=1` 时原先未写 `BrushSpraySizeEffector`，导致所有带散布（`scatter >= 0.1`）的 Procreate 笔刷压感粗细完全失效；现已同步写入 `BrushSpraySizeEffector` 并在回读时兼容读取。
  2. **联动双重笔刷尺寸畸变**：Procreate 组合笔刷开启 `link_size=True` 时 `Sub01` 的 `paintSize` 为历史残留值（如主笔刷 9.7px、副笔刷 279.4px）；现按主笔刷尺寸对齐 `DualSize`。
  3. **混色参数误开/空转**：干笔刷因 Procreate 浮点残留（如 `mix=0.002`）误开 `BrushUseWaterColor=1`（阈值改为 `>= 0.01`）；而真实拉色混色笔刷原先写出死值 `100/100/0`，现映射为有效 `BrushMixColorExtension` 与 `BrushMixColor`。
  4. **素材 `catalog.xml` 版本过高**：原先硬编码 `version="5.1.2"`，现按目标 `Manager.Version` 输出 `1.13.0` / `2.0.0` / `5.1.2`。

### 4. 可开关的更新检查与公告推送（`core/updater.py`、`gui/app.py`、`site/update.json`）
- 启动后延迟异步静默拉取官网静态清单 `https://brush.fallencinder.online/update.json`（国内直连无须代理，GitHub Releases API 作兜底），不上传任何遥测或本机信息。
- 发现新版本时弹出 `UpdateNoticeDialog` 展示更新公告，提供「前往官网更新」「国内网盘分流」「跳过此版本」「不再提醒」「稍后再说」；用户也可随时在右上角「关于 / 反馈与赞助」中勾选/取消「启动时自动检查更新并推送公告」或点击「立即检查更新」。

### 5. MSI Per-User 打包与官网防护指引（`scripts/build_msi.py`、`site/index.html`）
- `build_msi.py` 改为默认 `--scope user`（安装至 `%LOCALAPPDATA%\BrushBridge`，设置 `PID_WORDCOUNT=10` 免 UAC、`PID_PAGECOUNT=500`、`MSIINSTALLPERUSER=1`、按版本生成 `ProductCode` + 固定 `UpgradeCode`）。
- 官网 `site/index.html` 将免安装便携版 `.zip` 设为首选主按钮，新增 Windows SmartScreen 拦截解除锁定与 SHA-256 核对说明。

### 6. 大于 256 MiB 源文件转换失败（`BB-027`：`core/storage.py`、`core/plugin.py`、`core/reporting.py`、`formats/brushpkg.py`）
- 根因：`core/storage.py` 的 `seal_source()` 在每次 `read()` 与 `export_detailed()` 时无条件执行 `path.read_bytes()` 写入可选的 `source.snapshots`，并硬性限制 `st_size <= 256 MiB`（超出即抛 `ValueError("源文件超过 256 MiB 存档限制")`）；同时打开多笔刷大包时还会按笔刷数量重复读取整包，造成严重内存暴涨。
- 修复：
  - 将可选整包快照嵌入阈值设为 `MAX_SNAPSHOT_BYTES = 64 MiB`，超过阈值时**直接跳过可选原始整包快照**而正常完成指纹封存与全量笔刷转换（不再报错，也不把几百 MB 原文件读入内存）；
  - `export_detailed()` 对非 `.brushpkg` 目标关闭快照嵌入（`embed_snapshot=(cid == "brushpkg")`），同批次读取共享 `snapshot_cache` 避免重复 I/O；
  - `formats/brushpkg.py` 将单成员/总量上限提升至 `512 MiB / 4 GiB` 并启用 `Zip64`；
  - `core/reporting.py` 改为 4 MiB 分块流式计算输出文件 SHA-256，防止大包生成报告时内存飙升。
- 实测：真实构造 `264 MiB` 的 `.brushset`（Zip64）和 `264 MiB` 的 `.abr`（`mmap`），均正常打开并成功转换至 `.sut` / `.abr` / `.brushpkg`。
