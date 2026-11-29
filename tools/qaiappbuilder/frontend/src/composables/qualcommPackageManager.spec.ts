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

type Opts = {
  keySet?: boolean;
  closePanel?: boolean;
  failSave?: boolean;
  userId?: string;
  failUser?: string;
  /** What the write routes answer; a function sees the request body. */
  prepare?: unknown | ((body: any) => unknown);
  confirm?: unknown | ((body: any) => unknown);
};

function build(opts: Opts = {}) {
  const panels: Record<string, { title: any; component: any }> = {};
  const locale = Vue.ref("zh-CN");
  const api: Record<string, any> = {
    vue: Vue,
    get locale() {
      return locale.value;
    },
    panel: (spec: any) => {
      panels[spec.id ?? "default"] = { title: spec.title, component: spec.component };
    },
    toast: { success: vi.fn(), error: vi.fn() },
    sendPrompt: vi.fn(),
    fetch: vi.fn(async (path: string, init?: { method?: string; body?: any }) => {
      if (path === "status") return { api_key_set: opts.keySet ?? false, user_id: opts.userId ?? "" };
      const answer = (v: unknown) => (typeof v === "function" ? v(init?.body) : v);
      if (path === "write/prepare") return answer(opts.prepare);
      if (path === "write/confirm") return answer(opts.confirm);
      if (path === "write/cancel") return { ok: true, message: "" };
      if (path === "user" && init?.method === "POST") {
        if (opts.failUser) throw new Error(opts.failUser);
        return { user_id: String(init.body.user_id ?? "").trim() };
      }
      if (path === "key" && init?.method === "POST") {
        if (opts.failSave) throw new Error("The API key could not be stored.");
        return { api_key_set: true };
      }
      throw new Error(`unexpected ${path}`);
    }),
  };
  if (opts.closePanel !== false) api.closePanel = vi.fn();
  activate(api);
  return { api, locale, panels };
}

function panel(opts: Opts = {}) {
  const b = build(opts);
  const { title, component } = b.panels.guide!;
  return { api: b.api, locale: b.locale, title, wrapper: mount(component) };
}

function settings(opts: Opts = {}) {
  const b = build(opts);
  return { api: b.api, locale: b.locale, title: b.panels.settings!.title, wrapper: mount(b.panels.settings!.component) };
}

function submit(opts: Opts = {}) {
  const b = build(opts);
  return { api: b.api, locale: b.locale, title: b.panels.submit!.title, wrapper: mount(b.panels.submit!.component) };
}

const examples = (wrapper: any) => wrapper.findAll('[data-testid="qpm-example"]');

describe("Qualcomm Package Manager quick-start panel", () => {
  it("is named Get started in every language", () => {
    const { title } = panel();
    expect(title).toEqual({ en: "Get started", "zh-CN": "快速上手", "zh-TW": "快速上手" });
  });

  it("no longer offers to change QSC from an example: that is the Submit SR dialog", async () => {
    const { wrapper, api } = panel();
    await flushPromises();
    expect(wrapper.text()).not.toContain("确认提交到 QSC");
    expect(wrapper.text()).toContain("提交 SR");
    for (const ex of examples(wrapper)) await ex.trigger("click");
    for (const call of api.sendPrompt.mock.calls) expect(String(call[0])).not.toMatch(/prepare|submit/i);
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
    expect(examples(wrapper).length).toBeGreaterThanOrEqual(5);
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

  it("has no input of its own: it points to Settings and shows whether a key is saved", async () => {
    const none = panel({ keySet: false });
    await flushPromises();
    expect(none.wrapper.find("input").exists()).toBe(false);
    expect(none.wrapper.find('[data-testid="qpm-key-input"]').exists()).toBe(false);
    expect(none.wrapper.get('[data-testid="qpm-go-settings"]').text()).toContain("设置");
    expect(none.wrapper.get('[data-testid="qpm-key-state"]').text()).toContain("还没有保存");
    const set = panel({ keySet: true });
    await flushPromises();
    expect(set.wrapper.get('[data-testid="qpm-key-state"]').text()).toContain("已保存");
    expect(set.wrapper.find("input").exists()).toBe(false);
  });

  it("never saves anything itself", async () => {
    const { wrapper, api } = panel();
    await flushPromises();
    for (const b of wrapper.findAll("button")) await b.trigger("click");
    const writes = api.fetch.mock.calls.filter((c: any[]) => c[1]?.method === "POST");
    expect(writes).toEqual([]);
  });

  it("says the same in English", async () => {
    const { wrapper, locale } = panel({ keySet: false });
    locale.value = "en";
    await flushPromises();
    expect(wrapper.get('[data-testid="qpm-go-settings"]').text()).toContain('"Settings" button');
  });
});

// ---- the Settings dialog -------------------------------------------------------------------------

describe("Qualcomm Package Manager Settings dialog", () => {
  it("is named Settings in every language", () => {
    const { title } = settings();
    expect(title).toEqual({ en: "Settings", "zh-CN": "设置", "zh-TW": "設定" });
  });

  it("shows the saved user ID, and never the key", async () => {
    const { wrapper } = settings({ keySet: true, userId: "jsmith" });
    await flushPromises();
    expect((wrapper.get('[data-testid="qpm-set-user"]').element as HTMLInputElement).value).toBe("jsmith");
    expect((wrapper.get('[data-testid="qpm-set-key"]').element as HTMLInputElement).value).toBe("");
    expect(wrapper.text()).toContain("已保存");
    expect(wrapper.get('[data-testid="qpm-set-key"]').attributes("type")).toBe("password");
  });

  it("saves the key through the route, clears the field and never keeps the key in the page", async () => {
    const { wrapper, api } = settings();
    await flushPromises();
    const input = wrapper.get('[data-testid="qpm-set-key"]');
    const save = wrapper.get('[data-testid="qpm-set-key-save"]');
    expect(save.attributes("disabled")).toBeDefined(); // nothing typed yet
    await input.setValue("  SECRET-KEY-123  ");
    await save.trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("key", { method: "POST", body: { api_key: "SECRET-KEY-123" } });
    expect((input.element as HTMLInputElement).value).toBe("");
    expect(wrapper.html()).not.toContain("SECRET-KEY-123");
    expect(api.toast.success).toHaveBeenCalled();
    expect(wrapper.text()).toContain("已保存");
    expect(api.sendPrompt).not.toHaveBeenCalled(); // the key never goes near the chat
  });

  it("a failed key save is shown and nothing is sent to the chat", async () => {
    const { wrapper, api } = settings({ failSave: true });
    await flushPromises();
    await wrapper.get('[data-testid="qpm-set-key"]').setValue("k");
    await wrapper.get('[data-testid="qpm-set-key-save"]').trigger("click");
    await flushPromises();
    expect(wrapper.get('[data-testid="qpm-set-key-error"]').text()).toContain("could not be stored");
    expect(api.toast.error).toHaveBeenCalled();
    expect(api.sendPrompt).not.toHaveBeenCalled();
  });

  it("saves the user ID and keeps showing it; Save is off until it changes", async () => {
    const { wrapper, api } = settings({ userId: "old" });
    await flushPromises();
    const save = wrapper.get('[data-testid="qpm-set-user-save"]');
    expect(save.attributes("disabled")).toBeDefined(); // unchanged
    await wrapper.get('[data-testid="qpm-set-user"]').setValue("  jsmith  ");
    expect(save.attributes("disabled")).toBeUndefined();
    await save.trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("user", { method: "POST", body: { user_id: "  jsmith  " } });
    expect((wrapper.get('[data-testid="qpm-set-user"]').element as HTMLInputElement).value).toBe("jsmith");
    expect(wrapper.get('[data-testid="qpm-set-user-save"]').attributes("disabled")).toBeDefined();
    expect(api.toast.success).toHaveBeenCalled();
  });

  it("clears the user ID when it is saved empty", async () => {
    const { wrapper, api } = settings({ userId: "jsmith" });
    await flushPromises();
    await wrapper.get('[data-testid="qpm-set-user"]').setValue("");
    await wrapper.get('[data-testid="qpm-set-user-save"]').trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("user", { method: "POST", body: { user_id: "" } });
    expect(api.toast.success).toHaveBeenCalledWith("已清除用户 ID");
  });

  it("a refused user ID is shown and the old one stays", async () => {
    const { wrapper } = settings({ userId: "keep", failUser: "The user ID may only contain letters" });
    await flushPromises();
    await wrapper.get('[data-testid="qpm-set-user"]').setValue("a b");
    await wrapper.get('[data-testid="qpm-set-user-save"]').trigger("click");
    await flushPromises();
    expect(wrapper.get('[data-testid="qpm-set-user-error"]').text()).toContain("only contain letters");
    // still dirty: the user sees it was not saved
    expect(wrapper.get('[data-testid="qpm-set-user-save"]').attributes("disabled")).toBeUndefined();
  });

  it("saving the key does not touch the user ID and the other way round", async () => {
    const { wrapper, api } = settings({ userId: "jsmith" });
    await flushPromises();
    await wrapper.get('[data-testid="qpm-set-key"]').setValue("K");
    await wrapper.get('[data-testid="qpm-set-key-save"]').trigger("click");
    await flushPromises();
    expect(api.fetch.mock.calls.filter((c: any[]) => c[0] === "user")).toEqual([]);
    await wrapper.get('[data-testid="qpm-set-user"]').setValue("other");
    await wrapper.get('[data-testid="qpm-set-user-save"]').trigger("click");
    await flushPromises();
    expect(api.fetch.mock.calls.filter((c: any[]) => c[0] === "key").length).toBe(1);
  });

  it("asks for the e-mail address: label, placeholder and hint", async () => {
    const { wrapper, locale } = settings();
    await flushPromises();
    const label = wrapper.get('label[for="qpm-set-user"]').text();
    expect(label).toContain("邮箱");
    expect(wrapper.get('[data-testid="qpm-set-user"]').attributes("placeholder")).toBe("例如 name@company.com");
    expect(wrapper.get('[data-testid="qpm-set-user-hint"]').text()).toContain("完整邮箱地址");
    locale.value = "en";
    await flushPromises();
    expect(wrapper.get('label[for="qpm-set-user"]').text()).toContain("e-mail address");
    expect(wrapper.get('[data-testid="qpm-set-user"]').attributes("placeholder")).toBe("e.g. name@company.com");
    expect(wrapper.get('[data-testid="qpm-set-user-hint"]').text()).toContain("full e-mail address");
  });

  it.each(["jingweif", "jing wei@x.com", "a@b", "@x.com", "a@@x.com"])(
    "warns, without blocking, when %j does not look like an e-mail",
    async (value) => {
      const { wrapper, api } = settings();
      await flushPromises();
      expect(wrapper.find('[data-testid="qpm-set-user-warn"]').exists()).toBe(false); // empty: no nagging
      await wrapper.get('[data-testid="qpm-set-user"]').setValue(value);
      expect(wrapper.get('[data-testid="qpm-set-user-warn"]').text()).toContain("不是邮箱");
      // only a reminder: the value can still be saved as typed
      const save = wrapper.get('[data-testid="qpm-set-user-save"]');
      expect(save.attributes("disabled")).toBeUndefined();
      await save.trigger("click");
      await flushPromises();
      expect(api.fetch).toHaveBeenCalledWith("user", { method: "POST", body: { user_id: value } });
    },
  );

  it.each(["jingweif@qti.qualcomm.com", "  a.b+c@x.co  ", "name@company.com"])(
    "does not warn for the e-mail %j",
    async (value) => {
      const { wrapper } = settings();
      await flushPromises();
      await wrapper.get('[data-testid="qpm-set-user"]').setValue(value);
      expect(wrapper.find('[data-testid="qpm-set-user-warn"]').exists()).toBe(false);
    },
  );

  it("Get started also says the user ID is the e-mail address", async () => {
    const { wrapper } = panel();
    await flushPromises();
    expect(wrapper.get('[data-testid="qpm-go-settings"]').text()).toContain("邮箱地址");
  });
  it("works in English", async () => {
    const { wrapper, locale } = settings();
    locale.value = "en";
    await flushPromises();
    expect(wrapper.text()).toContain("QSC user ID (your e-mail address, optional)");
    expect(wrapper.text()).toContain("Not saved yet");
  });
});
// ---- the Submit SR dialog ------------------------------------------------------------------------

const READY = {
  ok: true,
  ready: true,
  token: "tok-1",
  operation: "Add CRs to SR 5 (batch 1/1, 2 CR(s))",
  summary: "Target SR 5\nCR 11: a title",
  message: "",
  expires_in: 300,
};
const tid = (id: string) => `[data-testid="${id}"]`;

async function fill(wrapper: any, kind: "add_cr" | "create_sr" = "add_cr") {
  if (kind === "add_cr") await wrapper.get(tid("qpm-sr-sr_id")).setValue("5");
  else await wrapper.get(tid("qpm-sr-sp")).setValue("SP.1");
  await wrapper.get(tid("qpm-sr-cr_ids")).setValue("11, 22");
  await wrapper.get(tid("qpm-sr-base_build")).setValue("BASE.1");
}

describe("Qualcomm Package Manager Submit SR dialog", () => {
  it("is named Submit SR and has two tabs", async () => {
    const { wrapper, title } = submit();
    await flushPromises();
    expect(title).toEqual({ en: "Submit SR", "zh-CN": "提交 SR", "zh-TW": "提交 SR" });
    expect(wrapper.get(tid("qpm-tab-add_cr")).text()).toBe("添加 CR 到已有 SR");
    expect(wrapper.get(tid("qpm-tab-create_sr")).text()).toBe("创建新 SR");
    expect(wrapper.find(tid("qpm-sr-sr_id")).exists()).toBe(true);
    expect(wrapper.find(tid("qpm-sr-sp")).exists()).toBe(false);
  });

  it("the other tab asks for the product instead of the SR number", async () => {
    const { wrapper } = submit();
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    expect(wrapper.find(tid("qpm-sr-sp")).exists()).toBe(true);
    expect(wrapper.find(tid("qpm-sr-sr_id")).exists()).toBe(false);
    expect(wrapper.find(tid("qpm-sr-comments")).exists()).toBe(true);
  });

  it("warns when no API key is saved, and not when one is", async () => {
    const none = submit({ keySet: false });
    await flushPromises();
    expect(none.wrapper.find(tid("qpm-sr-nokey")).exists()).toBe(true);
    const set = submit({ keySet: true });
    await flushPromises();
    expect(set.wrapper.find(tid("qpm-sr-nokey")).exists()).toBe(false);
  });
  it("Check sends the form, shows the summary and only then offers Confirm; nothing is confirmed yet", async () => {
    const { wrapper, api } = submit({ prepare: READY });
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false); // nothing checked yet
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("write/prepare", {
      method: "POST",
      body: { kind: "add_cr", base_build: "BASE.1", cr_ids: "11, 22", sr_id: "5" },
    });
    expect(wrapper.get(tid("qpm-sr-summary")).text()).toContain("CR 11: a title");
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(true);
    expect(api.fetch.mock.calls.some((c: any[]) => c[0] === "write/confirm")).toBe(false);
    expect(api.sendPrompt).not.toHaveBeenCalled(); // the assistant is not involved
  });

  it("Confirm sends only the token of the check, once, and shows QSC's answer", async () => {
    const { wrapper, api } = submit({
      prepare: READY,
      confirm: { ok: true, message: "[verified] 2 CR(s) are in SR 5" },
    });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-sr-confirm")).trigger("click");
    await flushPromises();
    const confirms = api.fetch.mock.calls.filter((c: any[]) => c[0] === "write/confirm");
    expect(confirms).toEqual([["write/confirm", { method: "POST", body: { token: "tok-1" } }]]);
    expect(wrapper.get(tid("qpm-sr-result")).text()).toContain("[verified] 2 CR(s) are in SR 5");
    expect(api.toast.success).toHaveBeenCalled();
    // the token is spent: no Confirm button is left to click a second time
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    expect(api.sendPrompt).not.toHaveBeenCalled();
  });

  it("a failed submit is shown as a failure and cannot be confirmed again", async () => {
    const { wrapper, api } = submit({
      prepare: READY,
      confirm: { ok: false, message: "[!] accepted but not visible yet; do not resubmit" },
    });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-sr-confirm")).trigger("click");
    await flushPromises();
    const box = wrapper.get(tid("qpm-sr-result"));
    expect(box.attributes("role")).toBe("alert");
    expect(box.text()).toContain("do not resubmit");
    expect(api.toast.error).toHaveBeenCalled();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });

  it("Cancel drops the check on the server and hides Confirm", async () => {
    const { wrapper, api } = submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-sr-cancel")).trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("write/cancel", { method: "POST", body: { token: "tok-1" } });
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    expect(wrapper.find(tid("qpm-sr-check")).exists()).toBe(true);
  });

  it("editing a field after the check withdraws it, so what is confirmed is what was checked", async () => {
    const { wrapper, api } = submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(true);
    await wrapper.get(tid("qpm-sr-cr_ids")).setValue("11, 22, 33");
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    expect(api.fetch).toHaveBeenCalledWith("write/cancel", { method: "POST", body: { token: "tok-1" } });
  });

  it("switching tabs withdraws the check too", async () => {
    const { wrapper } = submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });

  it("a check that finds nothing to do shows why and offers no Confirm", async () => {
    const { wrapper } = submit({
      prepare: { ok: true, ready: false, token: "", message: "Every CR is already Fixed in the baseline; nothing to add" },
    });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(wrapper.get(tid("qpm-sr-result")).text()).toContain("nothing to add");
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });

  it("a refused check shows the reason and offers no Confirm", async () => {
    const { wrapper } = submit({
      prepare: { ok: false, ready: false, token: "", message: "ERROR: The CR inclusion check did not give a clear Not Fixed" },
    });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(wrapper.get(tid("qpm-sr-error")).text()).toContain("clear Not Fixed");
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });

  it("a server-side validation error is shown in the dialog", async () => {
    const { wrapper } = submit({
      prepare: () => {
        throw new Error("'abc' is not a CR number.");
      },
    });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(wrapper.get(tid("qpm-sr-error")).text()).toContain("not a CR number");
  });

  it("the create tab sends the product, family and comments", async () => {
    const { wrapper, api } = submit({ prepare: { ...READY, operation: "Create a Standard Request" } });
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    await fill(wrapper, "create_sr");
    await wrapper.get(tid("qpm-sr-comments")).setValue("please");
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(api.fetch).toHaveBeenCalledWith("write/prepare", {
      method: "POST",
      body: { kind: "create_sr", base_build: "BASE.1", cr_ids: "11, 22", sp: "SP.1", family: "", comments: "please" },
    });
  });

  it("works in English", async () => {
    const { wrapper, locale } = submit();
    locale.value = "en";
    await flushPromises();
    expect(wrapper.get(tid("qpm-tab-add_cr")).text()).toBe("Add CRs to an SR");
    expect(wrapper.get(tid("qpm-sr-check")).text()).toBe("Check");
  });
});

// jsdom has no layout, so the real width is checked in a browser; this guards what causes the bug:
// a root wider than the dialog (a min-width in px/vw) makes the dialog scroll sideways and cuts it off.
describe("Qualcomm Package Manager dialogs fit the dialog they are shown in", () => {
  it.each([
    ["guide", () => panel().wrapper],
    ["submit", () => submit().wrapper],
  ])("the %s panel never asks for a width of its own", async (_name, make) => {
    const wrapper = make();
    await flushPromises();
    const root = wrapper.element as HTMLElement;
    expect(root.style.minWidth).toMatch(/^0(px)?$/); // it may shrink; the dialog decides the width
    expect(root.style.maxWidth).toBe("100%");
    expect(root.style.overflowWrap).toBe("anywhere"); // a long URL wraps instead of widening it
    const all = [root, ...root.querySelectorAll<HTMLElement>("*")];
    // no element may demand a minimum width (a small fixed badge may have a width, but it
    // cannot widen the dialog)
    for (const el of all) {
      expect(el.style.minWidth, el.outerHTML.slice(0, 60)).not.toMatch(/\d(px|vw|rem|em)$/);
    }
    expect(root.style.width).toBe(""); // the root has no width of its own either
  });
});

describe("Qualcomm Package Manager Submit SR keeps one size on both tabs", () => {
  // jsdom has no layout. The real heights were measured in a browser (603 px on both tabs; the
  // old code gave 393 and 579). What can be guarded here is the cause: both tabs' forms are laid
  // out in the same grid cell, and the one that is not open is hidden, not removed.
  it("lays both forms out in one grid cell and only shows the open one", async () => {
    const { wrapper } = submit();
    await flushPromises();
    const add = wrapper.get(tid("qpm-form-add_cr"));
    const create = wrapper.get(tid("qpm-form-create_sr"));
    expect(add.element.parentElement).toBe(create.element.parentElement);
    expect((add.element.parentElement as HTMLElement).style.display).toBe("grid");
    for (const f of [add, create]) expect((f.element as HTMLElement).style.gridArea).toBe("1 / 1");
    expect((add.element as HTMLElement).style.visibility).toBe("visible");
    expect((create.element as HTMLElement).style.visibility).toBe("hidden");
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    expect((add.element as HTMLElement).style.visibility).toBe("hidden");
    expect((create.element as HTMLElement).style.visibility).toBe("visible");
  });

  it("the form that is not shown cannot be typed into or tabbed to, and has no test id twice", async () => {
    const { wrapper } = submit();
    await flushPromises();
    const hidden = wrapper.get(tid("qpm-form-create_sr"));
    for (const el of hidden.findAll("input, textarea")) {
      expect(el.attributes("disabled")).toBeDefined();
      expect(el.attributes("tabindex")).toBe("-1");
      expect(el.attributes("data-testid")).toBeUndefined();
    }
    expect(hidden.attributes("aria-hidden")).toBe("true");
    // one field per name on screen: a test (or a user) never finds two of the same
    expect(wrapper.findAll(tid("qpm-sr-cr_ids")).length).toBe(1);
    expect(wrapper.findAll(tid("qpm-sr-base_build")).length).toBe(1);
  });

  it("what is typed on one tab is kept when the other tab is looked at, but the check is withdrawn", async () => {
    const { wrapper } = submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    await wrapper.get(tid("qpm-tab-add_cr")).trigger("click");
    expect((wrapper.get(tid("qpm-sr-cr_ids")).element as HTMLTextAreaElement).value).toBe("11, 22");
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });
});

describe("Qualcomm Package Manager Submit SR keeps Check / Confirm in reach", () => {
  // jsdom has no layout. In a browser (Edge) the buttons were visible without scrolling in 1000x900,
  // 420x640 and 600x520 windows, also after a 30-line summary appeared; without the sticky bar they
  // were not. Here the cause is guarded: the action row is sticky at the bottom of the dialog.
  it("the action row is sticky at the bottom, and holds Check, then Cancel and Confirm", async () => {
    const { wrapper } = submit({ prepare: READY });
    await flushPromises();
    const bar = wrapper.get(tid("qpm-sr-actions"));
    const style = (bar.element as HTMLElement).style;
    expect(style.position).toBe("sticky");
    // (jsdom drops the calc() offset, so `bottom` is only checked in the browser run)
    expect(bar.find(tid("qpm-sr-check")).exists()).toBe(true);
    expect(bar.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    const after = wrapper.get(tid("qpm-sr-actions"));
    expect(after.find(tid("qpm-sr-confirm")).exists()).toBe(true);
    expect(after.find(tid("qpm-sr-cancel")).exists()).toBe(true);
    expect((after.element as HTMLElement).style.position).toBe("sticky");
  });

  it("the Create tab shows product and family side by side", async () => {
    const { wrapper } = submit();
    await flushPromises();
    const sp = wrapper.get(tid("qpm-form-create_sr")).find("input");
    const row = sp.element.closest("label")!.parentElement as HTMLElement;
    expect(row.style.display).toBe("flex");
    expect(row.querySelectorAll("input").length).toBe(2); // product + family
  });
});