// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
// A sub-agent card whose session does not exist (every GET / interrupt answers 404) used to spin forever,
// with a Stop button that rolled back on 404, and came back on every restart. It is now settled as `error`
// after a sustained 404 (3 in a row AND 30 s since first seen), revived if the session shows up later, and
// left alone on network errors. A Stop that answers 404 ends the card.
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api", () => ({
  apiJson: (...args: unknown[]) => apiJson(...args),
}));

import { useChatTabsStore } from "@/stores/chatTabs";

const SID = "01SUBAGENTGONE";
const gone = Object.assign(new Error("not found"), { status: 404, code: "chat.sub_agent_session_not_found" });
const offline = Object.assign(new Error("network"), { status: 0, code: "network" });

function setup() {
  const store = useChatTabsStore();
  const tab = store.openTab({});
  const message = {
    id: "m-1",
    role: "assistant",
    content: "",
    subAgentBlocks: [
      { index: 0, total: 1, prompt_preview: "task", turns: [], rounds: 0, status: "background", subagent_id: SID },
    ],
  };
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  store._patchTab(tab.id, { messages: [message as any] });
  store.tabs.find((t) => t.id === tab.id)!.activeSubAgentIds.add(SID);
  return { store, tabId: tab.id };
}

function blockStatus(store: ReturnType<typeof useChatTabsStore>, tabId: string): string | undefined {
  return store.tabs.find((t) => t.id === tabId)?.messages[0]?.subAgentBlocks?.[0]?.status;
}

function isLive(store: ReturnType<typeof useChatTabsStore>, tabId: string): boolean {
  return store.tabs.find((t) => t.id === tabId)!.activeSubAgentIds.has(SID);
}

/** Resolve the lazy `import("@/api")` and the request promises. */
async function flush(): Promise<void> {
  for (let i = 0; i < 10; i++) await Promise.resolve();
  await vi.dynamicImportSettled?.();
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

describe("sub-agent card whose session is gone", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "Date"] });
    vi.setSystemTime(new Date("2026-12-03T00:00:00Z"));
    setActivePinia(createPinia());
    apiJson.mockReset();
  });

  afterEach(() => {
    useChatTabsStore().reset();
    vi.useRealTimers();
  });

  it("stays live while the 404s are fewer than 3 or younger than 30 s", async () => {
    const { store, tabId } = setup();
    apiJson.mockRejectedValue(gone);
    // 5 x 404 within 15 s: the streak is reached but not the grace
    for (let i = 0; i < 5; i++) {
      await store._reconcileActiveSubAgents();
      vi.setSystemTime(Date.now() + 3_000);
    }
    expect(blockStatus(store, tabId)).toBe("background");
    expect(isLive(store, tabId)).toBe(true);
  });

  it("a single late 404 after 30 s is not enough either", async () => {
    const { store, tabId } = setup();
    apiJson.mockResolvedValueOnce({ status: "running" });
    await store._reconcileActiveSubAgents();
    vi.setSystemTime(Date.now() + 40_000);
    apiJson.mockRejectedValue(gone);
    await store._reconcileActiveSubAgents();
    await store._reconcileActiveSubAgents();
    expect(blockStatus(store, tabId)).toBe("background"); // a success restarts the watch
  });

  it("settles as error once 3 x 404 AND 30 s are both met, and leaves the live set", async () => {
    const { store, tabId } = setup();
    apiJson.mockRejectedValue(gone);
    await store._reconcileActiveSubAgents();
    await store._reconcileActiveSubAgents();
    vi.setSystemTime(Date.now() + 31_000);
    await store._reconcileActiveSubAgents();
    expect(blockStatus(store, tabId)).toBe("error");
    expect(isLive(store, tabId)).toBe(false); // nothing left for the 3 s poll to chase
  });

  it("network errors never settle the card", async () => {
    const { store, tabId } = setup();
    apiJson.mockRejectedValue(offline);
    for (let i = 0; i < 6; i++) {
      await store._reconcileActiveSubAgents();
      vi.setSystemTime(Date.now() + 10_000);
    }
    expect(blockStatus(store, tabId)).toBe("background");
    expect(isLive(store, tabId)).toBe(true);
  });

  it("a session that appears later revives the card", async () => {
    const { store, tabId } = setup();
    apiJson.mockRejectedValue(gone);
    await store._reconcileActiveSubAgents();
    await store._reconcileActiveSubAgents();
    vi.setSystemTime(Date.now() + 31_000);
    await store._reconcileActiveSubAgents();
    expect(blockStatus(store, tabId)).toBe("error");

    // first slow re-check still 404, second one finds the run
    await vi.advanceTimersByTimeAsync(30_000);
    await flush();
    expect(blockStatus(store, tabId)).toBe("error");
    apiJson.mockReset();
    apiJson.mockResolvedValue({ status: "running" });
    await vi.advanceTimersByTimeAsync(30_000);
    await flush();
    expect(blockStatus(store, tabId)).toBe("background");
    expect(isLive(store, tabId)).toBe(true);
  });

  it("Stop answering 404 ends the card instead of rolling it back to running", async () => {
    const { store, tabId } = setup();
    apiJson.mockRejectedValue(gone);
    const ok = await store.interruptSubAgent(SID);
    expect(ok).toBe(false);
    expect(blockStatus(store, tabId)).toBe("error");
    expect(isLive(store, tabId)).toBe(false);
  });

  it("Stop failing on the network still rolls back", async () => {
    const { store, tabId } = setup();
    apiJson.mockRejectedValue(offline);
    await store.interruptSubAgent(SID);
    expect(blockStatus(store, tabId)).toBe("background");
  });
});
