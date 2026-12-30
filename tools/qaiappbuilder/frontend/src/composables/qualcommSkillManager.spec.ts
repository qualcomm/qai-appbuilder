// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// @vitest-environment happy-dom

// The built-in Qualcomm Skill Manager front end, activated with a stand-in `api`.

import { flushPromises, mount } from "@vue/test-utils";
import * as Vue from "vue";
import { describe, expect, it, vi } from "vitest";

// @ts-expect-error -- plain JavaScript shipped with the extension
import { activate } from "../../../factory/extensions/qualcomm-skill-manager/frontend/index.js";
import skillDocs from "../../../factory/extensions/qualcomm-skill-manager/frontend/skill-docs.json";

const SERVERS = {
  enabled: true,
  servers: [
    { name: "qskill-demo", enabled: true, connected: true, tool_count: 3, error: "" },
    { name: "someone-else", enabled: true, connected: true, tool_count: 1, error: "" },
  ],
};

function load(hostName: string | undefined) {
  const overlays = new Map<string, Vue.Component>();
  const api = {
    host_name: hostName,
    vue: Vue,
    i18n: { locale: Vue.ref("en"), merge: vi.fn(), t: (key: string) => key },
    http: { json: vi.fn().mockResolvedValue(SERVERS) },
    composer: { submit: vi.fn() },
    overlays: {
      register: (o: { id: string; component: Vue.Component }) => overlays.set(o.id, o.component),
      open: vi.fn(),
    },
    modes: { register: vi.fn() },
  };
  activate(api);
  const panel = overlays.get("qualcomm-skill-manager:packages") as Vue.Component;
  return { api, overlays, panel };
}

const byText = (w: ReturnType<typeof mount>, label: string) =>
  w.findAll("button").find((b) => b.text() === label)!;

describe("qualcomm skill manager front end", () => {
  it("registers two panels and one toolbar that opens them, on either host", async () => {
    for (const host of ["x_appbuilder", undefined]) {
      const { api, overlays } = load(host);
      expect([...overlays.keys()]).toHaveLength(2);
      const spec = api.modes.register.mock.calls[0]![0];
      const exit = vi.fn();
      const w = mount(spec.toolbar.classic, { props: { shell: "classic", exitable: true, exit } });
      await byText(w, "Skill packages").trigger("click");
      expect(api.overlays.open).toHaveBeenCalledWith("qualcomm-skill-manager:packages");
      await w.get(".rit-mode-badge").trigger("click");
      expect(exit).toHaveBeenCalled();
    }
  });

  it("uploads a picked ZIP and fills in the saved path", async () => {
    const { api, panel } = load("x_appbuilder");
    const upload = vi.fn().mockResolvedValue({ path: "C:\\data\\uploads\\model\\01_pack.zip" });
    (api.http as Record<string, unknown>).upload = upload;
    const w = mount(panel, { props: { open: true } });
    await flushPromises();
    const input = w.get('input[type="file"]');
    Object.defineProperty(input.element, "files", { value: [new File(["x"], "pack.zip")] });
    await input.trigger("change");
    await flushPromises();
    expect(upload.mock.calls[0]![0]).toBe("/api/uploads/model");
    expect((w.get('input[type="text"]').element as HTMLInputElement).value).toBe(
      "C:\\data\\uploads\\model\\01_pack.zip",
    );
  });

  it("lists only skill packages and hands the install to the chat", async () => {
    const { api, panel } = load("x_appbuilder");
    const w = mount(panel, { props: { open: true } });
    await flushPromises();
    expect(w.text()).toContain("demo");
    expect(w.text()).toContain("tools: 3");
    expect(w.text()).not.toContain("someone-else");

    await w.get("input").setValue("C:\\dl\\pack.zip");
    await byText(w, "Install in chat").trigger("click");
    expect(api.composer.submit).toHaveBeenCalledWith(expect.stringContaining("C:\\dl\\pack.zip"));
    expect(w.emitted("close")).toHaveLength(1);
  });

  it("deletes through mcp_manage on appbuilder, through the API elsewhere", async () => {
    for (const host of ["x_appbuilder", undefined]) {
      const { api, panel } = load(host);
      const w = mount(panel, { props: { open: true } });
      await flushPromises();
      await byText(w, "Delete").trigger("click");
      await byText(w, "Confirm delete").trigger("click");
      await flushPromises();
      const deleted = api.http.json.mock.calls.some((c) => c[1]?.method === "DELETE");
      expect(deleted).toBe(host === undefined);
      expect(api.composer.submit).toHaveBeenCalledTimes(host === undefined ? 0 : 1);
    }
  });

  it("lists the documents from the JSON file, with https download links only", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve([
          { name: "Alpha", dcn: "HS11-1", url: "https://docs.qualcomm.com/a.zip" },
          { name: "Beta", dcn: "HS11-2", url: "" },
          { name: "Gamma", dcn: "HS11-3", url: "javascript:alert(1)" },
        ]),
    });
    vi.stubGlobal("fetch", fetchMock);
    const { overlays } = load("x_appbuilder");
    const w = mount(overlays.get("qualcomm-skill-manager:guide")!, { props: { open: true } });
    await flushPromises();
    expect(String(fetchMock.mock.calls[0]![0])).toContain("skill-docs.json");
    expect(w.findAll("li")).toHaveLength(3);
    expect(w.findAll("li a").map((a) => a.attributes("href"))).toEqual([
      "https://docs.qualcomm.com/a.zip",
    ]);
    await w.get("input").setValue("beta");
    expect(w.findAll("li")).toHaveLength(1);
    vi.unstubAllGlobals();
  });

  it("says so when the document list cannot be read", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404 }));
    const { overlays } = load("x_appbuilder");
    const w = mount(overlays.get("qualcomm-skill-manager:guide")!, { props: { open: true } });
    await flushPromises();
    expect(w.get('[role="alert"]').text()).toBe("Could not read the skill list.");
    vi.unstubAllGlobals();
  });

  it("ships a document list whose links are on docs.qualcomm.com", () => {
    expect(skillDocs.length).toBeGreaterThan(0);
    for (const doc of skillDocs) {
      expect(doc.url.startsWith("https://docs.qualcomm.com/doc/" + doc.dcn + "/")).toBe(true);
    }
  });
});
