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
  account_menu: "Account menu",
  backend_log_copied: "Backend log copied to clipboard",
  backend_log_copy_failed: "Could not copy the backend log",
  backend_log_exported: "Backend log exported",
  backend_log_export_failed: "Could not export the backend log",
  check_update: "Check for updates",
  check_update_available: "New version {latest} is available (you have {current}).",
  check_update_available_beta: "New beta version {latest} is available (you have {current}).",
  check_update_checking: "Checking for updates…",
  check_update_error: "Could not check for updates.",
  check_update_latest: "You are on the latest version ({current}).",
  check_update_signin: "Please sign in first, then check again.",
  check_update_unknown: "Could not reach the release server. Check the network or proxy and try again.",
  contact_support: "Contact support",
  copy_backend_log: "Copy log",
  copy_email: "Copy address",
  email_copied: "Support address copied",
  export_backend_log: "Export log",
  no_mail_client_message: "No e-mail app was found on this computer. Please send your report to:\n\n{email}\n\nTip: use “Copy log” in this menu and paste the log into your e-mail.",
  no_mail_client_title: "Contact support",
  prompt_hint: "You'll be redirected to the Qualcomm sign-in page.",
  prompt_message: "Please sign in with your Qualcomm account to continue using QAI Appbuilder.",
  prompt_title: "Sign in required",
  redirecting: "Redirecting…",
  register_prompt: "Don't have an account? Register a Qualcomm ID →",
  sign_in: "Sign in",
  sign_out: "Sign out",
  sign_out_confirm: "Are you sure you want to sign out?",
  signed_in: "Signed in",
  serviceExpired: {
    text: "Your sign-in has expired, so qai-service models are unavailable. Sign in again with your account.",
    signIn: "Sign in again",
    failed: "Sign-in did not finish. Please try again.",
  },
  welcome_back: "Welcome back, {name}",
};

export default auth;
