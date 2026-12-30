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
  actionLabel: "Set work directory",
  browse: "Choose folder…",
  browseFailed: "Could not open the folder dialog",
  cancel: "Cancel",
  confirm: "Save",
  defaultLabel: "Default",
  headerLabel: "Work Dir",
  headerTitle: "Set the working directory for this conversation",
  hint: "Leave empty to use the global default directory (C:\\WoS_AI). The AI can read/write here for this session without re-prompting.",
  noAccess: "No read and write access to this folder",
  notAbsolute: "Enter the full path of a folder",
  notDirectory: "This path is a file, not a folder",
  notFound: "This folder does not exist",
  pillTitle: "Session work directory: {path}\nClick to change.",
  placeholder: "e.g. C:\\WoS_AI\\my-project",
  saveFailed: "Failed to set work directory",
  saving: "Saving...",
  title: "Session Work Directory",
};

export default sessionWorkspace;
