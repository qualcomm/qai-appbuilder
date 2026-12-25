// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// i18n sub-file for Settings -> Extensions (ExtensionsPanel.vue). UTF-8.
// zh-CN / zh-TW mirror the en key structure exactly (tsc + parity test).

const extensions = {
  builtin: "內建",
  builtinHint: "隨應用程式提供：可以停用，無法解除安裝。",
  title: "擴充",
  subtitle: "擴充用來為應用程式增加新功能。你可以在這裡安裝、啟用與管理擴充。",
  guidePrefix: "想自己開發擴充？請參考",
  guideLink: "擴充開發指南",
  guideSave: "儲存到…",
  guideSaved: "指南已儲存。",
  empty: {
    title: "尚未安裝擴充。",
    hint: "加入 .zip 或資料夾，或直接放進上方目錄後按「全部重新載入」。",
  },
  state: {
    loaded: "已啟用",
    failed: "載入失敗",
    disabled: "已停用",
    warnings: "有警告",
  },
  count: {
    tools: "{n} 個工具",
    skills: "{n} 個技能",
    mcp: "{n} 個 MCP 伺服器",
    prompts: "提示詞",
  },
  detail: {
    tools: "工具",
    skills: "技能",
    mcp: "MCP 伺服器",
    prompts: "提示詞",
    settings: "設定",
  },
  group: {
    read: "讀取",
    edit: "編輯",
    command: "命令",
    none: "一律可用",
  },
  action: {
    addZip: "加入 .zip…",
    addFolder: "加入資料夾…",
    reloadAll: "全部重新載入",
    details: "詳細",
    less: "收合",
    settings: "設定",
    enable: "啟用",
    disable: "停用",
    installDeps: "安裝相依套件",
    reload: "重新載入",
    working: "處理中…",
    uninstall: "解除安裝",
    install: "安裝",
    update: "更新",
  },
  install: {
    runsFrontendCode: "此擴充還會在應用程式頁面內執行 JavaScript，可使用你目前的登入工作階段。請只安裝完全信任來源的擴充。",
    title: "安裝擴充",
    titleUpdate: "更新擴充",
    replaces: "取代 v{v}",
    runsCode: "此擴充會在應用程式內執行 Python 程式碼。",
    trust: "目前尚未執行任何東西。請只安裝來源可信的擴充。",
  },
  settings: {
    title: "設定 — {name}",
    none: "此擴充沒有可設定項目。",
    secretKeep: "已儲存 — 留空則維持不變",
    secretUnset: "未設定",
    actionDone: "已完成",
    saveFirst: "先儲存，再執行",
    willClear: "儲存後將清除",
    undo: "復原",
    clear: "清除",
  },
  uninstall: {
    title: "解除安裝 {name}？",
    message: "它的工具、技能、提示詞和 MCP 伺服器會立即移除。",
    purge: "同時刪除它的資料和已儲存的密鑰",
  },
  sandbox: {
    label: "僅在擴充功能內可用",
    hint: "開啟後，只有從「擴充功能」選單進入它，才能使用它的工具、技能、提示詞和 MCP 服務。這只限制助理能看到什麼，不是安全隔離。",
  },
  toast: {
    sandboxOn: "已設為僅在擴充功能內可用",
    sandboxOff: "已設為所有對話可用",
    loadFailed: "無法載入擴充清單：{error}",
    failed: "{name} 載入失敗：{error}",
    depsInstalled: "相依套件已安裝",
    reloadedAll: "擴充已重新載入",
    reloaded: "{name} 已重新載入",
    enabled: "{name} 已啟用",
    disabled: "{name} 已停用",
    uninstalled: "{name} 已解除安裝",
    installed: "{name} 已安裝",
    settingsSaved: "{name} 的設定已儲存",
  },
  studio: {
    name: "擴充工坊",
    prefill: "我想做一個擴充功能：",
    editPrefill: "修改擴充功能 {name}：",
    restorePrefill: "把擴充功能 {name} 恢復到上一版。",
    edit: "用 AI 修改",
    restore: "恢復上一版",
    export: "匯出",
  },
  mode: {
    frontendFailed: "擴充介面載入失敗",
    close: "關閉",
    minimize: "收起（已填內容不會丟）",
    button: "擴充",
    exit: "離開此擴充模式",
    none: "尚無擴充在這裡提供入口。",
    settings: "擴充設定…",
  },
};

export default extensions;
