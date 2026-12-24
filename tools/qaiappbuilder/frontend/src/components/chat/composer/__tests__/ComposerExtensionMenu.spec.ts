// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { flushPromises, mount } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
const push = vi.fn();
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
const toast = { success: vi.fn(), error: vi.fn() };
vi.mock("@/composables/useToast", () => ({ useToast: () => toast }));

import enExtensions from "@/locales/en/extensions";
import {
  __resetExtensionModesForTests,
  activeExtensionsFor,
  useExtensionModes,
} from "@/composables/useExtensionModes";
import { visibleOverlays } from "@/composables/extensionRegistry";
import { __resetExtensionFrontendForTests } from "@/composables/useExtensionFrontend";
import { useUiStore } from "@/stores/ui";
import { createPinia, setActivePinia } from "pinia";
import ComposerExtensionMenu from "../ComposerExtensionMenu.vue";

const ENTRY = {
  name: "remote-host",
  label: "Remote Host",
  icon: "🖥",
  description: "d",
};

const mounted: { unmount: () => void }[] = [];
afterEach(() => {
  mounted.splice(0).forEach((w) => w.unmount());
});

function mountMenu(tabId = "tab-1") {
  const i18n = createI18n({
    legacy: false,
    locale: "en",
    messages: { en: { extensions: enExtensions, common: { cancel: "Cancel" } } },
  });
  const w = mount(ComposerExtensionMenu, {
    props: { tabId, conversationId: "conv-1" },
    slots: { default: '<button data-testid="default-mode-button">Model Builder</button>' },
    global: { plugins: [i18n] },
    attachTo: document.body,
  });
  mounted.push(w);
  return w;
}

beforeEach(() => {
  vi.clearAllMocks();
  document.body.innerHTML = "";
  setActivePinia(createPinia());
  __resetExtensionFrontendForTests();
  __resetExtensionModesForTests();
  apiJson.mockImplementation((method: string, path: string) =>
    method === "GET" && path === "/api/extensions/ui"
      ? Promise.resolve({ extensions: [ENTRY] })
      : Promise.reject(new Error(`unexpected ${method} ${path}`)),
  );
});

/** The server lists the extension with this front-end module. */
function serveModule(source: string): void {
  const module = `data:text/javascript,${encodeURIComponent(source)}`;
  apiJson.mockResolvedValue({ extensions: [{ ...ENTRY, module }] });
}

describe("ComposerExtensionMenu", () => {
  async function pick(w: ReturnType<typeof mountMenu>, name = "remote-host") {
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get(`[data-testid="ext-menu-item-${name}"]`).trigger("click");
  }

  it("menu -> pick -> mode tag; exit leaves the mode", async () => {
    const w = mountMenu();
    await flushPromises();
    expect(w.find('[data-testid="default-mode-button"]').exists()).toBe(true);
    expect(w.get('[data-testid="ext-mode"]').classes()).toContain("rit-left");
    await pick(w);

    expect(w.get('[data-testid="ext-mode-exit"]').text()).toContain("Remote Host");
    expect(w.find('[data-testid="default-mode-button"]').exists()).toBe(false);
    expect(w.find('[data-testid="ext-mode-exit"] .rit-close').exists()).toBe(true);
    expect(activeExtensionsFor("tab-1")).toEqual(["remote-host"]);
    expect(activeExtensionsFor("tab-2")).toEqual([]); // per tab

    await w.get('[data-testid="ext-mode-exit"]').trigger("click");
    expect(activeExtensionsFor("tab-1")).toEqual([]);
    expect(w.find('[data-testid="ext-menu-btn"]').exists()).toBe(true);
    expect(w.find('[data-testid="default-mode-button"]').exists()).toBe(true);
  });

  it("shows the menu entry and mode tag in the UI language, with a plain-label fallback", async () => {
    const localized = {
      ...ENTRY,
      name: "sys-info",
      label: "System Info",
      labels: { en: "System Info", "zh-CN": "本机信息", "zh-TW": "本機資訊" },
    };
    apiJson.mockResolvedValue({ extensions: [localized, ENTRY] });
    const ui = useUiStore();
    const texts = async (locale: string) => {
      ui.locale = locale as typeof ui.locale;
      const w = mountMenu(`tab-${locale}`);
      await flushPromises();
      await w.get('[data-testid="ext-menu-btn"]').trigger("click");
      await flushPromises();
      // Each item is `<icon><name>`; the name is in the item's last <span>.
      const menu = ["sys-info", "remote-host"].map((n) =>
        w.get(`[data-testid="ext-menu-item-${n}"]`).findAll("span").at(-1)!.text(),
      );
      await w.get('[data-testid="ext-menu-item-sys-info"]').trigger("click");
      return { menu, tag: w.get('[data-testid="ext-mode-exit"]').text() };
    };
    const zh = await texts("zh-CN");
    expect(zh.menu).toEqual(["本机信息", "Remote Host"]); // an extension without labels keeps its plain name
    expect(zh.tag).toContain("本机信息");
    expect((await texts("en")).menu[0]).toBe("System Info");
    expect((await texts("zh-TW")).menu[0]).toBe("本機資訊");
  });

  it("the extension's mode toolbar replaces the tag; its exit leaves the mode", async () => {
    serveModule(`export function activate(api) {
      const { h, defineComponent } = api.vue;
      api.modes.register({ id: "remote-host", toolbarKey: "remote_host", labelKey: "ext.remote_host.mode",
        toolbar: { classic: defineComponent({ props: ["exit"], setup: (props) => () =>
          h("button", { "data-testid": "own-toolbar", onClick: () => props.exit() }, "Own") }) } });
    }`);
    const w = mountMenu();
    await flushPromises();
    await pick(w);
    await vi.waitFor(() => expect(w.find('[data-testid="own-toolbar"]').exists()).toBe(true));
    expect(w.find('[data-testid="ext-mode-exit"]').exists()).toBe(false);
    await w.get('[data-testid="own-toolbar"]').trigger("click");
    expect(activeExtensionsFor("tab-1")).toEqual([]);
  });

  it("draws the composer buttons an extension registered and forwards appendText", async () => {
    const source = `export function activate(api) {
      const { h, defineComponent } = api.vue;
      api.composerActions.register({ id: "remote-host:go", order: 1, component: defineComponent({
        props: ["appendText"],
        setup: (props) => () =>
          h("button", { "data-testid": "ext-own-button", onClick: () => props.appendText("hi") }, "Go"),
      }) });
    }`;
    serveModule(source);
    const w = mountMenu();
    // The module is imported asynchronously: wait for its button, not for a tick count.
    await vi.waitFor(() => expect(w.find('[data-testid="ext-own-button"]').exists()).toBe(true));
    await w.get('[data-testid="ext-own-button"]').trigger("click");
    expect(w.emitted("append-text")).toEqual([["hi"]]);
  });

  it("open_panel opens the overlay <extension>:<panel> with its params", async () => {
    const source = `export function activate(api) {
      api.overlays.register({ id: "remote-host:guide", component: { render: () => null } });
    }`;
    serveModule(source);
    mountMenu();
    const modes = useExtensionModes();
    await modes.refreshEntries();
    modes.openExtensionPanel("tab-1", "remote-host", "guide", () => undefined, { draft_id: "7" });
    await vi.waitFor(() =>
      expect(visibleOverlays(null)[0]).toMatchObject({ open: true, props: { draft_id: "7" } }),
    );
  });

});
