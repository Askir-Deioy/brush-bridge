# FB-2026-11-29-01：Procreate 转 Krita 无法涂出、开关涂抹长度与动态纹理图案错误

日期：2026-11-29。关联问题：BB-017。

## 原始反馈摘要

用户反馈 Procreate 笔刷包转换导出为 Krita `.bundle` 导入后：
- 序号 **18**、**24**、**25**、**31** 笔刷导入 Krita 后无法涂出来，或需调节效果强度 / 反复开关「涂抹长度」后才有用，且重新导入修改后的文件仍需重新开关一次。
- 序号 **18** 调整能涂后会在画布上出现重复的奇怪环形图案（原 Procreate 的动态纹理效果）。

## 登记样本（仅保存元数据，不复制进仓库）

| 文件名 | 大小 | SHA-256 | 说明 |
|---|---:|---|---|
| `褶皱笔刷(1).brushset` | 9,755,943 | `B1212910DDA5A1113B5157C2B4D3308D3389AB906C87E9F6861D276EAA12AD46` | 32 支 Procreate 源笔刷 |
| `有问题的Bundle.bundle` | 1,046,492 | `766FC7E32DED23A73F6A24FD52C1B5B087171A39B9086F6FFA8BB99B03663F54` | 含 4 支问题 `.kpp`（18、24、25、31）的 Krita 资源包 |

## 根因定位（结构差分与源码审查）

1. **Procreate 湿混误判与 `dynamicsLoad=0` 语义错误（`brush_bridge/formats/procreate.py`）**：
   - `#18`（及 `#05`、`#07`、`#21`）在 Procreate 中仅开启了「强力混合」渲染模式（`renderingRecursiveMixing=True`），但湿混四个滑块（`dynamicsMix`、`dynamicsLoad`、`dynamicsWetAccumulation`、`dynamicsMixSoftening`）全部为 `0.0`。旧代码将其误判为 `wet.enabled=True`，导出到 Krita 变成了 **`colorsmudge` 且 `SmudgeRate=0`、`ColorRate=0`**，导致笔刷完全失效。
   - `#24`、`#25`（及 `#13`、`#20`、`#26`、`#28`、`#29`）在 Procreate 中 `dynamicsMix`（稀释）为 `0.0`，`dynamicsLoad`（颜料量）为 `0.0` 或 `0.01`。在 Procreate 中稀释为 0% 时颜料量滑块不生效（始终 100% 正常出颜料）；`#30`、`#31`、`#32` 稀释为 `1.0` 且 `dynamicsLoad=0.0`，在 Procreate 中 `Charge=0%` 代表「已停用（禁用颜料耗尽）」而非「0% 颜料」。旧代码把 `dynamicsLoad=0` 直译为 Krita `PressureColorRate=false, ColorRateValue=0`（或 `0.01`），导致在 Krita 空白图层上完全画不出颜料。
2. **Krita 5 `colorsmudge` 缺少新版引擎标志与遗留参数（`brush_bridge/formats/krita.py`）**：
   - 旧写出器未写入 `SmudgeRateUseNewEngine`（默认回落到旧引擎，导致 `ColorRate` 被 `SmudgeRate` 严重衰减）、未写入 `SmudgeRateSmearAlpha` 和 `SmudgeRadiusVersion=2`，且残留了像素笔刷专用的 `PaintOpAction=2`。
3. **Procreate 稀疏暗底动态滚动纹理导出为 Krita 静态画布图案（`brush_bridge/formats/krita.py`）**：
   - `#18`（及 `#04`、`#05`、`#07`、`#10`、`#21`）使用的 `Grain.png` 是 `2000×2000`、93%–97% 全黑、仅含细白弧环的 Procreate 移动/滚动颗粒（`textureApplication=0, textureMovement=0.259, textureZoom=0.0`）。
   - Krita 的 `Texture/Pattern` 仅支持锁定画布的静态平铺，将其写入 `Texture/Pattern` 会导致画布 95% 区域被黑底遮罩掉，并在画布上露出巨大的静态重复环形网格。

## 修复内容（0.5.20 开发修复，随 0.6.0 打包发布）

- `brush_bridge/formats/procreate.py`：仅在存在实际湿混数值（`dilution > 0.001` 或 `recursive` 且 `pull/grade > 0.001`）时启用 `WetMix`；当 `dilution <= 0.001` 时 `load = 1.0`；当 `dilution > 0.001` 且 `raw_load <= 0.001`（Procreate Charge=Disabled）时保留可涂抹出色的 `load = max(0.25, 1 - 0.75 * dilution)`。
- `brush_bridge/formats/krita.py`：
  - `colorsmudge` 仅在 `SmudgeRate > 0` 时启用，显式写出 `SmudgeRateUseNewEngine="true"`、`SmudgeRateSmearAlpha="true"`、`SmudgeRadiusVersion="2"` 并移除 `PaintOpAction`。
  - 对非 Krita 来源的稀疏暗底动态纹理（`per_tip=True`、平均亮度 `< 40`、暗像素 `> 80%`）：像素笔刷且无双重笔刷时改用 Krita `MaskingBrush`（双重笔刷遮罩，跟随笔刷大小和笔画移动）近似；若已有双重笔刷或为涂抹引擎则跳过静态画布平铺并记录转换提示。

## 验证证据

- 新增回归测试 `test_procreate_wet_mix_and_sparse_moving_grain_to_krita`（`tests/test_krita_gimp.py`）；格式自动回归测试通过。
- 已生成不覆盖原文件的测试输出：`c:\Users\Askir\Downloads\褶皱笔刷_0.5.20_修复测试.bundle`（L1 文件级回读验证通过；Krita 实机绘制验收仍标记为 `fixed_pending_real_app`）。
