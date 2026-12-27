// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * One press of Stop ends everything that is running for the tab's CONVERSATION:
 * every turn (also the ones under other tab ids, which this page does not show),
 * its sub-agents and its background processes. Other conversations are left
 * alone. The backend does the stopping; this settles what the page shows.
 */
import { apiJson } from "@/api";
import { stopActiveChatRunAttach } from "@/composables/chat/useActiveChatRunAttach";
import { useToast } from "@/composables/useToast";
import { useChatTabsStore, type TabId } from "@/stores/chatTabs";

type Translate = (key: string, params?: Record<string, unknown>) => string;

interface StopConversationWire {
  process_ids?: string[];
}

/**
 * @param hasTransport this page is streaming the turn itself; its transport
 *   settles the tab, so it must not be settled here as well.
 */
export async function stopConversationWork(
  tabId: TabId,
  hasTransport: boolean,
  t: Translate,
): Promise<void> {
  const store = useChatTabsStore();
  const tab = store.tabs.find((x) => x.id === tabId);
  if (tab === undefined) return;
  const conversationId = tab.conversationId;
  if (conversationId === null || conversationId === "") return;
  const marked = [...tab.activeBgProcessIds];

  let stopped: StopConversationWire;
  try {
    stopped = await apiJson<StopConversationWire>(
      "POST",
      `/api/chat/conversations/${encodeURIComponent(conversationId)}/stop`,
    );
  } catch {
    useToast().error(t("chat.stopFailed"));
    return;
  }
  // Nothing of this conversation runs any more, so also drop stale markers.
  for (const id of new Set([...marked, ...(stopped.process_ids ?? [])])) {
    store.noteBackgroundProcessState(id, "stopped");
  }
  if (
    !hasTransport &&
    (tab.status === "streaming" || tab.status === "aborting")
  ) {
    stopActiveChatRunAttach(tabId);
    store.requestCancel(tabId);
    store.confirmAbort(tabId);
  }
}
