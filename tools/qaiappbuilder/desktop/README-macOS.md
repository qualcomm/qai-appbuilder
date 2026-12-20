# QAI AppBuilder macOS 自包含版（.app / .dmg）

`desktop/build.ps1` / `installer/` 只覆盖 Windows（WebView2 + Inno Setup）。本目录新增的 `build_mac_dmg.sh` 补上 macOS：把 WebUI 应用（前端 dist + Python 后端）连同它依赖的运行时一起打进一个 `.app`，再用 `hdiutil` 生成 `.dmg`。

产物是**自包含**的：app 内置 Python 运行时、venv site-packages、应用源码、运行时 data 和 Playwright Chromium，拷到另一台 Apple Silicon Mac 也能直接跑，不依赖预先存在的项目目录。

## 它和 Windows 桌面版的区别

- Windows 版是 Tauri 原生壳（加载 `http://localhost:8989/`）；macOS 这份是轻量启动器 `.app`：双击后启动内置后端并打开系统浏览器。
- 没有 QNN 原生库：`BUILD.md` 的原生编译只支持 WoS / Linux / Android，macOS 没有 QNN SDK 路径，因此 macOS 版本质是 WebUI。

## 前置条件（仅打包机器需要）

| 组件 | 说明 |
|---|---|
| macOS 11+ / Apple Silicon | `hdiutil`、`sips`、`iconutil` 均为系统自带 |
| 已准备好的环境 | 先跑 `Setup.command`（或 `setup.sh`）生成 `envs/venv` 并初始化 `data/`；再跑 `build.sh` 生成 `frontend/dist` |
| Playwright Chromium | `Setup.command` 会下载；默认在 `~/Library/Caches/ms-playwright` |

最终用户机器**不需要** Python、Node、pnpm 或任何编译工具。

## 构建

```bash
# 在 tools/qaiappbuilder 目录下
./desktop/build_mac_dmg.sh
```

产物（均在被 `.gitignore` 忽略的 `dist/` 下）：

```
dist/mac-full/QAI AppBuilder.app
dist/mac-full/QAI AppBuilder SelfContained.dmg
```

脚本会依次：定位 venv 背后的 Python 运行时 → 复制运行时/venv/源码/前端/数据/Chromium 到 `Contents/Resources/` → 把 venv 的符号链接、入口脚本 shebang 重定位到 bundle 内 → 写 `Info.plist` 和启动器 → `hdiutil create` + `verify`。

## 运行与数据

- 双击 `.app`（或从 dmg 拖到「应用程序」后双击）：启动器检测后端是否已在 `127.0.0.1:8989`，未运行则拉起，然后打开浏览器。
- 端口可用环境变量 `QAI_PORT` 覆盖，便于并行跑多个实例。
- 运行时数据在用户可写目录 `~/Library/Application Support/QAI AppBuilder/data`，首次启动从 bundle 内的种子数据拷贝一份，因此 app 装到只读的 `/Applications` 也能正常工作。

## 实现要点（移植/排错时留意）

- **绕开 venv 激活**：启动器不 `source activate`，而是显式设 `PYTHONHOME=<bundle>/runtime/python`、`PYTHONPATH=<bundle>/app:<bundle>/app/src:<bundle>/app/envs/venv/lib/python3.13/site-packages`。因为 `pyvenv.cfg` 与可编辑安装的 `.pth` 里写死了原构建机绝对路径，直接激活 venv 在别的机器上会失效。
- **Python 运行时可移植**：官方 Python 的 `LC_RPATH` 是 `@executable_path/../lib`（相对），复制后仍正确解析 `libpython3.13.dylib`。
- **Chromium**：设 `PLAYWRIGHT_BROWSERS_PATH=<bundle>/browsers` 指向内置浏览器，避免依赖用户缓存。
- **数据目录变量**：后端用 pydantic settings（前缀 `QAI_`、嵌套字段双下划线），数据根目录正确变量是 `QAI_DATA__DATA_DIR`（不是 `QAI_DATA_ROOT`）。
- **顶层 `interfaces/` 包**必须一起打包：后端 `interfaces.http.error_handlers` 是启动必需的，漏拷会 `ModuleNotFoundError`。
- macOS 上日志里的 `native_file_guard.dll_missing` 是查找 Windows `guard64.dll` 的非致命警告，可忽略。
