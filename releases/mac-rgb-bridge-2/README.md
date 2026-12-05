# Apple silicon Mac RGB bridge preview 2

This directory contains the bridge and installer changes for the December 5 Mac preview. The build reuses the USB launchers, Python runtime and unchanged modules from the November 26 public Mac RGB upgrade. It validates that archive before reading it. The resulting installer includes all runtime source files under 安装资源.

Download RotatingFlower-Mac-RGB-Upgrade-1.zip from the [base release](https://github.com/dalaofei1154/rotating-flower/releases/tag/v0.7.0-mac-rgb-upgrade.1). From this directory run the following with Python 3.9 or later.

```sh
python3 build.py RotatingFlower-Mac-RGB-Upgrade-1.zip RotatingFlower-Mac-RGB-Bridge-2.zip
unzip -q RotatingFlower-Mac-RGB-Bridge-2.zip
(cd RotatingFlower-Mac-RGB-Bridge-2/安装资源 && shasum -a 256 -c SHA256SUMS)
PYTHONPATH="$PWD/RotatingFlower-Mac-RGB-Bridge-2/安装资源/integrated" python3 -m unittest discover -s tests
node --test tests/observer.test.mjs
```

The desktop tests used DSH 0.2.2-rc.5 with an RGB flower over USB. Choice, text entry and approval produced blue, yellow and red respectively. Submitting the answer or declining approval cleared the lamp. A background completion while another DSH chat was working produced steady green. Opening the result or finishing the last DSH task cleared green.
