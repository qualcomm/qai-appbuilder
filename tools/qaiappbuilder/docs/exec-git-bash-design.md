# exec 工具的 Git Bash 支持:设计文档(草案)

状态:A 层已实施(分支 feat/exec-git-bash-detect);B 层(安装器自动安装 Git)暂不做。日期:2026-12-11。

实施中根据 review 做的调整:
- 系统 Git 只认 `bin\{sh,bash}.exe`,不选 `usr\bin`:实测 `usr\bin\bash.exe` 启动时不补 PATH,`ls`/`sed`/`git` 全部找不到。
- 不再查找 `%LOCALAPPDATA%\QAIModelBuilder\git`(exe 安装包不会创建它,只有手动 `Setup.bat --git` 才有),只查系统 Git;因此也去掉了按 PE 架构挑选的逻辑。
- 判定只看 `bin\{sh,bash}.exe` 文件是否存在,不实际启动;结果只缓存在进程内存(命中每次 `is_file` 复查,未命中缓存 30 秒),每次构造工具列表和每次 `auto` 命中 POSIX 语法时调用,中途安装 Git 最多 30 秒后生效。
- 提示通过 `git_shell.apply_exec_hint` 在主会话、子代理、讨论发言人三处追加,避免各写一份。
- 工具描述、Host Environment、`AVAILABLE_TOOLS` 里的 “PortableGit” 统一改为 “Git Bash”。
- 行为变化(已确认接受):跑过 `Setup.bat --git`、但没装系统 Git 的老用户,`shell='sh'` 现在会报错并提示改用 cmd/powershell(此前可用)。`Setup.bat --git` 的说明已改为“只给 cmd/PowerShell 命令补 PATH,不启用 sh”。
- `_build_exec_env` 对 `%LOCALAPPDATA%\QAIModelBuilder\git` 的 PATH 处理**有意保留**:它只让 cmd/PowerShell 命令能用到 PortableGit 的 git 和 Unix 工具,与 `sh` 的解析无关;该目录不存在时是空操作,不影响本方案。是否清理它可以以后单独决定。
- 提示只对已找到 Git Bash 的机器追加(见 3.3);是否仅限云端模型见第 7 节。
- 本改动只对 Windows 生效:非 Windows 上 `resolve_git_shell` 返回 `None`,`exec` 仍直接用系统 `sh`,也不追加提示。

## 1. 背景与目标

日志统计(一次会话)里,`exec` 的 `shell=auto` 成功 107 次、失败 41 次;`cmd` 成功 22 次、失败 30 次;`powershell` 成功 18 次、失败 4 次。
失败的主要原因是模型写的命令和实际选中的 shell 语法不匹配。`auto` 靠命令文本猜 shell,猜错时会出现 `cmd` 解析 bash 语法、PowerShell 把 `$VAR` 提前展开等问题。

目标:
1. 运行时能找到系统已安装的 Git for Windows 的 bash(原先只找 `%LOCALAPPDATA%\QAIModelBuilder\git`,exe 安装包不会创建它)。
2. 机器上有 bash 时,提示词引导模型默认使用 Git Bash;没有时行为与现在完全相同(fallback)。
3. 告诉模型 Git Bash 的已知限制。

非目标:
- 不改变 `cmd` / `powershell` 的现有行为;不改变 FileGuard / 沙箱逻辑。
- **本期不做安装器自动安装 Git**(原 3.2,移到第 8 节“暂不做”)。

### 范围分层

本文的工作分两层,彼此独立:

- **A 层(必须做):运行时探测 bash + 按探测结果动态生成提示词。** 不管 bash 来自哪里(用户自己装的 Git、`Setup.bat --git`、将来的安装器步骤),这一层都是使用 bash 的前提。
- **B 层(可选,暂不做):安装器自动安装 Git。** 它只是让“机器上有 bash”的概率更高,不改变 A 层的任何设计。A 层先上线,B 层将来加上时不需要返工。

## 2. 现状(已读代码确认)

### 2.1 exec 如何把命令传给 bash

调用链(`src/qai/ai_coding/infrastructure/tools/handlers/exec.py`):

1. `_resolve_shell(command, shell)`:`auto` 在 Windows 上走 `_detect_shell_type`,其他平台是 `sh`。
2. `_detect_shell_type`:
   - PowerShell here-string 先判为 powershell。
   - 命令含 POSIX 语法(heredoc、herestring、`&&` 链、MSYS 路径、`$(...)`),并且 `_resolve_portable_git_shell("sh")` 能找到 bash,就选 `sh`。
   - 之后按 PowerShell 的 6 条规则判断,都不满足时选 `cmd`。
3. `_select_shell`,`sh`/`bash` 分支(约第 710–727 行):
   - 非 Windows:`[shell, "-c", command]`。
   - Windows:`_resolve_portable_git_shell` 找绝对路径,找不到抛 `ToolError`(提示运行 `Setup.bat --git`)。
   - 命令先经过 `_sanitize_win_paths_for_bash`(把 `X:\...` 转成 `X:/...`,heredoc 正文不动)和 `nul_redirects_to_dev_null`,最终 argv 是 `[bash.exe, "-c", command]`。
4. `_dispatch_exec` 调 `create_subprocess_for_argv`(`src/qai/platform/process/spawn.py`)。
   - 只有 `["cmd", "/c", <含双引号的命令>]` 会走 `create_subprocess_shell`。
   - 其他情况走 `asyncio.create_subprocess_exec(*argv)`。
   - bash 走 exec 路径,Python 用 `list2cmdline` 把 argv 拼成命令行。
5. 子进程环境由 `_build_exec_env` 构造。只有 `%LOCALAPPDATA%\QAIModelBuilder\git\cmd` 或 `usr\bin` 存在时,才会把 git 目录加到 PATH 前面,System32 插在 `usr\bin` 之前。

### 2.2 传参实测

用 `asyncio.create_subprocess_exec(bash.exe, "-c", cmd)` 在本机(ARM64 Windows,x64 Git 2.55.0,bash 5.3.15)直接测:

| 命令 | 结果 |
|---|---|
| `echo 'it'"'"'s ok' "$PWD"` | `it's ok /c/work/...`,正确 |
| `echo "a \"b\" c"` | `a "b" c`,正确 |
| `python -c "print(1+1)"` | `2` |
| `echo 中文 && echo "x y"` | 正确 |
| heredoc,含 `"q"` 和 `$HOME` | 正确 |
| `node -e "console.log(JSON.stringify({a:1}))"` | `{"a":1}` |

结论:exec.py 的传参方式没有引号转义问题。我之前在 PowerShell 里直接 `& bash -c "..."` 看到的异常是 PowerShell 给原生程序传参造成的,和 exec.py 无关。

已知的 Git Bash 限制(不是传参问题):
- 进程替换 `<(...)`:Windows 版 node 读不到 MSYS 的 `/proc/<pid>/fd/N`,报 `Cannot find module 'C:\proc\...'`。
- 每条命令有约 400–1000 ms 的启动开销(x64 模拟下实测)。

### 2.3 bash 路径的解析原有两份实现(改动前),都只认 PortableGit 目录

| 位置 | 作用 | 查找范围 |
|---|---|---|
| `ai_coding/.../handlers/exec.py::_resolve_portable_git_shell` | exec 工具选 bash,会按 PE 架构挑 | 只有 `%LOCALAPPDATA%\QAIModelBuilder\git` |
| `tools/infrastructure/exec_env.py`(第 131 行) | chat 流式路径的 PATH 构造(只补 PATH,不解析 bash) | 同上 |
| `platform/background_process/manager.py::_resolve_portable_git_shell` | 后台进程的 `shell=sh/bash` | 同上,不做架构匹配 |

此外 `exec.py` 的 `_resolve_portable_git_shell` 每次调用都会往 `%TEMP%\qai_sh_debug.log` 追加一行(标注为 TEMP DIAGNOSTIC)。`auto` 对每条命令都会调用它,日志会不断增长。

`exec.py` 与 `qai.tools` 之间有 import-linter 的 `context-isolation` 约束,`background_process` 也不允许依赖 `ai_coding`,所以这几份实现不能直接互相 import,只能抽到 `qai.platform` 共享内核里(已实现为 `qai.platform.process.git_shell`)。

### 2.4 安装

- exe 安装包运行 `installer\_setup_env.bat`,不运行 `Setup.bat`。
- `_setup_env.bat` 没有 PortableGit 步骤。
- `Setup.bat` 的 Step 5 有 PortableGit,但要 `--git` 才执行:先下载 7zr.exe,再下载 `PortableGit-<版本>-<arch>.7z.exe`(版本固定 2.54.0),解压到 `%LOCALAPPDATA%\QAIModelBuilder\git`,失败只警告。
- `_setup_env.bat` 已经在 `:fetch_guard` 里从 GitHub 下载 `guard.zip`(非致命),并带有 `QAI_GITHUB_MIRROR`、`:pick_gh_proxy`、`GH_DEAD` 等镜像、代理和重试逻辑。

## 3. 方案

总体思路:**不打包 Git,也不在安装时下载;运行时探测 bash,有就在提示词里引导模型默认使用,没有就保持现状。**

### 3.1 运行时:统一 bash 探测(A 层,优先级 P0)

新增共享模块 `qai.platform.process.git_shell`,按以下顺序返回 bash 路径(只在 Windows 生效):

1. 注册表 `HKLM\SOFTWARE\GitForWindows\InstallPath`(再查 `HKCU`;先读 64 位视图,再读默认视图)下的 `bin\bash.exe` / `bin\sh.exe`。
2. `%ProgramFiles%\Git`、`%ProgramFiles(x86)%\Git`、`%LOCALAPPDATA%\Programs\Git` 下的 `bin\bash.exe` / `bin\sh.exe`。

要求:
- 只接受 `bin\{bash,sh}.exe`,**不选 `usr\bin`**:实测 `usr\bin\bash.exe` 启动时用继承的 PATH,找不到 `ls`/`sed`/`git`;`bin\` 下的包装程序会自己补 `/usr/bin` 和 `/mingw64/bin`。
- 只靠文件是否存在判定,不依赖 `git.exe` 是否在 PATH 上(MinGit 有 git 没有 bash),也不实际启动 bash 探测。
- 不再按 PE 架构挑选(每个根目录只有一个候选);x64 Git 在 ARM64 上靠模拟运行已实测可用。
- 结果带缓存(进程内):命中的路径每次用 `is_file` 复查,未命中缓存 30 秒。
- 已删除 `qai_sh_debug.log` 的写入。

落点:`exec.py` 和 `background_process/manager.py` 的 `_resolve_portable_git_shell` 都改为调用它(函数名保留,因为调用方和测试会 patch)。`qai.platform` 是共享内核,各 context 依赖它是允许的;模块只依赖标准库。仓库里没找到 import-linter 配置,实际合约未跑过。

`_build_exec_env` 的 PATH 处理:
- `%LOCALAPPDATA%\QAIModelBuilder\git` 下的 PortableGit(只有手动运行 `Setup.bat --git` 才会有,exe 安装包不会装)保持现有逻辑(System32 插在 `usr\bin` 前,避免 `find`/`sort`/`timeout` 等被 GNU 版本覆盖)。
- 系统 Git **不做任何 PATH 处理**(已定)。实测在 PATH 只有 System32 和 Windows 时,直接运行系统 Git 的 `bash.exe -c`,bash 自己会加上 `/mingw64/bin`、`/usr/bin`,`sed`/`grep`/`ls`/`git` 都能找到。PATH 由 Git 安装时决定,appbuilder 不干预,也就不会影响 cmd/PowerShell 的命令解析。`_build_exec_env` 对 `%LOCALAPPDATA%\QAIModelBuilder\git` 的现有处理保持不变。

### 3.2 安装器自动安装 Git(B 层,本期不做,仅作记录)

与 A 层独立:不做它,3.1、3.3 照常工作;将来做了它,3.1 的探测会自动识别新装的 `%LOCALAPPDATA%\QAIModelBuilder\git`。

放在 `:fetch_guard` 之后,独立标签 `:fetch_git_bash`,总是 `exit /b 0`:

1. 探测系统 bash:查注册表 `InstallPath`,再查 `Program Files\Git\bin\bash.exe`。找到就打印 `[SKIP] system Git Bash: <path>`。
2. 探测 `%LOCALAPPDATA%\QAIModelBuilder\git\bin\bash.exe` 或 `usr\bin\bash.exe`。找到就 `[SKIP]`。
3. 如果用户在安装向导里取消勾选,或传了 `--no-git`,就 `[SKIP]`。
4. 否则按架构下载 PortableGit(x64 约 66 MB、arm64 约 64 MB):
   - URL 复用 `:fetch_guard` 的 GitHub 镜像/代理/重试机制。
   - 下载 7zr.exe,参照 `Setup.bat` 的 Step 5a。需要确认 `_setup_env.bat` 是否已有下载 7zr 的逻辑,没有就复用。
   - 解压到 `%LOCALAPPDATA%\QAIModelBuilder\git`。
   - 解压后检查 `bin\bash.exe`;失败打印 `[WARN] ... exec shell='sh' will be unavailable`,不中断安装。
5. 版本号不要在 `Setup.bat` 和 `_setup_env.bat` 里各写一份。放到一个共享位置(如 `installer\git_version.txt` 或现有的版本配置文件),两处读取。当前最新版是 `v2.56.1.windows.2`,`Setup.bat` 里固定的是 2.54.0。
6. 校验:`-MinSize` 取实际包大小的约 85%,下载后用 SHA256 校验(GitHub release 页面有每个文件的 SHA256),避免被代理截断或篡改。校验值随版本号一起放在共享配置里。

`qaiappbuilder.iss`:加一个默认勾选的组件或任务 “Install Git Bash (needed for shell='sh', downloaded from GitHub, about 65 MB)”,取消勾选时给 `_setup_env.bat` 传 `--no-git`。需要先看 `.iss` 里 `[Tasks]`/`[Components]` 现有的组织方式和 `_setup_env.bat` 的调用参数。

安装包体积不变。

### 3.3 动态提示词(A 层,优先级 P0)

提示词必须按探测结果生成,不能写死“默认用 bash”,否则没装 Git 的用户会被引导到必败的路径。

1. 工具描述(`_shared.py` 第 649 行和 1601 行附近,实施时再确认实际出处和是否还有 chat 流式路径的另一份)按探测结果分两种:
   - **探测到 bash**:写明 Windows 默认使用 `shell='sh'`(Git Bash);只有 PowerShell cmdlet、`.bat`/`.cmd` 才用 `powershell`/`cmd`。同时写 Git Bash 的限制:不要用 `<(...)` 进程替换(改用临时文件或管道),路径可写 `C:/...` 或 `/c/...`。
   - **未探测到**:保持现有文案,不提 `sh`。
2. 探测结果有缓存,工具 schema 的生成频率比命令执行低,但要确认 schema 是每次请求生成还是启动时生成。如果是启动时生成,用户中途装了 Git 要重启才生效,文档里要写清楚,或改成每次请求读缓存。
3. **本期不改 `auto` 的判定规则**,只改提示词。先观察日志里 `auto` 的失败率,再决定是否让 `auto` 在有 bash 时默认选 `sh`(只有明显的 PowerShell 语法才选 powershell)。
4. 可选的小规则:命令里出现 `<(` / `>(` 时 `auto` 不判为 `sh`。实施前需要先确认这个判断在现有测试里不会误伤。
5. 不改“Windows 固定 PowerShell”。理由:POSIX 风格的命令在 PowerShell 5.1 下有很多不兼容(`&&`、heredoc、`$(...)`),固定 PowerShell 会把当前 `auto` 判为 `sh` 的命令全部改成失败。如果要进一步收敛,可以让模型在系统提示里明确声明 shell,但这属于提示词层面,不在本文范围内。

### 3.4 `ToolError` 文案(A 层,优先级 P1)

`_select_shell` 找不到 bash 时的提示改为:
- 先说明已查了哪些位置(注册表 `InstallPath`、`Program Files\Git`)。
- 给出两个解决办法:安装 Git for Windows,或者改用 `shell='cmd'`/`'powershell'`。
- 不再提示运行 `Setup.bat --git`,因为 exe 安装用户没有这个脚本。

这一条在提示词默认引导 bash 之后更重要:模型偶尔仍会显式写 `shell='sh'`,而用户机器上没有 Git 时,它要能从错误信息里直接改用 cmd/powershell。

## 4. 兼容性与风险

| 风险 | 处理 |
|---|---|
| 系统 Git 是 x64,机器是 ARM64 | 已实测可以运行(模拟),只是慢;不做架构预检,真的跑不起来时按普通命令失败返回 |
| 跑过 `Setup.bat --git`、没装系统 Git 的老用户 | 不再查 `%LOCALAPPDATA%\QAIModelBuilder\git`,`shell='sh'` 报错并提示改用 cmd/powershell(已确认接受) |
| 没装 Git 的用户 | 提示词不提 `sh`,行为与现在完全相同;本方案对他们没有改善 |
| 提示词引导 bash 后,模型仍显式写 `shell='sh'`,但机器上没有 Git | 错误文案(3.4)直接告诉模型改用 cmd/powershell |
| 模型把 cmd 习惯的命令(`dir`、`%VAR%`、`copy`)送进 bash | 提示词里写明 cmd/PowerShell 专用语法的例外;`auto` 规则本期不动,观察日志后再定 |
| 系统 Git 版本很旧或被用户精简 | 只检查 `bash.exe` 存在;运行出错时按普通命令失败返回,不预先禁用 |
| 提示词在启动时生成,中途装 Git 不生效 | 已确认每次构造工具列表时重新探测,中途装 Git 最多 30 秒后生效 |
| 共享模块被各 context 导入,可能引入 import 循环 | 模块只依赖标准库;import-linter 配置在仓库里没找到,未实际跑过合约检查 |
| (B 层,暂不做)下载 PortableGit arm64 版后能否运行,没有实测 | 将来做 B 层时要在 ARM64 机器上验证 |
| (B 层,暂不做)GitHub 不可达 / 多下载约 65 MB | 将来做 B 层时:下载非致命、默认勾选可取消、已有 Git 时跳过 |

## 5. 测试计划

单元测试(当前环境缺 structlog 和 psutil,需要先补依赖,或在 CI 里跑):
- bash 探测:`Program Files\Git`、注册表路径、`usr\bin` 不可用、`%LOCALAPPDATA%\QAIModelBuilder\git` 不再被查找、注册表有值但文件不存在、缓存命中/过期/文件被删。用 monkeypatch 注册表和环境变量。
- 动态提示词:探测到 bash 时包含 `sh` 引导和 `<(...)` 限制;未探测到时与现有文案逐字一致。
- `_build_exec_env`:只有系统 Git 时,PATH 与现状完全相同(不插入任何 git 目录)。
- 错误文案:找不到 bash 时的提示内容。
- (若做 3.3 第 4 点)`_detect_shell_type`:含 `<(` 的命令不选 `sh`;已有的 POSIX 语法用例保持不变。

集成/手工测试:
- 本机(ARM64 + x64 Git)通过 `exec` 工具跑第 2.2 节那组命令,而不是直接 subprocess。
- 临时让探测失败(改环境变量或重命名 Git 目录):提示词回到现有文案,`auto` 行为不变。
- 观察上线后日志:`auto`/`sh`/`cmd`/`powershell` 各自的成功率,作为是否改 `auto` 规则的依据。

## 6. 实施顺序(A 层)

1. 运行时 bash 探测(3.1)+ 单元测试 + 去掉每次写 `qai_sh_debug.log`。
2. 动态提示词(3.3)+ 错误文案(3.4)。
3. 上线观察 `auto` 的失败率,再决定是否调整 `auto` 规则。

每一步单独分支、单独提交(`git commit -s`),可以分别合并和回退。

## 7. 已确认的决定与待查项

已确认(2026-12-11):
1. 系统 Git 不处理 PATH(见 3.1)。
2. 3 份找 bash 的逻辑用共享模块,放在 `qai.platform` 下。实施前先用 import-linter 配置确认依赖方向;如果不允许,回到各自保留并同步顺序,并在提交说明里写明原因。
3. 提示词措辞先用“优先”:Windows 上优先用 `shell='sh'`,PowerShell cmdlet 和 `.bat` 仍用对应 shell。观察日志后再决定是否收紧。

实施前自查(不需要用户决定):
- 工具 schema 是每次请求生成还是启动时生成,决定中途装 Git 是否需要重启。

## 8. 暂不做(B 层:安装器自动安装 Git)

与 A 层独立。A 层上线后,如果发现没有 Git 的用户比例高、值得投入,再做。设计见 3.2。额外待确认项:
- `.iss` 里的 Git Bash 选项默认勾选还是不勾选。
- 版本号和 SHA256 放在哪个共享文件。
- `Setup.bat` 里固定的 2.54.0 是否一并更新。