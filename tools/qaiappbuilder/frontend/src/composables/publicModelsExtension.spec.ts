// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The built-in public-models front end, loaded by the real extension loader.
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const apiJson = vi.fn(async (_m: string, path: string, _b?: any) => {
  if (path.endsWith("/public-models/host")) {
    return { download_dir: "C:/ws/models", release: "", chipset: "qualcomm-snapdragon-x-elite" };
  }
  if (path.endsWith("/ai-hub/host")) {
    return { default_site: "china", has_token: { china: true, global: false }, download_dir: "C:/ws/models" };
  }
  if (path.endsWith("/releases")) return { items: ["0.70.0", "0.69.0"], selected: "" };
  if (path.includes("/ai-hub/devices")) return { devices: [] };
  if (path.includes("/packages?")) {
    const item = { runtime: "onnx", precision: "float", chipset: "", chipset_name: "", qairt: "2.51.0.1" };
    return {
      model_id: "net",
      release: "0.70.0",
      items: [
        { ...item, file: "a.zip", folder: "", files: [] },
        { ...item, file: "b.zip", folder: "C:/ws/models/net", files: ["C:/ws/models/net/net.onnx"] },
      ],
    };
  }
  if (path.includes("/models?")) {
    const row = { id: "net", name: "Net", use_case: "image_classification", runtimes: ["onnx"] };
    return { release: "0.70.0", items: [{ ...row, available: true }], total: 1, page: 1, pages: 1, use_cases: [] };
  }
  if (path.includes("/tasks?")) {
    const task = { id: "t1", model_id: "net", runtime: "onnx", precision: "float", state: "running", size: 2097152, received: 1048576 };
    return { items: [task], total: 1, page: 1, pages: 1, active: false };
  }
  return {};
});
vi.mock("@/api/http", () => ({ apiJson: (m: string, p: string, b?: unknown) => apiJson(m, p, b), apiUpload: vi.fn() }));
vi.mock("@/api/sse", () => ({ apiSSE: vi.fn() }));
vi.mock("@/composables/chat/usePendingChatSubmit", () => ({ enqueueChatFill: vi.fn(), enqueueChatSubmit: vi.fn() }));
vi.mock("@/composables/useToast", () => ({ useToast: () => ({}) }));
vi.mock("@/stores/ui", () => ({ useUiStore: () => ({ locale: "zh-CN" }) }));
vi.mock("@/locales", () => ({ getAppI18nGlobal: () => ({ mergeLocaleMessage: vi.fn(), t: (k: string) => k }) }));

import { modeToolbarOf, visibleOverlays } from "./extensionRegistry";
import { loadExtensionFrontend, useExtensionFrontend } from "./useExtensionFrontend";

describe("public-models panel", () => {
  it("lists models, downloads a package, hands a file to AI Hub and saves settings", async () => {
    const source = readFileSync("../factory/extensions/public-models/frontend/index.js", "utf-8");
    await loadExtensionFrontend("public-models", `data:text/javascript;charset=utf-8,${encodeURIComponent(source)}`);
    expect(useExtensionFrontend().errorOf("public-models")).toBe("");
    const other = readFileSync("../factory/extensions/ai-hub/frontend/index.js", "utf-8");
    await loadExtensionFrontend("ai-hub", `data:text/javascript;charset=utf-8,${encodeURIComponent(other)}`);

    const Toolbar = modeToolbarOf("public-models") as any;
    const bar = mount(Toolbar, { props: { tab: {}, shell: "classic", exitable: true, exit: vi.fn(), fillPrompt: vi.fn() } });
    await bar.get('[data-testid="pmh-open"]').trigger("click");
    await flushPromises();
    const Panel = visibleOverlays(null).find((o) => o.id === "public-models:panel")!.component as any;
    const w = mount(Panel, { props: { open: true, shell: "classic" } });
    await flushPromises();

    // the library version is chosen above the list and stored at once
    await w.get('[data-testid="pmh-release"]').setValue("0.69.0");
    await flushPromises();
    const chosen = apiJson.mock.calls.find((c) => c[0] === "PUT")!;
    expect(chosen[1]).toBe("/api/extensions/public-models/config");
    expect(JSON.stringify(chosen[2])).toContain("0.69.0");

    await w.get('[data-testid="pmh-view"]').trigger("click");
    await flushPromises();
    const calls = () => apiJson.mock.calls.map((c) => c[1]);
    expect(calls().at(-1)).toContain("chipset=qualcomm-snapdragon-x-elite");
    // a downloaded ONNX file can go to the AI Hub panel
    await w.get('[data-testid="pmh-compile"]').trigger("click");
    expect(w.emitted("close")).toHaveLength(1);
    // the AI Hub panel opens by itself, on the right tab, with the file filled in
    const target = visibleOverlays(null).find((o) => o.id === "ai-hub:panel")!;
    expect(target.open).toBe(true);
    const hub = mount(target.component as any, { props: { open: true, shell: "classic", ...target.props } });
    await flushPromises();
    expect((hub.get('[data-testid="aih-model"]').element as HTMLInputElement).value).toBe("C:/ws/models/net/net.onnx");
    expect(hub.get('[data-testid="aih-tab-compile"]').attributes("aria-selected")).toBe("true");
    hub.unmount();

    await w.get('[data-testid="pmh-download"]').trigger("click");
    await flushPromises();
    const post = apiJson.mock.calls.find((c) => c[1] === "/api/ext/public-models/downloads")!;
    expect(JSON.stringify(post[2])).toContain("a.zip");
    expect(w.get('[data-testid="pmh-task"]').text()).toContain("1 | 2 MB");
    expect(w.find('[data-testid="pmh-cancel"]').exists()).toBe(true);

    await w.get('[data-testid="pmh-tab-settings"]').trigger("click");
    await flushPromises();
    await w.get('[data-testid="pmh-dir"]').setValue("D:/models");
    await w.get('[data-testid="pmh-save"]').trigger("click");
    await flushPromises();
    const put = apiJson.mock.calls.filter((c) => c[0] === "PUT").at(-1)!;
    expect(JSON.stringify(put[2])).toContain("D:/models");
    expect(JSON.stringify(put[2])).not.toContain("release");
    w.unmount();
    bar.unmount();
  });
});
