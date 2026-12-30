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

const sessionWorkspace = {
  actionLabel: "设置工作目录",
  browse: "选择文件夹…",
  browseFailed: "无法打开文件夹选择框",
  cancel: "取消",
  confirm: "保存",
  defaultLabel: "默认",
  headerLabel: "工作目录",
  headerTitle: "设置当前会话的工作目录",
  hint: "留空则使用全局默认目录（C:\\WoS_AI）。本会话内 AI 可在此目录读写，无需重复授权。",
  noAccess: "没有该文件夹的读写权限",
  notAbsolute: "请输入文件夹的完整路径",
  notDirectory: "该路径是文件，不是文件夹",
  notFound: "该文件夹不存在",
  pillTitle: "会话工作目录：{path}\n点击修改",
  placeholder: "例如 C:\\WoS_AI\\my-project",
  saveFailed: "设置工作目录失败",
  saving: "保存中...",
  title: "会话工作目录",
};

export default sessionWorkspace;
