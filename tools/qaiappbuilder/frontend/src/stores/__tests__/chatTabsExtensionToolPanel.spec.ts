// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// An extension tool that asks for a panel (manifest `tools[].opens_panel`) gets it when the turn
// ENDS, so the window never covers the assistant's closing words. A stopped or failed turn, an
// error result and a replayed (backfill) frame open nothing.

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
vi.mock("@/composables/useExtensionFrontend", () => ({
  syncExtensionFrontends: vi.fn(async () => undefined),
}));

import { __resetExtensionToolPanelsForTests } from "@/composables/extensionToolPanels";
import {
  __resetExtensionModesForTests,
  useExtensionModes,
} from "@/composables/useExtensionModes";
import { useChatTabsStore } from "@/stores/chatTabs";

const ID = "a5bf3103b1bb48808acb3045fd8cba5b";
const SAVED = `Draft saved.\ndraft_id: ${ID}\nPass this draft_id on EVERY later save.`;

async function setup() {
  apiJson.mockResolvedValue({
    extensions: [
      {
        name: "qualcomm-case-manager",
        label: "Case",
        icon: "",
        description: "",
        actions: [],
        commands: [],
        tool_panels: [{ tool: "case_save_draft", panel: "submit", key: "draft_id" }],
      },
    ],
  });
  await useExtensionModes().refreshEntries();
  const store = useChatTabsStore();
  store.restoreLayout({ version: 1, tabs: [{ conversationId: "c1", title: "a" }], activeIndex: 0 });
  const tabId = store.tabs[0]!.id;
  store._patchTab(tabId, { status: "streaming" });
  return { store, tabId };
}

const result = (result: string, backfill = false) => ({
  frame: {
    frame_id: "f1",
    frame_type: "tool_result" as const,
    sequence: 1,
    payload: { tool_name: "case_save_draft", tool_call_id: "tc1", result },
  },
  backfill,
});

beforeEach(() => {
  setActivePinia(createPinia());
  apiJson.mockReset();
  __resetExtensionModesForTests();
  __resetExtensionToolPanelsForTests();
});

describe("the panel an extension tool asked for", () => {
  it("does not open while the turn runs, opens when it ends", async () => {
    const { store, tabId } = await setup();
    const modes = useExtensionModes();
    const r = result(SAVED);
    store.applyFrame(tabId, r.frame as never, r.backfill);
    expect(modes.panelRequest.value).toBeNull(); // the assistant is still talking

    store.confirmDone(tabId);
    expect(modes.panelRequest.value).toMatchObject({
      tabId,
      extension: "qualcomm-case-manager",
      panel: "submit",
      params: { draft_id: ID },
    });
  });

  // The stopped / failed turn must not leave its request behind for the NEXT turn to open: after
  // it, a later turn that ends normally (here without any tool call of its own) opens nothing.
  it("opens nothing when the turn is stopped, not even at the end of a later turn", async () => {
    const { store, tabId } = await setup();
    const modes = useExtensionModes();
    const r = result(SAVED);
    store.applyFrame(tabId, r.frame as never, r.backfill);
    store.confirmAbort(tabId);
    expect(modes.panelRequest.value).toBeNull();

    store._patchTab(tabId, { status: "streaming" }); // the user asks something else
    store.confirmDone(tabId);
    expect(modes.panelRequest.value).toBeNull();
  });

  it("opens nothing when the turn fails, not even at the end of a later turn", async () => {
    const { store, tabId } = await setup();
    const modes = useExtensionModes();
    const r = result(SAVED);
    store.applyFrame(tabId, r.frame as never, r.backfill);
    store.recordError(tabId, { type: "X", code: "x", message: "boom" });
    expect(modes.panelRequest.value).toBeNull();

    store._patchTab(tabId, { status: "streaming" });
    store.confirmDone(tabId);
    expect(modes.panelRequest.value).toBeNull();
  });

  it("opens nothing for an error result or a replayed frame", async () => {
    const { store, tabId } = await setup();
    const bad = result("ERROR: The draft was NOT saved.");
    store.applyFrame(tabId, bad.frame as never, bad.backfill);
    const replay = result(SAVED, true);
    store.applyFrame(tabId, replay.frame as never, replay.backfill);
    store.confirmDone(tabId);
    expect(useExtensionModes().panelRequest.value).toBeNull();
  });

  it("the same draft saved again in a later turn does not open it a second time", async () => {
    const { store, tabId } = await setup();
    const modes = useExtensionModes();
    const r = result(SAVED);
    store.applyFrame(tabId, r.frame as never, r.backfill);
    store.confirmDone(tabId);
    expect(modes.panelRequest.value).not.toBeNull();
    modes.clearPanelRequest();

    store._patchTab(tabId, { status: "streaming" });
    store.applyFrame(tabId, r.frame as never, r.backfill);
    store.confirmDone(tabId);
    expect(modes.panelRequest.value).toBeNull();
  });
});
