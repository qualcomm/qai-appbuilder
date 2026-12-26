// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

//! Shell texts. Chosen from the Windows UI language once at start (zh -> Simplified Chinese, else English).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Lang {
    Zh,
    En,
}

pub fn detect() -> Lang {
    #[cfg(windows)]
    {
        use windows::Win32::Globalization::GetUserDefaultUILanguage;
        // primary language id is the low 10 bits; 0x04 = Chinese
        let id = unsafe { GetUserDefaultUILanguage() };
        if id & 0x3ff == 0x04 {
            return Lang::Zh;
        }
    }
    Lang::En
}

pub struct T {
    pub app_title: &'static str,
    pub tray_show: &'static str,
    pub tray_quit: &'static str,
    pub tray_tip: &'static str,
    pub tray_update: &'static str,
    pub tray_beta: &'static str,
    pub upd_beta_tag: &'static str,
    pub upd_connecting: &'static str,
    pub upd_busy: &'static str,
    pub upd_downloading: &'static str,
    pub upd_latest: &'static str,
    pub upd_check_failed: &'static str,
    pub upd_available: &'static str,
    pub upd_manual: &'static str,
    pub upd_download_failed: &'static str,
    pub upd_ready: &'static str,
    pub close_title: &'static str,
    pub close_main: &'static str,
    pub close_content: &'static str,
    pub btn_minimize: &'static str,
    pub btn_minimize_note: &'static str,
    pub btn_quit: &'static str,
    pub btn_quit_note: &'static str,
    pub remember: &'static str,
    pub splash_starting: &'static str,
    pub splash_failed: &'static str,
    pub splash_slow: &'static str,
    pub err_no_root: &'static str,
    pub err_no_venv: &'static str,
    pub err_port_busy: &'static str,
    pub err_spawn: &'static str,
    pub err_exited: &'static str,
    pub err_elevated: &'static str,
    pub err_timeout: &'static str,
    /// Python check failed. `{detail}` = what happened; `{home}` = the `home =` folder of the venv's pyvenv.cfg and
    /// whether it exists (or a note that it could not be read).
    pub err_python: &'static str,
    pub py_home_found: &'static str,
    pub py_home_missing: &'static str,
    pub py_home_unknown: &'static str,
    /// The shell itself failed to start (message-box text before the log path).
    pub err_shell: &'static str,
}

pub fn texts(l: Lang) -> &'static T {
    match l {
        Lang::Zh => &ZH,
        Lang::En => &EN,
    }
}

static ZH: T = T {
    app_title: "QAI Appbuilder",
    tray_show: "显示窗口",
    tray_quit: "退出",
    tray_tip: "QAI Appbuilder(后台运行中)",
    tray_update: "检查更新",
    tray_beta: "接收测试版(beta)",
    upd_beta_tag: " 测试版",
    upd_connecting: "正在连接下载源,准备下载 QAI Appbuilder v{ver}…",
    upd_busy: "{line}\n\n下载完成后会提示安装,无需重复检查。",
    upd_downloading: "正在下载 QAI Appbuilder v{ver}:{pct}%({done}/{total} MB)",
    upd_latest: "当前版本 {ver} 已是最新。",
    upd_check_failed: "检查更新失败(请检查网络或代理):",
    upd_available: "发现新版本 {ver}(当前 {cur})。

{notes}

是否现在下载更新?
是 = 下载;否 = 稍后提醒;取消 = 跳过此版本。",
    upd_manual: "发现新版本 {ver}。当前安装位置无法自动更新(不是安装程序登记的位置、不可写或路径含非 ASCII 字符)。

是否打开下载页面手动更新?",
    upd_download_failed: "下载或校验更新失败,可稍后重试,或到 GitHub 发布页手动下载:",
    upd_ready: "新版本 {ver} 已下载并校验完成。

现在退出并安装?(安装完成后会自动重新打开)",
    close_title: "QAI Appbuilder",
    close_main: "要关闭 QAI Appbuilder 吗?",
    close_content: "退出会停止后台服务;最小化到托盘则服务继续运行,可从系统托盘重新打开。",
    btn_minimize: "最小化到托盘",
    btn_minimize_note: "服务继续在后台运行",
    btn_quit: "退出程序",
    btn_quit_note: "停止服务并关闭窗口",
    remember: "记住我的选择,下次不再询问",
    splash_starting: "正在启动服务…",
    splash_failed: "启动失败",
    splash_slow: "首次启动较慢(需要初始化数据和编译程序),请稍候…",
    err_no_root: "找不到安装目录(应包含 src、apps、factory 文件夹)。请重新安装,或把本程序放回安装目录。",
    err_no_venv: "找不到 Python 运行环境。请重新运行安装程序，或使用开始菜单里的「修复」快捷方式。",
    err_port_busy: "端口 {port} 已被占用。请关闭浏览器版(Start.bat)或其他占用该端口的程序后重试。",
    err_spawn: "无法启动后台服务",
    err_exited: "后台服务意外退出",
    err_elevated: "当前是以管理员身份运行的,服务拒绝启动。\n以管理员身份运行产生的文件会归管理员所有,之后用普通账号运行会出现权限错误。\n\n请任选一种办法:\n1. 用普通(非管理员)账号登录 Windows,再启动本程序;不要使用「以管理员身份运行」。\n2. 如果你接受上述风险,把环境变量 QAI_ALLOW_ELEVATED 设为 1(系统属性 → 环境变量,或在命令行执行 setx QAI_ALLOW_ELEVATED 1),然后重新打开本程序。",
    err_timeout: "后台服务在 5 分钟内未能启动完成。请把下面的日志文件发给技术支持:",
    err_python: "无法运行 Python 运行环境({detail})。\n\n{home}\n\n常见原因:Python 所在文件夹被删除、由其他账号创建而当前账号无权访问,或被安全软件拦截。\n请使用开始菜单里的「修复」快捷方式重新安装运行环境;仍然失败时,请把下面的日志文件发给技术支持:",
    py_home_found: "Python 位置(pyvenv.cfg 的 home):{home}(存在)",
    py_home_missing: "Python 位置(pyvenv.cfg 的 home):{home}(不存在)",
    py_home_unknown: "无法读取 pyvenv.cfg 的 home。",
    err_shell: "QAI Appbuilder 无法启动窗口。",
};

static EN: T = T {
    app_title: "QAI Appbuilder",
    tray_show: "Show window",
    tray_quit: "Quit",
    tray_tip: "QAI Appbuilder (running in background)",
    tray_update: "Check for updates",
    tray_beta: "Receive beta versions",
    upd_beta_tag: " (beta)",
    upd_connecting: "Connecting to download QAI Appbuilder v{ver}…",
    upd_busy: "{line}\n\nYou will be asked to install when the download finishes.",
    upd_downloading: "Downloading QAI Appbuilder v{ver}: {pct}% ({done}/{total} MB)",
    upd_latest: "Version {ver} is the latest.",
    upd_check_failed: "Could not check for updates (check the network or proxy):",
    upd_available: "A new version {ver} is available (you have {cur}).

{notes}

Download the update now?
Yes = download; No = remind me later; Cancel = skip this version.",
    upd_manual: "A new version {ver} is available, but this copy cannot update itself (it is not the install the setup program registered, it is not writable, or the path has non-ASCII characters).

Open the download page to update manually?",
    upd_download_failed: "Downloading or verifying the update failed. Try again later, or download it from the GitHub release page:",
    upd_ready: "Version {ver} is downloaded and verified.

Quit and install now? (the app reopens when the installation is done)",
    close_title: "QAI Appbuilder",
    close_main: "Close QAI Appbuilder?",
    close_content: "Quitting stops the background service; minimizing to the tray keeps it running and you can reopen the window from the system tray.",
    btn_minimize: "Minimize to tray",
    btn_minimize_note: "The service keeps running in the background",
    btn_quit: "Quit",
    btn_quit_note: "Stop the service and close the window",
    remember: "Remember my choice and don't ask again",
    splash_starting: "Starting the service...",
    splash_failed: "Failed to start",
    splash_slow: "The first start takes longer (initialising data and compiling), please wait...",
    err_no_root: "Cannot find the install folder (it must contain src, apps and factory). Reinstall, or put this program back into the install folder.",
    err_no_venv: "The Python environment was not found. Please re-run the installer, or use the Repair shortcut in the Start menu.",
    err_port_busy: "Port {port} is already in use. Close the browser edition (Start.bat) or whatever uses the port, then try again.",
    err_spawn: "Could not start the background service",
    err_exited: "The background service exited unexpectedly",
    err_elevated: "The service refused to start because this program is running as administrator.\nFiles created by an elevated run become owned by Administrators, and later runs from a normal account then fail with permission errors.\n\nDo one of the following:\n1. Sign in to Windows with a standard (non-administrator) account and start this program again. Do not use 'Run as administrator'.\n2. If you accept that risk, set the environment variable QAI_ALLOW_ELEVATED to 1 (System Properties > Environment Variables, or run: setx QAI_ALLOW_ELEVATED 1), then reopen this program.",
    err_timeout: "The background service did not become ready within 5 minutes. Please send this log file to support:",
    err_python: "The Python environment cannot be run ({detail}).\n\n{home}\n\nCommon causes: the folder holding Python was deleted, was created by another account that this account cannot read, or is blocked by security software.\nUse the \"Repair\" shortcut in the Start menu to rebuild the environment; if it still fails, send this log file to support:",
    py_home_found: "Python location (pyvenv.cfg home): {home} (exists)",
    py_home_missing: "Python location (pyvenv.cfg home): {home} (does NOT exist)",
    py_home_unknown: "Could not read the home line of pyvenv.cfg.",
    err_shell: "QAI Appbuilder could not open its window.",
};

