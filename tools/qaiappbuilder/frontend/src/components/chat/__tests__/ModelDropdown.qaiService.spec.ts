// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * ModelDropdown — the QAI-SERVICE group starts expanded (every model, Route 1 first), a double-click on its
 * label collapses it to Route 1 alone (and back), the label shows a "double-click to expand / collapse" hint for
 * the current state, and the choice survives a remount. Other provider groups are never clamped.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { createPinia, setActivePinia } from "pinia";
import { ref } from "vue";

const CLOUD = [
  { model_id: "qai-service::route-1", name: "Route 1", provider: "qai-service" },
  { model_id: "qai-service::model-a", name: "Model A", provider: "qai-service" },
  { model_id: "qai-service::model-b", name: "Model B", provider: "qai-service" },
  { model_id: "other::x", name: "Other X", provider: "other" },
];

vi.mock("@/api", () => ({
  apiJson: vi.fn(async (_method: string, path: string) => {
    if (path === "/api/model-catalog/cloud-models") return { models: CLOUD };
    if (path === "/api/model-catalog/providers") return { providers: [] };
    return {};
  }),
}));

vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));

vi.mock("@/composables/useModelSelector", () => ({
  useModelSelector: () => ({
    models: ref([]),
    loading: ref(false),
    fetchModels: vi.fn(async () => undefined),
    getModelLabel: (m: { name?: string }) => m.name ?? "",
    getModelId: (m: { id?: string }) => m.id ?? "",
  }),
}));

vi.mock("@/stores/serviceRuntime", () => ({
  useServiceRuntimeStore: () => ({
    lifecycle: "idle",
    activeModel: null,
    acquire: vi.fn(),
    release: vi.fn(),
  }),
}));

vi.mock("@/stores/cloudModelPermissions", () => ({
  useCloudModelPermissionsStore: () => ({ getStatus: () => "allowed" }),
}));

import en from "@/locales/en";
import ModelDropdown from "@/components/chat/ModelDropdown.vue";

const STORAGE_KEY = "qai.chat.qaiServiceModelsCollapsed";
const mounted: VueWrapper[] = [];

async function mountDropdown(): Promise<VueWrapper> {
  const i18n = createI18n<false>({
    legacy: false,
    locale: "en",
    fallbackLocale: "en",
    missingWarn: false,
    fallbackWarn: false,
    messages: { en },
  });
  const wrapper = mount(ModelDropdown, {
    props: { selectedModelId: null },
    global: { plugins: [i18n] },
    attachTo: document.body,
  });
  mounted.push(wrapper);
  await flushPromises();
  return wrapper;
}

function names(wrapper: VueWrapper): string[] {
  return wrapper.findAll(".model-item-name").map((n) => n.text());
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
});

afterEach(() => {
  while (mounted.length > 0) mounted.pop()?.unmount();
  document.body.innerHTML = "";
});

describe("QAI-SERVICE group", () => {
  it("starts expanded with every model and a 'collapse' hint", async () => {
    const w = await mountDropdown();
    const shown = names(w);
    expect(shown.some((n) => n.includes("Route 1"))).toBe(true);
    expect(shown.some((n) => n.includes("Model A"))).toBe(true);
    expect(shown.some((n) => n.includes("Model B"))).toBe(true);
    expect(w.get('[data-testid="qai-service-group-hint"]').text()).toBe("Double-click to collapse");
  });

  it("double-click collapses to Route 1 alone, persists, and expands again", async () => {
    const w = await mountDropdown();
    await w.get('[data-testid="qai-service-group-label"]').trigger("dblclick");
    let shown = names(w);
    expect(shown.some((n) => n.includes("Route 1"))).toBe(true);
    expect(shown.some((n) => n.includes("Model A") || n.includes("Model B"))).toBe(false);
    expect(shown.some((n) => n.includes("Other X"))).toBe(true); // other providers are not clamped
    expect(w.get('[data-testid="qai-service-group-hint"]').text()).toBe("Double-click to expand");
    expect(localStorage.getItem(STORAGE_KEY)).toBe("1");

    w.unmount();
    mounted.pop();
    const again = await mountDropdown();
    shown = names(again);
    expect(shown.some((n) => n.includes("Model A"))).toBe(false); // the collapsed choice survives a remount

    await again.get('[data-testid="qai-service-group-label"]').trigger("dblclick");
    expect(names(again).some((n) => n.includes("Model A"))).toBe(true);
    expect(localStorage.getItem(STORAGE_KEY)).toBe("0");
  });

  it("ignores the old collapsed-by-default key: everyone starts expanded once", async () => {
    localStorage.setItem("qai.chat.qaiServiceModelsRevealed", "0");
    const w = await mountDropdown();
    expect(names(w).some((n) => n.includes("Model A"))).toBe(true);
  });

  it("only the QAI-SERVICE label carries the hint", async () => {
    const w = await mountDropdown();
    expect(w.findAll('[data-testid="qai-service-group-hint"]')).toHaveLength(1);
  });
});
