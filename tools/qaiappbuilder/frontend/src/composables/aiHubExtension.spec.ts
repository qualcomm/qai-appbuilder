// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The built-in ai-hub front end, loaded by the real extension loader.
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const rows = [
  { model_id: "m3", name: "squeezenet1_1_float", type: "QNN DLC", device: "Snapdragon X Elite CRD", origin: "compiled", intermediate: false },
  { model_id: "m1", name: "squeezenet1_1_float", type: "ONNX", device: null, origin: "uploaded", intermediate: false },
];
const apiJson = vi.fn(async (_m: string, path: string, _b?: any) => {
  if (path.endsWith("/host")) return { default_site: "china", download_dir: "C:/WoS_AI", has_token: { china: true, global: false }, chipset: "qualcomm-snapdragon-x-elite", release: "" };
  if (path.endsWith("/hub/releases")) return { items: ["0.70.0", "0.69.0"] };
  if (path.includes("/packages")) {
    const base = { runtime: "onnx", precision: "float", chipset: "", chipset_name: "", qairt: "2.51.0.1" };
    const done = { ...base, file: "b.zip", folder: "C:/ws/models/net", files: ["C:/ws/models/net/net.onnx"] };
  const prebuilt = { ...base, file: "c.zip", folder: "C:\\ws\\net\\hub\\v1\\net-dlc", files: ["C:\\ws\\net\\hub\\v1\\net-dlc\\net.dlc"] };
    return { model_id: "net", release: "0.70.0", items: [{ ...base, file: "a.zip", folder: "", files: [] }, done, prebuilt] };
  }
  if (path.includes("/hub/models?")) {
    const row = { id: "net", name: "Net", use_case: "image_classification", runtimes: ["onnx"], available: true };
    return { release: "0.70.0", items: [row], total: 1, page: 1, pages: 1, use_cases: [] };
  }
  if (path.includes("/hub/tasks?")) {
    const task = { id: "d1", model_id: "net", runtime: "onnx", precision: "float", state: "running", size: 2097152, received: 1048576, created_at: 0 };
    return { items: [task], total: 1, page: 1, pages: 1, active: false };
  }
  if (path.includes("/models?")) return { items: rows, total: 41, page: 1, pages: 3, types: ["ONNX", "QNN DLC"] };
  if (path.includes("/devices")) return { devices: [{ name: "Snapdragon X Elite CRD", system: "Windows", htp: "v73" }] };
  if (path.endsWith("/pick-file")) return { path: "C:/m/net.onnx" };
  if (path.endsWith("/pick-folder")) return { path: "E:/picked" };
  if (path.endsWith("/tasks/notices")) {
    const base = { kind: "profile", input: {}, created_at: new Date(2026, 11, 27, 9, 5).getTime() / 1000 };
    const done = { ...base, state: "done", title: "net-Device", output: { inference_ms: 1.4 } };
    return { items: [done, { ...base, state: "failed", title: "bad", error: "no memory" }], active: true };
  }
  if (path.endsWith("/report")) {
    const summary = {
      estimated_inference_time: 1423,
      warm_load_time: 158736,
      inference_memory_peak_range: [303104, 2750496],
      all_inference_times: [1763, 1505, 1423],
    };
    return { execution_summary: summary, execution_detail: [{ compute_unit: "NPU" }, { compute_unit: "NPU" }] };
  }
  if (path.includes("/tasks?")) {
    const page = Number(new URL("http://x" + path).searchParams.get("page"));
    const task = { id: "t1", kind: "profile", state: "done", created_at: new Date(2026, 11, 27, 9, 5).getTime() / 1000, title: "net-Device", input: {}, output: { layers_by_unit: {} } };
    return { items: [task], total: 11, page, pages: 2, active: false };
  }
  return { id: "t1" };
});
vi.mock("@/api/http", () => ({ apiJson: (m: string, p: string, b?: unknown) => apiJson(m, p, b), apiUpload: vi.fn() }));
vi.mock("@/api/sse", () => ({ apiSSE: vi.fn() }));
vi.mock("@/composables/chat/usePendingChatSubmit", () => ({ enqueueChatFill: vi.fn(), enqueueChatSubmit: vi.fn() }));
const toast = { success: vi.fn(), error: vi.fn() };
vi.mock("@/composables/useToast", () => ({ useToast: () => toast }));
vi.mock("@/stores/ui", () => ({ useUiStore: () => ({ locale: "zh-CN" }) }));
vi.mock("@/locales", () => ({ getAppI18nGlobal: () => ({ mergeLocaleMessage: vi.fn(), t: (k: string) => k }) }));

import { enqueueChatFill } from "@/composables/chat/usePendingChatSubmit";
import { modeToolbarOf, visibleOverlays } from "./extensionRegistry";
import { loadExtensionFrontend, useExtensionFrontend } from "./useExtensionFrontend";

describe("ai-hub panel", () => {
  it("lists models in column order and submits a profile job", async () => {
    const source = readFileSync("../factory/extensions/ai-hub/frontend/index.js", "utf-8");
    await loadExtensionFrontend("ai-hub", `data:text/javascript;charset=utf-8,${encodeURIComponent(source)}`);
    expect(useExtensionFrontend().errorOf("ai-hub")).toBe("");

    const Toolbar = modeToolbarOf("ai-hub") as any;
    const bar = mount(Toolbar, { props: { tab: {}, shell: "classic", exitable: true, exit: vi.fn(), fillPrompt: vi.fn() } });
    await flushPromises();
    // three buttons share one window; the site is chosen inside it, not here
    expect(bar.findAll("button").map((b) => b.attributes("data-testid"))).toEqual(
      ["mode-frame-exit", "aih-open-hub", "aih-open-cloud", "aih-open-settings"],
    );
    expect(bar.find("select").exists()).toBe(false);
    await bar.get('[data-testid="aih-open-cloud"]').trigger("click");
    await flushPromises();

    const Panel = visibleOverlays(null)[0]!.component as any;
    const w = mount(Panel, { props: { open: true, shell: "classic" } });
    await flushPromises();
    expect(w.findAll("th").slice(0, 4).map((c) => c.text())).toEqual(
      ["colId", "colName", "colType", "colDevice"].map((k) => "ext.ai_hub." + k),
    );
    const selected = () => w.findAll('[role="tab"][aria-selected="true"]').map((b) => b.attributes("data-testid"));
    expect(selected()).toEqual(["aih-tab-models"]);
    expect(w.get('[data-testid="aih-tab-models"]').classes()).toContain("aih-tab--active");
    const cells = w.findAll("tbody tr")[1]!.findAll("td");
    expect(cells[3]!.text()).toBe("None");
    expect(w.findAll('[data-testid="aih-download"]')).toHaveLength(1);

    // only a source model offers Compile; clicking an id copies it
    expect(w.findAll('[data-testid="aih-compile"]')).toHaveLength(1);
    // row actions are icons with the text as their tooltip
    const compile = w.get('[data-testid="aih-compile"]');
    expect([compile.text(), compile.attributes("title")]).toEqual(["", "ext.ai_hub.compile"]);
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await w.findAll('[data-testid="aih-id"]')[1]!.trigger("click");
    await flushPromises();
    expect(writeText).toHaveBeenCalledWith("m1");
    expect(w.get('[data-testid="aih-copied"]').text()).toBe("ext.ai_hub.copied");
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    await w.findAll('[data-testid="aih-id"]')[0]!.trigger("click");
    await flushPromises();
    expect(w.get('[data-testid="aih-copied"]').text()).toBe("ext.ai_hub.copyFailed");
    await w.get('[data-testid="aih-compile"]').trigger("click");
    await flushPromises();
    expect((w.get('[data-testid="aih-model"]').element as HTMLInputElement).value).toBe("m1");
    expect(w.find('[data-testid="aih-runtime"]').exists()).toBe(true);
    await w.get('[data-testid="aih-tab-models"]').trigger("click");
    await flushPromises();

    // "Profile" on a row moves to the form with the model id filled in
    await w.findAll("tbody tr")[0]!.findAll("button").at(-1)!.trigger("click");
    await flushPromises();
    expect((w.get('[data-testid="aih-model"]').element as HTMLInputElement).value).toBe("m3");
    // the device the model was compiled for is already chosen
    expect((w.get('[data-testid="aih-device"]').element as HTMLSelectElement).value).toBe("Snapdragon X Elite CRD");
    expect(w.get('[data-testid="aih-submit"]').attributes("disabled")).toBeUndefined();
    // the action sits in the footer, outside the scrolling body
    expect(w.find('[data-testid="aih-foot"] [data-testid="aih-submit"]').exists()).toBe(true);
    await w.get('[data-testid="aih-device"]').setValue("Snapdragon X Elite CRD");
    await w.get('[data-testid="aih-submit"]').trigger("click");
    await flushPromises();
    const post = apiJson.mock.calls.find((c) => c[1] === "/api/ext/ai-hub/profile")!;
    expect(post[0]).toBe("POST");
    expect(JSON.stringify(post[2])).toContain("m3");
    // keys are entered here: only the filled one is written, then verified
    await bar.get('[data-testid="aih-open-settings"]').trigger("click");
    await flushPromises();
    // a saved key is verified on opening; an unset one says so and cannot be deleted
    expect(w.find('[data-testid="aih-ok-china"]').exists()).toBe(true);
    expect(w.find('[data-testid="aih-key-global"]').exists()).toBe(false);
    expect(w.findAll('[role="tab"]')).toHaveLength(0);
    const yes = vi.spyOn(window, "confirm").mockReturnValue(true);
    await w.get('[data-testid="aih-del-china"]').trigger("click");
    await flushPromises();
    expect(JSON.stringify(apiJson.mock.calls.find((c) => c[0] === "PUT")![2])).toContain(`"api_token_china":null`);
    yes.mockRestore();
    apiJson.mockClear();
    await w.get('[data-testid="aih-site"]').setValue("global");
    await flushPromises();
    expect(w.get('[data-testid="aih-state-global"]').text()).toBe("ext.ai_hub.keyUnset");
    expect(w.find('[data-testid="aih-del-global"]').exists()).toBe(false);
    expect(apiJson.mock.calls.some((c) => c[0] === "PUT")).toBe(false); // nothing is stored until Save
    await w.get('[data-testid="aih-key-global"]').setValue(" new-key ");
    await w.get('[data-testid="aih-save"]').trigger("click");
    await flushPromises();
    const put = apiJson.mock.calls.find((c) => c[0] === "PUT")!;
    expect(put[1]).toBe("/api/extensions/ai-hub/config");
    expect(JSON.stringify(put[2])).toContain("api_token_global");
    expect(JSON.stringify(put[2])).not.toContain("api_token_china");
    expect(JSON.stringify(put[2])).toContain(`"default_site":"global"`);
    expect(apiJson.mock.calls.some((c) => c[1] === "/api/ext/ai-hub/check?site=global")).toBe(true);
    expect((w.get('[data-testid="aih-key-china"]').element as HTMLInputElement).value).toBe("");
    expect(w.find('[data-testid="aih-ok-china"]').exists()).toBe(false);
    // the download folder: a relative path is refused, a full one is saved alone
    const puts = () => apiJson.mock.calls.filter((c) => c[0] === "PUT");
    expect((w.get('[data-testid="aih-dir"]').element as HTMLInputElement).value).toBe("C:/WoS_AI");
    await w.get('[data-testid="aih-dir"]').setValue("models");
    await w.get('[data-testid="aih-save"]').trigger("click");
    await flushPromises();
    expect(puts()).toHaveLength(1);
    expect(w.get('[data-testid="aih-error"]').text()).toBe("ext.ai_hub.dirInvalid");
    await w.get('[data-testid="aih-dir"]').setValue("D:/models");
    await w.get('[data-testid="aih-save"]').trigger("click");
    await flushPromises();
    expect(JSON.stringify(puts()[1]![2])).toContain("D:/models");
    expect(JSON.stringify(puts()[1]![2])).not.toContain("api_token");
    // the folder dialog only fills the field; Save stores it
    await w.get('[data-testid="aih-browse-dir"]').trigger("click");
    await flushPromises();
    expect((w.get('[data-testid="aih-dir"]').element as HTMLInputElement).value).toBe("E:/picked");
    expect(puts()).toHaveLength(2);
    expect(w.get('[data-testid="aih-save"]').attributes("disabled")).toBeUndefined();
    // devices: searched locally, and a row carries its device to the form
    await bar.get('[data-testid="aih-open-cloud"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="aih-tab-devices"]').trigger("click");
    await flushPromises();
    expect(w.get('[data-testid="aih-device-pages"]').text()).toContain("1 | 1 (1");
    await w.get('[data-testid="aih-device-search"]').setValue("nothing");
    expect(w.find('[data-testid="aih-device-profile"]').exists()).toBe(false);
    await w.get('[data-testid="aih-device-search"]').setValue("v73");
    expect(w.findAll("tbody td").map((c) => c.text())).toContain("Windows");
    await w.get('[data-testid="aih-device-search"]').setValue("x_elite");
    await w.get('[data-testid="aih-device-profile"]').trigger("click");
    await flushPromises();
    expect((w.get('[data-testid="aih-device"]').element as HTMLSelectElement).value).toBe("Snapdragon X Elite CRD");

    // a local file: picked by the backend's dialog, and only an accepted type can be submitted
    const value = (id: string) => (w.get(`[data-testid="${id}"]`).element as HTMLInputElement).value;
    const submit = () => w.get('[data-testid="aih-submit"]').attributes("disabled");
    await w.get('[data-testid="aih-source"]').setValue("file");
    await w.get('[data-testid="aih-model"]').setValue("C:/m/net.txt");
    expect(submit()).toBeDefined();
    expect(w.get('[data-testid="aih-accepts"]').classes()).toContain("aih-err");
    await w.get('[data-testid="aih-browse"]').trigger("click");
    await flushPromises();
    expect(value("aih-model")).toBe("C:/m/net.onnx");
    expect(submit()).toBeUndefined();
    // each source keeps its own value
    await w.get('[data-testid="aih-source"]').setValue("id");
    expect(value("aih-model")).toBe(""); // the site changed: its model id is gone
    expect(w.find('[data-testid="aih-browse"]').exists()).toBe(false);
    // Model Hub: the same window with its own tabs
    await bar.get('[data-testid="aih-open-hub"]').trigger("click");
    await flushPromises();
    expect(w.findAll('[role="tab"]').map((b) => b.attributes("data-testid"))).toEqual(["aih-tab-hubModels", "aih-tab-hubTasks"]);
    apiJson.mockClear();
    await w.get('[data-testid="mh-release"]').setValue("0.69.0");
    await flushPromises();
    const chosen = apiJson.mock.calls.find((c) => c[0] === "PUT")!;
    expect(JSON.stringify(chosen[2])).toContain("0.69.0");
    await w.get('[data-testid="mh-view"]').trigger("click");
    await flushPromises();
    expect(apiJson.mock.calls.at(-1)![1]).toContain("/hub/models/net/packages?chipset=qualcomm-snapdragon-x-elite");
    // local conversion only writes the request into the chat box
    await w.get('[data-testid="mh-convert"]').trigger("click");
    expect((w.get('[data-testid="mh-publish"]').element as HTMLInputElement).checked).toBe(false);
    expect(w.find('[data-testid="mh-dataset"]').exists()).toBe(false); // FP16 needs no data
    // this computer is an X Elite, so it is the default target
    expect((w.get('[data-testid="mh-target"]').element as HTMLSelectElement).value).toBe("local");
    await w.get('[data-testid="mh-target"]').setValue("v81");
    await w.get('[data-testid="mh-precision"]').setValue("w8a8");
    await w.get('[data-testid="mh-dataset-folder"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="mh-convert-submit"]').trigger("click");
    const asked = vi.mocked(enqueueChatFill).mock.calls.at(-1)![0];
    expect(asked).toContain("C:/ws/models/net/net.onnx");
    expect(asked).toContain("W8A8");
    expect(asked).toContain("ext.ai_hub.askHtp: v81");
    expect(asked).toContain("E:/picked");
    expect(asked).toContain("ext.ai_hub.askNoPublish");
    expect(w.emitted("close")).toHaveLength(1);
    // a prebuilt NPU model can be packed for App Builder; a source model is converted instead
    expect(w.findAll('[data-testid="mh-import"]')).toHaveLength(1);
    await w.get('[data-testid="mh-import"]').trigger("click");
    await w.get('[data-testid="mh-import-submit"]').trigger("click");
    const packing = vi.mocked(enqueueChatFill).mock.calls.at(-1)![0];
    expect(packing).toContain("ext.ai_hub.askImport");
    expect(packing).toContain("--workdir C:/ws/net\n");
    expect(packing).toContain("--metadata C:/ws/net/hub/v1/net-dlc/metadata.json");
    expect(w.emitted("close")).toHaveLength(2);
    // a downloaded file goes to the compile form of the same window
    await w.get('[data-testid="mh-compile"]').trigger("click");
    await flushPromises();
    expect(selected()).toEqual(["aih-tab-compile"]);
    expect(value("aih-source")).toBe("file");
    expect(value("aih-model")).toBe("C:/ws/models/net/net.onnx");
    // each button returns to where its section was left
    await bar.get('[data-testid="aih-open-hub"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="mh-download"]').trigger("click");
    await flushPromises();
    const started = apiJson.mock.calls.find((c) => c[1] === "/api/ext/ai-hub/hub/downloads")!;
    expect(JSON.stringify(started[2])).toContain("a.zip");
    expect(selected()).toEqual(["aih-tab-hubTasks"]);
    expect(w.get('[data-testid="mh-task"]').text()).toContain("1 | 2 MB");
    expect(w.find('[data-testid="mh-cancel"]').exists()).toBe(true);
    await bar.get('[data-testid="aih-open-cloud"]').trigger("click");
    await flushPromises();
    expect(selected()).toEqual(["aih-tab-compile"]);

    // tasks: paging, search, report download, delete and clear
    const calls = (start: string) => apiJson.mock.calls.filter((c) => c[1].startsWith("/api/ext/ai-hub/tasks" + start));
    await w.get('[data-testid="aih-tab-tasks"]').trigger("click");
    await flushPromises();
    expect(selected()).toEqual(["aih-tab-tasks"]);
    expect(w.get('[data-testid="aih-task-head"]').find('[data-testid="aih-task-search"]').exists()).toBe(true);
    await w.get('[data-testid="aih-task-kind"]').setValue("compile");
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(apiJson.mock.calls.at(-1)![1]).toContain("kind=compile");
    await w.get('[data-testid="aih-task-kind"]').setValue("");
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(w.get('[data-testid="aih-task-time"]').text()).toBe("2026-12-27 09:05");
    // the actions are icons: the text is their tooltip
    const report = w.get('[data-testid="aih-report"]');
    expect(report.element.parentElement!.getAttribute("data-testid")).toBe("aih-actions-result");
    const common = w.get('[data-testid="aih-actions-common"]');
    expect(common.find('[data-testid="aih-remove"]').exists()).toBe(true);
    expect(report.text()).toBe("");
    expect(report.attributes("title")).toBe("ext.ai_hub.report");
    expect(w.get('[data-testid="aih-task-pages"]').text()).toContain("1 | 2 (11");
    await w.get('[data-testid="aih-task-next"]').trigger("click");
    await new Promise((r) => setTimeout(r, 5));
    await flushPromises();
    expect(calls("?").at(-1)![1]).toContain("page=2");
    await w.get('[data-testid="aih-task-search"]').setValue("net");
    await new Promise((r) => setTimeout(r, 300));
    await flushPromises();
    expect(calls("?").at(-1)![1]).toContain("q=net&page=1");
    expect(calls("?").at(-1)![1]).toContain("site=china");

    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await w.get('[data-testid="aih-view"]').trigger("click");
    await flushPromises();
    const metrics = w.get('[data-testid="aih-metrics"]').text();
    expect(metrics).toContain("1.4 ms");
    expect(metrics).toContain("0 - 3 MB");
    expect(metrics).toContain("NPU 2");
    expect(w.get('[data-testid="aih-stages"]').text()).toContain("158.7 ms");
    expect(w.get('[data-testid="aih-stages"]').text()).toContain("1.5 ms");
    expect(w.find('[data-testid="aih-chart"]').exists()).toBe(true);
    await w.get('[data-testid="aih-back"]').trigger("click");
    await w.get('[data-testid="aih-report"]').trigger("click");
    await flushPromises();
    expect(calls("/t1/report")).toHaveLength(2);
    expect(click).toHaveBeenCalledOnce();

    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await w.get('[data-testid="aih-remove"]').trigger("click");
    await flushPromises();
    const deletes = () => apiJson.mock.calls.filter((c) => c[0] === "DELETE").map((c) => c[1]);
    expect(deletes()).toEqual([]);
    confirm.mockReturnValue(true);
    await w.get('[data-testid="aih-remove"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="aih-clear"]').trigger("click");
    await flushPromises();
    expect(deletes()).toEqual(["/api/ext/ai-hub/tasks/t1", "/api/ext/ai-hub/tasks?site=china"]);
    w.unmount();
    bar.unmount();

    // jobs that ended are announced with sticky toasts, from the start of the app
    await visibleOverlays(null)[0]!.onAppMounted!();
    await flushPromises();
    expect(toast.success.mock.calls[0]![0]).toContain("net-Device");
    expect(toast.success.mock.calls[0]![0]).toContain("1.4 ms");
    expect(toast.success.mock.calls[0]![1]).toBe(0);
    expect(toast.error.mock.calls[0]![0]).toContain("no memory");
  });
});
