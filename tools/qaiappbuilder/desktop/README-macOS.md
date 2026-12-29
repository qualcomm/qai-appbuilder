# QAI Appbuilder macOS 安装包(.app / .dmg)

`desktop/build.ps1` 和 `installer/` 只覆盖 Windows(和 Linux)。`build_mac_dmg.sh` 补上 macOS(Apple Silicon)。

和 Windows 安装包一样是**小安装包 + 联网配置**:包里只有程序文件(与 Windows 同一份目录清单)、构建好的前端、`uv` 和一份带哈希的依赖锁定清单。Python 3.13、依赖和 Chromium headless shell 在用户机器首次启动时下载。**不带任何用户数据**,`data/` 也在首次启动时生成。最终用户不需要装 Python、Node 或任何开发工具。

和 Windows 版的区别:macOS 这份没有独立桌面窗口,用系统浏览器打开界面;没有 QNN 原生库(没有 macOS 版 QNN SDK),模型转换和端侧推理不可用。

## 打包

打包机器只需要:Apple Silicon Mac、[uv](https://docs.astral.sh/uv/) 和网络。脚本会先构建前端(从 nodejs.org 下载固定版本的 Node 到 `envs/node-build` 并校验哈希,不需要预装 Node、git 或开发者工具),不需要先跑 `Setup.command`。加 `--skip-frontend` 可直接打包现有的 `frontend/dist`。

```bash
# 在 tools/qaiappbuilder 目录下
./desktop/build_mac_dmg.sh
```

产物在 `dist/mac/`:`QAI Appbuilder.app` 和 `QAIAppBuilder-<版本>-macos-arm64.dmg`。版本号取自 `build_info.json`。依赖版本在打包时锁定(`requirements-macos.lock`),同一个包装出来的环境一致。

在 git 检出目录里(且装了开发者工具)时,程序文件只取**已提交**的内容。否则按磁盘现状复制并打印警告:这时请确认 `memory/`、`skills/`、`config/` 里没有自己使用时留下的东西。

## 安装和使用

1. 打开 `.dmg`,把 `QAI Appbuilder` 拖到"应用程序"。
2. 首次打开(见下面的"签名"):浏览器里出现进度页,下载 Python、依赖和浏览器组件(约几百 MB,需要网络和至少 2 GB 空间),初始化数据,启动后端,然后进度页自动转到 `http://localhost:8989/`。
3. 之后打开只需几秒。
4. **停止服务**:再次打开应用,选"停止服务"(关掉浏览器标签页不会停止后端)。

下载先走官方源,失败后换国内镜像(与 Windows 安装脚本相同)。中途失败时进度页会写出原因,再次打开应用从中断处继续。需要代理时,在终端里设好 `HTTPS_PROXY` 再运行 `"/Applications/QAI Appbuilder.app/Contents/MacOS/launch"`。

| 内容 | 位置 |
|---|---|
| 程序、数据、设置 | `~/Library/Application Support/QAI Appbuilder/app/`(数据在 `data/`) |
| Python、依赖、浏览器、下载缓存 | 同一目录下的 `app/envs/` |
| 启动器日志 / 后端输出 | `~/Library/Application Support/QAI Appbuilder/` 下的 `launcher.log`、`server.log` |

升级时直接替换"应用程序"里的 `.app`;下次打开会更新程序文件,依赖清单有变化才重新配置环境。保留 `data/`、`memory/USER.md`、用户装的技能和已有的 `config/` 文件。卸载:先停止服务,删掉 `.app` 和上面的用户目录。

端口可用环境变量 `QAI_PORT` 覆盖,但 SSO 登录回调固定是 8989,换端口后无法登录。`QAI_HOME` 可改用户目录(测试用)。

## 签名

目前只做了 **ad-hoc 签名,没有公证**。从网络下载的包会被 Gatekeeper 拦下,用户需要在"系统设置 → 隐私与安全性"里点"仍要打开";受公司管理的 Mac 可能不允许。正式对外分发需要公司的 Apple Developer ID 证书和公证。
