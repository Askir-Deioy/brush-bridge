# 问题台账

最后整理：2026-12-01。状态只在有证据时更新：`open`、`investigating`、`fixed_pending_real_app`、`verified`、`wont_fix`。

| 编号 | 状态 | 问题 | 当前证据 | 下一步 |
|---|---|---|---|---|
| BB-001 | fixed_pending_real_app | Photoshop ABR 兼容性：原生导出与 Procreate 往返后的 ABR 在用户机器上出现无法导入/版本不兼容 | 已定位并修复无分组 `phry` 层级差异。兼容输出的 `phry` 从 91/68 归一为原生风格的 43 字节，`samp`、`patt`、基础参数和笔尖像素保持不变；用户确认原文件均可导入 Photoshop。正确的海怪配对 `海怪测试`/`海怪ps导出测试` 除 UUID 外结构一致 | 在其他人的 Photoshop 版本中导入修复后的两个兼容输出，记录版本和结果；海怪作为成功对照样本保留 |
| BB-002 | fixed_pending_real_app | 完成提示内容过长，遮挡底部退出按钮 | 已将结果提示改为独立可滚动报告区，底部按钮固定；GUI 回归 8 passed | 在 Windows 冻结 GUI 中用长批量报告确认窗口缩放和按钮可操作 |
| BB-003 | fixed_pending_real_app | 多素材/固定颜色笔刷跨格式表达 | 两个 SUT 样本确认存在彩色多素材。公共模型新增 `tip_colors`，`.brushpkg` 与 CSP 回写可保留彩色素材和灰度遮罩；两个样本完成 `.sut → .brushpkg → .sut` 文件级彩色像素与 16/3 个素材数量回归。ABR/Procreate/SAI2/画世界 Pro/MyPaint 仍会降级，报告现在把“只使用第一张/单个形状”分类为 approximation | 核对 CSP 实机回写颜色；再按目标格式决定是否实现专门的彩色多素材近似 |
| BB-004 | open | 反馈、修复和交接记录没有持续更新，导致状态口径分散 | L0 用户反馈；已在工作区建立 `AI交接/` 目录 | 每次修复后同步更新本台账、`docs/feedback/` 和 `AI交接/` 目录 |
| BB-005 | deferred | CC BY-NC 许可路线 | 用户明确说“以后”，当前不作为本轮发布许可变更 | 另开许可决策记录，先不把受限代码或素材放入 MIT 发布包 |
| BB-006 | fixed_pending_real_app | 新版画世界 Pro v8 基础 BRU 读取 | `硬圆.bru` v8 无 PNG 参数记录已读取，尺寸/间距/流量/不透明度保留；主存档回环通过，真实新版设备导入未验证 | 收集新版 v8 的纹理、压力、倾斜和多笔尖样本，再按字段拆分版本适配 |
| BB-007 | fixed_pending_real_app | SAI2 V-HSV 与标准 HSV 的映射差异尚未确定 | 2026-11-18 根据 8 组带 H/S/V 与 R/G/B 滑块读数的 SAI2 对比图及 4 个色相的 108×108 无损方块像素，反推出 SAI2 V-HSV 精确解析式：`C(s, v) = s × (1 - 0.5 × s × (1 - v))`，`RGB = clamp(v - C × (1 - P), 0, 1)`。跨 4 个色相（H=264/328/010/219）全像素平均误差降至 `0.12 / 255`（中位误差 0，最大误差 1）；反算改为精确二次方程闭式解，彻底消除色相偏移与饱和度漂移（0.5.15） | 在 SAI2 中与 0.5.15 并排核对 H/S/V 与 R/G/B 读数 |
| BB-008 | fixed_pending_real_app | V-HSV 二维区域拖动卡顿 | 用户对比反馈确认原先拖动卡顿；已改为 NumPy 向量化生成并缓存，30 次 400×300 刷新本地测量约 0.16 秒 | 在用户机器上拖动色相环和二维区域各持续操作一段时间，确认没有新的输入延迟 |
| BB-009 | fixed_pending_real_app | 色环方向与 CSP/SAI 视觉习惯不一致 | 用户截图确认原方向与目标 UI 不同；已改为左上红/橙、右上绿、下方蓝/紫，并同步修正指针映射；界面已改为外圈色环套中央方块 | 用户确认新色环方向、嵌套比例和可放大行为 |
| BB-010 | fixed_pending_real_app | V-HSV 方块覆盖外圈、色轮无法随窗口放大 | 0.5.13 中 `Qt.AlignCenter` 导致色轮锁死在 180×180，且 `0.58 * side` 仍导致方块四角压环；0.5.14 移除居中锁死、实现 `Expanding` 自适应缩放，并严格按 `(inner_diameter - 6) / √2` 计算方块尺寸，加上环带半径命中检测避免四角空白误触 | 用户在 0.5.14 预览版中缩放窗口并拖动色环/方块确认 |
| BB-011 | fixed_pending_real_app | RGB/HSV 数字输入在键入过程中被实时回写 | 用户反馈输入 `1` 会被改成其他值；已移除逐键 `valueChanged` 回写，改为 Enter/失焦后提交 | 在 RGB、H、S、V 输入框中分别输入一位和多位数字，确认键入过程不被打断 |
| BB-012 | fixed_pending_real_app | RGB 三个输入框切换时前一个数值被重算覆盖 | 用户确认逐框输入仍会在切换到下一个框时改变前一个值；已改为整组延迟提交，并在 0.5.14 提供主面板可折叠内嵌数值抽屉（点击「数值」展开） | 连续输入 R、G、B 三个数字后点击 HEX 或其他控件，确认三个值按输入结果一起提交 |
| BB-013 | fixed_pending_real_app | 取色器独立置顶、暗色 Mod 风格与小尺寸文字截断 | 0.5.13 在最小尺寸下底部按钮截断为乱码且浅白背景与深色内孔割裂；0.5.14 全面重做为 CSP 深色面板风格（`#2b2b2b`），重构三行紧凑底部栏，250×340 最小尺寸下无任何文字截断 | 在 CSP/SAI 前方打开 0.5.14 取色器并缩到最小尺寸确认显示与操作 |
| BB-014 | fixed_pending_real_app | 色环渐变与色相指针存在约 30° 偏移 | 用户连续指出外环颜色位置错误；已确认渐变使用 180° 起点而指针使用 H=0 左上，改为 150° 起点使 H=0 落在红色段，0.5.14 升级为黑白双圈高反差指针 | 对照参考图检查左上红、顶部黄、右上绿、右侧青、下方蓝紫、左下品红的位置 |
| BB-015 | fixed_pending_real_app | 双色板与存色板无法分开保存颜色 | 0.5.13 在每次鼠标移动时用上一帧颜色覆盖 `previous_color`，且点击双色板不切换槽位；0.5.14 将 `DualSwatch` 改为真正独立的「主色/副色」双槽位（点击切换编辑槽位、右上互换按钮、取色只改当前槽位），并新增 8 格独立持久化存色板 `SwatchPaletteBar` | 分别在主色、副色和 8 个独立存色格中保存与切换不同颜色确认 |
| BB-016 | fixed_pending_real_app | V-HSV 取色器与 CSP 4.2 自动传色联动与 HEX 粘贴兼容 | 0.5.14 实测发现两处问题：(1) 125% Windows HiDPI 缩放下 Qt `mapToGlobal()` 逻辑坐标偏离物理像素导致 `Ctrl+F` 采到了 CSP 灰色背景 `#404040`；(2) 复制的 HEX 带前导 `#`（`#1E0172`）粘贴到 CSP 6 位 HEX 框后错位成 `01E017`。0.5.15 已改用 Win32 `ClientToScreen` 按 `devicePixelRatioF()` 换算精确物理像素并加 `GetPixel` 采样校验，同时复制输出为无 `#` 的 6 位纯 HEX（输入框兼容带/不带 `#`） | 在 125% DPI 本机实机测试 0.5.15 与 CSP 4.2.0.0 的自动同步（`Ctrl+F`）和直接粘贴 HEX |
| BB-017 | fixed_pending_real_app | Procreate 转 Krita 笔刷无法涂出、需开关涂抹长度、动态纹理出现静态重复图案网格（`褶皱笔刷(1).brushset` #18/#24/#25/#31） | 已定位 3 处根因并在 0.5.20 修复、随 **0.6.0** 打包发布：(1) `procreate.py` 修正湿混启用条件及 `dynamicsMix=0`/`dynamicsLoad=0`(Disabled) 颜料量语义；(2) `krita.py` 为 `colorsmudge` 显式写入 `SmudgeRateUseNewEngine=true`、`SmudgeRateSmearAlpha=true`、`SmudgeRadiusVersion=2` 并禁止写出 `SmudgeRate=0` 的死涂抹预设；(3) `krita.py` 将 Procreate 稀疏暗底动态滚动纹理改用 `MaskingBrush`（双重笔刷遮罩）近似而非静态 `Texture/Pattern`。详见 `docs/feedback/2026-11-29-Procreate转Krita涂抹与动态纹理反馈.md`；已生成 `褶皱笔刷_0.5.20_修复测试.bundle` 并完成 0.6.0 全量回归 | 在 Krita 中导入 0.6.0 导出结果或 `褶皱笔刷_0.5.20_修复测试.bundle`，实机确认 #18、#24、#25、#31 及其他褶皱笔刷可直接绘制且无静态重复环形网格 |
| BB-018 | fixed_pending_real_app | V-HSV 独立取色器自动同步重复触发两次；补充屏幕反向吸色与 CSP 全程双向同步 | 已在 **0.6.0** 修复并新增功能：(1) 去掉 `sync_to_target` 中的事件重入与冗余状态，改用单实例合并定时器 `_sync_timer`、`_syncing` 锁、`isModified()` 判断与同色短窗去重，单测确认只触发 1 次（手动点击「同步」仍强制执行）；(2) 新增带 `9×9` 放大镜的「吸色」反向屏幕取色按钮；(3) 新增下拉选项「全程同步 CSP」，支持自动差分/被动工具栏识别/右键手动定位 CSP 前景色块，通过 `7×7` 均匀色块双次轮询静默回写独立取色器且不回声触发 | 在本机 CSP 4.2 实机体验 0.6.0 取色器的单次同步、屏幕吸色与「全程同步 CSP」双向联动 |
| BB-019 | fixed_pending_real_app | 笔刷名称含尾空格/尾点/特殊字符或 Windows 保留名导致导出失败（`jiama.abr` 转 SAI2 报 `Errno 2` 找不到 `安装说明.txt`） | 已在 **0.6.1** 全链路修复：(1) 确认属通病——`gui/app.py` 单笔刷默认保存路径未调用 `safe_filename()`，含 `/:*?"<>\|` 或 `NUL` 会影响全部目标格式；目录型导出（`sai2.py` 剥离 `.saitdat` 后直接建目录、`images.py` 无后缀目录）因 Windows 静默去除目录末尾空格/句点而直接触发 `Errno 2` 或 `files=[]`；(2) 加固 `safe_filename()`（截断后再去尾空格/句点、转义 `CON/PRN/AUX/NUL/COM1-9/LPT1-9`），新增 `safe_output_path()` 接入 `reporting.py`/`convert.py`，并在 `gui/app.py`、`sai2.py`、`images.py` 同步清洗；(3) `jiama.abr` 与 8 组边界名跨全部 11 种可写格式文件级导出回读通过，新增 3 项回归单测。详见 `docs/feedback/2026-12-01-笔刷名称尾空格与非法路径导出失败反馈.md` | 用 0.6.1 转换 `jiama.abr` 至 SAI2 后在 SAI2 中实际导入确认工具与笔尖可用 |

## 记录规则

问题条目只描述一个可验证问题。用户原话、截图和商业样本不改写成结论；结论必须链接到测试、哈希、日志或真实软件记录。关闭问题时写关闭依据和仍未覆盖的边界。
