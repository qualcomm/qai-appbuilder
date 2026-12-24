# QAI Appbuilder macOS 安装包(.app / .dmg)

`desktop/build.ps1` 和 `installer/` 只覆盖 Windows(和 Linux)。`build_mac_dmg.sh` 补上 macOS(Apple Silicon)。

包里带:独立的 Python 3.13 运行时和依赖、`uv`、Playwright Chromium、程序文件(与 Windows 安装包同一份目录清单)和构建好的前端。**不带任何用户数据**,`data/` 在用户机器上首次启动时生成。最终用户不需要装 Python、Node 或任何开发工具。

和 Windows 版的区别:macOS 这份没有独立桌面窗口,用系统浏览器打开界面;没有 QNN 原生库(没有 macOS 版 QNN SDK),模型转换和端侧推理不可用。

## 打包

打包机器只需要:Apple Silicon Mac、[uv](https://docs.astral.sh/uv/)、网络,以及构建好的 `frontend/dist`(`build.sh`,或从别的机器拷过来)。不需要先跑 `Setup.command`。

```bash
# 在 tools/qaiappbuilder 目录下
./desktop/build_mac_dmg.sh
```

产物在 `dist/mac/`:`QAI Appbuilder.app` 和 `QAIAppBuilder-<版本>-macos-arm64.dmg`。版本号取自 `build_info.json`。

在 git 检出目录里(且装了开发者工具)时,程序文件只取**已提交**的内容。否则按磁盘现状复制并打印警告:这时请确认 `memory/`、`skills/`、`config/` 里没有自己使用时留下的东西。

## 安装和使用

1. 打开 `.dmg`,把 `QAI Appbuilder` 拖到"应用程序"。
2. 首次打开(见下面的"签名"),启动器把程序复制到用户目录、初始化数据、启动后端,然后在浏览器打开 `http://localhost:8989/`。
3. **停止服务**:再次打开应用,选"停止服务"(关掉浏览器标签页不会停止后端)。

| 内容 | 位置 |
|---|---|
| 程序、数据、设置 | `~/Library/Application Support/QAI Appbuilder/app/`(数据在其中的 `data/`) |
| 启动器日志 / 后端输出 | 同级的 `launcher.log`、`server.log` |

升级时直接替换"应用程序"里的 `.app`;下次打开会更新程序文件,保留 `data/`、`memory/USER.md`、用户装的技能和已有的 `config/` 文件。卸载:先停止服务,删掉 `.app` 和上面的用户目录。

端口可用环境变量 `QAI_PORT` 覆盖,但 SSO 登录回调固定是 8989,换端口后无法登录。

## 签名

目前只做了 **ad-hoc 签名,没有公证**。从网络下载的包会被 Gatekeeper 拦下,用户需要在"系统设置 → 隐私与安全性"里点"仍要打开";受公司管理的 Mac 可能不允许。正式对外分发需要公司的 Apple Developer ID 证书和公证。
