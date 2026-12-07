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
};

static EN: T = T {
    app_title: "QAI Appbuilder",
    tray_show: "Show window",
    tray_quit: "Quit",
    tray_tip: "QAI Appbuilder (running in background)",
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
};

