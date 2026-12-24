// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  stopAttachedChatRun,
  stopBackgroundProcesses,
} from "./useStopResidualWork";

const h = vi.hoisted(() => ({
  apiJson: vi.fn(),
  fetchBgpList: vi.fn(),
  stopBgp: vi.fn(),
  confirm: vi.fn(),
  toastError: vi.fn(),
  detach: vi.fn(),
  store: {
    tabs: [] as Array<{
      id: string;
      conversationId: string | null;
      activeBgProcessIds: Set<string>;
    }>,
    noteBackgroundProcessState: vi.fn(),
    requestCancel: vi.fn(),
    confirmAbort: vi.fn(),
  },
}));

vi.mock("@/api", () => ({ apiJson: h.apiJson }));
vi.mock("@/api/backgroundProcess", () => ({
  fetchBgpList: h.fetchBgpList,
  stopBgp: h.stopBgp,
}));
vi.mock("@/composables/useConfirm", () => ({
  useConfirm: () => ({ confirm: h.confirm }),
}));
vi.mock("@/composables/useToast", () => ({
  useToast: () => ({ error: h.toastError }),
}));
vi.mock("@/composables/chat/useActiveChatRunAttach", () => ({
  stopActiveChatRunAttach: h.detach,
}));
vi.mock("@/stores/chatTabs", () => ({ useChatTabsStore: () => h.store }));

const t = (key: string, p?: Record<string, unknown>): string =>
  p === undefined ? key : `${key} ${JSON.stringify(p)}`;

const proc = (id: string, session: string, status = "running") => ({
  id,
  session_id: session,
  status,
  command: `cmd ${id}`,
});

const chatRun = {
  kind: "chat",
  tab_id: "tab-other",
  conversation_id: "conv-1",
  stop: {
    method: "POST",
    path: "/api/chat/stop",
    body: { tab_id: "tab-other" },
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  h.store.tabs = [
    { id: "tab-1", conversationId: "conv-1", activeBgProcessIds: new Set() },
  ];
});

describe("stopAttachedChatRun", () => {
  it("stops the run through the backend using the run's own stop call", async () => {
    h.apiJson
      .mockResolvedValueOnce({ items: [chatRun] })
      .mockResolvedValueOnce({ aborted: true });

    await expect(stopAttachedChatRun("tab-1")).resolves.toBe(true);

    expect(h.apiJson).toHaveBeenLastCalledWith("POST", "/api/chat/stop", {
      tab_id: "tab-other",
    });
    expect(h.detach).toHaveBeenCalledWith("tab-1");
    expect(h.store.confirmAbort).toHaveBeenCalledWith("tab-1");
  });

  it("leaves the tab to settle itself when the run had already finished", async () => {
    h.apiJson
      .mockResolvedValueOnce({ items: [chatRun] })
      .mockResolvedValueOnce({ aborted: false });

    await expect(stopAttachedChatRun("tab-1")).resolves.toBe(true);

    expect(h.store.confirmAbort).not.toHaveBeenCalled();
  });

  it("reports nothing to stop when no chat run matches", async () => {
    h.apiJson.mockResolvedValueOnce({
      items: [{ ...chatRun, tab_id: "x", conversation_id: "conv-2" }],
    });

    await expect(stopAttachedChatRun("tab-1")).resolves.toBe(false);
  });
});

describe("stopBackgroundProcesses", () => {
  it("terminates only this conversation's live processes, after confirmation", async () => {
    h.fetchBgpList.mockResolvedValue([
      proc("a", "conv-1"),
      proc("b", "conv-2"),
      proc("c", "conv-1", "exited"),
    ]);
    h.confirm.mockResolvedValue(true);

    await stopBackgroundProcesses("tab-1", t);

    expect(h.confirm).toHaveBeenCalledTimes(1);
    expect(h.confirm.mock.calls[0]?.[0].message).toContain("cmd a");
    expect(h.confirm.mock.calls[0]?.[0].message).not.toContain("cmd b");
    expect(h.stopBgp.mock.calls).toEqual([["a"]]);
    expect(h.store.noteBackgroundProcessState).toHaveBeenCalledWith(
      "a",
      "stopped",
    );
  });

  it("keeps the processes running when the user declines", async () => {
    h.fetchBgpList.mockResolvedValue([proc("a", "conv-1")]);
    h.confirm.mockResolvedValue(false);

    await stopBackgroundProcesses("tab-1", t);

    expect(h.stopBgp).not.toHaveBeenCalled();
  });

  it("does not ask when nothing is running, and clears a stale marker", async () => {
    h.store.tabs[0]!.activeBgProcessIds.add("gone");
    h.fetchBgpList.mockResolvedValue([]);

    await stopBackgroundProcesses("tab-1", t);

    expect(h.confirm).not.toHaveBeenCalled();
    expect(h.store.noteBackgroundProcessState).toHaveBeenCalledWith(
      "gone",
      "stopped",
    );
  });

  it("tells the user when a process could not be stopped", async () => {
    h.fetchBgpList.mockResolvedValue([proc("a", "conv-1")]);
    h.confirm.mockResolvedValue(true);
    h.stopBgp.mockRejectedValue(new Error("boom"));

    await stopBackgroundProcesses("tab-1", t);

    expect(h.toastError).toHaveBeenCalledWith("chat.background.stopFailed");
  });
});
