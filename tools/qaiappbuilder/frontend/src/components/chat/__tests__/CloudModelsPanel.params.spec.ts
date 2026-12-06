// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * CloudModelsPanel "Supported Parameters": only max_tokens is shown (temperature / top_p / thought_signature
 * are hidden, their stored values round-trip unchanged); a "thinking" toggle appears for switchable Qwen
 * models only, defaults on, and switching it off saves ``params.thinking.enabled: false``.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { createPinia, setActivePinia } from "pinia";

const PROVIDERS = {
  providers: [
    {
      provider_id: "qai-service",
      config: {
        base_url: "https://broker.example/v1",
        models: [
          { model_id: "qai-service::qwen3.7-max", name: "Qwen3.7 Max", params: { temperature: { supported: false } } },
          { model_id: "qai-service::deepseek-v3", name: "DeepSeek V3" },
          { model_id: "qai-service::qwq-32b", name: "QwQ 32B" },
          { model_id: "qai-service::pinned-body", name: "Pinned Body", params: { extra_body: { reasoning_effort: "none" } } },
        ],
      },
    },
  ],
};

const calls: Array<{ method: string; path: string; body?: unknown }> = [];

vi.mock("@/api", () => ({
  apiJson: vi.fn(async (method: string, path: string, body?: unknown) => {
    calls.push({ method, path, body });
    if (method === "GET" && path === "/api/model-catalog/providers") return JSON.parse(JSON.stringify(PROVIDERS));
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

async function openEditor(modelName: string): Promise<VueWrapper> {
  const i18n = createI18n<false>({ legacy: false, locale: "en", fallbackLocale: "en", missingWarn: false, fallbackWarn: false, messages: { en } });
  const w = mount(CloudModelsPanel, { global: { plugins: [i18n] }, attachTo: document.body });
  mounted.push(w);
  await flushPromises();
  const card = w.findAll(".cloud-model-card").find((c) => c.text().includes(modelName));
  expect(card, `card for ${modelName}`).toBeTruthy();
  await card!.get('button[title="Edit"]').trigger("click");
  await flushPromises();
  return w;
}

function paramNames(w: VueWrapper): string[] {
  return w.findAll(".cloud-model-param-name").map((n) => n.text().split(/\s+/)[0] ?? "");
}

beforeEach(() => {
  setActivePinia(createPinia());
  calls.length = 0;
});

afterEach(() => {
  while (mounted.length > 0) mounted.pop()?.unmount();
  document.body.innerHTML = "";
});

describe("Supported Parameters", () => {
  it("shows only max_tokens and thinking for a Qwen model; thinking defaults on", async () => {
    const w = await openEditor("Qwen3.7 Max");
    expect(paramNames(w)).toEqual(["max_tokens", "thinking"]);
    const toggle = w.get('[data-testid="cloud-model-param-thinking"] input');
    expect((toggle.element as HTMLInputElement).checked).toBe(true);
  });

  it("hides thinking for non-Qwen and thinking-only models", async () => {
    expect(paramNames(await openEditor("DeepSeek V3"))).toEqual(["max_tokens"]);
    expect(paramNames(await openEditor("QwQ 32B"))).toEqual(["max_tokens"]);
  });

  it("has no extra-request-params input, and a stored params.extra_body survives an edit untouched", async () => {
    const w = await openEditor("Pinned Body");
    expect(w.find('[data-testid="cloud-model-param-extra-body"]').exists()).toBe(false);
    await w.get(".cloud-model-side-panel-footer .btn-primary").trigger("click");
    await flushPromises();
    const put = calls.find((c) => c.method === "PUT")!;
    type Body = { config: { models: Array<{ model_id: string; params?: Record<string, unknown> }> } };
    const m = (put.body as Body).config.models.find((x) => x.model_id === "qai-service::pinned-body")!;
    expect(m.params).toEqual({ extra_body: { reasoning_effort: "none" } });
  });

  it("saving with thinking off stores params.thinking.enabled=false and keeps hidden values", async () => {
    const w = await openEditor("Qwen3.7 Max");
    await w.get('[data-testid="cloud-model-param-thinking"] input').setValue(false);
    await w.get(".cloud-model-side-panel-footer .btn-primary").trigger("click");
    await flushPromises();
    const put = calls.find((c) => c.method === "PUT");
    expect(put).toBeTruthy();
    const models = (put!.body as { config: { models: Array<{ model_id: string; params?: Record<string, unknown> }> } }).config.models;
    const qwen = models.find((m) => m.model_id === "qai-service::qwen3.7-max")!;
    expect(qwen.params).toEqual({ temperature: { supported: false }, thinking: { enabled: false } });
  });
});
