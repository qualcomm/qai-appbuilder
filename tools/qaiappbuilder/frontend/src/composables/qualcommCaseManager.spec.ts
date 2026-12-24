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
  resolve(process.cwd(), "../factory/extensions/qualcomm-case-manager/frontend/index.js"),
  "utf8",
);
// The module has no imports; execute it with a stand-in host.
const activate = new Function(
  `${source
    .replace("export function activate", "function activate")
    .replace("export default { id: EXT, activate };", "")}; return activate;`,
)();
const ROUTES = "/api/ext/qualcomm-case-manager/";
const CONFIG = "/api/extensions/qualcomm-case-manager/config";
const NAMES = { guide: "CaseQuickStart", submit: "CaseSubmit", settings: "CaseSettings" };

const LONG = "QSC API changeRequests/search ".repeat(12);
const DRAFT = {
  id: "a".repeat(32),
  mode: "new",
  label: "",
  title: LONG,
  status: "unsubmitted",
  case: "",
  target_case: "",
  updated_at: 1,
};
const FULL = {
  id: DRAFT.id,
  mode: "new",
  project_type: "other",
  require_test_case: false,
  fields: { subject: "s", description: "d" },
  attachments: [],
  missing: ["CustomerProjectId", "CustomerTrackingNumber"],
  status: "unsubmitted",
  submitted_case: "",
};

function load(
  over: {
    quota?: unknown;
    username?: string;
    locale?: string;
    list?: unknown[];
    full?: unknown;
    host?: string;
    latest?: () => string;
    stored?: (id: string) => unknown;
    credentialsSet?: boolean;
  } = {},
) {
  const locale = Vue.ref(over.locale ?? "en");
  const fetchMock = vi.fn(async (path: string, init?: { method?: string; body?: any }) => {
    const p = path.split("?")[0];
    if (p === "drafts-latest") return { draft_id: over.latest?.() ?? "" };
    if (p === "drafts/save") return { ok: true, message: "", draft: { ...FULL, ...init?.body } };
    if (over.stored && p!.startsWith("drafts/")) return over.stored(p!.slice("drafts/".length));
    if (p === "status")
      return {
        credentials_set: over.credentialsSet ?? true,
        username: over.username ?? "u",
        quota: over.quota ?? { remaining: null, age_seconds: null, level: "unknown" },
      };
    if (p === "drafts")
      return {
        drafts: over.list ?? [DRAFT],
        total: (over.list ?? [DRAFT]).length,
        has_more: false,
        counts: { all: 1, unsubmitted: 1, submitted: 0 },
      };
    if (p === `drafts/${DRAFT.id}`) return over.full ?? FULL;
    if (p === "options")
      return {
        loaded: true,
        projects: [
          { id: "P1", name: "Alpha" },
          { id: "P2", name: "Beta" },
          { id: "P3", name: "Beta" },
        ],
        problem_areas: {},
        priorities: [],
        case_types: [],
        project_types: ["other", "wireless-device"],
      };
    if (p === "attachments/limits") return { available: true, max_files: 10, big_mb: 100 };
    return {};
  });
  const overlays: Record<string, any> = {};
  let toolbar: any = null;
  const sent = vi.fn();
  const toast = { success: vi.fn(), error: vi.fn() };
  const configPuts: unknown[] = [];
  const host: any = {
    host_name: over.host ?? "x_appbuilder",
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
      json: async (url: string, init?: { method?: string; body?: string }) => {
        const body = init?.body ? JSON.parse(init.body) : undefined;
        if (url === CONFIG) {
          if (init?.method === "PUT") configPuts.push(body.values);
          return { values: { timeout: 60 }, secrets_set: {} };
        }
        const path = url.replace(ROUTES, "");
        return init ? fetchMock(path, { method: init.method, body }) : fetchMock(path);
      },
    },
  };
  activate(host);
  // The content of each window, without the frame around it (found through the frame).
  const panels: Record<string, any> = {};
  for (const [id, name] of Object.entries(NAMES)) {
    panels[id] = Vue.defineComponent({
      setup(_p, { attrs }) {
        const frame = mount(overlays[id].component, { props: { open: true }, attachTo: document.body });
        const inner = frame.findComponent({ name }).vm.$options;
        frame.unmount();
        return () => Vue.h(inner, attrs);
      },
    });
  }
  const api = { toast, closePanel: vi.fn(), sendPrompt: sent };
  return { panels, fetchMock, api, overlays, toolbar: () => toolbar, sent, toast, configPuts, locale };
}

describe("qualcomm-case-manager panel", () => {
  it("keeps a long draft title on one line and the delete button in the row", async () => {
    const { panels } = load();
    const w = mount(panels.submit);
    await flushPromises();
    const row = w.get('[data-testid="case-draft-row"]');
    const open = w.get('[data-testid="case-draft"]');
    expect(open.attributes("title")).toBe(LONG);
    expect(open.find("div").attributes("style")).toContain("ellipsis");
    expect(row.attributes("style")).toContain("overflow: hidden");
    expect(row.find('[data-testid="case-draft-delete"]').exists()).toBe(true);
    expect(w.get('[data-testid="case-search"]').attributes("placeholder")).toBe("Search drafts");
  });

  it("shows project names only, filters by typing, and stores the id", async () => {
    const { panels, fetchMock } = load();
    const w = mount(panels.submit);
    await flushPromises();
    await w.get('[data-testid="case-draft"]').trigger("click");
    await flushPromises();
    const input = w.get('[data-testid="case-f-CustomerProjectId"]');
    const options = w.findAll("#case-project-list option").map((o) => o.attributes("value"));
    expect(options).toContain("Alpha");
    expect(options.join("|")).not.toContain("(P1)"); // no id next to a unique name
    expect(options).toEqual(expect.arrayContaining(["Beta (P2)", "Beta (P3)"])); // same name: told apart
    await input.setValue("Alpha");
    await flushPromises();
    await w.get('[data-testid="case-check"]').trigger("click"); // Check saves the draft first
    await flushPromises();
    const saved = fetchMock.mock.calls.find((c) => c[0] === "drafts/save");
    expect(saved?.[1]?.body.fields.CustomerProjectId).toBe("P1");
  });

  it("explains the tracking number on hover and marks it optional", async () => {
    const { panels } = load();
    const w = mount(panels.submit);
    await flushPromises();
    await w.get('[data-testid="case-draft"]').trigger("click");
    await flushPromises();
    const hint = w.get('[data-testid="case-hint-CustomerTrackingNumber"]');
    expect(hint.attributes("aria-label")).toContain("issue-tracking system");
    expect(w.text()).toContain("Customer tracking number");
    expect(w.text()).not.toContain("Customer tracking number *");
  });

  describe("the customer tracking number", () => {
    // The number is optional and never made up on the client: a new draft starts empty
    // (placeholder "None"), and an empty value is sent as "None" by the server.
    const NOW = new Date(2026, 11, 8, 14, 5, 9, 7);
    const field = (w: any) => w.get('[data-testid="case-f-CustomerTrackingNumber"]').element as HTMLInputElement;

    async function openNew(over: Parameters<typeof load>[0] = {}) {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(NOW);
      const ctx = load({ username: "svc-account", ...over });
      const w = mount(ctx.panels.submit);
      await flushPromises();
      await w.get('[data-testid="case-new"]').trigger("click");
      await flushPromises();
      return { w, ...ctx };
    }
    afterEach(() => vi.useRealTimers());

    it("a new case draft starts empty, with a None placeholder", async () => {
      const { w } = await openNew();
      expect(field(w).value).toBe("");
      expect(field(w).placeholder).toBe("None");
    });

    // The explanation sits behind the small (i) next to the label, not as a block of text under it.
    it("explains it in the (i) next to the label, and shows no text block under the field", async () => {
      const { w } = await openNew();
      const hint = w.get('[data-testid="case-hint-CustomerTrackingNumber"]').attributes("aria-label") ?? "";
      expect(hint).toContain("issue-tracking system");
      expect(hint).toContain("follow the Qualcomm case");
      expect(hint).toContain("Optional: leave it empty and None is sent");
      expect(hint).toContain("enter it");
      expect(w.find('[data-testid="case-tracking-note"]').exists()).toBe(false);
      expect(w.text()).not.toContain("issue-tracking system"); // only on hover, never printed
    });

    it("the (i) text is in the language of the dialog", async () => {
      const { w } = await openNew({ locale: "zh-CN" });
      const hint = w.get('[data-testid="case-hint-CustomerTrackingNumber"]').attributes("aria-label") ?? "";
      expect(hint).toBe(
        "客户跟踪号是客户内部问题跟踪系统里的编号，可以用来跟踪高通的 case。选填；没有就留空，发送时自动填 None。如果你有真实的内部编号，请填真实值。",
      );
    });

    it("has no Find existing cases button and never asks the server to search", async () => {
      const { w, fetchMock } = await openNew();
      expect(w.find('[data-testid="case-find-tracking"]').exists()).toBe(false);
      expect(w.text()).not.toMatch(/Find existing cases|查找已有 case/);
      expect(fetchMock.mock.calls.some((c) => String(c[0]).startsWith("cases/"))).toBe(false);
    });

    it("nothing is made up while no account is saved", async () => {
      const { w } = await openNew({ username: "" });
      expect(field(w).value).toBe("");
    });

    it("stays empty even when an account is saved", async () => {
      const { w } = await openNew({ username: "svc-account" });
      expect(field(w).value).toBe("");
    });

    it("a draft that already has a number keeps it", async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(NOW);
      const full = { ...FULL, fields: { ...FULL.fields, CustomerTrackingNumber: "JIRA-42" } };
      const { panels } = load({ username: "svc-account", full });
      const w = mount(panels.submit);
      await flushPromises();
      await w.get('[data-testid="case-draft"]').trigger("click");
      await flushPromises();
      expect(field(w).value).toBe("JIRA-42");
    });

    it("a draft made into a new template does not inherit the old case's number", async () => {
      vi.useFakeTimers({ toFake: ["Date"] });
      vi.setSystemTime(NOW);
      const full = {
        ...FULL,
        status: "submitted",
        submitted_case: "00012345",
        fields: { ...FULL.fields, CustomerTrackingNumber: "svc-account_20250101000000" },
      };
      const { panels } = load({ username: "svc-account", full });
      const w = mount(panels.submit);
      await flushPromises();
      await w.get('[data-testid="case-draft"]').trigger("click");
      await flushPromises();
      await w.get('[data-testid="case-template"]').trigger("click");
      await flushPromises();
      expect(field(w).value).toBe("");
    });

    it("an update-an-existing-case draft has no tracking number field at all", async () => {
      const { panels } = load({ username: "svc-account" });
      const w = mount(panels.submit);
      await flushPromises();
      await w.get('[data-testid="case-new-existing"]').trigger("click");
      await flushPromises();
      expect(w.find('[data-testid="case-f-CustomerTrackingNumber"]').exists()).toBe(false);
      expect(w.find('[data-testid="case-hint-CustomerTrackingNumber"]').exists()).toBe(false);
    });
  });

  it("asks for missing values with a question popup, never as chat text", async () => {
    for (const locale of ["en", "zh-CN"]) {
      const { panels, api } = load({ locale });
      const w = mount(panels.guide);
      await flushPromises();
      const items = w.findAll('[data-testid="case-example"]');
      expect(items).toHaveLength(4);
      const sent: string[] = [];
      api.sendPrompt.mockImplementation((t: string) => sent.push(t));
      for (const item of items) await item.trigger("click");
      // the three entries that need a value from the user all name the question popup
      const needInput = sent.filter((t) => !/projects and problem areas|项目和问题分类/.test(t));
      expect(needInput).toHaveLength(3);
      for (const text of needInput) expect(text).toMatch(/question/);
      expect(sent.join("\n")).not.toMatch(/do not ask me|不要在对话里逐项问我/);
    }
  });

  it("names a draft that has no name: the subject for a new case, `Update case N` for an update", async () => {
    const update = { ...DRAFT, mode: "existing", title: "", target_case: "8267053" };
    const named = { ...DRAFT, id: "b".repeat(32), label: "My template", title: "Some subject" };
    const { panels } = load({ list: [{ ...DRAFT, title: "Reboot after resume" }, update, named] });
    const w = mount(panels.submit);
    await flushPromises();
    const names = w.findAll('[data-testid="case-draft"]').map((b) => b.attributes("title"));
    expect(names).toEqual(["Reboot after resume", "Update case 8267053", "My template"]);
  });

  it("shows that default as the name box's placeholder and never stores it", async () => {
    const full = {
      ...FULL,
      label: "",
      fields: { subject: "Reboot after resume", description: "d" },
    };
    const { panels, fetchMock } = load({ full });
    const w = mount(panels.submit);
    await flushPromises();
    await w.get('[data-testid="case-draft"]').trigger("click");
    await flushPromises();
    const box = w.get('[data-testid="case-f-label"]');
    expect(box.attributes("placeholder")).toBe("Reboot after resume");
    expect((box.element as HTMLInputElement).value).toBe(""); // nothing stored
    // editing the subject moves the default along with it
    await w.get('[data-testid="case-f-subject"]').setValue("New subject");
    expect(w.get('[data-testid="case-f-label"]').attributes("placeholder")).toBe("New subject");
    await w.get('[data-testid="case-save"]').trigger("click");
    await flushPromises();
    const save = fetchMock.mock.calls.find(([p]) => p === "drafts/save");
    expect(save?.[1]?.body?.label ?? "").toBe("");
  });

  it("an update draft's name box shows `Update case N` and stores nothing", async () => {
    const full = {
      ...FULL,
      mode: "existing",
      label: "",
      case_number: "8267053",
      comment: "c",
      contact_email: "a@b.co",
      fields: {},
      missing: [],
    };
    const { panels } = load({ full });
    const w = mount(panels.submit);
    await flushPromises();
    await w.get('[data-testid="case-draft"]').trigger("click");
    await flushPromises();
    const box = w.get('[data-testid="case-f-label"]');
    expect(box.attributes("placeholder")).toBe("Update case 8267053");
    expect((box.element as HTMLInputElement).value).toBe("");
  });

  it("shows nothing at all while the remaining API calls are unknown", async () => {
    const { panels } = load({ quota: { remaining: null, age_seconds: null, level: "unknown" } });
    const w = mount(panels.submit);
    await flushPromises();
    expect(w.find('[data-testid="case-quota"]').exists()).toBe(false);
    expect(w.text()).not.toMatch(/Remaining API calls|剩余 API/); // neither the line nor its explanation
    expect(w.text()).not.toMatch(/has not told us|还没有告诉/);
  });

  it("shows the remaining API calls: low and limited", async () => {
    for (const [quota, level, text] of [
      [{ remaining: 30, age_seconds: 10, level: "low" }, "low", "30"],
      [{ remaining: 30, age_seconds: 10, level: "limited", retry_after: "3600" }, "limited", "429"],
    ] as const) {
      const { panels } = load({ quota });
      const w = mount(panels.submit);
      await flushPromises();
      const line = w.get('[data-testid="case-quota"]');
      expect(line.attributes("data-level")).toBe(level);
      expect(line.text()).toContain(text);
    }
  });
});

// ---- windows, the draft changing behind the form, and the settings window -----------------------

const by = (id: string) => `[data-testid="${id}"]`;
const inBody = (id: string) => document.body.querySelector<HTMLElement>(by(id));
const mounted: { unmount: () => void }[] = [];
afterEach(() => {
  while (mounted.length) mounted.pop()!.unmount();
  document.body.innerHTML = "";
});

async function openWindow(b: ReturnType<typeof load>, id: string, props: Record<string, unknown> = {}) {
  const bar = mount(b.toolbar(), {
    props: { tab: {}, shell: "classic", exitable: true, exit: vi.fn(), fillPrompt: vi.fn() },
  });
  const win = mount(b.overlays[id].component, { props: { open: false }, attachTo: document.body });
  mounted.push(bar, win);
  await bar.get(by(`case-open-${id}`)).trigger("click");
  await win.setProps({ open: true, ...props });
  await flushPromises();
  return { bar, win };
}
const shown = (id: string) => {
  const box = inBody(`case-window-${id}`);
  return box !== null && box.parentElement!.style.display !== "none";
};

describe("qualcomm-case-manager windows", () => {
  it("only Review & submit can be minimised; it keeps its input behind the other windows", async () => {
    const b = load();
    for (const spec of Object.values(b.overlays)) expect((spec as any).dismissible).toBe(false);
    const form = await openWindow(b, "submit", { draft_id: DRAFT.id });
    const panel = form.win.findComponent({ name: "CaseSubmit" }) as any;
    await panel.get(by("case-f-subject")).setValue("typed by me");
    await openWindow(b, "settings");
    expect(shown("submit")).toBe(false);
    expect(inBody("case-window-settings")!.querySelector(by("case-window-minimize"))).toBeNull();
    await form.bar.get(by("case-open-submit")).trigger("click");
    await flushPromises();
    expect(shown("submit")).toBe(true);
    expect((panel.get(by("case-f-subject")).element as HTMLInputElement).value).toBe("typed by me");
    expect(inBody("case-window-settings")).toBeNull();
  });
});

describe("qualcomm-case-manager: the draft changed behind the form", () => {
  async function setup(extra: Record<string, unknown> = {}) {
    let current: any = FULL;
    const b = load({ stored: (id) => (id === DRAFT.id ? current : { ...FULL, id, fields: { subject: "another" } }), ...extra });
    const form = await openWindow(b, "submit", { draft_id: DRAFT.id });
    const panel = form.win.findComponent({ name: "CaseSubmit" }) as any;
    const subject = () => (panel.get(by("case-f-subject")).element as HTMLInputElement).value;
    const change = () => {
      current = { ...FULL, fields: { subject: "from the assistant", description: "d" } };
    };
    const saves = () => b.fetchMock.mock.calls.filter((c) => c[0] === "drafts/save");
    const reopen = async () => {
      inBody("case-window-minimize")!.click();
      await flushPromises();
      await form.bar.get(by("case-open-submit")).trigger("click");
      await flushPromises();
    };
    return { b, form, panel, subject, change, saves, reopen };
  }

  it("an untouched form takes the new version", async () => {
    const t = await setup();
    t.change();
    await t.reopen();
    expect(t.subject()).toBe("from the assistant");
    expect(t.panel.find(by("case-newer")).exists()).toBe(false);
  });

  it("typed input is kept until the user chooses; Check cannot overwrite the new version", async () => {
    const t = await setup();
    await t.panel.get(by("case-f-subject")).setValue("mine");
    t.change();
    await t.panel.get(by("case-check")).trigger("click");
    await flushPromises();
    expect(t.saves()).toHaveLength(0);
    expect(t.subject()).toBe("mine");
    await t.panel.get(by("case-keep-mine")).trigger("click");
    await t.panel.get(by("case-check")).trigger("click");
    await flushPromises();
    expect(t.saves()[0]![1]!.body.fields.subject).toBe("mine");
  });

  it("loading the new version replaces the input", async () => {
    const t = await setup();
    await t.panel.get(by("case-f-subject")).setValue("mine");
    t.change();
    await t.reopen();
    await t.panel.get(by("case-load-newer")).trigger("click");
    expect(t.subject()).toBe("from the assistant");
  });

  it("another draft from the assistant: the edited one is saved first", async () => {
    const t = await setup();
    await t.panel.get(by("case-f-subject")).setValue("mine");
    await t.form.win.setProps({ draft_id: "c".repeat(32) });
    await flushPromises();
    expect(t.saves()[0]![1]!.body.fields.subject).toBe("mine");
    expect(t.subject()).toBe("another");
  });

  it("on ModelBuilder the window asks which draft the assistant saved", async () => {
    let latest = DRAFT.id;
    const b = load({ host: "modelbuilder", latest: () => latest });
    const form = await openWindow(b, "submit");
    latest = "";
    expect(form.win.findComponent({ name: "CaseSubmit" }).find(by("case-f-subject")).exists()).toBe(true);
  });
});

describe("qualcomm-case-manager settings window", () => {
  const open = async (over: Parameters<typeof load>[0] = {}) => {
    const b = load(over);
    const { win } = await openWindow(b, "settings");
    return { b, panel: win.findComponent({ name: "CaseSettings" }) as any };
  };
  const posts = (b: ReturnType<typeof load>, path: string) =>
    b.fetchMock.mock.calls.filter((c) => c[0] === path).map((c) => c[1]!.body);

  it("shows the user name, never the password, and saves only what changed", async () => {
    const { b, panel } = await open({ username: "svc" });
    expect((panel.get(by("case-set-username")).element as HTMLInputElement).value).toBe("svc");
    expect(panel.get(by("case-set-password")).attributes("type")).toBe("password");
    await panel.get(by("case-set-timeout")).setValue("90");
    await panel.get(by("case-set-save")).trigger("click");
    await flushPromises();
    expect(b.configPuts).toEqual([{ timeout: 90 }]);
    expect(posts(b, "credentials")).toEqual([]);
    await panel.get(by("case-set-password")).setValue("pw");
    await panel.get(by("case-set-save")).trigger("click");
    await flushPromises();
    expect(posts(b, "credentials")).toMatchObject([{ username: "svc", password: "pw" }]);
  });

  it("tests only what is saved, and removes the account on request", async () => {
    const { b, panel } = await open();
    await panel.get(by("case-set-test")).trigger("click");
    await flushPromises();
    expect(posts(b, "test")).toHaveLength(1);
    await panel.get(by("case-set-password")).setValue("x");
    expect(panel.get(by("case-set-test")).attributes("disabled")).toBeDefined();
    await panel.get(by("case-set-clear")).trigger("click");
    await flushPromises();
    expect(posts(b, "credentials")).toMatchObject([{ clear: true }]);
  });
});

describe("window position", () => {
  it("sits just above its toolbar button, not in the middle of the page", async () => {
    const rect = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockReturnValue({ left: 40, top: window.innerHeight - 50 } as DOMRect);
    const b = load();
    const bar = mount(b.toolbar(), {
      props: { tab: {}, shell: "classic", exitable: true, exit: vi.fn(), fillPrompt: vi.fn() },
      attachTo: document.body,
    });
    const win = mount(b.overlays.submit.component, { props: { open: false }, attachTo: document.body });
    mounted.push(bar, win);
    await bar.get('[data-testid="case-open-submit"]').trigger("click");
    await win.setProps({ open: true });
    await flushPromises();
    const style = document.body.querySelector<HTMLElement>('[data-testid="case-window-submit"]')!.style;
    expect([style.position, style.left, style.bottom]).toEqual(["fixed", "40px", "58px"]);
    rect.mockRestore();
  });
});
