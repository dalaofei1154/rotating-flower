# 旋转花 · Rotating Flower

[English](README.md) · **简体中文**

我做了一朵放在键盘旁边的小雏菊，USB 插上电脑，抬头就知道 Codex 在忙什么。它开工，花瓣就转。它等我回答，花盆上的小灯就亮。换成 WorkBuddy 或 DeepSeek Harness 也能用。

**[下载蓝盆雏菊模型](https://github.com/dalaofei1154/rotating-flower/releases/tag/b01-daisy-20261211)** · **[看中文装配图解](docs/diy-guide/README.md)** · **[选适合你的软件](#compatibility)**

> 🎄 **[圣诞特别款](https://dalaofei1154.github.io/rotating-flower/christmas/?lang=zh)** · 糖果套环、蝴蝶结和透光星帽

<p align="center"><img src="docs/media/codex-four-colors-preview.jpg" width="580" alt="Mac 旁的小猫旋转花。下方四张实拍依次演示红灯等审批、黄灯等打字、蓝灯等选择、绿灯常亮提示未读结果。" /></p>

<a id="watch"></a>

## 看它怎么动，也看它怎么装

**[在 B 站看完整装配教程 · 中文配音，2 分 59 秒](https://www.bilibili.com/video/BV1kWCtzkE2W/)**。我负责动手，小飞行员 Rivet 负责讲解。想看花盆里有什么，从 00:45 看装托盘和接线。想看五档转速和四色灯，直接跳到 02:08。

下面这段 46 秒实拍演示了任务开始、花盘变速、等回复时亮灯，以及回答后继续转动。英文旁白，中英字幕。[下载演示视频](docs/media/rotating-flower-demo-en-zh.mp4)

https://github.com/user-attachments/assets/f6ea34b5-76c4-4571-9aa7-4811f79ccf80

<a id="start"></a>
<a id="models"></a>

## 做一朵视频里的蓝盆雏菊

B01 一盆共十个打印件。下载包里有实拍用的七盘 3MF、十三个分色 STL 网格，以及可编辑的 Blender 源文件。电子件需要另购。按我 2026 年 11 月那次用料计算，清单里的电子件、线材和打印件合计 **53.92 元**。

1. 下载 **[B01 模型 ZIP](https://github.com/dalaofei1154/rotating-flower/releases/download/b01-daisy-20261211/Rotating-Flower-B01-Daisy.zip)**，对照[材料与费用清单](docs/diy-guide/BOM.md#costs)备料，按[打印说明](hardware/README.md)选文件。
2. 跟着[中文装配图解](docs/diy-guide/README.md)和[接线图](docs/diy-guide/WIRING.md)动手。接线前先拔 USB。电机的白插头要先穿过盆盖的方孔，再插花茎，这一步做反了得拆回来。
3. 烧录[电机与灯光组合固件](firmware/README.md)，用 USB 数据线连接电脑，再按下表安装桥接软件。装好后可以照[检查表](docs/diy-guide/CHECKLIST.md)试转、试灯。

<a id="compatibility"></a>
<a id="install"></a>

## 按你的设备选软件

| 手上的设备和应用 | 从哪里开始 |
| --- | --- |
| Apple 芯片 Mac，用 Codex、WorkBuddy 或 DeepSeek Harness | [Mac 稳定版 v0.7.0](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0)。Codex、WorkBuddy 需要 macOS 12 或以上，DeepSeek Harness 需要 macOS 13 或以上。 |
| Apple 芯片 Mac，小花已装四色固件 | [Mac 四色桥接预览版 .2](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-mac-rgb-upgrade.2)。如果还是旧版琥珀灯固件，先按[板型升级说明](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-mac-rgb-upgrade.1)核对自己的板子。 |
| Windows，用原生 Codex | [Windows 四色候选版 rc.3](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-windows-codex-colors-rc.3) · [Windows 安装与验证说明](docs/windows.md) |
| Claude Code 或 Qoder CN | 按源码接入 [Claude Code 交互式命令行](docs/claude-code.md#中文说明)或 [Qoder CN](docs/qodercn.md)。Claude Code 已测 Windows CLI 2.1.225，Mac 和实物联动还待验证。 |

Mac 稳定版解压后，双击 **安装小花.command**，安装包自带 Python。使用 DeepSeek Harness 时，先打开一次应用，再装小花，装完重启应用以加载插件。[安装、升级与卸载](docs/open-release/INSTALL.md) · [DeepSeek Harness 接入说明](docs/dsh-macos.md)

## 看懂花盘和灯

电脑上的程序读取本地任务状态，通过 USB 告诉 ESP32 该怎么驱动电机和灯。如果一项任务还在跑，另一项等你回答，你会看到花一边转、一边亮灯。多项任务同时运行时，花盘取当前最高的预设转速。任务全部结束、也没有待处理的事时，花停、灯灭。

| Codex 四色版的表现 | 它在告诉你什么 |
| --- | --- |
| 红灯呼吸 | 有操作需要你批准 |
| 黄灯亮 | 有任务在等你打字回复 |
| 蓝灯亮 | 有选项等你来选 |
| 花在转，绿灯常亮 | 有一份结果还没读，另一项任务仍在跑 |

[v0.7.0 桥接源码](https://github.com/dalaofei1154/rotating-flower/tree/v0.7.0/m1)

<a id="faq"></a>

## 关于这朵花

小花读取应用在本机的任务状态，无需单独填写 API Key。任务记录不会上传到本项目的服务器。[本地数据说明](docs/open-release/INSTALL.md#data)

我是 **Flynn**，负责这朵花的设计和实物制作，建模和代码用到了 AI 工具。雏菊造型的灵感来自**秋池飞叶**。如果你也装了一朵，欢迎发张照片给我看看。[晒出你的小花](https://github.com/dalaofei1154/rotating-flower/issues) · [创作与致谢](docs/open-release/ATTRIBUTION.md) · [Windows 贡献记录](docs/windows-contributions.md) · [参与贡献](CONTRIBUTING.md)

软件与固件采用 MIT 许可，教程文字采用 CC BY 4.0，模型、图片、渲染与视频采用 CC BY-NC-SA 4.0。[许可范围与商用说明](LICENSES.md)
