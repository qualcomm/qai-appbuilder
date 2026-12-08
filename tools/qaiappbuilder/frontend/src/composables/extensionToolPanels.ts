// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * An extension tool that finished can open one of the extension's panels (`tools[].opens_panel` in
 * its manifest), e.g. Qualcomm Case Manager's "Review & submit" form after the assistant saved a
 * draft. The tool result is plain text; the line `<key>: <value>` (`opens_panel_key`, e.g.
 * `draft_id: 3f2a...`) names what the panel should show.
 *
 * Two rules keep the window from getting in the way:
 *
 * - It opens when the assistant's turn is OVER, not when the tool returns: the assistant's closing
 *   words ("the draft is saved, please fill in ...") are written after the tool call, and a window
 *   that opened earlier would sit on top of them. `queuePanelForToolResult` only remembers the
 *   request; `openQueuedPanel` (called when the turn ends) opens it. A turn that was stopped or
 *   failed drops it (`dropQueuedPanel`).
 * - It opens once per distinct value of the key, so the assistant saving the same draft again does
 *   not pop it up a second time.
 */
import { useExtensionModes } from "@/composables/useExtensionModes";

/** What was already opened: `tab / extension / panel / value`. */
const opened = new Set<string>();

interface Queued {
  token: string;
  extension: string;
  panel: string;
  params: Record<string, string> | null;
  leaveBuiltInMode: () => void;
}

/** The request waiting for the turn to end, per tab (the last one wins: it is the newest draft). */
const queued = new Map<string, Queued>();

/** The value on the `<key>: <value>` line of a tool result, or `""`. */
export function resultValue(output: string, key: string): string {
  if (!/^[a-z][a-z0-9_]*$/.test(key)) return "";
  // One fixed pattern for "a line that is `<name>: <one word>`"; the key is compared as plain
  // text afterwards, so no pattern is ever built from a variable.
  for (const line of output.split(/\r?\n/)) {
    const match = /^([a-z][a-z0-9_]*):[ \t]*(\S+)[ \t]*$/.exec(line);
    if (match !== null && match[1] === key) return match[2] ?? "";
  }
  return "";
}

/**
 * Called when a tool result arrives. Remembers the panel the tool's manifest asks for, unless it
 * was already opened for this value. Returns `true` when a request was queued.
 */
export function queuePanelForToolResult(
  tabId: string,
  tool: string,
  output: string,
  failed: boolean,
  leaveBuiltInMode: () => void,
): boolean {
  if (failed || !tabId) return false;
  const target = useExtensionModes().toolPanelFor(tool);
  if (target === null) return false;
  const value = target.key ? resultValue(output, target.key) : "";
  if (target.key && !value) return false; // an error text or a result without the key
  const token = `${tabId}\u0000${target.extension}\u0000${target.panel}\u0000${value}`;
  if (opened.has(token)) return false;
  queued.set(tabId, {
    token,
    extension: target.extension,
    panel: target.panel,
    params: target.key ? { [target.key]: value } : null,
    leaveBuiltInMode,
  });
  return true;
}

/** The turn of `tabId` ended normally: open what its tools asked for. `true` when one opened. */
export function openQueuedPanel(tabId: string): boolean {
  const request = queued.get(tabId);
  if (request === undefined) return false;
  queued.delete(tabId);
  const made = useExtensionModes().openExtensionPanel(
    tabId,
    request.extension,
    request.panel,
    request.leaveBuiltInMode,
    request.params,
  );
  if (made) opened.add(request.token);
  return made;
}

/** The turn was stopped or failed: the user did not get the answer, so do not pop anything up. */
export function dropQueuedPanel(tabId: string): void {
  queued.delete(tabId);
}

/** Test helper. */
export function __resetExtensionToolPanelsForTests(): void {
  opened.clear();
  queued.clear();
}
