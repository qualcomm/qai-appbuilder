// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Stop must reach the backend even when the control WebSocket is half-open.
 * `sendStop` returns `true` on `readyState === 1` without any ack, so cancel
 * sends the stop over the control channel AND always POSTs the REST stop.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { apiJson, sendStop, store } = vi.hoisted(() => ({
  apiJson: vi.fn(),
  sendStop: vi.fn(),
  store: {
    tabs: [] as Array<{ id: string; status: string }>,
    requestCancel: vi.fn(),
    confirmAbort: vi.fn(),
  },
}));

vi.mock("@/api", () => ({ apiJson, apiSSE: vi.fn() }));
vi.mock("@/stores/chatTabs", () => ({
  useChatTabsStore: () => store,
  getOrCreateAbortController: () => new AbortController(),
  resetAbortController: vi.fn(),
  attachWebSocket: vi.fn(),
  clearWebSocket: vi.fn(),
}));
vi.mock("./useChatControlChannel", () => ({
  useChatControlChannel: () => ({ sendStop }),
}));
vi.mock("./useChatWebSocket", () => ({ useChatWebSocket: vi.fn() }));
vi.mock("./useActiveChatRunAttach", () => ({ attachActiveChatRun: vi.fn() }));
vi.mock("@/stores/conversations", () => ({ useConversationsStore: () => ({}) }));
vi.mock("@/stores/ui", () => ({ useUiStore: () => ({ locale: "en" }) }));
vi.mock("@/composables/useForgeConfig", () => ({
  gomasterMode: { value: "external" },
}));
vi.mock("@/composables/useExtensionModes", () => ({
  activeExtensionsFor: () => [],
}));

import type { TabId } from "@/stores/chatTabs";
import { useChatTransport } from "./useChatTransport";

const TAB = "tab-1" as TabId;

describe("useChatTransport cancel", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    apiJson.mockReset();
    apiJson.mockResolvedValue({ aborted: true, reason: "user_requested" });
    sendStop.mockReset();
    store.tabs = [{ id: TAB, status: "aborting" }];
    store.requestCancel.mockReset();
    store.confirmAbort.mockReset();
  });

  afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
  });

  for (const transport of ["ws", "sse"] as const) {
    it(`${transport}: sends the control-channel stop AND the REST stop even when the socket reports sent`, () => {
      sendStop.mockReturnValue(true);
      const t = useChatTransport({ tabId: TAB, forceTransport: transport });

      t.cancel();

      expect(store.requestCancel).toHaveBeenCalledWith(TAB);
      expect(sendStop).toHaveBeenCalledWith(TAB, "user_requested");
      expect(apiJson).toHaveBeenCalledWith("POST", "/api/chat/stop", {
        tab_id: TAB,
        reason: "user_requested",
      });
    });

    it(`${transport}: a failing REST stop is swallowed and the local fallback still settles`, async () => {
      sendStop.mockReturnValue(false);
      apiJson.mockRejectedValue(new Error("network down"));
      const t = useChatTransport({ tabId: TAB, forceTransport: transport });

      expect(() => t.cancel()).not.toThrow();
      await Promise.resolve();
      expect(apiJson).toHaveBeenCalledTimes(1);

      vi.advanceTimersByTime(1500);
      expect(store.confirmAbort).toHaveBeenCalledWith(TAB);
    });
  }
});
