// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
/**
 * What the Stop button does when the page holds no in-flight transport for the
 * tab, yet something is still running:
 *
 *   - a turn this page did not start (re-attached after a reload / re-open, or a
 *     headless follow-up) -> stop it through the backend;
 *   - only background processes are left -> ask first, then terminate them.
 *     Unlike stopping a turn this is irreversible, and the process may be a long
 *     job the user wants to keep (a model conversion, a download, a server).
 */
import { apiJson } from "@/api";
import { stopBgp, type BgpInfo } from "@/api/backgroundProcess";
import { liveBackgroundProcesses } from "@/composables/chat/backgroundProcessSync";
import { stopActiveChatRunAttach } from "@/composables/chat/useActiveChatRunAttach";
import type { ActiveRunItemWire } from "@/composables/chat/useActiveChatRuns";
import { useConfirm } from "@/composables/useConfirm";
import { useToast } from "@/composables/useToast";
import { useChatTabsStore, type TabId } from "@/stores/chatTabs";

type Translate = (key: string, params?: Record<string, unknown>) => string;

const COMMAND_PREVIEW_CHARS = 80;

function preview(command: string): string {
  const oneLine = command.replace(/\s+/g, " ").trim();
  return oneLine.length > COMMAND_PREVIEW_CHARS
    ? `${oneLine.slice(0, COMMAND_PREVIEW_CHARS)}…`
    : oneLine;
}

/**
 * Stop the turn that is running for this tab but that this page holds no
 * transport for. Returns `false` when the backend knows no such run, so the
 * caller can go on to the other kinds of running work.
 */
export async function stopAttachedChatRun(tabId: TabId): Promise<boolean> {
  const store = useChatTabsStore();
  const tab = store.tabs.find((t) => t.id === tabId);
  if (tab === undefined) return false;
  try {
    const res = await apiJson<{ items?: ActiveRunItemWire[] }>(
      "GET",
      "/api/chat/active-runs",
    );
    const run = (res.items ?? []).find(
      (it) =>
        it.kind === "chat" &&
        (it.tab_id === tabId ||
          (tab.conversationId !== null &&
            it.conversation_id === tab.conversationId)),
    );
    if (run === undefined) return false;
    const stopped = await apiJson<{ aborted?: boolean }>(
      run.stop.method,
      run.stop.path,
      run.stop.body,
    );
    // `aborted: false` = it had just finished; its `done` settles the tab.
    if (stopped?.aborted !== false) {
      stopActiveChatRunAttach(tabId);
      store.requestCancel(tabId);
      store.confirmAbort(tabId);
    }
    return true;
  } catch {
    return false;
  }
}

/** Ask, then terminate the background processes of this tab's conversation. */
export async function stopBackgroundProcesses(
  tabId: TabId,
  t: Translate,
): Promise<void> {
  const store = useChatTabsStore();
  const tab = store.tabs.find((x) => x.id === tabId);
  if (tab === undefined) return;
  const conversationId = tab.conversationId;
  if (conversationId === null || conversationId === "") return;
  const marked = [...tab.activeBgProcessIds];

  let live: BgpInfo[];
  try {
    live = await liveBackgroundProcesses(conversationId);
  } catch {
    useToast().error(t("chat.background.stopFailed"));
    return;
  }
  // Ids the server no longer reports as running: drop the stale busy marker.
  const liveIds = new Set(live.map((p) => p.id));
  for (const id of marked) {
    if (!liveIds.has(id)) store.noteBackgroundProcessState(id, "stopped");
  }
  if (live.length === 0) return;

  const ok = await useConfirm().confirm({
    title: t("chat.background.confirmTitle"),
    message: t("chat.background.confirmMessage", {
      n: live.length,
      commands: live.map((p) => preview(p.command)).join(" ; "),
    }),
    confirmText: t("chat.background.confirmOk"),
    cancelText: t("chat.background.confirmKeep"),
    confirmStyle: "danger",
  });
  if (!ok) return;

  let failed = false;
  for (const p of live) {
    try {
      await stopBgp(p.id);
      store.noteBackgroundProcessState(p.id, "stopped");
    } catch {
      failed = true;
    }
  }
  if (failed) useToast().error(t("chat.background.stopFailed"));
}
