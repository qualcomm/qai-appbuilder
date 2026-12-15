// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The `/` hint list: what it shows for what the user typed, and when Enter sends vs completes.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";

vi.mock("@/api/http", () => ({ apiJson: vi.fn() }));
vi.mock("@/composables/useExtensionFrontend", () => ({
  syncExtensionFrontends: vi.fn(async () => undefined),
}));

import {
  BUILTIN_COMMANDS,
  enterSendsAsIs,
  menuItems,
  slashContext,
} from "../slashCommandMenu";

const QPM = {
  name: "pkg-ext",
  label: "Package Manager",
  labels: { en: "Package Manager", "zh-CN": "包管理" },
  icon: "",
  description: "",
  actions: [],
  commands: [
    {
      name: "qpm",
      action: "open",
      description: "Open it",
      descriptions: { en: "Open it", "zh-CN": "打开它" },
      subcommands: [
        { name: "settings", description: "Settings", descriptions: { en: "Settings", "zh-CN": "设置" } },
        { name: "submit", description: "Submit" },
        { name: "help", description: "Usage" },
      ],
    },
    { name: "plain", action: "open", description: "No subs" },
  ],
};

const at = (text: string, caret = text.length) => slashContext(text, caret);
const labels = (text: string, entries: unknown[] = [QPM], locale = "en") =>
  menuItems(at(text), entries as never, locale).map((i) => i.label);

describe("when the menu applies", () => {
  it.each(["", "hello", "hello /help", " /help", "/usr/bin/x", "/路径", "/a\nb", "/qpm a b"])(
    "shows nothing for %j",
    (text) => {
      expect(labels(text)).toEqual([]);
    },
  );

  it("opens on a bare slash with every command", () => {
    const names = labels("/");
    for (const c of BUILTIN_COMMANDS) expect(names).toContain(c.name);
    expect(names).toContain("qpm");
    // built-ins first, then extensions
    expect(names.indexOf("help")).toBeLessThan(names.indexOf("qpm"));
  });

  it("looks only at the text before the caret", () => {
    // caret after `/mo`: only that is read, not the `/x` after it
    expect(menuItems(at("/model /x", 3), [] as never, "en").map((i) => i.label)).toEqual([
      "model",
      "models",
    ]);
  });
});

describe("narrowing as the user types", () => {
  it("/m lists the commands starting with m; the one /m stands for comes first", () => {
    // `m` is the alias of `model`, so it leads; `models` (and any other m-word) follows
    expect(labels("/m", [])).toEqual(["model", "models"]);
  });

  it("typing a full name lists it first, then the longer names that start with it", () => {
    expect(labels("/model", [])).toEqual(["model", "models"]);
  });

  it("the match is on the name prefix, case-insensitive", () => {
    expect(labels("/MOD", [])).toEqual(["model", "models"]);
    expect(labels("/q")).toEqual(["qpm"]);
  });

  it("an alias typed in full finds its command", () => {
    expect(labels("/ms", [])).toContain("models");
    expect(labels("/del", [])).toContain("delete");
  });

  it("nothing matches: nothing is shown (so the text goes on as a normal message)", () => {
    expect(labels("/zzz")).toEqual([]);
  });

  it("the explicit /<extension>:<command> form lists nothing", () => {
    expect(labels("/pkg-ext:q")).toEqual([]);
  });
});

describe("the subcommands", () => {
  it("a full extension command and a space list its subcommands", () => {
    expect(labels("/qpm ")).toEqual(["settings", "submit", "help"]);
  });

  it("narrows by the word typed after it", () => {
    expect(labels("/qpm s")).toEqual(["settings", "submit"]);
    expect(labels("/qpm se")).toEqual(["settings"]);
    expect(labels("/qpm x")).toEqual([]);
  });

  it("accepting a subcommand inserts the whole line", () => {
    const [settings] = menuItems(at("/qpm "), [QPM] as never, "en");
    expect(settings?.insert).toBe("/qpm settings");
  });

  it("a command without subcommands shows nothing after the space", () => {
    expect(labels("/plain ")).toEqual([]);
  });

  it("an unknown command shows nothing after the space", () => {
    expect(labels("/nope ")).toEqual([]);
  });

  it("/<extension>:<command> followed by a space names exactly that extension", () => {
    expect(labels("/pkg-ext:qpm ")).toEqual(["settings", "submit", "help"]);
    expect(labels("/other:qpm ")).toEqual([]);
  });

  it("past the subcommand (a second space) the menu is gone", () => {
    expect(labels("/qpm settings ")).toEqual([]);
  });
});

describe("rows", () => {
  it("accepting a command that needs an argument leaves a trailing space", () => {
    const [model] = menuItems(at("/model"), [] as never, "en");
    expect(model).toMatchObject({ label: "model", insert: "/model ", usage: "<n>", complete: false });
  });

  it("a command with no argument and no subcommands is complete", () => {
    const [help] = menuItems(at("/help"), [] as never, "en");
    expect(help).toMatchObject({ insert: "/help", complete: true });
  });

  it("a command with subcommands inserts a trailing space so the second list opens", () => {
    const [qpm] = menuItems(at("/qpm"), [QPM] as never, "en");
    expect(qpm).toMatchObject({ insert: "/qpm ", complete: false });
  });

  it("describes every row in the UI language, with the extension's own name", () => {
    expect(menuItems(at("/qpm"), [QPM] as never, "en")[0]?.description).toBe("Open it  (Package Manager)");
    expect(menuItems(at("/qpm"), [QPM] as never, "zh-CN")[0]?.description).toBe("打开它  (包管理)");
    expect(menuItems(at("/qpm "), [QPM] as never, "zh-CN")[0]?.description).toBe("设置");
    expect(menuItems(at("/qpm "), [QPM] as never, "en")[1]?.description).toBe("Submit");
  });

  it("every built-in command has a description in all three languages", () => {
    for (const c of BUILTIN_COMMANDS) {
      for (const lang of ["en", "zh-CN", "zh-TW"] as const) {
        expect(c.description[lang].trim(), `${c.name} ${lang}`).not.toBe("");
      }
    }
  });

  it("never lists a name twice (a built-in wins over an extension of the same name)", () => {
    const clash = { ...QPM, commands: [{ name: "help", action: "x", description: "mine" }] };
    const names = labels("/he", [clash]);
    expect(names).toEqual(["help"]);
    expect(menuItems(at("/help"), [clash] as never, "en")[0]?.description).not.toContain("mine");
  });
});

describe("Enter", () => {
  const item = (text: string) => menuItems(at(text), [QPM] as never, "en")[0];

  it("sends a complete command as typed", () => {
    expect(enterSendsAsIs("/help", item("/help"))).toBe(true);
    expect(enterSendsAsIs("/HELP ", item("/help"))).toBe(true);
  });

  it("completes a partial one instead of sending it", () => {
    expect(enterSendsAsIs("/he", item("/he"))).toBe(false);
  });

  it("completes a command that needs an argument instead of sending it bare", () => {
    expect(enterSendsAsIs("/model", item("/model"))).toBe(false);
  });

  it("completes a command that has subcommands (the user has not chosen one)", () => {
    expect(enterSendsAsIs("/qpm", item("/qpm"))).toBe(false);
  });

  it("sends a chosen subcommand as typed, and completes a partial one", () => {
    const rows = menuItems(at("/qpm settings"), [QPM] as never, "en");
    expect(enterSendsAsIs("/qpm settings", rows[0])).toBe(true);
    expect(enterSendsAsIs("/qpm se", menuItems(at("/qpm se"), [QPM] as never, "en")[0])).toBe(false);
  });

  it("with no highlighted row, Enter is an ordinary send", () => {
    expect(enterSendsAsIs("/x", undefined)).toBe(true);
  });
});

describe("the built-in list matches the chat box's commands", () => {
  it("covers every command and alias useChatCommands handles", () => {
    const source = readFileSync(resolve(__dirname, "../useChatCommands.ts"), "utf8");
    const handled = [...source.matchAll(/case "\/([a-z]+)":/g)].map((m) => m[1]!);
    const block = source.split("const TOP_LEVEL_ALIASES")[1]!.split("};")[0]!;
    const aliases = [...block.matchAll(/^\s*([a-z]+):\s*"([a-z]+)"/gm)];
    const known = new Set(BUILTIN_COMMANDS.flatMap((c) => [c.name, ...c.aliases]));
    // /cc and /oc are channel-only commands: the web chat shows a hint for them instead
    for (const name of handled.filter((n) => n !== "cc" && n !== "oc")) {
      expect(known.has(name), `/${name} is handled but not in the menu`).toBe(true);
    }
    for (const [, alias, target] of aliases) {
      const cmd = BUILTIN_COMMANDS.find((c) => c.name === target);
      expect(cmd?.aliases, `alias ${alias} -> ${target}`).toContain(alias);
    }
  });
});
