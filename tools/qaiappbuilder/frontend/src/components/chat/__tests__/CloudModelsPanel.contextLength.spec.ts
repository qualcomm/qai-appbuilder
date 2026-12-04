// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * "Add cloud model" prefills Context Length from the model id (200K when the
 * id is not recognised) until the user types a value; editing a saved model
 * never rewrites its value.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { createPinia, setActivePinia } from "pinia";

import { DEFAULT_CONTEXT_LENGTH, guessContextLength } from "@/utils/modelContextGuess";

const PROVIDERS = {
  providers: [
    {
      provider_id: "acme",
      config: {
        base_url: "https://acme.example/v1",
        models: [
          { model_id: "acme::my-gpt-4o", name: "Saved GPT", context_length: 64_000 },
          { model_id: "acme::no-length", name: "No Length" },
        ],
      },
    },
  ],
};

vi.mock("@/api", () => ({
  apiJson: vi.fn(async (method: string, path: string) => {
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

describe("guessContextLength", () => {
  it.each([
    ["anthropic::claude-5-5-opus", 200_000],
    ["claude-sonnet-4-5", 200_000],
    ["gpt-4o-mini", 128_000],
    ["openai::gpt-5.1", 1_000_000],
    ["gemini-2.5-pro", 1_000_000],
    ["Qwen3-235B", 32_768],
    ["deepseek-v3", 65_536],
  ])("%s -> %d", (id, want) => {
    expect(guessContextLength(id)).toBe(want);
  });

  it("returns null for an unknown or empty id", () => {
    expect(guessContextLength("my-private-model")).toBeNull();
    expect(guessContextLength("")).toBeNull();
    expect(guessContextLength(undefined)).toBeNull();
  });
});

const mounted: VueWrapper[] = [];

async function mountPanel(): Promise<VueWrapper> {
  const i18n = createI18n<false>({ legacy: false, locale: "en", fallbackLocale: "en", missingWarn: false, fallbackWarn: false, messages: { en } });
  const w = mount(CloudModelsPanel, { global: { plugins: [i18n] }, attachTo: document.body });
  mounted.push(w);
  await flushPromises();
  return w;
}

function field(w: VueWrapper, label: string) {
  const f = w.findAll(".config-field").find((el) => el.find(".config-label").text().startsWith(label));
  expect(f, `field ${label}`).toBeTruthy();
  return f!.get("input");
}

const contextValue = (w: VueWrapper) => Number((field(w, "Context Length").element as HTMLInputElement).value);

async function openAdd(w: VueWrapper): Promise<void> {
  await w.get(".cloud-models-toolbar button").trigger("click");
  await flushPromises();
}

async function cardAction(w: VueWrapper, modelName: string, index: number): Promise<void> {
  const card = w.findAll(".cloud-model-card").find((c) => c.text().includes(modelName));
  expect(card, `card for ${modelName}`).toBeTruthy();
  await card!.findAll(".cloud-model-card-actions button")[index]!.trigger("click");
  await flushPromises();
}

beforeEach(() => setActivePinia(createPinia()));
afterEach(() => {
  while (mounted.length > 0) mounted.pop()?.unmount();
  document.body.innerHTML = "";
});

describe("Add cloud model: context length", () => {
  it("defaults to 200K and follows the model id", async () => {
    const w = await mountPanel();
    await openAdd(w);
    expect(contextValue(w)).toBe(DEFAULT_CONTEXT_LENGTH);
    await field(w, "Model ID").setValue("gpt-4.1");
    expect(contextValue(w)).toBe(1_000_000);
    await field(w, "Model ID").setValue("private-model");
    expect(contextValue(w)).toBe(DEFAULT_CONTEXT_LENGTH);
  });

  it("prefers the API model id when one is given", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await field(w, "Model ID").setValue("my-alias");
    await field(w, "API Model ID").setValue("gpt-4o");
    expect(contextValue(w)).toBe(128_000);
  });

  it("keeps a value the user typed", async () => {
    const w = await mountPanel();
    await openAdd(w);
    await field(w, "Context Length").setValue("500000");
    await field(w, "Model ID").setValue("gpt-4o");
    expect(contextValue(w)).toBe(500_000);
    // A fresh Add starts guessing again.
    await openAdd(w);
    await field(w, "Model ID").setValue("gpt-4o");
    expect(contextValue(w)).toBe(128_000);
  });

  it("edit mode never rewrites a saved value", async () => {
    const w = await mountPanel();
    await cardAction(w, "Saved GPT", 0);
    expect(contextValue(w)).toBe(64_000);
    await field(w, "API Model ID").setValue("gpt-5");
    expect(contextValue(w)).toBe(64_000);
  });

  it("clone keeps the source's value, or guesses when it had none", async () => {
    const w = await mountPanel();
    await cardAction(w, "Saved GPT", 1);
    await field(w, "Model ID").setValue("gpt-5");
    expect(contextValue(w)).toBe(64_000);
    await cardAction(w, "No Length", 1);
    await field(w, "Model ID").setValue("gpt-5");
    expect(contextValue(w)).toBe(1_000_000);
  });
});
