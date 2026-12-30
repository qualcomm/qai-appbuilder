// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// @vitest-environment happy-dom

// The session working-directory dialog's "Choose folder" button.

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createI18n } from "vue-i18n";

import ConversationWorkspaceDialog from "@/components/chat/ConversationWorkspaceDialog.vue";
import { useConversationWorkspace } from "@/composables/useConversationWorkspace";
import en from "@/locales/en";
import type { ConversationSummary } from "@/stores/conversations";

const apiJson = vi.fn();
vi.mock("@/api", () => ({
  apiJson: (...args: unknown[]) => apiJson(...args),
  ApiError: class extends Error {},
}));

function open(available: boolean) {
  apiJson.mockImplementation((method: string) =>
    Promise.resolve(method === "GET" ? { available } : { path: "D:\\picked" }),
  );
  return mount(ConversationWorkspaceDialog, {
    props: { visible: true, modelValue: "C:\\old" },
    global: {
      plugins: [createI18n({ legacy: false, locale: "en", messages: { en } })],
      stubs: { teleport: true },
    },
  });
}

describe("conversation workspace dialog", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiJson.mockReset();
  });

  it("fills in the folder picked in the system dialog", async () => {
    const w = open(true);
    await flushPromises();
    await w.get('[data-testid="workspace-browse"]').trigger("click");
    await flushPromises();
    expect(apiJson).toHaveBeenLastCalledWith("POST", "/api/chat/folder-dialog", {
      initial: "C:\\old",
    });
    expect(w.emitted("update:modelValue")).toEqual([["D:\\picked"]]);
  });

  it("hides the button when the backend cannot show a dialog", async () => {
    const w = open(false);
    await flushPromises();
    expect(w.find('[data-testid="workspace-browse"]').exists()).toBe(false);
  });
});

describe("saving a new tab's working directory", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiJson.mockReset();
  });

  it("creates one conversation even when the folder is refused and saved again", async () => {
    let api!: ReturnType<typeof useConversationWorkspace>;
    mount(
      {
        setup() {
          api = useConversationWorkspace();
          return () => null;
        },
      },
      { global: { plugins: [createI18n({ legacy: false, locale: "en", messages: { en } })] } },
    );
    apiJson.mockRejectedValue(new Error("refused"));
    const ensure = vi.fn().mockResolvedValue("c1");

    api.setConversationWorkspace({ id: "" } as ConversationSummary, ensure);
    api.workspaceValue.value = "C:\\missing";
    await api.confirmWorkspace();
    await api.confirmWorkspace();

    expect(ensure).toHaveBeenCalledTimes(1);
    expect(apiJson).toHaveBeenCalledTimes(2);
    expect(api.workspaceOpen.value).toBe(true);
  });
});
