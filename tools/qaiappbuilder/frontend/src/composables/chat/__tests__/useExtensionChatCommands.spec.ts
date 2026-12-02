// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// Slash commands declared by extensions: finding the owner, running its action, what the chat shows,
// and the cases that must NOT reach the model.

import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/api/errors";

const apiJson = vi.fn();
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
vi.mock("@/composables/useExtensionFrontend", () => ({
  syncExtensionFrontends: vi.fn(async () => undefined),
}));
const uiState = { locale: "en" };
vi.mock("@/stores/ui", () => ({ useUiStore: () => uiState }));

import {
  commandArg,
  commandWord,
  useExtensionChatCommands,
  type ExtensionCommandIo,
} from "../useExtensionChatCommands";
import {
  __resetExtensionModesForTests,
  useExtensionModes,
} from "@/composables/useExtensionModes";

const entry = (name: string, label: string, commands: unknown[], extra: object = {}) => ({
  name,
  label,
  icon: "",
  description: "",
  actions: [],
  ...extra,
  commands,
});
const cmd = (name: string, action = "run", description = `does ${name}`) => ({
  name,
  action,
  description,
});

function serve(entries: unknown[], onAction?: (url: string, body: any) => unknown) {
  apiJson.mockImplementation(async (method: string, url: string, body?: any) => {
    if (method === "GET" && url === "/api/extensions/ui") return { extensions: entries };
    if (method === "POST" && url.includes("/actions/")) {
      return onAction ? onAction(url, body) : { ok: true, message: "", prompt: "", open_panel: "" };
    }
    throw new Error(`unexpected ${method} ${url}`);
  });
}

function io(over: Partial<ExtensionCommandIo> = {}) {
  // `order` records the visible chat lines in the sequence they were shown
  const order: string[] = [];
  const calls = {
    echo: vi.fn(() => void order.push("echo")),
    reply: vi.fn((text: string) => void order.push(`reply:${text}`)),
    sendPrompt: vi.fn(),
    leave: vi.fn(),
    order,
  };
  const value: ExtensionCommandIo = {
    echo: calls.echo,
    reply: calls.reply,
    sendPrompt: calls.sendPrompt,
    leaveBuiltInMode: calls.leave,
    tabId: "t1",
    conversationId: "c1",
    text: {
      notAvailable: (n) => `GONE ${n}`,
      failed: (n, e) => `FAILED ${n}: ${e}`,
    },
    ...over,
  };
  return { value, calls };
}

beforeEach(() => {
  apiJson.mockReset();
  __resetExtensionModesForTests();
  uiState.locale = "en";
});

describe("parsing the typed line", () => {
  it.each([
    ["/qpm", "qpm", ""],
    ["/QPM  settings  now ", "qpm", "settings now"],
    ["  /ext:qpm go", "ext:qpm", "go"],
  ])("%j -> word %j, arg %j", (line, word, arg) => {
    expect(commandWord(line)).toBe(word);
    expect(commandArg(line)).toBe(arg);
  });
});

describe("running a command", () => {
  it("runs the owner's action with the text after the name, the language and the conversation", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm", "open")])]);
    const { value } = io();
    expect(await useExtensionChatCommands().run("/qpm settings  now", value)).toBe(true);
    const post = apiJson.mock.calls.find((c) => c[0] === "POST")!;
    expect(post[1]).toBe("/api/extensions/pkg/actions/open");
    expect(post[2]).toEqual({
      values: {},
      conversation_id: "c1",
      tab_id: "t1",
      lang: "en",
      arg: "settings now",
    });
  });

  it("shows the action's message as the reply and does not send anything to the model", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => ({
      ok: true,
      message: "hello there",
      prompt: "",
      open_panel: "",
    }));
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(calls.reply).toHaveBeenCalledWith("hello there");
    expect(calls.sendPrompt).not.toHaveBeenCalled();
  });

  it("sends the action's prompt as the user's next message", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => ({
      ok: true,
      message: "",
      prompt: "list my SRs",
      open_panel: "",
    }));
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(calls.sendPrompt).toHaveBeenCalledWith("list my SRs");
  });

  it("does not send a prompt when the action failed, and says it failed", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => ({
      ok: false,
      message: "no key",
      prompt: "ignored",
      open_panel: "",
    }));
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(calls.sendPrompt).not.toHaveBeenCalled();
    expect(calls.reply).toHaveBeenCalledWith("FAILED qpm: no key");
  });

  it("selects the extension for the tab and asks for its panel when the action says so", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => ({
      ok: true,
      message: "",
      prompt: "",
      open_panel: "guide",
    }));
    const modes = useExtensionModes();
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(modes.selectedFor("t1")?.name).toBe("pkg"); // the mode: its prompt joins the next turns
    expect(modes.panelRequest.value).toMatchObject({ tabId: "t1", extension: "pkg", panel: "guide" });
    expect(calls.leave).toHaveBeenCalledTimes(1); // a built-in mode is left, like picking from the menu
  });

  it("does not touch the mode when no panel is asked for", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => ({ ok: true, message: "x", prompt: "", open_panel: "" }));
    const modes = useExtensionModes();
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(modes.selectedFor("t1")).toBeNull();
    expect(calls.leave).not.toHaveBeenCalled();
  });
});

describe("the order of the chat lines", () => {
  it("shows what the user typed BEFORE the reply", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => ({
      ok: true,
      message: "usage",
      prompt: "",
      open_panel: "",
    }));
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm help", value);
    expect(calls.order).toEqual(["echo", "reply:usage"]);
  });

  it("echoes once even when the answer is an error", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => {
      throw new Error("boom");
    });
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(calls.order).toEqual(["echo", "reply:FAILED qpm: boom"]);
  });

  it("echoes before the line that says the command is gone", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => {
      throw new ApiError({ type: "not_found", code: "x", message: "x" }, 404);
    });
    const { value, calls } = io();
    await useExtensionChatCommands().run("/qpm", value);
    expect(calls.order).toEqual(["echo", "reply:GONE qpm"]);
  });

  it("does not echo a line that is not an extension command (the model gets it as is)", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])]);
    const { value, calls } = io();
    expect(await useExtensionChatCommands().run("/nothing", value)).toBe(false);
    expect(calls.echo).not.toHaveBeenCalled();
  });
});

describe("what is not an extension command", () => {
  it("leaves an unknown name to the caller (it goes to the model like any text)", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])]);
    const { value, calls } = io();
    expect(await useExtensionChatCommands().run("/nothing", value)).toBe(false);
    expect(apiJson.mock.calls.some((c) => c[0] === "POST")).toBe(false);
    expect(calls.reply).not.toHaveBeenCalled();
  });

  it.each(["/", "/ x", "/路径", "/a/b", "/UPPER case?"])("does not even look up %j", async (line) => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])]);
    const { value } = io();
    expect(await useExtensionChatCommands().run(line, value)).toBe(false);
  });

  it("finds nothing when no extension declares commands", async () => {
    serve([entry("pkg", "Pkg", [])]);
    const { value } = io();
    expect(await useExtensionChatCommands().run("/qpm", value)).toBe(false);
  });
});

describe("the list is not there yet", () => {
  it("waits for the first fetch instead of treating the command as a question", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    apiJson.mockImplementation(async (method: string, url: string) => {
      if (url === "/api/extensions/ui") {
        await gate;
        return { extensions: [entry("pkg", "Pkg", [cmd("qpm")])] };
      }
      return { ok: true, message: "hi", prompt: "", open_panel: "" };
    });
    const { value, calls } = io();
    const pending = useExtensionChatCommands().run("/qpm", value);
    release();
    expect(await pending).toBe(true);
    expect(calls.reply).toHaveBeenCalledWith("hi");
  });

  it("gives up waiting after a while (a slow or dead server must not freeze the chat box)", async () => {
    vi.useFakeTimers();
    try {
      apiJson.mockImplementation(() => new Promise(() => undefined)); // never answers
      const { value } = io();
      const pending = useExtensionChatCommands().run("/qpm", value);
      await vi.advanceTimersByTimeAsync(3500);
      expect(await pending).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("treats a failed fetch as 'no commands'", async () => {
    apiJson.mockRejectedValue(new Error("offline"));
    const { value } = io();
    expect(await useExtensionChatCommands().run("/qpm", value)).toBe(false);
  });
});

describe("an extension that went away", () => {
  const gone = () =>
    new ApiError({ type: "not_found", code: "extensions.action_not_found", message: "x" }, 404);

  it("says the command is gone, refreshes the list, and does not send it to the model", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => {
      throw gone();
    });
    const { value, calls } = io();
    expect(await useExtensionChatCommands().run("/qpm", value)).toBe(true);
    expect(calls.reply).toHaveBeenCalledWith("GONE qpm");
    // the list was fetched again so the command disappears
    const lists = apiJson.mock.calls.filter((c) => c[1] === "/api/extensions/ui");
    expect(lists.length).toBeGreaterThanOrEqual(2);
  });

  it("reports any other error without sending the text to the model", async () => {
    serve([entry("pkg", "Pkg", [cmd("qpm")])], () => {
      throw new Error("boom");
    });
    const { value, calls } = io();
    expect(await useExtensionChatCommands().run("/qpm", value)).toBe(true);
    expect(calls.reply).toHaveBeenCalledWith("FAILED qpm: boom");
  });
});

describe("two extensions, one name", () => {
  // The host already gave the bare name to one extension; the list only carries the owner's.
  const entries = [
    entry("alpha-ext", "Alpha", [cmd("demo", "a")]),
    entry("zeta-ext", "Zeta", []),
  ];

  it("runs the owner's action for the bare name", async () => {
    serve(entries);
    const { value } = io();
    await useExtensionChatCommands().run("/demo", value);
    expect(apiJson.mock.calls.find((c) => c[0] === "POST")![1]).toBe("/api/extensions/alpha-ext/actions/a");
  });

  it("/<extension>:<name> always names that extension, and only that one", async () => {
    serve(entries);
    const { value } = io();
    expect(await useExtensionChatCommands().run("/alpha-ext:demo", value)).toBe(true);
    expect(await useExtensionChatCommands().run("/zeta-ext:demo", value)).toBe(false);
    expect(await useExtensionChatCommands().run("/nobody:demo", value)).toBe(false);
  });
});

describe("/help", () => {
  it("lists every command with its description in the UI language and the exact way to name it", async () => {
    serve([
      entry(
        "pkg",
        "Pkg",
        [{ name: "qpm", action: "run", description: "Open it", descriptions: { en: "Open it", "zh-CN": "打开它" } }],
        { labels: { en: "Package Manager", "zh-CN": "包管理" } },
      ),
    ]);
    await useExtensionModes().refreshEntries();
    const help = useExtensionChatCommands();
    expect(help.helpText("Extension commands")).toBe(
      "Extension commands\n\n  /qpm\n    Open it  (Package Manager; /pkg:qpm)",
    );
    uiState.locale = "zh-CN";
    expect(help.helpText("扩展命令")).toContain("打开它  (包管理; /pkg:qpm)");
  });

  it("is empty when no extension has a command (the built-in help is unchanged)", async () => {
    serve([entry("pkg", "Pkg", [])]);
    await useExtensionModes().refreshEntries();
    expect(useExtensionChatCommands().helpText("Extension commands")).toBe("");
  });
});

describe("disabling and enabling", () => {
  it("a command stops working the moment the refreshed list no longer has it, and returns with it", async () => {
    const modes = useExtensionModes();
    serve([entry("pkg", "Pkg", [cmd("qpm")])]);
    await modes.refreshEntries();
    expect(modes.findCommand("/qpm")).not.toBeNull();
    serve([]); // disabled
    await modes.refreshEntries();
    expect(modes.findCommand("/qpm")).toBeNull();
    expect(await useExtensionChatCommands().run("/qpm", io().value)).toBe(false);
    serve([entry("pkg", "Pkg", [cmd("qpm")])]); // enabled again
    await modes.refreshEntries();
    expect(modes.findCommand("/qpm")).not.toBeNull();
  });

  it("an extension that is no longer loaded loses its mode on that tab", async () => {
    const modes = useExtensionModes();
    serve([entry("pkg", "Pkg", [cmd("qpm")])]);
    await modes.refreshEntries();
    modes.select("t1", "pkg");
    serve([]);
    await modes.refreshEntries();
    expect(modes.selectedFor("t1")).toBeNull();
  });
});
