# Brush Bridge 0.7.1

发布日期：2026-12-09

0.7.1 针对用户反馈的 **Photoshop 2024 导入转换后的 `.abr` 报错“版本不兼容”** 问题，基于 761 支多版本原生 Adobe Photoshop 预设逐字节比对，彻底修复 5 处底层二进制与描述符缺陷（`BB-022`）。

## 修复内容（`BB-022`）

- **修复纹理段 `8BIM patt` VMAL 截断硬缺 92 字节**：
  - 原生 Photoshop 的 `patt` VMAL（`nch=24`）固定要求 `26` 个通道槽（1 个写入灰度通道 + 25 个空槽）；旧版仅写出 `3` 槽，导致所有带纹理/纸纹/颗粒的笔刷在严格边界检查下被拒。现已补齐完整 `26` 槽，并让 `encode_channel()` 在 PackBits RLE 与未压缩 `comp=0` 间自动择优，避免噪点纹理膨胀或行长溢出。
- **修复散布伪键 `"Sctr"` 与缺失 `"scatterDynamics"`**：
  - 移除 Photoshop 不存在的 `"Sctr"` 键，改为原生 `scatterDynamics.jitter`（同时修复顶层与 `dualBrush`）；读入侧同步改为优先读取 `scatterDynamics.jitter`（并保留旧 `"Sctr"` 兼容回退），一并修复此前读取原生 PS 散布笔刷丢散布的问题。
- **对齐原生 v6.2 描述符结构与完整 `toolOptions`**：
  - `usePaintDynamics=True` 时按原生顺序写出全部 4 项 `prVr / opVr / wtVr / mxVr`；关闭各项动态时不再写出冗余子键；移除 `computedBrush` 内部非法的 `Nm  `；对齐 `szVr.Mnm = 0.0`。
  - 补全 `PbTl` 与橡皮 `ErTl` 的完整原生 v6.2 工具选项（与 `MixB` 一致）；默认普通画笔（正常模式、100% 不透明度与流量）对齐原生直接省略 `toolOptions`。
- **全参数安全钳位、未来版本兼容与旧版损坏 `.abr` 自动修复**：
  - 钳位笔尖尺寸（≤ 5000px）、纹理尺寸（≤ 4096px）、直径/间距/圆度/角度/缩放/对比度/不透明度/流量以及合法的 10 种纹理混合模式，防止越界值或 `NaN/Inf`。
  - `prefer_native` 透传前新增结构与 `patt` VMAL 完整性校验，导入旧版 Brush Bridge 导出的残缺 `.abr` 并重导出时会自动重建修复。
  - `parse()` 与 `sniff()` 读入版本范围放宽至 `v6–v12`。

## 验证

- **多版本/多格式实测校验**：覆盖 32 个源文件共 907 支真实笔刷（PS CS3/CS4 v6.2、PS CC v6.2、PS 2023 `Brushes.psp` v10.2、Procreate 5–5.4、Krita 4/5、GIMP）× 两种导出模式 = **1,814 次导出，0 错误**。
- **全量单元测试**：`pytest` 全量回归通过（`192 passed, 5 skipped`，含新增 6 项 ABR 结构与修复回归单测）。
