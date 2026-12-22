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
  resolve(process.cwd(), "../factory/extensions/qualcomm-case-manager/web/index.js"),
  "utf8",
);
// A standalone route-A module has no imports; execute it with the host API.
const activate = new Function(
  `${source.replace("export function activate", "function activate")}; return activate;`,
)();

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
  } = {},
) {
  const panels: Record<string, any> = {};
  const locale = Vue.ref(over.locale ?? "en");
  const fetchMock = vi.fn(async (path: string, init?: { method?: string; body?: any }) => {
    const p = path.split("?")[0];
    if (p === "status")
      return {
        credentials_set: true,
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
  const api = {
    vue: Vue,
    get locale() {
      return locale.value;
    },
    panel: (spec: any) => {
      panels[spec.id] = spec.component;
    },
    toast: { success: vi.fn(), error: vi.fn() },
    fetch: fetchMock,
    sendPrompt: vi.fn(),
    closePanel: vi.fn(),
    components: { SettingsForm: { render: () => null } },
  };
  activate(api);
  return { panels, fetchMock, api };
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
