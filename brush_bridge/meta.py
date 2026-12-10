"""Brush Bridge project metadata, author credits, placeholders, and public notices."""
from __future__ import annotations

APP_NAME = "Brush Bridge"
ORIGINAL_AUTHOR = "CanderFlower"
SECOND_AUTHOR = "askir"

CREDITS_LINE = "原作者：CanderFlower · 二次开发与维护：askir"
TESTER_NAMES = (
    "怎见青山",
    "红辣椒大王",
    "小亚",
    "77",
    "茉莉白团",
    "Elowen_e",
    "希治阁",
)
TESTER_THANKS = (
    "特别鸣谢参与实机测试的画师与测试人员："
    + "、".join(TESTER_NAMES)
    + "，以及所有提交报错样本与改进建议的朋友。"
)

REPO_URL = "https://github.com/Askir-Deioy/brush-bridge"
UPSTREAM_URL = "https://github.com/CanderFlower/brush-bridge"
WEBSITE_URL = "https://brush.fallencinder.online"
UPDATE_MANIFEST_URL = "https://brush.fallencinder.online/update.json"
GITHUB_RELEASES_API_URL = "https://api.github.com/repos/Askir-Deioy/brush-bridge/releases/latest"

# 专用问题反馈邮箱（软件「关于」弹窗与文案同步更新）
FEEDBACK_EMAIL = "brushbridge@outlook.com"

# 爱发电赞助主页链接与随包二维码文件名
SPONSOR_LINK = "https://afdian.com/a/askir"
SPONSOR_QR_FILENAME = "sponsor_qr.png"

ANTI_RESALE_NOTICE_ZH = "本软件完全免费开源 · 严禁闲鱼、淘宝等任何平台收费倒卖"

DISCLAIMER_ZH = (
    "【免责声明与使用须知】\n"
    "1. 按原样提供：本软件基于 MIT 许可证开源，按“现状（AS IS）”免费提供，不附带任何明示或默示担保；"
    "因使用本软件产生的数据变化、软件兼容性差异或工作损失，作者与贡献者不承担赔偿责任。\n"
    "2. 操作前请备份：在执行批量转换、覆盖导出或使用 SAI2 本地安装等功能前，请务必备份您的原始笔刷文件与绘画软件配置目录。\n"
    "3. 跨引擎近似边界：不同绘画软件的笔刷渲染管线、压感曲线、混色与纹理机制存在本质差异；"
    "文件结构回读校验通过不代表笔触与原软件逐像素一致，导入后可能需根据创作习惯微调。\n"
    "4. 商标独立声明：Adobe (Photoshop)、CELSYS (Clip Studio Paint)、优动漫、Savage Interactive (Procreate)、"
    "SYSTEMAX (PaintTool SAI)、KDE / Krita Foundation、GIMP 团队、MyPaint 与画世界 Pro 等名称及商标均归各自权利人所有；"
    "本项目为独立第三方开源工具，与上述官方无任何隶属、合作或授权关系。\n"
    "5. 尊重笔刷版权与反倒卖：请仅将本工具用于个人合法持有笔刷的跨平台自用迁移，严禁用于盗版笔刷拆包或商业倒卖；"
    "本软件本身永久免费开源，如遇收费售卖请立即退款举报。"
)

OPEN_SOURCE_SUMMARY_ZH = (
    "【开源许可与第三方运行时组件声明】\n"
    "· Brush Bridge 主程序：MIT License\n"
    "  Copyright (c) 2026 CanderFlower and Brush Bridge contributors\n"
    "  Modifications Copyright (c) 2026 askir (Askir-Deioy)\n"
    "· PySide6-Essentials / Qt 6：LGPL-3.0-only（Windows 发行版采用 --onedir 目录动态链接方式分发，"
    "保留用户依据 LGPL-3.0 条款查看、替换目录内 Qt 动态链接库的完整权利）\n"
    "· Pillow (PIL Fork)：MIT-CMU / HPND License\n"
    "· NumPy：BSD-3-Clause License\n"
    "· Python 运行时：PSF License 2.0\n"
    "· PyInstaller 引导器：GPL-2.0-or-later with Bootloader Exception\n\n"
    "完整第三方格式研究致谢与开源声明见安装目录内《第三方开源与免责声明.md》（仓库路径 docs/THIRD_PARTY_ZH.md 与 docs/THIRD_PARTY.md）。"
)
