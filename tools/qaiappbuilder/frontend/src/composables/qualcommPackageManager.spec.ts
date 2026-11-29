// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import * as Vue from "vue";
import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

const source = readFileSync(
  resolve(process.cwd(), "../factory/extensions/qualcomm-package-manager/web/index.js"),
  "utf8",
);
// A standalone route-A module has no imports; execute it with the host API.
const activate = new Function(
  `${source.replace("export function activate", "function activate")}; return activate;`,
)();

function panel(opts: { keySet?: boolean; closePanel?: boolean; failSave?: boolean } = {}) {
  let component: any;
  let title: any;
  const locale = Vue.ref("zh-CN");
  const api: Record<string, any> = {
    vue: Vue,
    get locale() {
      return locale.value;
    },
    panel: (spec: any) => {
      component = spec.component;
      title = spec.title;
    },
    toast: { success: vi.fn(), error: vi.fn() },
    sendPrompt: vi.fn(),
    fetch: vi.fn(async (path: string, init?: { method?: string; body?: unknown }) => {
      if (path === "status") return { api_key_set: opts.keySet ?? false };
      if (path === "key" && init?.method === "POST") {
        if (opts.failSave) throw new Error("The API key could not be stored.");
        return { api_key_set: true };
      }
      throw new Error(`unexpected ${path}`);
    }),
  };
  if (opts.closePanel !== false) api.closePanel = vi.fn();
  activate(api);
  return { api, locale, title, wrapper: mount(component) };
}

const examples = (wrapper: any) => wrapper.findAll('[data-testid="qpm-example"]');

describe("Qualcomm Package Manager quick-start panel", () => {
  it("is named Get started in every language", () => {
    const { title } = panel();
    expect(title).toEqual({ en: "Get started", "zh-CN": "快速上手", "zh-TW": "快速上手" });
  });

  it("shows the flow, the official key steps and the examples without calling any model", async () => {
    const { wrapper, api } = panel();
    await flushPromises();
    const text = wrapper.text();
    expect(wrapper.find('[data-testid="qpm-flow"]').exists()).toBe(true);
    for (const needle of ["Settings", "API Keys", "Generate", "6 个月"]) {
      expect(text).toContain(needle);
    }
    expect(wrapper.find('a[href^="https://api-docs.qualcomm.com/"]').exists()).toBe(true);
    expect(examples(wrapper).length).toBeGreaterThanOrEqual(6);
    expect(api.sendPrompt).not.toHaveBeenCalled();
  });

  it("links Qualcomm Software Center and the official steps, to open outside the app", async () => {
    const { wrapper } = panel();
    await flushPromises();
    const links = wrapper.findAll("a");
    const byHref = Object.fromEntries(links.map((a: any) => [a.attributes("href"), a]));
    expect(Object.keys(byHref).sort()).toEqual([
      "https://api-docs.qualcomm.com/qualcomm-software-center/getting-started",
      "https://softwarecenter.qualcomm.com/",
    ]);
    expect(byHref["https://softwarecenter.qualcomm.com/"].text()).toBe("Qualcomm Software Center");
    for (const a of links) {
      // a new window, never the app's own page; no opener handle for the site
      expect(a.attributes("target")).toBe("_blank");
      expect(a.attributes("rel")).toContain("noopener");
      expect(a.attributes("rel")).toContain("noreferrer");
      expect(a.attributes("href")).toMatch(/^https:\/\//);
    }
  });

  it("clicking an example sends its prompt and closes the dialog", async () => {
    const { wrapper, api } = panel();
    await flushPromises();
    await examples(wrapper)[0].trigger("click");
    expect(api.sendPrompt).toHaveBeenCalledTimes(1);
    expect(String(api.sendPrompt.mock.calls[0][0]).length).toBeGreaterThan(10);
    expect(api.closePanel).toHaveBeenCalledTimes(1);
  });

  it("still sends the prompt on a host without closePanel", async () => {
    const { wrapper, api } = panel({ closePanel: false });
    await flushPromises();
    await examples(wrapper)[0].trigger("click");
    expect(api.sendPrompt).toHaveBeenCalledTimes(1);
  });

  it("sends the example in English when the UI is English", async () => {
    const { wrapper, api, locale } = panel();
    locale.value = "en";
    await flushPromises();
    await examples(wrapper)[0].trigger("click");
    expect(String(api.sendPrompt.mock.calls[0][0])).toMatch(/^I want /);
  });

  it("says whether a key is saved", async () => {
    const none = panel({ keySet: false });
    await flushPromises();
    expect(none.wrapper.text()).toContain("尚未设置");
    const set = panel({ keySet: true });
    await flushPromises();
    expect(set.wrapper.text()).toContain("已设置");
  });

  it("saves the key through the route, clears the field and never keeps the key in the page", async () => {
    const { wrapper, api } = panel();
    await flushPromises();
    const input = wrapper.get('[data-testid="qpm-key-input"]');
    expect(input.attributes("type")).toBe("password");
    const save = wrapper.get('[data-testid="qpm-key-save"]');
    expect(save.attributes("disabled")).toBeDefined(); // nothing typed yet
    await input.setValue("  SECRET-KEY-123  ");
    await save.trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("key", {
      method: "POST",
      body: { api_key: "SECRET-KEY-123" },
    });
    expect((input.element as HTMLInputElement).value).toBe("");
    expect(wrapper.text()).not.toContain("SECRET-KEY-123");
    expect(wrapper.html()).not.toContain("SECRET-KEY-123");
    expect(api.toast.success).toHaveBeenCalled();
    expect(wrapper.text()).toContain("已设置");
    expect(api.sendPrompt).not.toHaveBeenCalled(); // the key never goes near the chat
  });

  it("shows an error and keeps the dialog open when saving fails", async () => {
    const { wrapper, api } = panel({ failSave: true });
    await flushPromises();
    await wrapper.get('[data-testid="qpm-key-input"]').setValue("k");
    await wrapper.get('[data-testid="qpm-key-save"]').trigger("click");
    await flushPromises();
    expect(wrapper.get('[role="alert"]').text()).toContain("could not be stored");
    expect(api.toast.error).toHaveBeenCalled();
    expect(api.closePanel).not.toHaveBeenCalled();
    expect(api.sendPrompt).not.toHaveBeenCalled();
  });
});
