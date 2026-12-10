// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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
  clearExtensionMode,
  useExtensionModes,
} from "@/composables/useExtensionModes";
import { __resetExtensionFrontendForTests } from "@/composables/useExtensionFrontend";
import { useUiStore } from "@/stores/ui";
import { createPinia, setActivePinia } from "pinia";
import ComposerExtensionMenu from "../ComposerExtensionMenu.vue";

const ENTRY = {
  name: "remote-host",
  label: "Remote Host",
  icon: "🖥",
  description: "d",
  actions: [
    {
      id: "authorize",
      label: "Authorize host",
      description: "",
      fields: [
        {
          key: "host",
          type: "text",
          label: "Host",
          description: "",
          required: true,
          default: null,
        },
        { key: "password", type: "secret", label: "Password", description: "", required: false },
      ],
    },
  ],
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

describe("ComposerExtensionMenu", () => {
  it("menu -> pick -> mode tag + action buttons; exit leaves the mode", async () => {
    const w = mountMenu();
    await flushPromises();
    expect(w.find('[data-testid="default-mode-button"]').exists()).toBe(true);
    expect(w.get('[data-testid="ext-mode"]').classes()).toContain("rit-left");
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");

    expect(w.get('[data-testid="ext-mode-exit"]').text()).toContain("Remote Host");
    expect(w.find('[data-testid="default-mode-button"]').exists()).toBe(false);
    expect(w.find('[data-testid="ext-mode-exit"] .rit-close').exists()).toBe(true);
    expect(w.find('[data-testid="ext-action-authorize"]').exists()).toBe(true);
    expect(activeExtensionsFor("tab-1")).toEqual(["remote-host"]);
    expect(activeExtensionsFor("tab-2")).toEqual([]); // per tab

    await w.get('[data-testid="ext-mode-exit"]').trigger("click");
    expect(activeExtensionsFor("tab-1")).toEqual([]);
    expect(w.find('[data-testid="ext-menu-btn"]').exists()).toBe(true);
    expect(w.find('[data-testid="default-mode-button"]').exists()).toBe(true);
  });

  it("shows the menu entry, mode tag and buttons in the UI language, with a plain-label fallback", async () => {
    const localized = {
      ...ENTRY,
      name: "sys-info",
      label: "System Info",
      labels: { en: "System Info", "zh-CN": "本机信息", "zh-TW": "本機資訊" },
      actions: [
        {
          id: "overview",
          label: "Overview",
          labels: { en: "Overview", "zh-CN": "概览", "zh-TW": "總覽" },
          description: "",
          fields: [],
        },
        { id: "plain", label: "Plain", description: "", fields: [] }, // no per-language texts
      ],
    };
    apiJson.mockImplementation((method: string, path: string) =>
      method === "GET" && path === "/api/extensions/ui"
        ? Promise.resolve({ extensions: [localized, ENTRY] })
        : Promise.reject(new Error(`unexpected ${method} ${path}`)),
    );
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
      const tag = w.get('[data-testid="ext-mode-exit"]').text();
      const buttons = ["overview", "plain"].map((a) => w.get(`[data-testid="ext-action-${a}"]`).text());
      return { menu, tag, buttons };
    };
    const zh = await texts("zh-CN");
    expect(zh.menu).toEqual(["本机信息", "Remote Host"]); // an extension without labels keeps its plain name
    expect(zh.tag).toContain("本机信息");
    expect(zh.buttons).toEqual(["概览", "Plain"]);
    const en = await texts("en");
    expect(en.menu[0]).toBe("System Info");
    expect(en.buttons).toEqual(["Overview", "Plain"]);
    expect((await texts("zh-TW")).menu[0]).toBe("本機資訊");
  });

  it("a button without fields runs at once (no empty dialog) and sends its prompt", async () => {
    const entry = {
      ...ENTRY,
      actions: [{ id: "overview", label: "Overview", description: "", fields: [] }],
    };
    apiJson.mockImplementation((method: string, path: string) => {
      if (method === "GET" && path === "/api/extensions/ui") return Promise.resolve({ extensions: [entry] });
      if (method === "POST" && path === "/api/extensions/remote-host/actions/overview")
        return Promise.resolve({ ok: true, message: "", prompt: "summarise this computer" });
      return Promise.reject(new Error(`unexpected ${method} ${path}`));
    });
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await w.get('[data-testid="ext-action-overview"]').trigger("click");
    await flushPromises();
    expect(document.querySelector('[data-testid="ext-action-dialog"]')).toBeNull();
    expect(w.emitted("send-prompt")).toEqual([["summarise this computer"]]);
    expect(apiJson).toHaveBeenCalledWith(
      "POST",
      "/api/extensions/remote-host/actions/overview",
      expect.objectContaining({ values: {} }),
    );
  });

  it("a failing button without fields shows the error and leaves no dialog behind", async () => {
    const entry = {
      ...ENTRY,
      actions: [{ id: "overview", label: "Overview", description: "", fields: [] }],
    };
    apiJson.mockImplementation((method: string, path: string) => {
      if (method === "GET" && path === "/api/extensions/ui") return Promise.resolve({ extensions: [entry] });
      return Promise.resolve({ ok: false, message: "boom", prompt: "" });
    });
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await w.get('[data-testid="ext-action-overview"]').trigger("click");
    await flushPromises();
    expect(toast.error).toHaveBeenCalledWith("boom");
    expect(document.querySelector('[data-testid="ext-action-dialog"]')).toBeNull();
    expect(w.emitted("send-prompt")).toBeUndefined();
  });

  it("shows the extension panel button with a localized Settings label", async () => {
    const url = `data:text/javascript;charset=utf-8,${encodeURIComponent(`
      export function activate(api) {
        api.panel({
          title: { en: "Settings", "zh-CN": "设置" },
          component: api.vue.defineComponent({ render: () => null }),
        });
      }`)}`;
    // The host loads the module the server lists for the extension.
    apiJson.mockImplementation((method: string, path: string) =>
      method === "GET" && path === "/api/extensions/ui"
        ? Promise.resolve({ extensions: [{ ...ENTRY, module: url }] })
        : Promise.reject(new Error(`unexpected ${method} ${path}`)),
    );
    const ui = useUiStore();
    ui.locale = "zh-CN";
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    // The module is imported asynchronously: wait for its panel, not for a tick count.
    await vi.waitFor(() => expect(w.find('[data-testid="ext-panel-btn"]').exists()).toBe(true));
    expect(w.get('[data-testid="ext-panel-btn"]').text()).toBe("设置");
    ui.locale = "en";
    await flushPromises();
    expect(w.get('[data-testid="ext-panel-btn"]').text()).toBe("Settings");
  });

  it("a panel can send a prompt and close its own dialog", async () => {
    const url = `data:text/javascript;charset=utf-8,${encodeURIComponent(`
      export function activate(api) {
        const { h, defineComponent } = api.vue;
        api.panel({
          title: "Go",
          component: defineComponent({
            render: () => h("button", {
              "data-testid": "panel-go",
              onClick: () => { api.sendPrompt("hello from panel"); api.closePanel(); },
            }, "go"),
          }),
        });
      }`)}`;
    apiJson.mockImplementation((method: string, path: string) =>
      method === "GET" && path === "/api/extensions/ui"
        ? Promise.resolve({ extensions: [{ ...ENTRY, module: url }] })
        : Promise.reject(new Error(`unexpected ${method} ${path}`)),
    );
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await vi.waitFor(() => expect(w.find('[data-testid="ext-panel-btn"]').exists()).toBe(true));
    await w.get('[data-testid="ext-panel-btn"]').trigger("click");
    expect(document.querySelector('[data-testid="ext-panel"]')).not.toBeNull();
    (document.querySelector('[data-testid="panel-go"]') as HTMLButtonElement).click();
    await flushPromises();
    expect(w.emitted("send-prompt")).toEqual([["hello from panel"]]);
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
  });

  it("each panel gets its own button and dialog; only one is open; closePanel closes it", async () => {
    const url = `data:text/javascript;charset=utf-8,${encodeURIComponent(`
      export function activate(api) {
        const { h, defineComponent } = api.vue;
        const make = (label) => defineComponent({
          render: () => h("div", { "data-testid": "body-" + label }, [
            label,
            h("button", { "data-testid": "close-" + label, onClick: () => api.closePanel() }, "x"),
          ]),
        });
        api.panel({ id: "guide", title: "Guide", component: make("guide") });
        api.panel({ id: "submit", title: "Submit", component: make("submit") });
      }`)}`;
    apiJson.mockImplementation((method: string, path: string) =>
      method === "GET" && path === "/api/extensions/ui"
        ? Promise.resolve({ extensions: [{ ...ENTRY, module: url }] })
        : Promise.reject(new Error(`unexpected ${method} ${path}`)),
    );
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await vi.waitFor(() => expect(w.findAll("[data-panel-id]").length).toBe(2));
    expect(
      w.findAll("[data-panel-id]").map((b) => [b.attributes("data-panel-id"), b.text()]),
    ).toEqual([
      ["guide", "Guide"],
      ["submit", "Submit"],
    ]);
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();

    await w.get('[data-panel-id="submit"]').trigger("click");
    expect(document.querySelectorAll('[data-testid="ext-panel"]').length).toBe(1);
    expect(document.querySelector('[data-testid="body-submit"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="body-guide"]')).toBeNull();

    (document.querySelector('[data-testid="close-submit"]') as HTMLButtonElement).click();
    await flushPromises();
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();

    await w.get('[data-panel-id="guide"]').trigger("click");
    expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="body-submit"]')).toBeNull();
    // the dialog is teleported to <body>, so look there (not inside the component)
    (document.querySelector('[data-testid="ext-panel-close"]') as HTMLButtonElement).click();
    await flushPromises();
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
  });

  it("a click on the backdrop does not close a panel; the X does", async () => {
    const url = `data:text/javascript;charset=utf-8,${encodeURIComponent(`
      export function activate(api) {
        const { h, defineComponent } = api.vue;
        api.panel({ id: "form", title: "Form", component: defineComponent({
          render: () => h("input", { "data-testid": "typed" }),
        }) });
      }`)}`;
    apiJson.mockImplementation((method: string, path: string) =>
      method === "GET" && path === "/api/extensions/ui"
        ? Promise.resolve({ extensions: [{ ...ENTRY, module: url }] })
        : Promise.reject(new Error(`unexpected ${method} ${path}`)),
    );
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await vi.waitFor(() => expect(w.find('[data-testid="ext-panel-btn"]').exists()).toBe(true));
    await w.get('[data-testid="ext-panel-btn"]').trigger("click");
    expect(document.querySelector('[data-testid="ext-panel"]')).not.toBeNull();

    // a click on the dark area around the dialog (the overlay itself) must keep it open
    const overlay = document.querySelector(".ext-panel-overlay") as HTMLElement;
    overlay.click();
    overlay.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    await flushPromises();
    expect(document.querySelector('[data-testid="ext-panel"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="typed"]')).not.toBeNull();

    // the X still closes it
    (document.querySelector('[data-testid="ext-panel-close"]') as HTMLButtonElement).click();
    await flushPromises();
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
  });

  it("action dialog posts the values and sends the returned prompt", async () => {
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await w.get('[data-testid="ext-action-authorize"]').trigger("click");

    apiJson.mockResolvedValueOnce({ ok: true, message: "authorized", prompt: "check host h1" });
    const host = document.querySelector(
      '[data-testid="ext-action-field-host"]',
    ) as HTMLInputElement;
    host.value = "h1";
    host.dispatchEvent(new Event("input"));
    (document.querySelector('[data-testid="ext-action-dialog"]') as HTMLFormElement).dispatchEvent(
      new Event("submit"),
    );
    await flushPromises();

    expect(apiJson).toHaveBeenLastCalledWith(
      "POST",
      "/api/extensions/remote-host/actions/authorize",
      { values: { host: "h1", password: null }, conversation_id: "conv-1", tab_id: "tab-1" },
    );
    expect(toast.success).toHaveBeenCalledWith("authorized");
    expect(w.emitted("send-prompt")).toEqual([["check host h1"]]);
    expect(document.querySelector('[data-testid="ext-action-dialog"]')).toBeNull();
  });

  it("an extension error keeps the dialog open and shows the message", async () => {
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    await w.get('[data-testid="ext-action-authorize"]').trigger("click");
    apiJson.mockResolvedValueOnce({ ok: false, message: "RuntimeError: no route", prompt: "" });
    (document.querySelector('[data-testid="ext-action-dialog"]') as HTMLFormElement).dispatchEvent(
      new Event("submit"),
    );
    await flushPromises();
    expect(toast.error).toHaveBeenCalledWith("RuntimeError: no route");
    expect(document.querySelector('[data-testid="ext-action-dialog"]')).not.toBeNull();
    expect(w.emitted("send-prompt")).toBeUndefined();
  });

  describe("a slash command asks for a panel (ActionResult.open_panel)", () => {
    const panelModule = `data:text/javascript;charset=utf-8,${encodeURIComponent(`
      export function activate(api) {
        const { h, defineComponent } = api.vue;
        for (const id of ["guide", "settings"]) {
          api.panel({
            id,
            title: id,
            component: defineComponent({ render: () => h("i", { "data-testid": "body-" + id }, id) }),
          });
        }
      }`)}`;

    async function mountWithPanels(tabId = "tab-1") {
      apiJson.mockImplementation((method: string, path: string) =>
        method === "GET" && path === "/api/extensions/ui"
          ? Promise.resolve({ extensions: [{ ...ENTRY, module: panelModule }] })
          : Promise.reject(new Error(`unexpected ${method} ${path}`)),
      );
      const w = mountMenu(tabId);
      await flushPromises();
      await vi.waitFor(() => expect(useExtensionModes().entries.value.length).toBe(1));
      return w;
    }
    const request = (panel: string, tabId = "tab-1") => {
      const modes = useExtensionModes();
      return modes.openExtensionPanel(tabId, "remote-host", panel, () => undefined);
    };

    it("selects the extension and opens the named panel, with no menu click", async () => {
      const w = await mountWithPanels();
      expect(request("settings")).toBe(true);
      await vi.waitFor(() =>
        expect(document.querySelector('[data-testid="body-settings"]')).not.toBeNull(),
      );
      expect(document.querySelector('[data-testid="body-guide"]')).toBeNull(); // only that one
      expect(activeExtensionsFor("tab-1")).toEqual(["remote-host"]); // its prompt joins the turns
      expect(w.find('[data-testid="ext-mode-exit"]').exists()).toBe(true);
      expect(useExtensionModes().panelRequest.value).toBeNull(); // consumed
    });

    it("asking again after the dialog was closed opens it again", async () => {
      await mountWithPanels();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull());
      (document.querySelector('[data-testid="ext-panel-close"]') as HTMLElement | null)?.click();
      useExtensionModes().clearPanelRequest();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull());
    });

    it("the window is not modal: it does not claim the screen from the conversation", async () => {
      await mountWithPanels();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="ext-panel"]')).not.toBeNull());
      const dialog = document.querySelector('[data-testid="ext-panel"]') as HTMLElement;
      expect(dialog.getAttribute("aria-modal")).toBe("false"); // assistive tech: the page behind is live
    });

    // jsdom does not apply the component's stylesheet, so the rules are read from the shipped file:
    // the layer behind the window takes no mouse and paints nothing (no dimming, no blur), and only
    // the window itself takes the mouse.
    it("the layer behind the window is see-through and lets the mouse through", () => {
      const source = readFileSync(resolve(__dirname, "../ComposerExtensionMenu.vue"), "utf-8");
      const rule = /\.ext-panel-overlay\s*\{([^}]*)\}/.exec(source)?.[1];
      expect(rule, "the .ext-panel-overlay rule exists").toBeTruthy();
      expect(rule).toMatch(/pointer-events:\s*none/);
      expect(rule).toMatch(/background:\s*transparent/);
      expect(rule).toMatch(/backdrop-filter:\s*none/);
      const dialog = /\.ext-panel-dialog\s*\{([^}]*)\}/.exec(source)?.[1];
      expect(dialog, "the .ext-panel-dialog rule exists").toBeTruthy();
      expect(dialog).toMatch(/pointer-events:\s*auto/);
    });

    it("minimising hides the dialog without unmounting it, and its button brings it back", async () => {
      const w = await mountWithPanels();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull());
      const body = document.querySelector('[data-testid="body-guide"]');
      const overlay = document.querySelector('[data-testid="ext-panel"]')!.parentElement as HTMLElement;
      (document.querySelector('[data-testid="ext-panel-minimize"]') as HTMLElement).click();
      await flushPromises();
      expect(overlay.style.display).toBe("none"); // the conversation behind it can be read
      expect(document.querySelector('[data-testid="body-guide"]')).toBe(body); // same node: state kept
      await w.find('[data-panel-id="guide"]').trigger("click");
      await flushPromises();
      expect(overlay.style.display).not.toBe("none");
      expect(document.querySelector('[data-testid="body-guide"]')).toBe(body);
    });

    it("clicking the open panel's button again tucks it away, like the minimise button", async () => {
      const w = await mountWithPanels();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull());
      const body = document.querySelector('[data-testid="body-guide"]');
      const overlay = document.querySelector('[data-testid="ext-panel"]')!.parentElement as HTMLElement;
      expect(overlay.style.display).not.toBe("none");
      await w.find('[data-panel-id="guide"]').trigger("click"); // second click: tuck away
      await flushPromises();
      expect(overlay.style.display).toBe("none");
      expect(document.querySelector('[data-testid="body-guide"]')).toBe(body); // content kept
      await w.find('[data-panel-id="guide"]').trigger("click"); // third click: back
      await flushPromises();
      expect(overlay.style.display).not.toBe("none");
      expect(document.querySelector('[data-testid="body-guide"]')).toBe(body);
      // the header's minimise button gives the same result as the second click
      (document.querySelector('[data-testid="ext-panel-minimize"]') as HTMLElement).click();
      await flushPromises();
      expect(overlay.style.display).toBe("none");
    });

    it("closing (X) after minimising really closes it", async () => {
      await mountWithPanels();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull());
      (document.querySelector('[data-testid="ext-panel-minimize"]') as HTMLElement).click();
      await flushPromises();
      (document.querySelector('[data-testid="ext-panel-close"]') as HTMLElement).click();
      await flushPromises();
      expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
    });

    it("a new request for the panel rebuilds it on what the request names", async () => {
      await mountWithPanels();
      request("guide");
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBeNull());
      const first = document.querySelector('[data-testid="body-guide"]');
      (document.querySelector('[data-testid="ext-panel-minimize"]') as HTMLElement).click();
      await flushPromises();
      useExtensionModes().clearPanelRequest();
      request("guide"); // e.g. the assistant saved another draft
      await vi.waitFor(() => expect(document.querySelector('[data-testid="body-guide"]')).not.toBe(first));
      const overlay = document.querySelector('[data-testid="ext-panel"]')!.parentElement as HTMLElement;
      expect(overlay.style.display).not.toBe("none"); // and it is shown again
    });

    it("an unknown panel id still selects the extension but opens no dialog", async () => {
      const w = await mountWithPanels();
      request("nope");
      await flushPromises();
      await flushPromises();
      expect(activeExtensionsFor("tab-1")).toEqual(["remote-host"]);
      expect(w.find('[data-testid="ext-mode-exit"]').exists()).toBe(true);
      expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
    });

    it("a request for another tab does not open a dialog on this one", async () => {
      await mountWithPanels("tab-1");
      request("guide", "tab-2");
      await flushPromises();
      await flushPromises();
      expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
      expect(activeExtensionsFor("tab-1")).toEqual([]);
    });

    it("refuses an extension that is not loaded (nothing is selected)", async () => {
      await mountWithPanels();
      const modes = useExtensionModes();
      expect(modes.openExtensionPanel("tab-1", "gone-ext", "guide", () => undefined)).toBe(false);
      expect(activeExtensionsFor("tab-1")).toEqual([]);
      expect(modes.panelRequest.value).toBeNull();
    });
  });

  it("picking an extension emits entered; clearExtensionMode leaves the mode", async () => {
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    expect(w.emitted("entered")).toEqual([["remote-host"]]); // parent leaves built-in modes
    clearExtensionMode("tab-1"); // what the tabs store does when a built-in mode is entered
    await flushPromises();
    expect(activeExtensionsFor("tab-1")).toEqual([]);
    expect(w.find('[data-testid="ext-menu-btn"]').exists()).toBe(true);
  });

  it("a selected extension that disappears ends its mode", async () => {
    const w = mountMenu();
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="ext-menu-item-remote-host"]').trigger("click");
    expect(activeExtensionsFor("tab-1")).toEqual(["remote-host"]);

    // Uninstalled elsewhere; the next refresh (any menu, any tab) drops the mode.
    apiJson.mockResolvedValueOnce({ extensions: [] });
    await useExtensionModes().refreshEntries();
    await flushPromises();
    expect(activeExtensionsFor("tab-1")).toEqual([]);
    expect(w.find('[data-testid="ext-menu-btn"]').exists()).toBe(true);
  });

  it("the menu is wide enough for the longest built-in name and keeps each entry on one line", () => {
    // jsdom does not lay anything out, so this checks the stylesheet the browser will apply.
    // (Measured in a real browser: "Qualcomm Package Manager" wrapped in the old 220px minimum.)
    const source = readFileSync(resolve(__dirname, "../ComposerExtensionMenu.vue"), "utf-8");
    const css = source.slice(source.indexOf("<style>"));
    const menu = /\.ext-mode__menu\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
    const min = Number(/min-width:\s*min\((\d+)px/.exec(menu)?.[1]);
    const max = Number(/max-width:\s*min\((\d+)px/.exec(menu)?.[1]);
    expect(min).toBeGreaterThanOrEqual(300);
    expect(max).toBeGreaterThan(min);
    expect(menu).toMatch(/94vw/); // never wider than a narrow window
    const label = /\.ext-mode__item\s*>\s*span:not\(\.ext-mode__icon\)\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
    expect(label).toContain("white-space: nowrap");
    expect(label).toContain("text-overflow: ellipsis");
    expect(css).toMatch(/\.ext-mode__icon\s*\{[^}]*flex-shrink:\s*0/);
  });
});
