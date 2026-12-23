# Rotating Flower · 旋转花

**English** · [简体中文](README.zh-CN.md)

I built this USB desk daisy so I could tell when Codex needed me without switching windows. The petals spin while a task runs. When the assistant needs my input, the little light on the pot comes on. It also works with WorkBuddy and DeepSeek Harness.

**[Print the blue-pot daisy](https://github.com/dalaofei1154/rotating-flower/releases/tag/b01-daisy-20261211)** · **[Follow the illustrated build](docs/diy-guide/README.en.md)** · **[Choose your software](#compatibility)**

> 🎄 **[Christmas edition](https://dalaofei1154.github.io/rotating-flower/christmas/)** · Dress up your daisy with a striped collar, a bow and a glowing star.

<p align="center"><img src="docs/media/codex-four-colors-preview-en.jpg" width="580" alt="A cat-faced flower next to a Mac. Four close-ups show the red approval light, yellow text-input light, blue choice light and steady green unread-result light." /></p>

<a id="watch"></a>

## See it in action

Watch the petals change speed as the task runs, then watch the light when the assistant needs a reply. The 46-second demo has English narration and English and Chinese subtitles.

https://github.com/user-attachments/assets/f6ea34b5-76c4-4571-9aa7-4811f79ccf80

[Download the demo](docs/media/rotating-flower-demo-en-zh.mp4) · [Full assembly video on Bilibili (Mandarin, 2 min 59 sec)](https://www.bilibili.com/video/BV1kWCtzkE2W/)

<a id="start"></a>
<a id="models"></a>

## Build the blue-pot daisy

The B01 model pack contains the ten printed parts shown in the build, arranged across seven 3MF print projects. It also includes thirteen color-separated STL meshes and editable Blender files. Buy the electronics separately. My November 2026 build came to CNY 53.92 for the listed electronics, wiring and printed parts.

1. Download the **[B01 model ZIP](https://github.com/dalaofei1154/rotating-flower/releases/download/b01-daisy-20261211/Rotating-Flower-B01-Daisy.zip)**. Check the [bill of materials](docs/diy-guide/BOM.md#costs) and [print settings](hardware/README.md).
2. Follow the [photo guide](docs/diy-guide/README.en.md) and [wiring diagram](docs/diy-guide/WIRING.md). Unplug USB before wiring. Thread the white motor plug through the square hole in the lid before fitting the stem.
3. Flash the [motor and light firmware](firmware/README.md), connect with a USB data cable and choose the bridge software below. Use the [checklist](docs/diy-guide/CHECKLIST.md) to test the assembled flower.

<a id="compatibility"></a>
<a id="install"></a>

## Choose your software

| Your setup | Where to start |
| --- | --- |
| Apple silicon Mac with Codex, WorkBuddy or DeepSeek Harness | [Stable Mac installer v0.7.0](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0) · macOS 12+ for Codex and WorkBuddy, 13+ for DeepSeek Harness |
| Apple silicon Mac with four-color firmware already on the flower | [Four-color Mac bridge preview .2](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-mac-rgb-upgrade.2). If your flower still uses the amber reminder firmware, check the [board upgrade guide](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-mac-rgb-upgrade.1) first. |
| Windows with native Codex | [Four-color Windows release candidate rc.3](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-windows-codex-colors-rc.3) · [Windows setup and testing](docs/windows.md) |
| Claude Code or Qoder CN | Source setup for the [Claude Code interactive CLI](docs/claude-code.md) or [Qoder CN](docs/qodercn.md). The Claude Code adapter was tested with Windows CLI 2.1.225. Mac and physical-device validation are pending. |

For the stable Mac installer, unzip the download and double-click **安装小花.command**. It includes Python. For DeepSeek Harness, open the app once before installing, then restart it to load the plugin. [Installation, upgrades and removal](docs/open-release/INSTALL.md#en) · [DeepSeek Harness setup](docs/dsh-macos.md#english)

## Read the flower

The bridge reads task status locally and sends it over USB to an ESP32, which drives the motor and light. The petals can keep spinning while the light is on if one task is working and another is waiting. Multiple running tasks use the fastest active speed preset. When everything finishes and there’s nothing left to check, the petals stop and the light goes out.

| On the four-color Codex build | What it means |
| --- | --- |
| Red pulses | An action needs your approval |
| Yellow light | A task is waiting for you to type a reply |
| Blue light | A task is waiting for you to choose an option |
| Steady green while the petals spin | A result is ready to read while another task is running |

[Bridge source for v0.7.0](https://github.com/dalaofei1154/rotating-flower/tree/v0.7.0/m1)

<a id="faq"></a>

## About the project

The flower uses your apps’ local task status. It needs no separate API key and sends no task records to a project server. [Local data and setup](docs/open-release/INSTALL.md#data)

Designed and built by **Flynn**, with help from AI tools for modeling and code. The daisy shape was inspired by **秋池飞叶**. If you make one, I’d love to see how it turned out. [Share your build](https://github.com/dalaofei1154/rotating-flower/issues) · [Contributors and acknowledgements](docs/open-release/ATTRIBUTION.md) · [Windows contributors](docs/windows-contributions.md) · [Contributing](CONTRIBUTING.md)

Software and firmware are MIT licensed. Written guides use CC BY 4.0. Models, photos, renders and videos use CC BY-NC-SA 4.0. [License details and commercial use](LICENSES.md)
