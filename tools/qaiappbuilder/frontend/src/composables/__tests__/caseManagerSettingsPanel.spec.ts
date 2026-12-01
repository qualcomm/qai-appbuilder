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
const getExtensionSettings = vi.fn(async (_name: string) => settings);
const saveExtensionSettings = vi.fn(async (_name: string, _values: Record<string, unknown>) => settings);
vi.mock("@/api/extensions", () => ({
  getExtensionSettings: (name: string) => getExtensionSettings(name),
  saveExtensionSettings: (name: string, values: Record<string, unknown>) =>
    saveExtensionSettings(name, values),
}));

import en from "@/locales/en/extensions";
import {
  __resetExtensionFrontendForTests,
  loadExtensionFrontend,
  useExtensionFrontend,
} from "@/composables/useExtensionFrontend";

const NAME = "qualcomm-case-manager";
const q = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLInputElement;

async function mountPanel(status = { credentials_set: true, username: "jingweif" }) {
  apiJson.mockImplementation(async (_method: string, path: string) => {
    if (path.includes("credentials/test")) return { ok: true, projects: 3, remaining_api_calls: 99 };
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

describe("Case Manager Settings panel on the shared form", () => {
  it("shows the host form's fields: user name in clear, password masked, timeout", async () => {
    await mountPanel();
    expect(q("ext-secret-case_username").value).toBe("jingweif");
    expect(q("ext-secret-case_username").type).toBe("text");
    expect(q("ext-secret-case_password").type).toBe("password");
    expect(q("ext-secret-case_password").placeholder).toBe("********");
    expect(q("ext-field-timeout").value).toBe("60");
    expect(q("case-set-state").textContent).toContain("Account saved");
  });

  it("Test connection is the extension's own button and reports the result", async () => {
    await mountPanel();
    const test = q("case-set-test") as unknown as HTMLButtonElement;
    expect(test.disabled).toBe(false);
    test.click();
    await flushPromises();
    expect(q("case-set-test-result").textContent).toContain("3 project");
    expect(apiJson).toHaveBeenCalledWith("POST", `/api/ext/${NAME}/credentials/test`, expect.anything());
  });

  it("Test connection waits while the form has unsaved changes", async () => {
    await mountPanel();
    q("ext-field-timeout").value = "120";
    q("ext-field-timeout").dispatchEvent(new Event("input"));
    await flushPromises();
    expect((q("case-set-test") as unknown as HTMLButtonElement).disabled).toBe(true);
  });

  it("is disabled until an account is saved", async () => {
    await mountPanel({ credentials_set: false, username: "" });
    expect((q("case-set-test") as unknown as HTMLButtonElement).disabled).toBe(true);
    expect(q("case-set-state").textContent).toContain("No complete account");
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
