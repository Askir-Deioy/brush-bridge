# 2026-12-15 综合反馈排查与 v0.7.4 修复记录

## 用户反馈汇总
1. 官网突然出现 GitHub Pages `404 File not found`（截图地址栏显示 `https://brush.fallencinder.online/%7C`）。
2. CSP 波浪线等连续笔刷转 Procreate 后断开不连续，变成间隔印章（`BB-029`）。
3. 转换 Photoshop（`.abr`）笔刷非常卡顿（`BB-030`）。
4. 从 `.brushset` 转画世界 Pro `.bru` 时，一个文件包含多支笔刷却只能转出 1 支，排查是否通病（`BB-031`）。
5. 许愿新增「纹理反相」功能，适配 CSP 白底黑纹与 Procreate / 画世界 Pro 等极性相反的纹理（`BB-032`）。
6. 通过便捷工具直接导入 SAI2 的笔刷超过 25px 卡顿，希望转换/导入时可直接限定笔刷大小（`BB-033`）。

## 根因与修复要点

1. **官网 404（`site/404.html`）**：根域名 `200 OK`，报错源于链接末尾误带 `|`（`/%7C`）。已添加 `site/404.html` 自动跳转回首页。
2. **CSP 丝带转 Procreate 断开（`BB-029`）**：只读核对本机 CSP `EditImageTool.todb` 确认未读写 `BrushRibbon`、`BrushThickness=100` 时 `BrushVerticalThicknes=1` 误加 `90°`、以及 Procreate 方形填充未裁透明留白并按流向跨度校准 `plotSpacing`。已全链路修复（含 `ribbon_spacing()` 7% 搭接防急弯断缝）。
3. **PS `.abr` 卡顿（`BB-030`）**：NumPy 向量化 PackBits 编码使 2048² 编码提速 **14.3×–48.5×**；`open_batch` 批量单次解析使 100 支 `.abr` 加载提速 **11.4×** 且立即释放 Windows mmap 锁；`write_abr()` 自动去重相同笔尖/纹理；修复 `dualBrush.useScatter` 误常开并新增高密度大笔尖提示。
4. **`.brushset` 转 `.bru` 只转出 1 支及全格式通病排查（`BB-031`）**：确认 `huashijie.py` `_encode()` 将第 0 条记录结束偏移 `0x7C` 错写为 `EOF`（`len(data)`），导致画世界 Pro 读完第 1 支即跳转至文件尾。已统一 50 字节记录头写入并加入 `_validate_prefix_chain()` 严格校验；跨 9 个可写格式审计确认不是普遍截断通病，但顺手修掉了 `sai2.py` 批量导出同参去重计数报错与 `mypaint.py`/`reporting.py` 重名 `_prev.png` 预览配对问题。
5. **纹理反相（`BB-032`）**：新增 `invert_brush_textures()` 及转换页「纹理反相（黑白反转）」勾选框与 CLI `--invert-texture`，反转主/双笔刷纹理像素并屏蔽原字节透传，不改动原对象。
6. **SAI2 >25px 卡顿与大小/分辨率限制（`BB-033`）**：实查 SAI2 出厂 `init/scatter/星.ini` 确认官方默认 `HighQualitySampling = 0`（此前硬编码 `1` 触发 CPU 高开销超采样），已改回 `0` 并增加过密大笔尖提示；在转换页、`03 便捷工具 → SAI2 笔刷管理` 及 CLI 新增可选「笔刷大小上限（px）」与「笔尖分辨率（512/256/1024 px）」限制。

## 验证
- 全量测试：`332 passed, 7 skipped`（exit code 0），私有补丁包独立隔离不受影响。
