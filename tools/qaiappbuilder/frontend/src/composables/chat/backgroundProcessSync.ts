// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
/**
 * Which background processes of a conversation are still running, asked from
 * the server.
 *
 * A tab's `activeBgProcessIds` is filled from live frames only, so after a page
 * reload (or when a conversation is re-opened in a new tab) it is empty while
 * the processes keep running - and the Stop button disappears with it. A process
 * record is owned by the CONVERSATION id, so it can always be found again.
 */
import { fetchBgpList, type BgpInfo } from "@/api/backgroundProcess";
import { useChatTabsStore } from "@/stores/chatTabs";

const TERMINAL = new Set<string>(["exited", "failed", "stopped"]);

/** The not-yet-finished background processes owned by `conversationId`. */
export async function liveBackgroundProcesses(
  conversationId: string,
): Promise<BgpInfo[]> {
  const all = await fetchBgpList();
  return (Array.isArray(all) ? all : []).filter(
    (p) => p.session_id === conversationId && !TERMINAL.has(p.status),
  );
}

/** Mark the conversation's running processes on its tab. Best-effort. */
export async function syncBackgroundProcesses(
  conversationId: string,
): Promise<void> {
  let live: BgpInfo[];
  try {
    live = await liveBackgroundProcesses(conversationId);
  } catch {
    return; // transient - the next live frame marks the tab anyway
  }
  const store = useChatTabsStore();
  for (const p of live) {
    store.noteBackgroundProcessState(p.id, p.status, p.session_id);
  }
}
