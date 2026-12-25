// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createI18n } from "vue-i18n";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ExtensionStatus, InstallSummary } from "@/api/extensions";

vi.mock("@/api/extensions", () => ({
  listExtensions: vi.fn(),
  reloadAllExtensions: vi.fn(),
  reloadExtension: vi.fn(),
  setExtensionEnabled: vi.fn(),
  uninstallExtension: vi.fn(),
  getExtensionSettings: vi.fn(),
  saveExtensionSettings: vi.fn(),
  stageExtensionZip: vi.fn(),
  stageExtensionFolderFiles: vi.fn(),
  confirmExtensionInstall: vi.fn(),
  discardExtensionInstall: vi.fn(),
}));
const toast = { success: vi.fn(), error: vi.fn() };
vi.mock("@/composables/useToast", () => ({ useToast: () => toast }));

const openStudioMock = vi.fn();
vi.mock("@/composables/useExtensionStudio", () => ({
  EXTENSION_STUDIO: "extension-studio",
  useExtensionStudio: () => openStudioMock,
}));

import * as api from "@/api/extensions";
import enExtensions from "@/locales/en/extensions";
import zhCnExtensions from "@/locales/zh-CN/extensions";
import zhTwExtensions from "@/locales/zh-TW/extensions";
import { useUiStore } from "@/stores/ui";
import ExtensionsPanel from "../ExtensionsPanel.vue";

const m = vi.mocked(api);

function ext(over: Partial<ExtensionStatus> = {}): ExtensionStatus {
  return {
    name: "demo-ext", version: "1.0.0", state: "loaded", error: "", tools: ["demo_echo"],
    skills: [], warnings: [], prompts: {}, mcp_servers: [], ...over,
  };
}

function mountPanel(locale = "en") {
  const pinia = createPinia();
  setActivePinia(pinia);
  useUiStore().locale = locale as never;
  const i18n = createI18n({
    legacy: false,
    locale: "en",
    messages: {
      en: { extensions: enExtensions, common: { loading: "Loading", cancel: "Cancel", save: "Save" } },
    },
  });
  return mount(ExtensionsPanel, { global: { plugins: [pinia, i18n] }, attachTo: document.body });
}

beforeEach(() => {
  vi.clearAllMocks();
  document.body.innerHTML = "";
  m.listExtensions.mockResolvedValue({ directory: "C:/data/extensions", extensions: [ext()] });
});

describe("ExtensionsPanel", () => {
  it("lists extensions with their state", async () => {
    m.listExtensions.mockResolvedValue({
      directory: "d",
      extensions: [ext(), ext({ name: "bad-ext", state: "failed", error: "boom", tools: [] })],
    });
    const w = mountPanel();
    await flushPromises();
    expect(w.get('[data-testid="ext-card-demo-ext"]').text()).toContain("Enabled");
    expect(w.get('[data-testid="ext-card-bad-ext"]').text()).toContain("boom");
  });

  it("disables an extension and shows the new state", async () => {
    m.setExtensionEnabled.mockResolvedValue(ext({ state: "disabled" }));
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-testid="ext-toggle-demo-ext"]').trigger("click");
    await flushPromises();
    expect(m.setExtensionEnabled).toHaveBeenCalledWith("demo-ext", false);
    expect(w.get('[data-testid="ext-card-demo-ext"]').text()).toContain("Disabled");
    expect(w.get('[data-testid="ext-toggle-demo-ext"]').text()).toBe("Enable");
  });

  it("stages a zip, shows its capabilities, installs on confirm", async () => {
    const summary: InstallSummary = {
      token: "0123456789abcdef", name: "zip-ext", version: "2.0.0", description: "d",
      runs_code: true, tools: [{ name: "zip_run", group: "command" }], skills: ["s1"],
      prompts: [], settings: [], mcp_servers: [], installed_version: null, replaces: false,
      files: 2, bytes: 10, warnings: [],
    };
    m.stageExtensionZip.mockResolvedValue(summary);
    m.confirmExtensionInstall.mockResolvedValue(ext({ name: "zip-ext", version: "2.0.0" }));
    const w = mountPanel();
    await flushPromises();
    const input = w.get('[data-testid="ext-zip-input"]');
    Object.defineProperty(input.element, "files", { value: [new File(["x"], "z.zip")] });
    await input.trigger("change");
    await flushPromises();

    const dialog = document.querySelector('[data-testid="ext-install-dialog"]');
    expect(dialog?.textContent).toContain("zip_run · command");
    expect(dialog?.textContent).toContain("runs Python code");
    expect(m.confirmExtensionInstall).not.toHaveBeenCalled(); // nothing installed before confirming
    (document.querySelector('[data-testid="ext-install-confirm"]') as HTMLButtonElement).click();
    await flushPromises();
    expect(m.confirmExtensionInstall).toHaveBeenCalledWith("0123456789abcdef", false);
    expect(w.find('[data-testid="ext-card-zip-ext"]').exists()).toBe(true);
  });

  it("Add folder opens the system folder picker and stages the chosen files", async () => {
    const summary: InstallSummary = {
      token: "fedcba9876543210", name: "dir-ext", version: "1.0.0", description: "d",
      runs_code: false, tools: [], skills: [], prompts: [], settings: [], mcp_servers: [],
      installed_version: null, replaces: false, files: 2, bytes: 10, warnings: [],
    };
    m.stageExtensionFolderFiles.mockResolvedValue(summary);
    const w = mountPanel();
    await flushPromises();
    const input = w.get('[data-testid="ext-folder-input"]');
    expect(input.attributes("type")).toBe("file");
    expect(input.attributes()).toHaveProperty("webkitdirectory");
    expect(w.find('input[type="text"]').exists()).toBe(false); // no typed path box any more
    const clicked = vi.spyOn(input.element as HTMLInputElement, "click");
    const addFolder = w.findAll("button").find((b) => b.text().includes("folder"));
    await addFolder!.trigger("click");
    expect(clicked).toHaveBeenCalled();

    const files = [new File(["{}"], "extension.json"), new File(["x"], "main.py")];
    Object.defineProperty(input.element, "files", { value: files, configurable: true });
    await input.trigger("change");
    await flushPromises();
    expect(m.stageExtensionFolderFiles).toHaveBeenCalledWith(files);
    expect(document.querySelector('[data-testid="ext-install-dialog"]')?.textContent).toContain(
      "dir-ext",
    );
    expect(m.confirmExtensionInstall).not.toHaveBeenCalled();
  });

  it("uninstall sends the purge choice", async () => {
    m.uninstallExtension.mockResolvedValue(undefined);
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-testid="ext-remove-demo-ext"]').trigger("click");
    await flushPromises();
    const purge = document.querySelector('[data-testid="ext-purge"]') as HTMLInputElement;
    purge.click();
    (document.querySelector('[data-testid="ext-uninstall-confirm"]') as HTMLButtonElement).click();
    await flushPromises();
    expect(m.uninstallExtension).toHaveBeenCalledWith("demo-ext", true);
    expect(w.find('[data-testid="ext-card-demo-ext"]').exists()).toBe(false);
  });

  it("settings: an untouched stored secret is not resent", async () => {
    m.getExtensionSettings.mockResolvedValue([
      { key: "endpoint", type: "string", label: "Endpoint", required: false, value: "https://a", default: null },
      { key: "token", type: "secret", label: "Token", required: true, is_set: true },
    ]);
    m.saveExtensionSettings.mockResolvedValue([]);
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-testid="ext-settings-demo-ext"]').trigger("click");
    await flushPromises();
    const secret = document.querySelector('[data-testid="ext-secret-token"]') as HTMLInputElement;
    expect(secret.value).toBe(""); // never filled with the stored value
    (document.querySelector('[data-testid="ext-settings-form"]') as HTMLFormElement).dispatchEvent(
      new Event("submit"),
    );
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenCalledWith("demo-ext", { endpoint: "https://a" });
  });

  it("settings: a `reveal` secret shows as plain text; Clear sits beside a hidden one", async () => {
    m.getExtensionSettings.mockResolvedValue([
      { key: "user", type: "secret", label: "User", required: false, is_set: true, reveal: true, value: "svc-account" },
      { key: "pass", type: "secret", label: "Pass", required: false, is_set: true },
    ]);
    m.saveExtensionSettings.mockResolvedValue([]);
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-testid="ext-settings-demo-ext"]').trigger("click");
    await flushPromises();
    const user = document.querySelector('[data-testid="ext-secret-user"]') as HTMLInputElement;
    const pass = document.querySelector('[data-testid="ext-secret-pass"]') as HTMLInputElement;
    expect(user.type).toBe("text");
    expect(user.value).toBe("svc-account");
    expect(document.querySelector('[data-testid="ext-secret-clear-user"]')).toBeNull();
    expect(pass.type).toBe("password");
    expect(pass.value).toBe("");
    expect(pass.placeholder).toBe("********");
    // the Clear button is in the same row as the input, not below it
    const clear = document.querySelector('[data-testid="ext-secret-clear-pass"]') as HTMLElement;
    expect(clear.parentElement).toBe(pass.parentElement);
    // untouched: nothing is sent; edited: the new value is
    (document.querySelector('[data-testid="ext-settings-form"]') as HTMLFormElement).dispatchEvent(new Event("submit"));
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenLastCalledWith("demo-ext", {});
  });
});

describe("extension settings card: language and Clear", () => {
  it("shows the per-language label / hint, and Clear empties the box and says so", async () => {
    m.getExtensionSettings.mockResolvedValue([
      {
        key: "pass", type: "secret", label: "Password", required: false, is_set: true,
        labels: { en: "Password", "zh-CN": "密码" },
      },
    ]);
    m.saveExtensionSettings.mockResolvedValue([]);
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-testid="ext-settings-demo-ext"]').trigger("click");
    await flushPromises();
    const dialog = document.querySelector('[data-testid="ext-settings-dialog"]') as HTMLElement;
    expect(dialog.textContent).toContain("Password");
    expect(dialog.textContent).not.toContain("密码");
    const pass = document.querySelector('[data-testid="ext-secret-pass"]') as HTMLInputElement;
    pass.value = "typed";
    pass.dispatchEvent(new Event("input"));
    const clear = document.querySelector('[data-testid="ext-secret-clear-pass"]') as HTMLButtonElement;
    clear.click();
    await flushPromises();
    expect(pass.disabled).toBe(true);
    expect(pass.value).toBe(""); // typed text is dropped, nothing left to save
    expect(pass.placeholder).toBe("Will be cleared on save");
    expect(clear.textContent?.trim()).toBe("Undo");
    (document.querySelector('[data-testid="ext-settings-form"]') as HTMLFormElement).dispatchEvent(new Event("submit"));
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenLastCalledWith("demo-ext", { pass: null });
  });
});

describe("extension settings card: Chinese UI", () => {
  it("shows the label in the UI language, and the plain text when there is none", async () => {
    m.getExtensionSettings.mockResolvedValue([
      {
        key: "pass", type: "secret", label: "Password", required: false, is_set: true,
        labels: { en: "Password", "zh-CN": "密码" },
      },
      { key: "plain", type: "string", label: "Plain label", required: false, value: "", default: null },
    ]);
    const w = mountPanel("zh-CN");
    await flushPromises();
    await w.get('[data-testid="ext-settings-demo-ext"]').trigger("click");
    await flushPromises();
    const text = (document.querySelector('[data-testid="ext-settings-dialog"]') as HTMLElement).textContent ?? "";
    expect(text).toContain("密码");
    expect(text).toContain("Plain label");
  });
});

describe("extensions locale parity", () => {
  const keys = (o: object, p = ""): string[] =>
    Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v, `${p}${k}.`) : [`${p}${k}`]));
  it("zh-CN and zh-TW have exactly the en keys", () => {
    expect(keys(zhCnExtensions).sort()).toEqual(keys(enExtensions).sort());
    expect(keys(zhTwExtensions).sort()).toEqual(keys(enExtensions).sort());
  });
});

describe("ExtensionsPanel groups", () => {
  const list = [
    ext({ name: "core-a", builtin: true }),
    ext({ name: "core-b", builtin: true, state: "disabled" }),
    ext({ name: "mine-a" }),
    ext({ name: "mine-b", state: "failed", error: "boom" }),
    ext({ name: "mine-c" }),
  ];

  it("splits built-in and user-added with total and active counts", async () => {
    m.listExtensions.mockResolvedValue({ directory: "d", extensions: list });
    const w = mountPanel();
    await flushPromises();
    const builtin = w.get('[data-testid="ext-group-builtin"]');
    const user = w.get('[data-testid="ext-group-user"]');
    expect(builtin.text()).toContain("2 total, 1 active");
    expect(user.text()).toContain("3 total, 2 active");
    expect(builtin.find('[data-testid="ext-card-core-a"]').exists()).toBe(true);
    expect(builtin.find('[data-testid="ext-card-mine-a"]').exists()).toBe(false);
    expect(user.find('[data-testid="ext-card-mine-a"]').exists()).toBe(true);
  });

  it("collapses and expands each group independently", async () => {
    m.listExtensions.mockResolvedValue({ directory: "d", extensions: list });
    const w = mountPanel();
    await flushPromises();
    await w.get('[data-testid="ext-group-toggle-builtin"]').trigger("click");
    expect(w.find('[data-testid="ext-card-core-a"]').exists()).toBe(false);
    expect(w.find('[data-testid="ext-card-mine-a"]').exists()).toBe(true);
    expect(w.get('[data-testid="ext-group-toggle-builtin"]').text()).toContain("2 total");
    await w.get('[data-testid="ext-group-toggle-builtin"]').trigger("click");
    expect(w.find('[data-testid="ext-card-core-a"]').exists()).toBe(true);
  });

  it("shows an empty hint for a group with no extensions", async () => {
    m.listExtensions.mockResolvedValue({ directory: "d", extensions: [ext({ name: "core-a", builtin: true })] });
    const w = mountPanel();
    await flushPromises();
    expect(w.get('[data-testid="ext-group-user"]').text()).toContain("0 total, 0 active");
    expect(w.get('[data-testid="ext-group-user"]').text()).toContain("No user-added extensions yet.");
  });
});
describe("ExtensionsPanel studio link", () => {
  it("offers the guide and, when the studio is loaded, a link that opens it", async () => {
    m.listExtensions.mockResolvedValue({
      directory: "d",
      extensions: [ext({ name: "extension-studio", builtin: true })],
    });
    const w = mountPanel();
    await flushPromises();
    expect(w.find('[data-testid="ext-guide-link"]').exists()).toBe(true);
    await w.get('[data-testid="ext-studio-link"]').trigger("click");
    expect(openStudioMock).toHaveBeenCalledWith(enExtensions.studio.prefill);
  });

  it("hides the studio link when the studio is not loaded", async () => {
    const w = mountPanel();
    await flushPromises();
    expect(w.find('[data-testid="ext-guide-link"]').exists()).toBe(true);
    expect(w.find('[data-testid="ext-studio-link"]').exists()).toBe(false);
  });
});


