// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, nextTick, reactive } from "vue";

import {
  __resetExtensionRegistryForTests,
  contribute,
  noteComposerClick,
  openOverlay,
} from "@/composables/extensionRegistry";
import { useChatTabsStore } from "@/stores/chatTabs";
import ExtensionOverlayHost from "./ExtensionOverlayHost.vue";

const route = reactive({ fullPath: "/chat" });
vi.mock("vue-router", async (original) => ({
  ...(await original<typeof import("vue-router")>()),
  useRoute: () => route,
}));

const panel = (name: string) =>
  defineComponent({
    props: ["open"],
    setup: (props) => () => (props.open ? h("div", { role: "dialog", "data-testid": name }) : null),
  });

function button(left: number, top: number): Element {
  const el = document.createElement("button");
  el.getBoundingClientRect = () => ({ left, top }) as DOMRect;
  return el;
}

beforeEach(() => {
  setActivePinia(createPinia());
  __resetExtensionRegistryForTests();
  contribute({
    overlays: ["a", "b"].map((n) => ({ id: `ext:${n}`, owner: "ext", component: panel(n) })),
    composerActions: [],
    settingsSections: [],
  });
});

describe("ExtensionOverlayHost anchoring", () => {
  it("anchors a panel opened by a composer button, one at a time per extension", async () => {
    const w = mount(ExtensionOverlayHost);
    noteComposerClick(button(40, window.innerHeight - 30));
    openOverlay("ext:a");
    await nextTick();
    const wrapper = w.get('[data-testid="a"]').element.parentElement!;
    expect(wrapper.classList.contains("ext-overlay--anchored")).toBe(true);
    expect(wrapper.style.getPropertyValue("--ext-anchor-x")).toBe("40px");
    expect(wrapper.style.getPropertyValue("--ext-anchor-bottom")).toBe("30px");

    noteComposerClick(button(90, 500));
    openOverlay("ext:b");
    await nextTick();
    expect(w.find('[data-testid="a"]').exists()).toBe(false);
    expect(w.find('[data-testid="b"]').exists()).toBe(true);
  });

  async function openFromButton(w: ReturnType<typeof mount>) {
    noteComposerClick(button(40, 500));
    openOverlay("ext:a");
    await nextTick();
    expect(w.find('[data-testid="a"]').exists()).toBe(true);
  }
  const press = (target: Element) =>
    target.dispatchEvent(new Event("pointerdown", { bubbles: true }));

  it("closes an anchored panel on an outside click, Esc, a page or a tab switch", async () => {
    const w = mount(ExtensionOverlayHost, { attachTo: document.body });
    const dismissals = [
      () => press(document.body),
      () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })),
      () => (route.fullPath = "/settings"),
      () => (useChatTabsStore().activeTabId = "other" as never),
    ];
    for (const dismiss of dismissals) {
      await openFromButton(w);
      press(w.get('[data-testid="a"]').element); // inside: stays
      await nextTick();
      expect(w.find('[data-testid="a"]').exists()).toBe(true);
      dismiss();
      await nextTick();
      expect(w.find('[data-testid="a"]').exists()).toBe(false);
    }
    w.unmount();
  });

  it("does not dismiss a panel the user did not open from a button", async () => {
    const w = mount(ExtensionOverlayHost, { attachTo: document.body });
    openOverlay("ext:a");
    await nextTick();
    press(document.body);
    route.fullPath = "/elsewhere";
    await nextTick();
    expect(w.find('[data-testid="a"]').exists()).toBe(true);
    w.unmount();
  });

  it("leaves a panel opened otherwise where the extension put it", async () => {
    const w = mount(ExtensionOverlayHost);
    openOverlay("ext:a");
    await nextTick();
    const wrapper = w.get('[data-testid="a"]').element.parentElement!;
    expect(wrapper.classList.contains("ext-overlay--anchored")).toBe(false);
  });
});
