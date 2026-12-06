// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * "Add cloud model": pick a built-in provider preset (or Custom), fetch the live
 * model list with the typed Base URL + key (nothing saved), pick a model, save.
 * The model-id -> context-window table lives only in the backend; the frontend
 * just shows what the probe returns.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { createPinia, setActivePinia } from "pinia";

const PROVIDERS = {
  providers: [
    {
      provider_id: "acme",
      config: {
        base_url: "https://acme.example/v1",
        models: [{ model_id: "acme::saved", name: "Saved", context_length: 64_000 }],
      },
    },
  ],
};
const PRESETS = {
  presets: [
    { id: "deepseek", name: "DeepSeek", name_zh: "深度求索", region: "cn", category: "cn_official", base_url: "https://api.deepseek.com", api_key_url: "https://platform.deepseek.com/api_keys", requires_api_key: true },
    { id: "ollama", name: "Ollama (local)", name_zh: "", region: "local", category: "local", base_url: "http://localhost:11434/v1", api_key_url: "", requires_api_key: false },
  ],
};

const calls: Array<{ method: string; path: string; body?: unknown }> = [];
let probeResponse: unknown = { ok: true, status: 200, error: null, models: [] };

vi.mock("@/api", () => ({
  apiJson: vi.fn(async (method: string, path: string, body?: unknown) => {
    calls.push({ method, path, body });
    if (method === "GET" && path === "/api/model-catalog/providers") return JSON.parse(JSON.stringify(PROVIDERS));
    if (method === "GET" && path === "/api/model-catalog/presets") return JSON.parse(JSON.stringify(PRESETS));
    if (method === "POST" && path === "/api/model-catalog/probe") return probeResponse;
    return {};
  }),
}));
vi.mock("@/composables/useToast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }),
}));
vi.mock("@/composables/useConfirm", () => ({ useConfirm: () => ({ confirm: vi.fn(async () => true) }) }));

import en from "@/locales/en";
import CloudModelsPanel from "@/components/chat/CloudModelsPanel.vue";

const mounted: VueWrapper[] = [];

async function mountPanel(): Promise<VueWrapper> {
  const i18n = createI18n<false>({ legacy: false, locale: "en", fallbackLocale: "en", missingWarn: false, fallbackWarn: false, messages: { en } });
  const w = mount(CloudModelsPanel, { global: { plugins: [i18n] }, attachTo: document.body });
  mounted.push(w);
  await flushPromises();
  return w;
}

function field(w: VueWrapper, label: string) {
  const f = w
    .findAll(".config-field")
    .find((el) => el.find(".config-label").exists() && el.get(".config-label").text().startsWith(label));
  expect(f, `field ${label}`).toBeTruthy();
  return f!.get("input");
}
const ctx = (w: VueWrapper) => Number((field(w, "Context Length").element as HTMLInputElement).value);
const probeCalls = () => calls.filter((c) => c.path === "/api/model-catalog/probe");

async function pickPreset(w: VueWrapper, id: string): Promise<void> {
  await w.get('[data-testid="preset-select"]').trigger("focus");
  await w.get(`[data-testid="preset-option-${id}"]`).trigger("mousedown");
  await flushPromises();
}

async function typePreset(w: VueWrapper, text: string): Promise<void> {
  const box = w.get('[data-testid="preset-select"]');
  await box.trigger("focus");
  await box.setValue(text);
}

const optionIds = (w: VueWrapper) =>
  w.findAll(".preset-combo-row").map((r) => r.attributes("data-testid")!.replace("preset-option-", ""));

async function openAdd(w: VueWrapper): Promise<void> {
  await w.get(".cloud-models-toolbar button").trigger("click");
  await flushPromises();
}

beforeEach(() => {
  setActivePinia(createPinia());
  calls.length = 0;
  probeResponse = { ok: true, status: 200, error: null, models: [] };
});
afterEach(() => {
  while (mounted.length > 0) mounted.pop()?.unmount();
  document.body.innerHTML = "";
});

describe("Add cloud model: presets", () => {
  it("lists presets and fills the Base URL when one is picked", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await w.get('[data-testid="preset-select"]').trigger("focus");
    expect(w.findAll(".preset-combo-row").length).toBe(1 + PRESETS.presets.length); // Custom + presets
    await w.get('[data-testid="preset-option-deepseek"]').trigger("mousedown");
    await flushPromises();
    expect((w.get('[data-testid="base-url"]').element as HTMLInputElement).value).toBe("https://api.deepseek.com");
    const providerInput = w
      .findAll(".config-field")
      .find((el) => el.find(".config-label").exists() && el.get(".config-label").text() === "Provider")!
      .get("input");
    expect((providerInput.element as HTMLInputElement).value).toBe("deepseek");
  });

  it("filters by English or Chinese name, case-insensitively; id and URL are not searched", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await typePreset(w, "deepseek");
    expect(optionIds(w)).toEqual(["custom", "deepseek"]);
    await typePreset(w, "DEEP");
    expect(optionIds(w)).toEqual(["custom", "deepseek"]);
    await typePreset(w, "深度");
    expect(optionIds(w)).toEqual(["custom", "deepseek"]);
    await typePreset(w, "ollama");
    expect(optionIds(w)).toEqual(["custom", "ollama"]);
    await typePreset(w, "api.deepseek.com"); // URL is not a search field
    expect(optionIds(w)).toEqual(["custom"]);
    expect(w.find('[data-testid="preset-empty"]').exists()).toBe(true);
  });

  it("Enter picks the highlighted match, Arrow keys move, Escape closes without closing the panel", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await typePreset(w, "ol");
    await w.get('[data-testid="preset-select"]').trigger("keydown", { key: "Enter" });
    await flushPromises();
    expect((w.get('[data-testid="base-url"]').element as HTMLInputElement).value).toBe("http://localhost:11434/v1");
    expect(w.find(".preset-combo-list").exists()).toBe(false);
    expect((w.get('[data-testid="preset-select"]').element as HTMLInputElement).value).toContain("Ollama");

    await w.get('[data-testid="preset-select"]').trigger("focus");
    await w.get('[data-testid="preset-select"]').trigger("keydown", { key: "Escape" });
    expect(w.find(".preset-combo-list").exists()).toBe(false);
    expect(w.find(".cloud-model-side-panel").exists()).toBe(true);
  });

  it("choosing Custom after a preset keeps the URL the preset filled", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await pickPreset(w, "deepseek");
    await w.get('[data-testid="preset-select"]').trigger("focus");
    await w.get('[data-testid="preset-option-custom"]').trigger("mousedown");
    await flushPromises();
    expect((w.get('[data-testid="preset-select"]').element as HTMLInputElement).value).toBe("");
    expect((w.get('[data-testid="base-url"]').element as HTMLInputElement).value).toBe("https://api.deepseek.com");
  });

  it("starts empty (nothing to delete before typing); focusing a picked preset empties the box and shows it as the placeholder", async () => {
    const w = await mountPanel();
    await openAdd(w);
    const box = () => w.get('[data-testid="preset-select"]');
    expect((box().element as HTMLInputElement).value).toBe("");
    expect(box().attributes("placeholder")).toContain("Custom");

    await pickPreset(w, "deepseek");
    expect((box().element as HTMLInputElement).value).toContain("DeepSeek");
    await box().trigger("focus");
    expect((box().element as HTMLInputElement).value).toBe("");
    expect(box().attributes("placeholder")).toContain("DeepSeek");
    await box().trigger("blur");
    expect((box().element as HTMLInputElement).value).toContain("DeepSeek");
  });

  it("clicking the box again does not wipe what was typed", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await typePreset(w, "deep");
    await w.get('[data-testid="preset-select"]').trigger("click");
    expect((w.get('[data-testid="preset-select"]').element as HTMLInputElement).value).toBe("deep");
    expect(optionIds(w)).toEqual(["custom", "deepseek"]);
  });

  it("Custom keeps a hand-typed URL", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await w.get('[data-testid="base-url"]').setValue("https://my.gateway/v1");
    expect((w.get('[data-testid="base-url"]').element as HTMLInputElement).value).toBe("https://my.gateway/v1");
  });

  it("edit mode shows no preset picker", async () => {
    const w = await mountPanel();
    await w.findAll(".cloud-model-card")[0]!.findAll(".cloud-model-card-actions button")[0]!.trigger("click");
    await flushPromises();
    expect(w.find('[data-testid="preset-select"]').exists()).toBe(false);
  });
});

describe("Add cloud model: fetch models (same call for preset and custom)", () => {
  it("probes with the typed URL + key, lists models, picking one fills id and backend context", async () => {
    probeResponse = {
      ok: true, status: 200, error: null,
      models: [{ model_id: "m-big", context_length: 1_000_000 }, { model_id: "m-other", context_length: 200_000 }],
    };
    const w = await mountPanel();
    await openAdd(w);
    await pickPreset(w, "deepseek");
    await w.get('[data-testid="api-key"]').setValue("sk-test");
    await w.get('[data-testid="fetch-models"]').trigger("click");
    await flushPromises();

    expect(probeCalls()).toHaveLength(1);
    expect(probeCalls()[0]!.body).toEqual({ base_url: "https://api.deepseek.com", api_key: "sk-test" });
    const rows = w.findAll(".fetched-model-row");
    expect(rows.map((r) => r.text())).toEqual(["m-big", "m-other"]);

    await rows[0]!.trigger("click");
    expect((field(w, "Model ID").element as HTMLInputElement).value).toBe("m-big");
    expect((field(w, "Display Name").element as HTMLInputElement).value).toBe("m-big");
    expect(ctx(w)).toBe(1_000_000);
  });

  it("custom endpoint uses the identical probe request", async () => {
    probeResponse = { ok: true, status: 200, error: null, models: [{ model_id: "x", context_length: 200_000 }] };
    const w = await mountPanel();
    await openAdd(w);
    await w.get('[data-testid="base-url"]').setValue("https://my.gateway/v1");
    await w.get('[data-testid="api-key"]').setValue("k");
    await w.get('[data-testid="fetch-models"]').trigger("click");
    await flushPromises();
    expect(probeCalls()[0]!.body).toEqual({ base_url: "https://my.gateway/v1", api_key: "k" });
  });

  it("does not call the backend without a URL, or without a key when one is required", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await w.get('[data-testid="fetch-models"]').trigger("click");
    expect(w.get('[data-testid="fetch-error"]').text()).toContain("Base URL");
    await w.get('[data-testid="base-url"]').setValue("https://x/v1");
    await w.get('[data-testid="fetch-models"]').trigger("click");
    expect(w.get('[data-testid="fetch-error"]').text()).toContain("API Key");
    expect(probeCalls()).toHaveLength(0);
  });

  it("keyless local preset may fetch without a key (sends null)", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await pickPreset(w, "ollama");
    await w.get('[data-testid="fetch-models"]').trigger("click");
    await flushPromises();
    expect(probeCalls()[0]!.body).toEqual({ base_url: "http://localhost:11434/v1", api_key: null });
  });

  it("shows the error and still allows typing a Model ID when the probe fails", async () => {
    probeResponse = { ok: false, status: 401, error: "HTTP 401", models: [] };
    const w = await mountPanel();
    await openAdd(w);
    await pickPreset(w, "deepseek");
    await w.get('[data-testid="api-key"]').setValue("bad");
    await w.get('[data-testid="fetch-models"]').trigger("click");
    await flushPromises();
    expect(w.get('[data-testid="fetch-error"]').text()).toContain("HTTP 401");
    await field(w, "Model ID").setValue("typed-by-hand");
    expect((field(w, "Model ID").element as HTMLInputElement).value).toBe("typed-by-hand");
  });

  it("a context length the user typed is not overwritten by picking a model", async () => {
    probeResponse = { ok: true, status: 200, error: null, models: [{ model_id: "m", context_length: 1_000_000 }] };
    const w = await mountPanel();
    await openAdd(w);
    await w.get('[data-testid="base-url"]').setValue("https://x/v1");
    await w.get('[data-testid="api-key"]').setValue("k");
    await w.get('[data-testid="fetch-models"]').trigger("click");
    await flushPromises();
    await field(w, "Context Length").setValue("500000");
    await field(w, "Context Length").trigger("input");
    await w.findAll(".fetched-model-row")[0]!.trigger("click");
    expect(ctx(w)).toBe(500_000);
  });
});
