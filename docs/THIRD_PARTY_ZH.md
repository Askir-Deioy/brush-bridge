# Brush Bridge 第三方开源组件与免责声明

## 1. 项目版权与致谢

- **原作者**：CanderFlower（上游仓库：<https://github.com/CanderFlower/brush-bridge>）
- **二次开发与维护**：askir（维护仓库：<https://github.com/Askir-Deioy/brush-bridge>）
- **主程序开源许可证**：MIT License
  - `Copyright (c) 2026 CanderFlower and Brush Bridge contributors`
  - `Modifications Copyright (c) 2026 askir (Askir-Deioy)`
- **特别鸣谢**：参与跨软件实机测试、提交报错样本与改进建议的画师及测试人员——怎见青山、红辣椒大王、小亚、77、茉莉白团、Elowen_e、希治阁，以及所有提供反馈的朋友。

---

## 2. 免费开源与反倒卖声明

**Brush Bridge 永久免费且开放源代码。**
严禁任何个人或店铺在闲鱼、淘宝、拼多多、小红书等任何渠道将本软件或其安装包冒充付费商品倒卖。如您通过付费渠道购得本软件，请立即申请退款并举报卖家。

---

## 3. 随发行包分发的运行时开源组件声明

Windows 用户版（`.zip` 与 `.msi`）采用 `--onedir` 目录独立运行结构分发，包含以下开源运行时组件：

1. **PySide6-Essentials / Qt 6** — **LGPL-3.0-only**
   - 本软件仅以动态链接（目录内 `.dll` / `.pyd`）方式调用未修改的 PySide6 / Qt 6 库，未对 Qt 源码作任何静态合并或闭源修改。
   - 用户享有依据 GNU Lesser General Public License v3.0 查看、升级或替换程序目录 `_internal/PySide6/` 下对应 Qt 动态链接库的完整权利。
2. **Pillow (PIL Fork)** — **MIT-CMU / HPND License**（Copyright © Jeffrey A. Clark and contributors）
3. **NumPy** — **BSD-3-Clause License**（Copyright © NumPy Developers）
4. **Python 3.11 运行时** — **PSF License Version 2**（Copyright © Python Software Foundation）
5. **PyInstaller 引导程序** — **GPL-2.0-or-later with Bootloader Exception**（允许将独立打包后的应用程序按其自身许可证条款分发）

各绘画软件格式文件规范研究致谢（仅格式知识参考，未拷贝任何 GPL/CC BY-NC 第三方代码，亦未分发任何商业软件内置笔尖或纹理资产）详见英文对照文档 `docs/THIRD_PARTY.md`。

---

## 4. 商标独立声明

- **Adobe** 与 **Photoshop** 是 Adobe Inc. 的注册商标；
- **CLIP STUDIO PAINT** 是 CELSYS, Inc. 的注册商标；**优动漫 PAINT** 相关权利归其权利人所有；
- **Procreate** 是 Savage Interactive Pty Ltd 的注册商标；
- **PaintTool SAI** 是 SYSTEMAX Software Development 的商标；
- **Krita** 是 KDE e.V. / Krita Foundation 的商标；**GIMP** 由 GIMP 团队开发维护；**MyPaint** 由 MyPaint 社区维护；**画世界 Pro** 归其各自权利人所有。

**Brush Bridge 为独立第三方开源工具，与上述任何公司或组织均无隶属、合作、赞助或官方授权关系。**

---

## 5. 免责声明与数据备份须知

1. **按“现状（AS IS）”提供**：本软件不附带任何适销性、特定用途适用性或不侵权的明示或默示担保。因使用或无法使用本软件导致的任何直接或间接损失，作者与贡献者均不承担责任。
2. **操作前请务必备份**：在转换笔刷、执行问题修复或使用 SAI2 本地笔刷安装等功能前，请务必自行备份原始笔刷文件及绘画软件设置目录。
3. **跨引擎近似边界**：不同绘画软件的笔刷渲染引擎差异较大，文件级转换与结构回读通过并不代表在目标软件中的实际笔触与原软件 100% 一致，建议导入后结合手绘习惯微调。
4. **尊重原创笔刷版权**：本工具仅限用于用户个人合法拥有或获授权使用的笔刷跨平台自用迁移，请尊重原笔刷作者版权，切勿用于盗版拆包或非法传播。
