/* eslint-disable @typescript-eslint/ban-ts-comment */
// @ts-nocheck -- v1 front-end API
// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The real Qualcomm Package Manager panel in the real composer menu: clicking an
// example must send the prompt AND close the dialog (api.closePanel of the host).

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { flushPromises, mount } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/composables/useToast", () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn() }) }));

import enExtensions from "@/locales/en/extensions";
import { __resetExtensionModesForTests } from "@/composables/useExtensionModes";
import { __resetExtensionFrontendForTests } from "@/composables/useExtensionFrontend";
import { createPinia, setActivePinia } from "pinia";
import ComposerExtensionMenu from "../ComposerExtensionMenu.vue";

const NAME = "qualcomm-package-manager";
const source = readFileSync(
  resolve(process.cwd(), `../factory/extensions/${NAME}/web/index.js`),
  "utf8",
);
const moduleUrl = `data:text/javascript;charset=utf-8,${encodeURIComponent(source)}`;

const mounted: { unmount: () => void }[] = [];
afterEach(() => mounted.splice(0).forEach((w) => w.unmount()));
beforeEach(() => {
  setActivePinia(createPinia());
  __resetExtensionModesForTests();
  __resetExtensionFrontendForTests();
  apiJson.mockReset();
  apiJson.mockImplementation((method: string, path: string) => {
    if (method === "GET" && path === "/api/extensions/ui") {
      return Promise.resolve({
        extensions: [
          {
            name: NAME,
            label: "Qualcomm Package Manager",
            icon: "📦",
            description: "d",
            actions: [],
            module: moduleUrl,
          },
        ],
      });
    }
    if (method === "GET" && path === `/api/ext/${NAME}/status`) {
      return Promise.resolve({ api_key_set: false });
    }
    // the settings dialog is the host's settings form: it reads the fields and the buttons
    if (method === "GET" && path === `/api/extensions/${NAME}/settings`) {
      return Promise.resolve({
        settings: [
          { key: "qsc_api_key", type: "secret", label: "QSC API key", description: "", required: true, is_set: false },
          { key: "qsc_user_id", type: "secret", label: "QSC user ID", description: "", required: false, is_set: false, reveal: true, value: "" },
          { key: "timeout", type: "number", label: "Request timeout (s)", description: "", required: false, min: 5, max: 600, value: 60, default: 60 },
        ],
        actions: [
          { id: "test_connection", label: "Test connection", labels: {}, description: "", requires_saved: true },
        ],
      });
    }
    return Promise.reject(new Error(`unexpected ${method} ${path}`));
  });
});

// Skipped until qualcomm-package-manager is migrated to the MB extension format.
describe.skip("Qualcomm Package Manager panel in the composer", () => {
  it("clicking an example sends the prompt and closes the Get started dialog", async () => {
    const i18n = createI18n({
      legacy: false,
      locale: "en",
      messages: { en: { extensions: enExtensions, common: { cancel: "Cancel" } } },
    });
    const w = mount(ComposerExtensionMenu, {
      props: { tabId: "tab-1", conversationId: "conv-1" },
      slots: { default: "<span />" },
      global: { plugins: [i18n] },
      attachTo: document.body,
    });
    mounted.push(w);
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get(`[data-testid="ext-menu-item-${NAME}"]`).trigger("click");
    await vi.waitFor(() => expect(w.find('[data-testid="ext-panel-btn"]').exists()).toBe(true));

    await w.get('[data-testid="ext-panel-btn"]').trigger("click");
    expect(document.querySelector('[data-testid="ext-panel"]')).not.toBeNull();

    const example = document.querySelector('[data-testid="qpm-example"]') as HTMLButtonElement;
    expect(example).not.toBeNull();
    example.click();
    await flushPromises();

    expect(w.emitted("send-prompt")?.length).toBe(1); // the LLM request is sent
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull(); // and the dialog closes
  });

  it("shows three buttons, Get started, Request CR delivery and Settings, each opening its own dialog", async () => {
    const i18n = createI18n({
      legacy: false,
      locale: "en",
      messages: { en: { extensions: enExtensions, common: { cancel: "Cancel" } } },
    });
    const w = mount(ComposerExtensionMenu, {
      props: { tabId: "tab-1", conversationId: "conv-1" },
      slots: { default: "<span />" },
      global: { plugins: [i18n] },
      attachTo: document.body,
    });
    mounted.push(w);
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get(`[data-testid="ext-menu-item-${NAME}"]`).trigger("click");
    await vi.waitFor(() => expect(w.findAll("[data-panel-id]").length).toBe(3));
    expect(w.findAll("[data-panel-id]").map((b) => b.text())).toEqual([
      "Get started",
      "Request CR delivery",
      "Settings",
    ]);

    await w.get('[data-panel-id="submit"]').trigger("click");
    expect(document.querySelector('[data-testid="qpm-tab-add_cr"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="qpm-key-input"]')).toBeNull();

    // clicking another button switches to its dialog
    await w.get('[data-panel-id="settings"]').trigger("click");
    // the host's settings form: key (hidden), user ID (shown), timeout, and the Test connection button
    await vi.waitFor(() => expect(document.querySelector('[data-testid="ext-secret-qsc_api_key"]')).not.toBeNull());
    expect(document.querySelector('[data-testid="ext-secret-qsc_api_key"]')?.getAttribute("type")).toBe("password");
    expect(document.querySelector('[data-testid="ext-secret-qsc_user_id"]')?.getAttribute("type")).toBe("text");
    expect(document.querySelector('[data-testid="ext-field-timeout"]')).not.toBeNull();
    await vi.waitFor(() => expect(document.querySelector('[data-testid="ext-action-test_connection"]')).not.toBeNull());
    expect(document.querySelector('[data-testid="qpm-tab-add_cr"]')).toBeNull();
    await w.get('[data-panel-id="guide"]').trigger("click");
    // Get started has no input: it only points to Settings
    expect(document.querySelector('[data-testid="qpm-go-settings"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="ext-secret-qsc_api_key"]')).toBeNull();
    expect(document.querySelector('[data-testid="qpm-key-input"]')).toBeNull();
  });

  it("the dialog has the SSH dialog's shell: a title bar with an X, and the app's own input style", async () => {
    const i18n = createI18n({
      legacy: false,
      locale: "en",
      messages: { en: { extensions: enExtensions, common: { cancel: "Cancel" } } },
    });
    const w = mount(ComposerExtensionMenu, {
      props: { tabId: "tab-1", conversationId: "conv-1" },
      slots: { default: "<span />" },
      global: { plugins: [i18n] },
      attachTo: document.body,
    });
    mounted.push(w);
    await flushPromises();
    await w.get('[data-testid="ext-menu-btn"]').trigger("click");
    await flushPromises();
    await w.get(`[data-testid="ext-menu-item-${NAME}"]`).trigger("click");
    await vi.waitFor(() => expect(w.findAll("[data-panel-id]").length).toBe(3));
    await w.get('[data-panel-id="submit"]').trigger("click");

    const overlay = document.querySelector(".rename-dialog-overlay");
    const dialog = document.querySelector('[data-testid="ext-panel"]') as HTMLElement;
    expect(overlay).not.toBeNull();
    expect(dialog.classList.contains("rename-dialog")).toBe(true);
    // the title is in a header with the close X (not a button row at the bottom)
    const header = dialog.querySelector(".rename-dialog-title") as HTMLElement;
    expect(header.textContent).toContain("Request CR delivery");
    const close = header.querySelector('[data-testid="ext-panel-close"]') as HTMLButtonElement;
    expect(close).not.toBeNull();
    expect(dialog.querySelector(".ext-modal__buttons")).toBeNull();
    // the form uses the app's input style, like the SSH dialog
    const inputs = dialog.querySelectorAll("input, textarea");
    expect(inputs.length).toBeGreaterThanOrEqual(3);
    for (const el of inputs) expect(el.classList.contains("config-input")).toBe(true);

    close.click();
    await flushPromises();
    expect(document.querySelector('[data-testid="ext-panel"]')).toBeNull();
  });
});