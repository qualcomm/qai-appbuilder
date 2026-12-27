// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
import { beforeEach, describe, expect, it, vi } from "vitest";
import { stopConversationWork } from "./useStopResidualWork";

const h = vi.hoisted(() => ({
  apiJson: vi.fn(),
  toastError: vi.fn(),
  detach: vi.fn(),
  store: {
    tabs: [] as Array<{
      id: string;
      conversationId: string | null;
      status: string;
      activeBgProcessIds: Set<string>;
    }>,
    noteBackgroundProcessState: vi.fn(),
    requestCancel: vi.fn(),
    confirmAbort: vi.fn(),
  },
}));

vi.mock("@/api", () => ({ apiJson: h.apiJson }));
vi.mock("@/composables/useToast", () => ({
  useToast: () => ({ error: h.toastError }),
}));
vi.mock("@/composables/chat/useActiveChatRunAttach", () => ({
  stopActiveChatRunAttach: h.detach,
}));
vi.mock("@/stores/chatTabs", () => ({ useChatTabsStore: () => h.store }));

const t = (key: string): string => key;

function tab(status: string, processes: string[] = []) {
  return {
    id: "tab-1",
    conversationId: "conv-1",
    status,
    activeBgProcessIds: new Set(processes),
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  h.apiJson.mockResolvedValue({ process_ids: ["p1"] });
  h.store.tabs = [tab("idle", ["p1", "stale"])];
});

describe("stopConversationWork", () => {
  it("asks the backend to stop the whole conversation in one call", async () => {
    await stopConversationWork("tab-1", false, t);

    expect(h.apiJson.mock.calls).toEqual([
      ["POST", "/api/chat/conversations/conv-1/stop"],
    ]);
    expect(h.store.noteBackgroundProcessState.mock.calls).toEqual([
      ["p1", "stopped"],
      ["stale", "stopped"],
    ]);
  });

  it("settles a turn this page only watches", async () => {
    h.store.tabs = [tab("streaming")];

    await stopConversationWork("tab-1", false, t);

    expect(h.detach).toHaveBeenCalledWith("tab-1");
    expect(h.store.confirmAbort).toHaveBeenCalledWith("tab-1");
  });

  it("leaves the page's own stream to its transport", async () => {
    h.store.tabs = [tab("aborting")];

    await stopConversationWork("tab-1", true, t);

    expect(h.apiJson).toHaveBeenCalledTimes(1);
    expect(h.store.confirmAbort).not.toHaveBeenCalled();
  });

  it("tells the user when the stop did not go through", async () => {
    h.apiJson.mockRejectedValue(new Error("boom"));

    await stopConversationWork("tab-1", false, t);

    expect(h.toastError).toHaveBeenCalledWith("chat.stopFailed");
    expect(h.store.noteBackgroundProcessState).not.toHaveBeenCalled();
  });
});
