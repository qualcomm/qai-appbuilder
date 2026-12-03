// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------
// A background sub-agent's card in the parent tab is settled by the reconcile
// poll (GET /api/chat/subagents/{id}), not by a frame - the parent stream only
// ever sees `subagent_start(status="background")`. The poll used to read only
// `status`, so a failed run showed a red card with no reason. It now carries
// the detail's `error_kind` / `error_message` / `recovery_hint` onto the block,
// which SubAgentBlock.vue already renders as a typed error.
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api", () => ({
  apiJson: (...args: unknown[]) => apiJson(...args),
}));

import { useChatTabsStore } from "@/stores/chatTabs";

const SID = "01SUBAGENTFAILED";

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
  store._patchTab(tab.id, { messages: [message as never] });
  store.tabs.find((t) => t.id === tab.id)!.activeSubAgentIds.add(SID);
  return { store, tabId: tab.id };
}

function block(store: ReturnType<typeof useChatTabsStore>, tabId: string) {
  return store.tabs.find((t) => t.id === tabId)?.messages[0]?.subAgentBlocks?.[0];
}

describe("background sub-agent card shows why it failed", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiJson.mockReset();
  });

  afterEach(() => {
    useChatTabsStore().reset();
  });

  it("an error detail with a reason fills the typed-error fields", async () => {
    const { store, tabId } = setup();
    apiJson.mockResolvedValue({
      status: "error",
      error_kind: "execution",
      error_message: "No LLM endpoint is configured for model 'no-such-model-xyz'.",
      recovery_hint: "Check the round error above.",
    });
    await store._reconcileActiveSubAgents();
    const b = block(store, tabId)!;
    expect(b.status).toBe("error");
    expect(b.errorKind).toBe("execution");
    expect(b.errorMessage).toBe("No LLM endpoint is configured for model 'no-such-model-xyz'.");
    expect(b.error).toBe(b.errorMessage); // the legacy field stays in step
    expect(b.recoveryHint).toBe("Check the round error above.");
    expect(store.tabs.find((t) => t.id === tabId)!.activeSubAgentIds.has(SID)).toBe(false);
  });

  it("an error detail without a reason still settles as a plain error", async () => {
    const { store, tabId } = setup();
    apiJson.mockResolvedValue({ status: "error", error_kind: null, error_message: null, recovery_hint: null });
    await store._reconcileActiveSubAgents();
    const b = block(store, tabId)!;
    expect(b.status).toBe("error");
    expect(b.errorKind).toBeUndefined();
    expect(b.errorMessage).toBeUndefined();
    expect(b.error).toBeUndefined();
  });

  it("an unknown error_kind is dropped but the message is kept", async () => {
    const { store, tabId } = setup();
    apiJson.mockResolvedValue({ status: "error", error_kind: "from_the_future", error_message: "boom" });
    await store._reconcileActiveSubAgents();
    const b = block(store, tabId)!;
    expect(b.errorKind).toBeUndefined();
    expect(b.error).toBe("boom");
  });

  it("an interrupted run is settled without failure fields", async () => {
    const { store, tabId } = setup();
    apiJson.mockResolvedValue({ status: "interrupted", error_message: "ignored" });
    await store._reconcileActiveSubAgents();
    const b = block(store, tabId)!;
    expect(b.status).toBe("error");
    expect(b.errorMessage).toBeUndefined();
  });

  it("a done run is unaffected", async () => {
    const { store, tabId } = setup();
    apiJson.mockResolvedValue({ status: "done" });
    await store._reconcileActiveSubAgents();
    expect(block(store, tabId)!.status).toBe("done");
  });
});
