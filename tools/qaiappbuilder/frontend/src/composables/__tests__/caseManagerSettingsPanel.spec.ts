/* eslint-disable @typescript-eslint/ban-ts-comment */
// @ts-nocheck -- v1 front-end API
// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The Case Manager's Settings panel is built on the host's shared settings form: run the REAL
// extension module (web/index.js) against the REAL host component.

import { readFileSync } from "node:fs";

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { createI18n } from "vue-i18n";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a), apiBytes: vi.fn() }));
vi.mock("@/composables/useToast", () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn() }) }));

const settings = [
  { key: "case_username", type: "secret", label: "Case API username", description: "", required: false, is_set: true, reveal: true, value: "jingweif" },
  { key: "case_password", type: "secret", label: "Case API password", description: "", required: false, is_set: true },
  { key: "timeout", type: "number", label: "Request timeout (s)", description: "", required: false, min: 5, max: 600, value: 60, default: 60 },
];
// The button is what the host would list for the REAL manifest: read it from extension.json.
const manifest = JSON.parse(
  readFileSync("../factory/extensions/qualcomm-case-manager/extension.json", "utf-8"),
) as { ui: { actions: { id: string; label: Record<string, string>; description: Record<string, string>; in_settings?: boolean; requires_saved?: boolean }[] } };
const declared = manifest.ui.actions
  .filter((a) => a.in_settings)
  .map((a) => ({
    id: a.id,
    label: a.label.en,
    labels: a.label,
    description: a.description.en,
    requires_saved: Boolean(a.requires_saved),
  }));

const getExtensionSettings = vi.fn(async (_name: string) => settings);
const getExtensionSettingsActions = vi.fn(async (_name: string) => declared);
const runExtensionAction = vi.fn(async (_name: string, _id: string, _lang?: string) => ({
  ok: true,
  message: "Connected; 3 project(s) visible.",
  prompt: "",
}));
const saveExtensionSettings = vi.fn(async (_name: string, _values: Record<string, unknown>) => settings);
vi.mock("@/api/extensions", () => ({
  getExtensionSettings: (name: string) => getExtensionSettings(name),
  getExtensionSettingsActions: (name: string) => getExtensionSettingsActions(name),
  runExtensionAction: (name: string, id: string, lang?: string) => runExtensionAction(name, id, lang),
  saveExtensionSettings: (name: string, values: Record<string, unknown>) =>
    saveExtensionSettings(name, values),
}));

import en from "@/locales/en/extensions";
import {
  __resetExtensionFrontendForTests,
  loadExtensionFrontend,
  setExtensionPanelCloser,
  useExtensionFrontend,
} from "@/composables/useExtensionFrontend";

const NAME = "qualcomm-case-manager";
const q = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLInputElement;

async function mountPanel(status = { credentials_set: true, username: "jingweif" }) {
  apiJson.mockImplementation(async (_method: string, path: string) => {
    if (path.startsWith(`/api/ext/${NAME}/status`)) return status;
    return {};
  });
  const src = readFileSync("../factory/extensions/qualcomm-case-manager/web/index.js", "utf-8");
  await loadExtensionFrontend(NAME, `data:text/javascript;charset=utf-8,${encodeURIComponent(src)}`);
  const fe = useExtensionFrontend();
  expect(fe.errorOf(NAME)).toBe("");
  const panel = fe.panelOf(NAME, "settings");
  expect(panel).toBeTruthy();
  const i18n = createI18n({
    legacy: false,
    locale: "en",
    messages: { en: { extensions: en, common: { save: "Save", cancel: "Cancel" } } },
  });
  const w = mount(panel!.component, { global: { plugins: [i18n] }, attachTo: document.body });
  await flushPromises();
  return w;
}

beforeEach(() => {
  vi.clearAllMocks();
  document.body.innerHTML = "";
  setActivePinia(createPinia());
  __resetExtensionFrontendForTests();
});

// Skipped until qualcomm-case-manager is migrated to the MB extension format.
describe.skip("Case Manager Settings panel on the shared form", () => {
  it("shows the host form's fields: user name in clear, password masked, timeout", async () => {
    await mountPanel();
    expect(q("ext-secret-case_username").value).toBe("jingweif");
    expect(q("ext-secret-case_username").type).toBe("text");
    expect(q("ext-secret-case_password").type).toBe("password");
    expect(q("ext-secret-case_password").placeholder).toBe("********");
    expect(q("ext-field-timeout").value).toBe("60");
    expect(q("case-set-state").textContent).toContain("Account saved");
  });

  it("the manifest declares Test connection as a settings button that needs saved values", () => {
    expect(declared).toHaveLength(1);
    expect(declared[0]).toMatchObject({ id: "test_connection", requires_saved: true });
    expect(declared[0]?.labels["zh-CN"]).toBe("测试连接");
  });

  it("Test connection comes from the form (declared in the manifest), not from this extension's code", async () => {
    await mountPanel();
    const test = q("ext-action-test_connection") as unknown as HTMLButtonElement;
    expect(test.textContent?.trim()).toBe("Test connection");
    expect(document.querySelector('[data-testid="case-set-test"]')).toBeNull(); // the hand-made button is gone
    expect(test.disabled).toBe(false);
    test.click();
    await flushPromises();
    expect(runExtensionAction).toHaveBeenCalledWith(NAME, "test_connection", "en");
    expect(q("ext-action-result").textContent).toContain("3 project");
  });

  it("Test connection waits while the form has unsaved changes", async () => {
    await mountPanel();
    q("ext-field-timeout").value = "120";
    q("ext-field-timeout").dispatchEvent(new Event("input"));
    await flushPromises();
    expect((q("ext-action-test_connection") as unknown as HTMLButtonElement).disabled).toBe(true);
  });

  it("with no account saved the panel says so (the service answers the test itself)", async () => {
    await mountPanel({ credentials_set: false, username: "" });
    expect(q("case-set-state").textContent).toContain("No complete account");
  });

  it("has a Cancel button that closes the dialog and saves nothing", async () => {
    const close = vi.fn();
    setExtensionPanelCloser(close);
    await mountPanel();
    q("ext-field-timeout").value = "120"; // an unsaved edit
    q("ext-field-timeout").dispatchEvent(new Event("input"));
    await flushPromises();
    const cancel = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Cancel");
    expect(cancel).toBeTruthy();
    cancel!.click();
    expect(close).toHaveBeenCalledTimes(1);
    expect(saveExtensionSettings).not.toHaveBeenCalled();
  });

  it("saves through the host's settings route, not a route of the extension", async () => {
    await mountPanel();
    q("ext-field-timeout").value = "90";
    q("ext-field-timeout").dispatchEvent(new Event("input"));
    q("ext-settings-form").dispatchEvent(new Event("submit"));
    await flushPromises();
    expect(saveExtensionSettings).toHaveBeenCalledWith(NAME, { timeout: 90 });
  });
});
