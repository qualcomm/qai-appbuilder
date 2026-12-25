// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The host loads an extension's ES module at run time and gives it the MB `api` subset.
// Real `import()` of a data: URL, so the loader's actual code path runs.

import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
const apiUpload = vi.fn();
vi.mock("@/api/http", () => ({
  apiJson: (...a: unknown[]) => apiJson(...a),
  apiUpload: (...a: unknown[]) => apiUpload(...a),
}));
const apiSSE = vi.fn();
vi.mock("@/api/sse", () => ({ apiSSE: (...a: unknown[]) => apiSSE(...a) }));
const enqueueChatFill = vi.fn();
const enqueueChatSubmit = vi.fn();
vi.mock("@/composables/chat/usePendingChatSubmit", () => ({
  enqueueChatFill: (...a: unknown[]) => enqueueChatFill(...a),
  enqueueChatSubmit: (...a: unknown[]) => enqueueChatSubmit(...a),
}));
const toast = { success: vi.fn(), error: vi.fn() };
vi.mock("@/composables/useToast", () => ({ useToast: () => toast }));
vi.mock("@/stores/ui", () => ({ useUiStore: () => ({ locale: "zh-CN" }) }));
const i18n = { mergeLocaleMessage: vi.fn(), t: vi.fn((key: string) => `t:${key}`) };
vi.mock("@/locales", () => ({ getAppI18nGlobal: () => i18n }));

import {
  openOverlay,
  modeToolbarOf,
  openOverlayWhenReady,
  settingsSectionsOf,
  visibleComposerActions,
  visibleOverlays,
} from "../extensionRegistry";
import {
  __resetExtensionFrontendForTests,
  loadExtensionFrontend,
  syncExtensionFrontends,
  unloadExtensionFrontend,
  useExtensionFrontend,
} from "../useExtensionFrontend";

/** A unique module URL per source (the module cache is keyed by URL). */
let counter = 0;
function mod(source: string): string {
  counter += 1;
  return `data:text/javascript;charset=utf-8,${encodeURIComponent(`// ${counter}\n${source}`)}`;
}

const fe = useExtensionFrontend();
const seen = globalThis as Record<string, unknown>;

/** Load a module and hand back the `api` it was given. */
async function apiOf(name = "demo-ext"): Promise<any> {
  await loadExtensionFrontend(name, mod("export function activate(api) { globalThis.__api = api; }"));
  return seen.__api;
}

/** Load a module whose activate() is `body`; returns the recorded error (`""` = loaded). */
async function activate(body: string, name = "demo-ext"): Promise<string> {
  await loadExtensionFrontend(name, mod(`export function activate(api) { ${body} }`));
  return fe.errorOf(name);
}

const C = "{ render: () => null }";

beforeEach(() => {
  vi.clearAllMocks();
  __resetExtensionFrontendForTests();
});

describe("loading", () => {
  it("calls activate(api) once per version", async () => {
    const url = mod("export function activate() { globalThis.__n = (globalThis.__n || 0) + 1; }");
    seen.__n = 0;
    await loadExtensionFrontend("demo-ext", url);
    await loadExtensionFrontend("demo-ext", url);
    expect(fe.isLoaded("demo-ext")).toBe(true);
    expect(seen.__n).toBe(1);
  });

  it("reports a module without activate, or one that throws", async () => {
    await loadExtensionFrontend("a", mod("export const x = 1;"));
    expect(fe.errorOf("a")).toContain("no activate()");
    expect(await activate("throw new Error('boom');", "b")).toBe("boom");
    expect(fe.isLoaded("b")).toBe(false);
  });

  it("refuses an async activate", async () => {
    await loadExtensionFrontend("a", mod("export async function activate() {}"));
    expect(fe.errorOf("a")).toContain("synchronous");
  });

  it("registers nothing when activate() throws part-way", async () => {
    await activate(`api.overlays.register({ id: "demo-ext:p", component: ${C} }); throw new Error("x");`);
    expect(visibleOverlays(null)).toEqual([]);
  });

  it("closes the registration window after activate()", async () => {
    const api = await apiOf();
    expect(() => api.overlays.register({ id: "demo-ext:late", component: {} })).toThrow(/activate/);
    expect(() => api.i18n.merge({})).toThrow(/activate/);
  });
});

describe("the api", () => {
  it("is MB's subset, with the appbuilder host marker", async () => {
    const api = await apiOf();
    expect(api.name).toBe("demo-ext");
    expect(api.host_name).toBe("x_appbuilder");
    expect(api.i18n.locale.value).toBe("zh-CN");
    expect(api.components.useToast()).toBe(toast);
    expect(Object.isFrozen(api.vue)).toBe(true);
    expect(api.panel).toBeUndefined();
  });

  it("accepts MB's modes.register with MB's validation", async () => {
    const spec = (over = "") =>
      `{ id: "demo-mode", toolbarKey: "demo_mode", labelKey: "ext.demo_ext.mode", icon: { classic: "x" } ${over} }`;
    expect(await activate(`api.modes.register(${spec()});`)).toBe("");
    expect(await activate(`api.modes.register(${spec()}); api.modes.register(${spec()});`)).toContain("already");
    expect(
      await activate(`api.modes.register({ id: "demo-mode", toolbarKey: "demo_mode", labelKey: "other.key" });`),
    ).toContain("labelKey");
    expect(await activate(`api.modes.register({ id: "Bad_Id", toolbarKey: "demo_mode", labelKey: "ext.demo_ext.m" });`))
      .toContain("kebab-case");
  });

  it("keeps the mode's toolbar for the composer, and drops it on unload", async () => {
    await activate(`api.modes.register({ id: "demo-mode", toolbarKey: "demo_mode",
      labelKey: "ext.demo_ext.mode", toolbar: { classic: ${C} } });`);
    expect(modeToolbarOf("demo-ext")).not.toBeNull();
    unloadExtensionFrontend("demo-ext");
    expect(modeToolbarOf("demo-ext")).toBeNull();
  });

  it("http.json takes a full app path and a JSON string body", async () => {
    const api = await apiOf();
    await api.http.json("/api/ext/demo-ext/x", { method: "post", body: '{"a":1}' });
    expect(apiJson).toHaveBeenCalledWith("POST", "/api/ext/demo-ext/x", { a: 1 }, {});
    for (const path of ["x", "//host/x", "https://host/x"]) {
      await expect(api.http.json(path)).rejects.toThrow(TypeError);
    }
    await expect(api.http.json("/api/x", { body: { a: 1 } })).rejects.toThrow(/JSON string/);
  });

  it("http.sse posts the JSON body, reports failures once and closes", async () => {
    const api = await apiOf();
    const onError = vi.fn();
    const onClose = vi.fn();
    apiSSE.mockImplementationOnce(async (_p: string, h: { onError: (e: unknown) => void }) => {
      h.onError(new Error("frame"));
      throw new Error("frame");
    });
    api.http.sse("/api/ext/demo-ext/s", { onError, onClose }, { method: "post", body: '{"a":1}' });
    await vi.waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(onError).toHaveBeenCalledTimes(1);
    expect(apiSSE.mock.calls[0]![2]).toMatchObject({ method: "POST", body: { a: 1 } });

    apiSSE.mockRejectedValueOnce(new Error("offline"));
    api.http.sse("/api/ext/demo-ext/s", { onError, onClose });
    await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(2));
  });

  it("http.sse stays silent after abort and rejects bad arguments", async () => {
    const api = await apiOf();
    const onClose = vi.fn();
    apiSSE.mockResolvedValueOnce(undefined);
    const abort = api.http.sse("/api/ext/demo-ext/s", { onClose });
    abort();
    await new Promise((r) => setTimeout(r, 0));
    expect(onClose).not.toHaveBeenCalled();
    expect(() => api.http.sse("//host/x", {})).toThrow(TypeError);
    expect(() => api.http.sse("/api/x", {}, { method: "PUT" })).toThrow(TypeError);
    expect(() => api.http.sse("/api/x", {}, { body: { a: 1 } })).toThrow(/JSON string/);
  });

  it("http.upload and postForm post FormData", async () => {
    const api = await apiOf();
    const form = new FormData();
    form.append("file", new Blob(["abc"]));
    const progress = vi.fn();
    await api.http.upload("/api/ext/demo-ext/up", form, progress);
    await api.http.postForm("/api/ext/demo-ext/up", form);
    expect(apiUpload).toHaveBeenCalledTimes(2);
    expect(progress).toHaveBeenCalledWith(3, 3);
  });

  it("composer fills or submits", async () => {
    const api = await apiOf();
    api.composer.fillPrompt("draft");
    api.composer.submit("go");
    expect(enqueueChatFill).toHaveBeenCalledWith("draft");
    expect(enqueueChatSubmit).toHaveBeenCalledWith("go");
  });

  it("i18n merges only its own keys", async () => {
    expect(await activate('api.i18n.merge({ en: { ext: { demo_ext: { hi: "Hi" } } } });')).toBe("");
    expect(i18n.mergeLocaleMessage).toHaveBeenCalledWith("en", { ext: { demo_ext: { hi: "Hi" } } });
    expect(await activate('api.i18n.merge({ en: { common: { save: "x" } } });')).toContain(
      "ext.demo_ext.",
    );
  });
});

describe("registries", () => {
  it("overlays open with props, also when asked before the module loaded", async () => {
    openOverlayWhenReady("demo-ext:p", { draft_id: "1" });
    await activate(`api.overlays.register({ id: "demo-ext:p", component: ${C} });`);
    expect(visibleOverlays(null)[0]).toMatchObject({ open: true, props: { draft_id: "1" } });
    expect(openOverlay("demo-ext:unknown")).toBe(false);
  });

  it("orders composer actions and hides one whose `when` is false or throws", async () => {
    await activate(`
      const component = ${C};
      api.composerActions.register({ id: "demo-ext:b", order: 2, component });
      api.composerActions.register({ id: "demo-ext:a", order: 1, component });
      api.composerActions.register({ id: "demo-ext:no", order: 0, component, when: () => false });
      api.composerActions.register({ id: "demo-ext:bad", order: 0, component,
        when: () => { throw new Error("x"); } });`);
    expect(visibleComposerActions.value.map((a) => a.id)).toEqual(["demo-ext:a", "demo-ext:b"]);
  });

  it("registers settings sections", async () => {
    await activate(`api.settingsSections.register({ id: "demo-ext:s", order: 1,
      titleKey: "ext.demo_ext.title", component: { classic: ${C}, terminal: ${C} } });`);
    expect(settingsSectionsOf("demo-ext").map((s) => s.id)).toEqual(["demo-ext:s"]);
  });

  it.each([
    [`api.overlays.register({ id: "other:p", component: ${C} });`, "must start with"],
    [`api.overlays.register({ id: "demo-ext:p" });`, "needs a component"],
    [`api.composerActions.register({ id: "demo-ext:p", component: ${C} });`, "finite number"],
    [`const s = { id: "demo-ext:p", component: ${C} };
      api.overlays.register(s); api.overlays.register(s);`, "already registered"],
    [`api.settingsSections.register({ id: "demo-ext:s", order: 1, titleKey: "x", component: ${C} });`, "titleKey"],
  ])("rejects %s", async (body, message) => {
    expect(await activate(body)).toContain(message);
  });
});

describe("reload / unload", () => {
  const reg = (id: string): string =>
    `export function activate(api) { api.overlays.register({ id: "${id}", component: ${C} }); }`;

  it("a new URL withdraws the old registrations", async () => {
    await loadExtensionFrontend("demo-ext", mod(reg("demo-ext:one")));
    await loadExtensionFrontend("demo-ext", mod(reg("demo-ext:two")));
    expect(visibleOverlays(null).map((o) => o.id)).toEqual(["demo-ext:two"]);
    unloadExtensionFrontend("demo-ext");
    expect(visibleOverlays(null)).toEqual([]);
  });

  it("sync loads what the server lists and drops what went away", async () => {
    await syncExtensionFrontends([{ name: "a", module: mod(reg("a:p")) }, { name: "b" }]);
    expect(fe.isLoaded("a")).toBe(true);
    await syncExtensionFrontends([]);
    expect(fe.isLoaded("a")).toBe(false);
    expect(visibleOverlays(null)).toEqual([]);
  });
});
