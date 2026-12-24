// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import * as Vue from "vue";
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

const source = readFileSync(
  resolve(process.cwd(), "../factory/extensions/qualcomm-package-manager/frontend/index.js"),
  "utf8",
);
// The module has no imports; execute it with a stand-in host.
const activate = new Function(
  `${source
    .replace("export function activate", "function activate")
    .replace("export default { id: EXT, activate };", "")}; return activate;`,
)();

type Opts = {
  keySet?: boolean;
  userId?: string;
  host?: string;
  /** What the routes answer; a function sees the request body. */
  prepare?: unknown | ((body: any) => unknown);
  confirm?: unknown | ((body: any) => unknown);
  form?: unknown;
  status?: () => unknown;
};

const ROUTES = "/api/ext/qualcomm-package-manager/";
const CONFIG = "/api/extensions/qualcomm-package-manager/config";

function build(opts: Opts = {}) {
  const overlays: Record<string, any> = {};
  let toolbar: any = null;
  const locale = Vue.ref("zh-CN");
  const sent = vi.fn();
  const toast = { success: vi.fn(), error: vi.fn() };
  const calls: { path: string; method: string; body: any }[] = [];
  const stored: Record<string, unknown> = { timeout: 60, qsc_user_id: opts.userId ?? "" };
  const host: Record<string, any> = {
    name: "qualcomm-package-manager",
    host_name: opts.host ?? "x_appbuilder",
    vue: Vue,
    i18n: { locale, merge: vi.fn(), t: (key: string) => key },
    composer: { submit: sent },
    components: { useToast: () => toast },
    overlays: {
      register: (spec: any) => {
        overlays[spec.id.split(":")[1]] = spec;
      },
      open: vi.fn(),
    },
    modes: {
      register: (spec: any) => {
        toolbar = spec.toolbar.classic;
      },
    },
    http: {
      json: vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
        const body = init?.body ? JSON.parse(init.body) : undefined;
        const method = init?.method ?? "GET";
        calls.push({ path: url === CONFIG ? "config" : url.replace(ROUTES, ""), method, body });
        if (url === CONFIG) {
          if (method === "PUT") for (const [key, value] of Object.entries(body.values)) stored[key] = value;
          return { values: { ...stored }, secrets_set: {} };
        }
        const path = url.replace(ROUTES, "");
        const answer = (v: unknown) => (typeof v === "function" ? (v as any)(body) : v);
        if (path === "status") {
          return opts.status ? opts.status() : { api_key_set: opts.keySet ?? false, user_id: opts.userId ?? "" };
        }
        if (path === "write/prepare") return answer(opts.prepare);
        if (path === "write/confirm") return answer(opts.confirm);
        if (path === "write/cancel") return { ok: true, message: "" };
        if (path === "test") return { ok: true, message: "Connected" };
        if (path === "forms-latest" || path.startsWith("forms/")) return { form: opts.form ?? null };
        throw new Error(`unexpected ${path}`);
      }),
    },
  };
  activate(host);
  return { host, toast, locale, sent, calls, overlays, toolbar: () => toolbar };
}

const mounted: { unmount: () => void }[] = [];
afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount();
  document.body.innerHTML = "";
});

const byId = (id: string) => document.body.querySelector<HTMLElement>(`[data-testid="${id}"]`);

/** Press the toolbar button of one window and mount that window, as the app does. */
async function openWindow(b: ReturnType<typeof build>, id: string) {
  const props = { tab: {}, shell: "classic", exitable: true, exit: vi.fn(), fillPrompt: vi.fn() };
  const bar = mount(b.toolbar(), { props });
  const onClose = vi.fn();
  const win = mount(b.overlays[id].component, { props: { open: false, onClose }, attachTo: document.body });
  mounted.push(bar, win);
  await bar.get(`[data-testid="qpm-open-${id}"]`).trigger("click");
  await win.setProps({ open: true });
  await flushPromises();
  return { bar, win, onClose };
}

/** The content of one window, without the frame around it. */
async function content(b: ReturnType<typeof build>, id: string) {
  const { win } = await openWindow(b, id);
  const panel = win.findComponent({ name: { guide: "QpmQuickStart", submit: "QpmSubmitSr", settings: "QpmSettings" }[id]! });
  return panel as any;
}

async function view(id: string, opts: Opts) {
  const b = build(opts);
  const wrapper = await content(b, id);
  const title = () => byId(`qpm-window-${id}`)!.getAttribute("aria-label");
  return { ...b, b, wrapper, title };
}
const panel = (opts: Opts = {}) => view("guide", opts);
const settings = (opts: Opts = {}) => view("settings", opts);
const submit = (opts: Opts = {}) => view("submit", opts);

const examples = (wrapper: any) => wrapper.findAll('[data-testid="qpm-example"]');

describe("Qualcomm Package Manager quick-start panel", () => {
  it("is named Get started in every language", async () => {
    const { title, locale } = await panel();
    expect(title()).toBe("快速上手");
    locale.value = "en";
    await flushPromises();
    expect(title()).toBe("Get started");
  });

  it("offers Add CRs to an ST and Create an SR, each asking for the details first", async () => {
    const { wrapper, sent, calls } = await panel();
    await flushPromises();
    const text = wrapper.text();
    expect(text).toContain("把 CR 添加到一个 ST");
    expect(text).toContain("创建一个 Standard Request (SR)");
    expect(text).toContain("你确认后才提交");
    const find = (needle: string) => examples(wrapper).find((e: any) => e.text().includes(needle))!;
    for (const [needle, must] of [
      ["把 CR 添加到一个 ST", ["ST 编号", "CR 编号", "基线构建"]],
      ["创建一个 Standard Request", ["软件产品", "CR 编号", "基线构建"]],
    ] as const) {
      sent.mockClear();
      await find(needle).trigger("click");
      const message = String(sent.mock.calls[0]![0]);
      for (const word of must) expect(message).toContain(word);
      // the example only starts the conversation: check first, submit after an explicit yes
      expect(message).toContain("qpm_check_write");
      expect(message).toContain("确认");
      expect(message).not.toContain("qpm_submit_write");
    }
  });

  it("words the two change examples in English too", async () => {
    const { wrapper, sent, locale } = await panel();
    locale.value = "en";
    await flushPromises();
    const sentFor = async (needle: string) => {
      sent.mockClear();
      const ex = examples(wrapper).find((e: any) => e.text().includes(needle))!;
      await ex.trigger("click");
      return String(sent.mock.calls[0]![0]);
    };
    const add = await sentFor("Add CRs to an ST");
    expect(add).toMatch(/ST number.*CR numbers.*baseline build/s);
    expect(add).toContain("qpm_check_write");
    const sr = await sentFor("Create a Standard Request");
    expect(sr).toMatch(/software product.*CR numbers.*baseline build/s);
    expect(sr).toContain("confirm");
    expect(wrapper.text()).toContain("sent only after you confirm");
  });

  it("shows the flow, the official key steps and the examples without calling any model", async () => {
    const { wrapper, sent, calls } = await panel();
    await flushPromises();
    const text = wrapper.text();
    expect(wrapper.find('[data-testid="qpm-flow"]').exists()).toBe(true);
    for (const needle of ["Settings", "API Keys", "Generate", "6 个月"]) {
      expect(text).toContain(needle);
    }
    expect(wrapper.find('a[href^="https://api-docs.qualcomm.com/"]').exists()).toBe(true);
    expect(examples(wrapper).length).toBeGreaterThanOrEqual(5);
    expect(sent).not.toHaveBeenCalled();
  });

  it("links Qualcomm Software Center and the official steps, to open outside the app", async () => {
    const { wrapper } = await panel();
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
    const { wrapper, sent } = await panel();
    await examples(wrapper)[0]!.trigger("click");
    expect(sent).toHaveBeenCalledTimes(1);
    expect(String(sent.mock.calls[0]![0]).length).toBeGreaterThan(10);
    expect(byId("qpm-window-guide")).toBeNull();
  });

  it("sends the example in English when the UI is English", async () => {
    const { wrapper, sent, locale } = await panel();
    locale.value = "en";
    await flushPromises();
    await examples(wrapper)[0]!.trigger("click");
    expect(String(sent.mock.calls[0]![0])).toMatch(/^I want /);
  });

  it("has no input of its own: it points to Settings and shows whether a key is saved", async () => {
    const none = await panel({ keySet: false });
    await flushPromises();
    expect(none.wrapper.find("input").exists()).toBe(false);
    expect(none.wrapper.find('[data-testid="qpm-key-input"]').exists()).toBe(false);
    expect(none.wrapper.get('[data-testid="qpm-go-settings"]').text()).toContain("设置");
    expect(none.wrapper.get('[data-testid="qpm-key-state"]').text()).toContain("还没有保存");
    const set = await panel({ keySet: true });
    await flushPromises();
    expect(set.wrapper.get('[data-testid="qpm-key-state"]').text()).toContain("已保存");
    expect(set.wrapper.find("input").exists()).toBe(false);
  });

  it("never saves anything itself", async () => {
    const { wrapper, calls } = await panel();
    for (const b of wrapper.findAll("button")) await b.trigger("click");
    expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
  });

  it("says the same in English", async () => {
    const { wrapper, locale } = await panel({ keySet: false });
    locale.value = "en";
    await flushPromises();
    expect(wrapper.get('[data-testid="qpm-go-settings"]').text()).toContain('"Settings" button');
  });
});

// ---- the Settings window -------------------------------------------------------------------------
// ModelBuilder draws no settings form, so the extension draws it; the values go through the app's
// own config route.

const input = (wrapper: any, key: string) => wrapper.get(`[data-testid="qpm-set-${key}"]`);
const puts = (calls: { method: string; body: any }[]) => calls.filter((c) => c.method === "PUT").map((c) => c.body.values);

describe("Qualcomm Package Manager Settings window", () => {
  it("is named Settings in every language", async () => {
    const { title, locale } = await settings();
    expect(title()).toBe("设置");
    locale.value = "en";
    await flushPromises();
    expect(title()).toBe("Settings");
  });

  it("shows the stored user ID and timeout, and never the key", async () => {
    const { wrapper } = await settings({ keySet: true, userId: "jsmith" });
    expect(input(wrapper, "qsc_api_key").attributes("type")).toBe("password");
    expect(input(wrapper, "qsc_api_key").element.value).toBe("");
    expect(input(wrapper, "qsc_user_id").element.value).toBe("jsmith");
    expect(input(wrapper, "timeout").element.value).toBe("60");
    expect(wrapper.get('[data-testid="qpm-key-state"]').text()).toContain("已保存");
  });

  it("saves only what changed, so an empty key box keeps the saved key", async () => {
    const { wrapper, calls, sent } = await settings({ keySet: true, userId: "jsmith" });
    await input(wrapper, "timeout").setValue("90");
    await wrapper.get('[data-testid="qpm-set-save"]').trigger("click");
    await flushPromises();
    expect(puts(calls)).toEqual([{ timeout: 90 }]);
    expect(sent).not.toHaveBeenCalled(); // nothing goes near the chat
  });

  it("saves a typed key once and empties the box; an emptied user ID is cleared", async () => {
    const { wrapper, calls } = await settings({ userId: "jsmith" });
    await input(wrapper, "qsc_api_key").setValue(" k-123 ");
    await input(wrapper, "qsc_user_id").setValue("");
    await wrapper.get('[data-testid="qpm-set-save"]').trigger("click");
    await flushPromises();
    expect(puts(calls)).toEqual([{ qsc_api_key: "k-123", qsc_user_id: null }]);
    expect(input(wrapper, "qsc_api_key").element.value).toBe("");
  });

  it("removes a saved key only on request", async () => {
    const { wrapper, calls } = await settings({ keySet: true });
    await wrapper.get('[data-testid="qpm-set-clear"]').trigger("click");
    await flushPromises();
    expect(puts(calls)).toEqual([{ qsc_api_key: null }]);
  });

  it("tests the SAVED settings: unavailable while there are unsaved changes", async () => {
    const { wrapper, calls } = await settings({ keySet: true });
    const test = wrapper.get('[data-testid="qpm-set-test"]');
    await test.trigger("click");
    await flushPromises();
    expect(calls.at(-1)).toMatchObject({ path: "test", body: { lang: "zh-CN" } });
    expect(wrapper.get('[data-testid="qpm-set-result"]').text()).toBe("Connected");
    await input(wrapper, "timeout").setValue("90");
    expect(test.attributes("disabled")).toBeDefined();
  });

  it("Cancel closes the window", async () => {
    const { wrapper } = await settings();
    await wrapper.get('[data-testid="qpm-set-cancel"]').trigger("click");
    expect(byId("qpm-window-settings")).toBeNull();
  });

  it("works in English", async () => {
    const { wrapper, locale } = await settings();
    locale.value = "en";
    await flushPromises();
    expect(wrapper.text()).toContain("QSC user ID (optional)");
  });

  it("shows a failed status read as an error line and keeps the form", async () => {
    const { wrapper } = await settings({
      status: () => {
        throw new Error("offline");
      },
    });
    expect(wrapper.get('[data-testid="qpm-set-error"]').text()).toContain("offline");
    expect(wrapper.find('[data-testid="qpm-set-qsc_api_key"]').exists()).toBe(true);
  });
});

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
  if (kind === "add_cr") await wrapper.get(tid("qpm-sr-st_id")).setValue("5");
  else await wrapper.get(tid("qpm-sr-sp")).setValue("SP.1");
  await wrapper.get(tid("qpm-sr-cr_ids")).setValue("11, 22");
  await wrapper.get(tid("qpm-sr-base_build")).setValue("BASE.1");
}

describe("Qualcomm Package Manager Submit SR dialog", () => {
  it("is named Request CR delivery and has its tabs", async () => {
    const { wrapper, title } = await submit();
    expect(wrapper.find(tid("qpm-tab-add_cr")).exists()).toBe(true);
    expect(wrapper.find(tid("qpm-tab-create_sr")).exists()).toBe(true);
    expect(title()).toBe("申请 CR 交付");
  });

  it("the other tab asks for the product instead of the SR number", async () => {
    const { wrapper } = await submit();
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    expect(wrapper.find(tid("qpm-sr-sp")).exists()).toBe(true);
    expect(wrapper.find(tid("qpm-sr-st_id")).exists()).toBe(false);
    expect(wrapper.find(tid("qpm-sr-comments")).exists()).toBe(true);
  });

  it("warns when no API key is saved, and not when one is", async () => {
    const none = await submit({ keySet: false });
    await flushPromises();
    expect(none.wrapper.find(tid("qpm-sr-nokey")).exists()).toBe(true);
    const set = await submit({ keySet: true });
    await flushPromises();
    expect(set.wrapper.find(tid("qpm-sr-nokey")).exists()).toBe(false);
  });
  it("Check sends the form, shows the summary and only then offers Confirm; nothing is confirmed yet", async () => {
    const { wrapper, sent, calls } = await submit({ prepare: READY });
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false); // nothing checked yet
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(calls).toContainEqual({
      path: "write/prepare", method: "POST",
      body: { kind: "add_cr", base_build: "BASE.1", cr_ids: "11, 22", st_id: "5" },
    });
    expect(wrapper.get(tid("qpm-sr-summary")).text()).toContain("CR 11: a title");
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(true);
    expect(calls.some((c) => c.path === "write/confirm")).toBe(false);
    expect(sent).not.toHaveBeenCalled(); // the assistant is not involved
  });

  it("Confirm sends only the token of the check, once, and shows QSC's answer", async () => {
    const { wrapper, sent, calls, toast } = await submit({
      prepare: READY,
      confirm: { ok: true, message: "[verified] 2 CR(s) are in SR 5" },
    });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-sr-confirm")).trigger("click");
    await flushPromises();
    const confirms = calls.filter((c) => c.path === "write/confirm");
    expect(confirms.map((c) => c.body)).toEqual([{ token: "tok-1" }]);
    expect(wrapper.get(tid("qpm-sr-result")).text()).toContain("[verified] 2 CR(s) are in SR 5");
    expect(toast.success).toHaveBeenCalled();
    // the token is spent: no Confirm button is left to click a second time
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    expect(sent).not.toHaveBeenCalled();
  });

  it("a failed submit is shown as a failure and cannot be confirmed again", async () => {
    const { wrapper, sent, calls , toast } = await submit({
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
    expect(toast.error).toHaveBeenCalled();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });

  it("Cancel drops the check on the server and hides Confirm", async () => {
    const { wrapper, sent, calls } = await submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-sr-cancel")).trigger("click");
    await flushPromises();
    expect(calls).toContainEqual({ path: "write/cancel", method: "POST", body: { token: "tok-1" } });
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    expect(wrapper.find(tid("qpm-sr-check")).exists()).toBe(true);
  });

  it("editing a field after the check withdraws it, so what is confirmed is what was checked", async () => {
    const { wrapper, sent, calls } = await submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(true);
    await wrapper.get(tid("qpm-sr-cr_ids")).setValue("11, 22, 33");
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
    expect(calls).toContainEqual({ path: "write/cancel", method: "POST", body: { token: "tok-1" } });
  });

  it("switching tabs withdraws the check too", async () => {
    const { wrapper } = await submit({ prepare: READY });
    await flushPromises();
    await fill(wrapper);
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    await flushPromises();
    expect(wrapper.find(tid("qpm-sr-confirm")).exists()).toBe(false);
  });

  it("a check that finds nothing to do shows why and offers no Confirm", async () => {
    const { wrapper } = await submit({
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
    const { wrapper } = await submit({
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
    const { wrapper } = await submit({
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
    const { wrapper, sent, calls } = await submit({ prepare: { ...READY, operation: "Create a Standard Request" } });
    await flushPromises();
    await wrapper.get(tid("qpm-tab-create_sr")).trigger("click");
    await fill(wrapper, "create_sr");
    await wrapper.get(tid("qpm-sr-comments")).setValue("please");
    await wrapper.get(tid("qpm-sr-check")).trigger("click");
    await flushPromises();
    expect(calls).toContainEqual({
      path: "write/prepare", method: "POST",
      body: { kind: "create_sr", base_build: "BASE.1", cr_ids: "11, 22", sp: "SP.1", family: "", comments: "please" },
    });
  });

  it("works in English", async () => {
    const { wrapper, locale } = await submit();
    locale.value = "en";
    await flushPromises();
    expect(wrapper.get(tid("qpm-tab-add_cr")).text()).toBe("Add CRs to ST");
    expect(wrapper.get(tid("qpm-sr-check")).text()).toBe("Check");
  });
});

// jsdom has no layout, so the real width is checked in a browser; this guards what causes the bug:
// a root wider than the dialog (a min-width in px/vw) makes the dialog scroll sideways and cuts it off.
describe("Qualcomm Package Manager dialogs fit the dialog they are shown in", () => {
  it.each([
    ["guide", async () => (await panel()).wrapper],
    ["submit", async () => (await submit()).wrapper],
  ])("the %s panel never asks for a width of its own", async (_name, make) => {
    const wrapper = await make();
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
    const { wrapper } = await submit();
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
    const { wrapper } = await submit();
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
    const { wrapper } = await submit({ prepare: READY });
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
    const { wrapper } = await submit({ prepare: READY });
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
    const { wrapper } = await submit();
    await flushPromises();
    const sp = wrapper.get(tid("qpm-form-create_sr")).find("input");
    const row = sp.element.closest("label")!.parentElement as HTMLElement;
    expect(row.style.display).toBe("flex");
    expect(row.querySelectorAll("input").length).toBe(2); // product + family
  });
});

// ---- the window frame and the toolbar ------------------------------------------------------------

describe("Qualcomm Package Manager windows and toolbar", () => {
  const shown = (id: string) => {
    const win = byId(`qpm-window-${id}`);
    return win !== null && win.parentElement!.style.display !== "none";
  };

  it("registers three windows that a click outside does not dismiss", async () => {
    const b = build();
    expect(Object.keys(b.overlays).sort()).toEqual(["guide", "settings", "submit"]);
    for (const spec of Object.values(b.overlays)) expect(spec.dismissible).toBe(false);
  });

  it("the toolbar button opens, minimises and restores, keeping what was typed", async () => {
    const b = build();
    const { bar, win } = await openWindow(b, "submit");
    const panelOf = win.findComponent({ name: "QpmSubmitSr" }) as any;
    await panelOf.get(tid("qpm-sr-st_id")).setValue("5");
    const button = bar.get(tid("qpm-open-submit"));
    await button.trigger("click");
    expect(shown("submit")).toBe(false);
    expect(button.attributes("style")).toContain("dashed");
    await button.trigger("click");
    expect(shown("submit")).toBe(true);
    expect((panelOf.get(tid("qpm-sr-st_id")).element as HTMLInputElement).value).toBe("5");
    byId("qpm-window-minimize")!.click();
    await flushPromises();
    expect(shown("submit")).toBe(false);
  });

  it("closing forgets what was typed; Esc closes; a click outside does not", async () => {
    const b = build();
    const { bar, win, onClose } = await openWindow(b, "submit");
    await win.findComponent({ name: "QpmSubmitSr" }).find(tid("qpm-sr-st_id")).setValue("5");
    document.body.click();
    await flushPromises();
    expect(shown("submit")).toBe(true);
    byId("qpm-window-submit")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await flushPromises();
    expect(byId("qpm-window-submit")).toBeNull();
    expect(onClose).toHaveBeenCalled();
    await win.setProps({ open: false });
    await bar.get(tid("qpm-open-submit")).trigger("click");
    await win.setProps({ open: true });
    await flushPromises();
    const again = win.findComponent({ name: "QpmSubmitSr" }).find(tid("qpm-sr-st_id"));
    expect((again.element as HTMLInputElement).value).toBe("");
  });

  const pointerDown = (el: Element) => el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));

  it("Get started and Settings cannot be minimised; their button closes them", async () => {
    for (const id of ["guide", "settings"]) {
      const b = build();
      const { bar, win } = await openWindow(b, id);
      expect(byId("qpm-window-minimize")).toBeNull();
      await bar.get(tid(`qpm-open-${id}`)).trigger("click");
      await win.setProps({ open: false });
      expect(byId(`qpm-window-${id}`)).toBeNull();
    }
  });

  it("a click outside closes Get started, not Settings", async () => {
    const b = build();
    await openWindow(b, "guide");
    pointerDown(byId("qpm-window-guide")!);
    await flushPromises();
    expect(shown("guide")).toBe(true);
    pointerDown(document.body);
    await flushPromises();
    expect(byId("qpm-window-guide")).toBeNull();
    await openWindow(b, "settings");
    pointerDown(document.body);
    await flushPromises();
    expect(shown("settings")).toBe(true);
  });

  it("Settings only minimises the delivery form, which keeps its input and sees the new key", async () => {
    let keySet = false;
    const b = build({ status: () => ({ api_key_set: keySet, user_id: "" }) });
    const form = await openWindow(b, "submit");
    const panelOf = form.win.findComponent({ name: "QpmSubmitSr" }) as any;
    await panelOf.get(tid("qpm-sr-st_id")).setValue("5");
    expect(panelOf.find(tid("qpm-sr-nokey")).exists()).toBe(true);
    await openWindow(b, "settings");
    expect(shown("settings")).toBe(true);
    expect(byId("qpm-window-submit")).not.toBeNull();
    expect(shown("submit")).toBe(false);
    keySet = true;
    document.querySelector<HTMLElement>('[data-testid="qpm-window-settings"] [data-testid="qpm-window-close"]')!.click();
    await flushPromises();
    expect(byId("qpm-window-settings")).toBeNull();
    expect(shown("submit")).toBe(false); // stays minimised until asked for
    await form.bar.get(tid("qpm-open-submit")).trigger("click");
    await flushPromises();
    expect(shown("submit")).toBe(true);
    expect((panelOf.get(tid("qpm-sr-st_id")).element as HTMLInputElement).value).toBe("5");
    expect(panelOf.find(tid("qpm-sr-nokey")).exists()).toBe(false);
  });

  it("Esc works right after opening; leaving the extension closes every window", async () => {
    const b = build();
    const { bar } = await openWindow(b, "guide");
    expect(document.activeElement).toBe(byId("qpm-window-guide"));
    await openWindow(b, "submit");
    expect(byId("qpm-window-guide")).toBeNull();
    bar.unmount();
    await flushPromises();
    expect(byId("qpm-window-submit")).toBeNull();
  });

  it("a form the assistant saved fills the window the app opens", async () => {
    const b = build({ form: { kind: "create_st", sp: "SP.9" } });
    const win = mount(b.overlays.submit.component, {
      props: { open: true, form_id: "abc" },
      attachTo: document.body,
    });
    mounted.push(win);
    await flushPromises();
    expect(b.calls.map((c) => c.path)).toContain("forms/abc");
    expect(byId("qpm-sr-sp")).not.toBeNull();
  });

  it("on ModelBuilder the window asks for the newest saved form itself", async () => {
    const b = build({ host: "modelbuilder", form: { kind: "update_st", st_id: "7" } });
    await openWindow(b, "submit");
    expect(b.calls.map((c) => c.path)).toContain("forms-latest");
    expect((byId("qpm-sr-st_id") as HTMLInputElement).value).toBe("7");
  });
});

describe("Qualcomm Package Manager: the assistant saves a newer form", () => {
  async function setup(typed: boolean) {
    let form: unknown = { kind: "update_st", st_id: "1", subject: "first" };
    const b = build();
    const json = b.host.http.json;
    b.host.http.json = vi.fn(async (url: string, init?: any) =>
      url.includes("/forms/") ? { form } : json(url, init),
    );
    const win = mount(b.overlays.submit.component, { props: { open: true, form_id: "a" }, attachTo: document.body });
    mounted.push(win);
    await flushPromises();
    const panel = win.findComponent({ name: "QpmSubmitSr" }) as any;
    const value = () => (panel.get(tid("qpm-sr-st_id")).element as HTMLInputElement).value;
    if (typed) await panel.get(tid("qpm-sr-st_id")).setValue("77");
    form = { kind: "update_st", st_id: "2", subject: "second" };
    await win.setProps({ form_id: "b" });
    await flushPromises();
    return { panel, value };
  }

  it("fills an untouched form with it", async () => {
    const { panel, value } = await setup(false);
    expect(value()).toBe("2");
    expect(panel.find(tid("qpm-sr-newer")).exists()).toBe(false);
  });

  it("keeps typed input until the user chooses", async () => {
    const mine = await setup(true);
    expect(mine.value()).toBe("77");
    await mine.panel.get(tid("qpm-sr-keep-mine")).trigger("click");
    expect(mine.value()).toBe("77");
    const theirs = await setup(true);
    await theirs.panel.get(tid("qpm-sr-load-newer")).trigger("click");
    expect(theirs.value()).toBe("2");
  });
});

describe("window position", () => {
  it("sits just above its toolbar button, not in the middle of the page", async () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ left: 40, top: window.innerHeight - 50 } as DOMRect);
    const b = build();
    const bar = mount(b.toolbar(), {
      props: { tab: {}, shell: "classic", exitable: true, exit: vi.fn(), fillPrompt: vi.fn() },
      attachTo: document.body,
    });
    const win = mount(b.overlays.submit.component, { props: { open: false }, attachTo: document.body });
    mounted.push(bar, win);
    await bar.get('[data-testid="qpm-open-submit"]').trigger("click");
    await win.setProps({ open: true });
    await flushPromises();
    const style = document.body.querySelector<HTMLElement>('[data-testid="qpm-window-submit"]')!.style;
    expect([style.position, style.left, style.bottom]).toEqual(["fixed", "40px", "58px"]);
    rect.mockRestore();
  });
});
