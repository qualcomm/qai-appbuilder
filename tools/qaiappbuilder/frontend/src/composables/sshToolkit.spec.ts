// The built-in ssh-toolkit front end, loaded by the real extension loader.
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

let installState = "empty";
const card = (id: string, host: string, port: number) => ({
  id, name: "", host, ssh_port: 22, username: "u", auth_method: "password", key_path: "",
  remote_port: port, enable_sso: true, release_tag: "", install_dir: "~/qaiappbuilder",
  remember_password: true, has_password: false,
});
const instance = (id: string, host: string, port: number, state: string) =>
  ({ instance_id: id, server_id: id, host, port, state, error_message: "" });
let listed: any[] = [];
let found: any[] = [];
let stopResult: any = { stopped: true, processes: [] };
let records: any[] = [];
const apiJson = vi.fn(async (m: string, path: string, b?: any) => {
  if (path.endsWith("/releases")) return { releases: [{ tag: "v3.2.1" }, { tag: "v3.2.0" }] };
  if (path.endsWith("/instances")) return { instances: listed };
  if (path.endsWith("/servers")) return { servers: records };
  if (path.includes("/servers/")) return m === "PUT" ? { has_password: Boolean(b.remember_password && b.password) } : {};
  if (path.includes("/local-ports/")) return { in_use: path.endsWith("/8989"), by_instance: "" };
  if (path.endsWith("/installation")) return { state: installState, version: "3.2.0", running: false, processes: found };
  if (m === "DELETE" && path.includes("/instances/")) return stopResult;
  if (path.endsWith("/connect")) return { success: true, message: "" };
  return { local_url: "http://localhost:28688/chat" };
});
const called = (method: string, path: string) =>
  apiJson.mock.calls.filter((c) => c[0] === method && c[1] === "/api/ext/ssh-toolkit" + path);
vi.mock("@/api/http", () => ({ apiJson: (m: string, p: string, b?: unknown) => apiJson(m, p, b), apiUpload: vi.fn() }));
const apiSSE = vi.fn(async (_p: string, h: any, _o?: unknown) => {
  const id = (_o as any).body.server_id;
  listed = [{ instance_id: id, server_id: id, host: "10.0.0.1", port: 28688, state: _p.endsWith("/start") ? "running" : "installed", error_message: "" }];
  h.onProgress({ line: "[upload] 50%", percent: 40 });
  h.onDone({ local_url: "http://localhost:28688/chat" });
});
vi.mock("@/api/sse", () => ({ apiSSE: (p: string, h: any, o: unknown) => apiSSE(p, h, o) }));
vi.mock("@/composables/chat/usePendingChatSubmit", () => ({ enqueueChatFill: vi.fn(), enqueueChatSubmit: vi.fn() }));
vi.mock("@/composables/useToast", () => ({ useToast: () => ({}) }));
vi.mock("@/stores/ui", () => ({ useUiStore: () => ({ locale: "zh-CN" }) }));
vi.mock("@/locales", () => ({ getAppI18nGlobal: () => ({ mergeLocaleMessage: vi.fn(), t: (k: string) => k }) }));

import { modeToolbarOf, visibleComposerActions, visibleOverlays } from "./extensionRegistry";
import { loadExtensionFrontend, useExtensionFrontend } from "./useExtensionFrontend";

describe("ssh-toolkit panel", () => {
  it("renders, lists releases, installs and starts", async () => {
    const source = readFileSync("../factory/extensions/ssh-toolkit/frontend/index.js", "utf-8");
    await loadExtensionFrontend("ssh-toolkit", `data:text/javascript;charset=utf-8,${encodeURIComponent(source)}`);
    expect(useExtensionFrontend().errorOf("ssh-toolkit")).toBe("");
    // nothing permanent in the composer: the toolbar shows only while the extension is selected
    expect(visibleComposerActions.value).toEqual([]);
    const Toolbar = modeToolbarOf("ssh-toolkit") as any;
    let bar: any;
    const exit = vi.fn();
    bar = mount(Toolbar, { props: { tab: {}, shell: "classic", exitable: true, exit, fillPrompt: vi.fn() } });
    await bar.get('[data-testid="ssh-toolkit-deploy"]').trigger("click");
    expect(visibleOverlays(null)[0]!.open).toBe(true);
    await bar.get('[data-testid="mode-frame-exit"]').trigger("click");
    expect(exit).toHaveBeenCalled();
    const Panel = visibleOverlays(null)[0]!.component as any;
    const opened = vi.spyOn(window, "open").mockReturnValue(null);
    const w = mount(Panel, { props: { open: true, shell: "classic" } });
    await flushPromises();
    expect(w.text()).toContain("v3.2.1");
    await w.get('[data-testid="ssh-host"]').setValue("10.0.0.1");
    await w.get('[data-testid="ssh-username"]').setValue("u");
    await w.get('[data-testid="ssh-authRef"]').setValue("secret");
    await w.get('[data-testid="ssh-releaseTag"]').setValue("v3.2.0");
    await w.get('[data-testid="ssh-connect"]').trigger("click");
    await w.get('[data-testid="ssh-save"]').trigger("click");
    await w.get('[data-testid="ssh-install"]').trigger("click");
    await flushPromises();
    expect(apiSSE.mock.calls[0]![0]).toBe("/api/ext/ssh-toolkit/install");
    expect((apiSSE.mock.calls[0]![2] as any).body).toMatchObject({ host: "10.0.0.1", auth_ref: "secret", release_tag: "v3.2.0", remote_port: 28688, remote_install_dir: "~/qaiappbuilder" });
    expect(w.get('[data-testid="ssh-log"]').text()).toContain("[upload] 50%");
    // the card is saved on the backend, which keeps the password (on by default)
    const saved = apiJson.mock.calls.filter((c) => c[0] === "PUT").at(-1)!;
    expect(saved[2]).toMatchObject({ host: "10.0.0.1", password: "secret", remember_password: true });
    expect((apiSSE.mock.calls[0]![2] as any).body.server_id).toBe(String(saved[1]).split("/").at(-1));
    await w.get('[data-testid="ssh-remember"]').setValue(false);
    await flushPromises();
    expect(apiJson.mock.calls.filter((c) => c[0] === "PUT").at(-1)![2]).toMatchObject({ remember_password: false });
    expect(w.find('[data-testid="ssh-port-busy"]').exists()).toBe(false);
    await w.get('[data-testid="ssh-remotePort"]').setValue("8989");
    expect(w.find('[data-testid="ssh-port-busy"]').exists()).toBe(true);
    await w.get('[data-testid="ssh-remotePort"]').setValue("28688");
    await w.get('[data-testid="ssh-start"]').trigger("click");
    await flushPromises();
    expect(opened).toHaveBeenCalledWith("http://localhost:28688/chat", "_blank");
    expect(w.find('[data-testid="ssh-open-blocked"]').exists()).toBe(true);

    // a run that ended while the window was hidden is flagged on the toolbar button;
    // looking at it and closing clears the flag, the log stays
    expect(visibleOverlays(null)[0]!.dismissible).toBe(false);
    await w.setProps({ open: false });
    const deploy = bar.get('[data-testid="ssh-toolkit-deploy"]');
    expect(deploy.text()).toContain("✓");
    expect(deploy.attributes("style")).toContain("dashed");
    await w.setProps({ open: true });
    expect(deploy.attributes("aria-pressed")).toBe("true");
    await w.get('[data-testid="ssh-close"]').trigger("click");
    expect(w.emitted("close")).toHaveLength(1);
    await w.setProps({ open: false });
    expect(deploy.text()).not.toContain("✓");
    expect(deploy.attributes("style") ?? "").not.toContain("dashed");
    await w.setProps({ open: true });
    expect(w.get('[data-testid="ssh-log"]').text()).toContain("[upload] 50%");

    // a click elsewhere closes it; clicks inside and on the toolbar button do not
    const closes = () => w.emitted("close")?.length ?? 0;
    const count = closes();
    document.body.appendChild(w.element);
    w.get('[data-testid="ssh-host"]').element.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    document.body.appendChild(bar.element);
    bar.get('[data-testid="ssh-toolkit-deploy"]').element.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    expect(closes()).toBe(count);
    document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    expect(closes()).toBe(count + 1);

    // an existing installation is reported with its version and nothing runs until chosen
    // running: no install button until the service is stopped
    expect(w.find('[data-testid="ssh-install"]').exists()).toBe(false);
    listed = [{ ...listed[0], state: "stopped" }];
    await w.setProps({ open: false });
    await w.setProps({ open: true });
    await flushPromises();
    installState = "installed";
    const before = apiSSE.mock.calls.length;
    await w.get('[data-testid="ssh-install"]').trigger("click");
    await flushPromises();
    expect(w.get('[data-testid="ssh-found"]').text()).toContain("v3.2.0");
    expect(apiSSE.mock.calls.length).toBe(before);
    vi.spyOn(window, "confirm").mockReturnValue(false);
    await w.get('[data-testid="ssh-reinstall-clean"]').trigger("click");
    expect(apiSSE.mock.calls.length).toBe(before);
    await w.get('[data-testid="ssh-reinstall-keep"]').trigger("click");
    await flushPromises();
    expect((apiSSE.mock.calls.at(-1)![2] as any).body).toMatchObject({ reinstall: "keep_data" });
    expect(w.find('[data-testid="ssh-found"]').exists()).toBe(false);
  });

  it("shows each server's state and offers one set of buttons for it", async () => {
    records = [card("run", "b", 28688), card("stop", "c", 8989), card("new", "d", 28688), card("bad", "e", 28688), card("busy", "f", 28688)];
    listed = [
      instance("run", "b", 28688, "running"),
      instance("stop", "c", 8989, "stopped"),
      instance("new", "d", 28688, "unknown"),
      instance("bad", "e", 28688, "install_failed"),
      instance("busy", "f", 28688, "installing"),
    ];
    const Panel = visibleOverlays(null)[0]!.component as any;
    const w = mount(Panel, { props: { open: true, shell: "classic" } });
    await flushPromises();
    const lines = () => w.findAll('[data-testid="ssh-status"]');
    const buttons = lines().map((line) => line.findAll("button").map((b) => b.attributes("data-testid")!.replace(/^ssh-(instance-)?/, "")));
    expect(buttons).toEqual([
      ["open", "stop", "refresh"],
      ["start", "install", "refresh"],
      ["install", "refresh"],
      ["install", "refresh"],
      [],
    ]);
    expect(lines()[0]!.text()).toContain(":28688");
    expect(w.findAll('[data-testid="ssh-install"]')).toHaveLength(3); // never two on a card

    // the card's login goes with the request
    const all = listed;
    await lines()[1]!.get('[data-testid="ssh-start"]').trigger("click");
    await flushPromises();
    expect((apiSSE.mock.calls.at(-1)![2] as any).body).toMatchObject({ host: "c", server_id: "stop" });
    listed = all; // the stand-in run replaced the list
    await w.setProps({ open: false });
    await w.setProps({ open: true });
    await flushPromises();

    // installing next to a running AppBuilder is refused
    found = [{ pid: 7, port: 8989, directory: "/home/u/other" }];
    const before = apiSSE.mock.calls.length;
    await lines()[2]!.get('[data-testid="ssh-install"]').trigger("click");
    await flushPromises();
    expect(apiSSE.mock.calls.length).toBe(before);
    expect(w.text()).toContain("PID 7 :8989 /home/u/other");
    found = [];

    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    confirm.mockClear();
    const remove = () => w.findAll('[data-testid="ssh-remove-server"]');
    await remove()[4]!.trigger("click"); // being installed
    await remove()[2]!.trigger("click"); // unknown: asks, answered no
    await flushPromises();
    expect(called("DELETE", "/servers/busy")).toHaveLength(0);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(called("DELETE", "/servers/new")).toHaveLength(0);

    // a stop that fails says so
    stopResult = { stopped: false, processes: [{ pid: 9, port: 28688, directory: "" }] };
    await remove()[0]!.trigger("click");
    await flushPromises();
    await w.get('[data-testid="ssh-remove-stop"]').trigger("click");
    await flushPromises();
    expect(called("DELETE", "/instances/run")).toHaveLength(1);
    expect(called("POST", "/instances/run/refresh")).toHaveLength(1);
    expect(called("DELETE", "/servers/run")).toHaveLength(0); // deleting is a second click
    expect(w.text()).toContain("PID 9 :28688");

    await remove()[0]!.trigger("click");
    await flushPromises();
    await w.get('[data-testid="ssh-remove-now"]').trigger("click");
    await flushPromises();
    expect(called("DELETE", "/servers/run")).toHaveLength(1);
    expect(remove()).toHaveLength(4);
    confirm.mockRestore();
  });
});
