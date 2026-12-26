// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * The few things the page may ask the desktop shell to do.
 *
 * The page is served by the local backend and gets no Tauri IPC. It navigates to
 * `qai-shell://update/<action>`; the shell intercepts that (the page stays where
 * it is) and, for the channel, answers with a `qai-shell-update` window event.
 * The accepted actions are listed in `desktop/src-tauri/src/update_ui.rs`.
 */

export type ShellUpdateAction =
  | "check"
  | "status"
  | "channel/beta"
  | "channel/stable";

export const SHELL_UPDATE_EVENT = "qai-shell-update";

export function askShell(action: ShellUpdateAction): void {
  window.location.assign(`qai-shell://update/${action}`);
}
