// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// =============================================================================
// i18n locale sub-file — 手工维护，UTF-8（无 BOM）。
//
// 真值源说明：本项目 i18n 已无自动生成管道（旧的 _L8-locale-gen.py 与
// _migrated/*.json 均未保留在仓库）。因此本文件就是当前唯一真值源，
// 必须手工维护。修改时严守 AGENTS.md §3.10 文件编码铁律（UTF-8，禁止
// GBK/CP437 等非 UTF-8 编码，禁止双重编码损坏）。
//
// 类型：en/{ns}.ts 经主入口 en.ts 组装后由 typeof 推导出 MessageSchema；
// zh-CN / zh-TW 的同名子文件须保持与 en 完全一致的 key 结构（由 locale
// parity 测试 + tsc 强制）。
// =============================================================================

const auth = {
  account_menu: "帳戶選單",
  backend_log_copied: "後端日誌已複製到剪貼簿",
  backend_log_copy_failed: "後端日誌複製失敗",
  backend_log_exported: "後端日誌已匯出",
  backend_log_export_failed: "後端日誌匯出失敗",
  check_update: "檢查更新",
  check_update_available: "發現新版本 {latest}(目前 {current})。",
  check_update_available_beta: "發現新的測試版 {latest}(目前 {current})。",
  check_update_checking: "正在檢查更新…",
  check_update_error: "檢查更新失敗。",
  check_update_latest: "目前已是最新版本({current})。",
  check_update_signin: "請先登入,再檢查更新。",
  check_update_unknown: "無法連線發佈伺服器,請檢查網路或代理後重試。",
  contact_support: "聯絡支援",
  copy_backend_log: "複製日誌",
  copy_email: "複製信箱",
  email_copied: "支援信箱已複製",
  export_backend_log: "匯出日誌",
  no_mail_client_message: "這台電腦上找不到郵件程式。請將問題寄送到：\n\n{email}\n\n提示：可以使用本選單裡的「複製日誌」，再把日誌貼到郵件裡。",
  no_mail_client_title: "聯絡支援",
  prompt_hint: "您將被跳轉到 Qualcomm 登入頁面。",
  prompt_message: "請使用您的 Qualcomm 帳號登入後繼續使用 QAI Appbuilder。",
  prompt_title: "需要登入",
  redirecting: "正在跳轉…",
  register_prompt: "還沒有帳號？點此註冊 Qualcomm ID →",
  sign_in: "登入",
  sign_out: "登出",
  sign_out_confirm: "確定要登出嗎？",
  signed_in: "已登入",
  serviceExpired: {
    text: "登入已過期，qai-service 模型暫時無法使用。請重新輸入帳號登入。",
    signIn: "重新登入",
    failed: "登入未完成，請重試。",
  },
  welcome_back: "歡迎回來，{name}",
};

export default auth;
