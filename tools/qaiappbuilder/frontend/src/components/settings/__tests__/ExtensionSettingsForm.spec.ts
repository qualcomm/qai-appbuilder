// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The shared settings form: the one component behind Settings > Extensions > Configure and
// behind `api.components.SettingsForm` in an extension's own panel.

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { h } from "vue";
import { createI18n } from "vue-i18n";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ExtensionSetting } from "@/api/extensions";

vi.mock("@/api/extensions", () => ({
  getExtensionSettings: vi.fn(),
  saveExtensionSettings: vi.fn(),
}));

import * as api from "@/api/extensions";
import enExtensions from "@/locales/en/extensions";
import { useUiStore } from "@/stores/ui";
import ExtensionSettingsForm from "../ExtensionSettingsForm.vue";

const m = vi.mocked(api);

const USER: ExtensionSetting = {
  key: "user", type: "secret", label: "User", description: "", required: false,
  is_set: true, reveal: true, value: "svc-account",
};
const PASS: ExtensionSetting = {
  key: "pass", type: "secret", label: "Password", description: "", required: false, is_set: true,
};
const TIMEOUT: ExtensionSetting = {
  key: "timeout", type: "number", label: "Timeout", description: "", required: false,
  min: 5, max: 600, value: 60, default: 60,
};

function mountForm(props: Record<string, unknown> = {}, slots: Record<string, unknown> = {}, locale = "en") {
  const pinia = createPinia();
  setActivePinia(pinia);
  useUiStore().locale = locale as never;
  const i18n = createI18n({
    legacy: false,
    locale: "en",
    messages: { en: { extensions: enExtensions, common: { cancel: "Cancel", save: "Save" } } },
  });
  return mount(ExtensionSettingsForm, {
    props: { extension: "demo-ext", ...props },
    slots: slots as never,
    global: { plugins: [pinia, i18n] },
    attachTo: document.body,
  });
}

const q = (id: string) => document.querySelector(`[data-testid="${id}"]`) as HTMLInputElement | null;
const submit = () => q("ext-settings-form")!.dispatchEvent(new Event("submit"));

beforeEach(() => {
  vi.clearAllMocks();
  document.body.innerHTML = "";
  m.getExtensionSettings.mockResolvedValue([USER, PASS, TIMEOUT]);
  m.saveExtensionSettings.mockResolvedValue([USER, PASS, TIMEOUT]);
});

describe("ExtensionSettingsForm", () => {
  it("reads the settings of the extension it is given", async () => {
    mountForm();
    await flushPromises();
    expect(m.getExtensionSettings).toHaveBeenCalledWith("demo-ext");
    expect(q("ext-secret-user")!.value).toBe("svc-account");
    expect(q("ext-secret-pass")!.value).toBe("");
    expect(q("ext-field-timeout")!.value).toBe("60");
  });

  it("Save is off until something changed, and sends only what changed", async () => {
    mountForm();
    await flushPromises();
    const save = q("ext-settings-save") as unknown as HTMLButtonElement;
    expect(save.disabled).toBe(true);

    const t = q("ext-field-timeout")!;
    t.value = "90";
    t.dispatchEvent(new Event("input"));
    await flushPromises();
    expect(save.disabled).toBe(false);
    submit();
    await flushPromises();
    // the stored password is not resent, and the unchanged user name is left alone
    expect(m.saveExtensionSettings).toHaveBeenCalledWith("demo-ext", { timeout: 90 });
  });

  it("a revealed secret: editing sends it, emptying clears it", async () => {
    mountForm();
    await flushPromises();
    const u = q("ext-secret-user")!;
    u.value = "  new-name ";
    u.dispatchEvent(new Event("input"));
    submit();
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenLastCalledWith("demo-ext", { timeout: 60, user: "new-name" });
    u.value = "";
    u.dispatchEvent(new Event("input"));
    submit();
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenLastCalledWith("demo-ext", { timeout: 60, user: null });
  });

  it("Clear empties the password box, says so, and Undo takes it back", async () => {
    mountForm();
    await flushPromises();
    const pass = q("ext-secret-pass")!;
    pass.value = "typed";
    pass.dispatchEvent(new Event("input"));
    q("ext-secret-clear-pass")!.click();
    await flushPromises();
    expect(pass.disabled).toBe(true);
    expect(pass.value).toBe("");
    expect(pass.placeholder).toBe("Will be cleared on save");
    expect(q("ext-secret-clear-pass")!.textContent?.trim()).toBe("Undo");

    q("ext-secret-clear-pass")!.click(); // Undo
    await flushPromises();
    expect(pass.disabled).toBe(false);
    expect(pass.placeholder).toBe("********");
    expect((q("ext-settings-save") as unknown as HTMLButtonElement).disabled).toBe(true);

    q("ext-secret-clear-pass")!.click();
    await flushPromises();
    submit();
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenLastCalledWith("demo-ext", { timeout: 60, pass: null });
  });

  it("after a save the password box is empty again and `saved` is emitted", async () => {
    const w = mountForm();
    await flushPromises();
    const pass = q("ext-secret-pass")!;
    pass.value = "new-secret";
    pass.dispatchEvent(new Event("input"));
    submit();
    await flushPromises();
    expect(m.saveExtensionSettings).toHaveBeenLastCalledWith("demo-ext", { timeout: 60, pass: "new-secret" });
    expect(w.emitted("saved")).toHaveLength(1);
    expect(q("ext-secret-pass")!.value).toBe("");
  });

  it("a rejected save shows the field errors, keeps what was typed and emits `error`", async () => {
    const { ApiError } = await import("@/api/errors");
    m.saveExtensionSettings.mockRejectedValue(
      new ApiError(
        {
          type: "validation",
          code: "extensions.invalid_settings",
          message: "some settings are invalid",
          details: { field_errors: { timeout: ["must be >= 5"] } },
        },
        400,
      ),
    );
    const w = mountForm();
    await flushPromises();
    const t = q("ext-field-timeout")!;
    t.value = "1";
    t.dispatchEvent(new Event("input"));
    submit();
    await flushPromises();
    expect(q("ext-settings-error")!.textContent).toContain("timeout: must be >= 5");
    expect(q("ext-field-timeout")!.value).toBe("1");
    expect(w.emitted("error")).toHaveLength(1);
    expect(w.emitted("saved")).toBeUndefined();
  });

  it("shows the label and hint in the UI language, and the plain text when there is none", async () => {
    m.getExtensionSettings.mockResolvedValue([
      {
        ...PASS, label: "Password", description: "Stored encrypted",
        labels: { en: "Password", "zh-CN": "密码" }, descriptions: { en: "Stored encrypted", "zh-CN": "加密保存" },
      },
      { key: "plain", type: "text", label: "Plain label", description: "Plain hint", required: false, value: "" },
    ]);
    mountForm({}, {}, "zh-CN");
    await flushPromises();
    const text = q("ext-settings-form")!.textContent ?? "";
    expect(text).toContain("密码");
    expect(text).toContain("加密保存");
    expect(text).not.toContain("Stored encrypted");
    expect(text).toContain("Plain label");
    expect(text).toContain("Plain hint");
  });

  it("an extension's own buttons go in the `actions` slot and see busy / dirty", async () => {
    const seen: { busy: boolean; dirty: boolean }[] = [];
    mountForm({}, {
      actions: (p: { busy: boolean; dirty: boolean }) => {
        seen.push({ busy: p.busy, dirty: p.dirty });
        return h("button", { type: "button", "data-testid": "mine", disabled: p.dirty }, "Test connection");
      },
      default: () => h("p", { "data-testid": "note" }, "a note"),
    });
    await flushPromises();
    expect(q("mine")!.textContent).toBe("Test connection");
    expect(q("note")!.textContent).toBe("a note");
    expect((q("mine") as unknown as HTMLButtonElement).disabled).toBe(false);
    const t = q("ext-field-timeout")!;
    t.value = "70";
    t.dispatchEvent(new Event("input"));
    await flushPromises();
    expect((q("mine") as unknown as HTMLButtonElement).disabled).toBe(true); // unsaved: the slot can react
    expect(seen.some((s) => s.dirty)).toBe(true);
  });

  it("Cancel shows only when asked for", async () => {
    const w = mountForm();
    await flushPromises();
    expect(w.text()).not.toContain("Cancel");
    const w2 = mountForm({ cancellable: true });
    await flushPromises();
    const cancel = [...document.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Cancel");
    cancel!.click();
    expect(w2.emitted("cancel")).toHaveLength(1);
  });

  it("a failed load is reported, not thrown", async () => {
    m.getExtensionSettings.mockRejectedValue(new Error("boom"));
    const w = mountForm();
    await flushPromises();
    expect(q("ext-settings-error")!.textContent).toBe("boom");
    expect(w.emitted("error")).toHaveLength(1);
  });
});
