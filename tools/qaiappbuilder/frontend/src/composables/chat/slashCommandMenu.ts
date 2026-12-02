// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * The hint list under the chat box when the user types `/`.
 *
 * Pure functions, no DOM and no store, so the rules are easy to test:
 *   - typing `/` or `/m` lists the commands whose name starts with what was typed;
 *   - once the name is complete and followed by a space (`/qpm `), the list is that command's
 *     subcommands, narrowed by the word typed after it;
 *   - nothing is shown for ordinary text, or once the text has gone past the subcommand.
 *
 * It is a HINT. Nothing here runs a command: accepting an item only changes the text, and
 * what the text means is still decided by `useChatCommands` / the extension.
 */
import { resolveLocalizedText } from "@/composables/extensionText";
import type { ExtensionUiEntry } from "@/composables/useExtensionModes";

export interface MenuItem {
  /** What the row shows after `/`, e.g. `model` or `qpm settings`. */
  label: string;
  /** The text the input becomes when the row is accepted (always ends with a space or is final). */
  insert: string;
  description: string;
  /** A hint for an argument the command takes, e.g. `<n>`; `""` when none. */
  usage: string;
  /** `true`: accepting it completes a command the user can send as is (no argument needed). */
  complete: boolean;
}

export interface BuiltinCommand {
  name: string;
  /** Short names that run the same command (`m` for `model`). */
  aliases: string[];
  usage: string;
  /** Per UI locale. */
  description: Record<"en" | "zh-CN" | "zh-TW", string>;
  /** Words offered after the name, e.g. `/cc new`. */
  subcommands?: { name: string; description: Record<"en" | "zh-CN" | "zh-TW", string> }[];
}

/** The commands `useChatCommands` handles. Kept in step with its `TOP_LEVEL_ALIASES` table. */
export const BUILTIN_COMMANDS: readonly BuiltinCommand[] = [
  {
    name: "help",
    aliases: ["h"],
    usage: "",
    description: { en: "Show help", "zh-CN": "显示帮助", "zh-TW": "顯示說明" },
  },
  {
    name: "new",
    aliases: ["n"],
    usage: "",
    description: {
      en: "Save this conversation and start a new one",
      "zh-CN": "保存当前会话并开启新会话",
      "zh-TW": "儲存目前會話並開啟新會話",
    },
  },
  {
    name: "clear",
    aliases: ["cl"],
    usage: "",
    description: {
      en: "Delete this conversation's history and start a new one",
      "zh-CN": "删除当前会话历史并开启新会话",
      "zh-TW": "刪除目前會話歷史並開啟新會話",
    },
  },
  {
    name: "list",
    aliases: ["l"],
    usage: "[N]",
    description: {
      en: "List recent conversations",
      "zh-CN": "查看最近的历史会话",
      "zh-TW": "查看最近的歷史會話",
    },
  },
  {
    name: "use",
    aliases: ["u"],
    usage: "<n>",
    description: {
      en: "Switch to a conversation (number from /list)",
      "zh-CN": "切换到指定编号的历史会话",
      "zh-TW": "切換到指定編號的歷史會話",
    },
  },
  {
    name: "status",
    aliases: ["s"],
    usage: "",
    description: {
      en: "Show this conversation's status",
      "zh-CN": "查看当前会话状态",
      "zh-TW": "查看目前會話狀態",
    },
  },
  {
    name: "rename",
    aliases: ["rn"],
    usage: "<name>",
    description: {
      en: "Rename this conversation",
      "zh-CN": "重命名当前会话",
      "zh-TW": "重新命名目前會話",
    },
  },
  {
    name: "delete",
    aliases: ["del"],
    usage: "",
    description: {
      en: "Delete this conversation (cannot be undone)",
      "zh-CN": "删除当前会话（不可恢复）",
      "zh-TW": "刪除目前會話（不可恢復）",
    },
  },
  {
    name: "stop",
    aliases: ["st"],
    usage: "",
    description: { en: "Stop the current task", "zh-CN": "停止当前任务", "zh-TW": "停止目前任務" },
  },
  {
    name: "compact",
    aliases: ["c"],
    usage: "[rounds]",
    description: {
      en: "Trim this conversation's history",
      "zh-CN": "裁剪当前会话历史",
      "zh-TW": "裁剪目前會話歷史",
    },
  },
  {
    name: "model",
    aliases: ["m"],
    usage: "<n>",
    description: {
      en: "Switch model (number from /models; 0 follows the global setting)",
      "zh-CN": "切换模型（编号见 /models；0 跟随全局设置）",
      "zh-TW": "切換模型（編號見 /models；0 跟隨全域設定）",
    },
  },
  {
    name: "models",
    aliases: ["ms"],
    usage: "",
    description: {
      en: "List available models",
      "zh-CN": "查看所有可用模型",
      "zh-TW": "查看所有可用模型",
    },
  },
  {
    name: "reboot",
    aliases: ["r"],
    usage: "",
    description: {
      en: "Restart the QAI AppBuilder service",
      "zh-CN": "重新启动 QAI AppBuilder 服务",
      "zh-TW": "重新啟動 QAI AppBuilder 服務",
    },
  },
];

/** What the user typed, split for the menu. */
export interface SlashContext {
  /** Text after `/` up to the first space. */
  word: string;
  /** `true` once a space follows the word. */
  hasSpace: boolean;
  /** Text after the first space (the part being typed as a subcommand / argument). */
  rest: string;
}

/**
 * The menu only looks at a FIRST-line text that starts with `/` and where the caret is still in
 * the first word or in the one after it. A path (`/usr/bin`), or anything past a second word,
 * gets no menu.
 */
export function slashContext(text: string, caret: number): SlashContext | null {
  if (!text.startsWith("/")) return null;
  if (text.includes("\n")) return null;
  const before = text.slice(1, Math.min(caret, text.length));
  if (before.includes("\n")) return null;
  const space = before.indexOf(" ");
  const word = space < 0 ? before : before.slice(0, space);
  if (!/^[a-z0-9_:-]*$/i.test(word)) return null; // `/usr/bin`, `/路径`: not a command
  if (space < 0) return { word: word.toLowerCase(), hasSpace: false, rest: "" };
  const rest = before.slice(space + 1);
  if (rest.includes(" ")) return null; // past the subcommand: it is an argument now
  return { word: word.toLowerCase(), hasSpace: true, rest: rest.toLowerCase() };
}

function describe(description: Record<string, string> | undefined, fallback: string, locale: string): string {
  if (description && Object.keys(description).length > 0) {
    return resolveLocalizedText(description, locale) || fallback;
  }
  return fallback;
}

/** Everything the menu can offer: built-ins first, then each loaded extension's commands. */
function topLevel(entries: readonly ExtensionUiEntry[], locale: string): (MenuItem & { name: string; aliases: string[] })[] {
  const out: (MenuItem & { name: string; aliases: string[] })[] = BUILTIN_COMMANDS.map((c) => ({
    name: c.name,
    aliases: c.aliases,
    label: c.name,
    insert: `/${c.name}${c.usage ? " " : ""}`,
    description: describe(c.description, "", locale),
    usage: c.usage,
    complete: c.usage === "",
  }));
  const taken = new Set(BUILTIN_COMMANDS.flatMap((c) => [c.name, ...c.aliases]));
  for (const entry of entries) {
    const owner = describe(entry.labels, entry.label, locale);
    for (const c of entry.commands ?? []) {
      if (taken.has(c.name)) continue; // the host refuses such names; never list one twice
      taken.add(c.name);
      const subs = c.subcommands ?? [];
      out.push({
        name: c.name,
        aliases: [],
        label: c.name,
        insert: `/${c.name}${subs.length > 0 ? " " : ""}`,
        description: `${describe(c.descriptions, c.description, locale)}  (${owner})`,
        usage: "",
        complete: subs.length === 0,
      });
    }
  }
  return out;
}

/** The rows to show for `ctx`. Empty means: show nothing. */
export function menuItems(
  ctx: SlashContext | null,
  entries: readonly ExtensionUiEntry[],
  locale: string,
): MenuItem[] {
  if (ctx === null) return [];
  if (!ctx.hasSpace) {
    // `/qpm:` / `/ext:cmd` is the explicit form: list nothing, the user knows what they mean.
    if (ctx.word.includes(":")) return [];
    const all = topLevel(entries, locale);
    const starts = all.filter(
      (c) => c.name.startsWith(ctx.word) || c.aliases.some((a) => a === ctx.word),
    );
    // What was typed in full (a name or an alias: `/model`, `/m`) comes first, so Enter on it does
    // not turn `/model` into `/models`. The rest keep their order (the stable sort).
    const exact = (c: { name: string; aliases: string[] }): number =>
      c.name === ctx.word || c.aliases.includes(ctx.word) ? 0 : 1;
    return [...starts]
      .sort((a, b) => exact(a) - exact(b))
      .map(({ name: _n, aliases: _a, ...item }) => item);
  }
  // `/name ` -> the subcommands of that command.
  const subs = subcommandsOf(ctx.word, entries, locale);
  return subs.filter((s) => s.label.startsWith(ctx.rest));
}

function subcommandsOf(word: string, entries: readonly ExtensionUiEntry[], locale: string): MenuItem[] {
  const builtin = BUILTIN_COMMANDS.find((c) => c.name === word || c.aliases.includes(word));
  if (builtin !== undefined) {
    return (builtin.subcommands ?? []).map((s) => ({
      label: s.name,
      insert: `/${builtin.name} ${s.name}`,
      description: describe(s.description, "", locale),
      usage: "",
      complete: true,
    }));
  }
  const only = word.includes(":") ? word.slice(0, word.indexOf(":")) : "";
  const name = word.includes(":") ? word.slice(word.indexOf(":") + 1) : word;
  for (const entry of entries) {
    if (only && entry.name !== only) continue;
    const command = (entry.commands ?? []).find((c) => c.name === name);
    if (command === undefined) continue;
    return (command.subcommands ?? []).map((s) => ({
      label: s.name,
      insert: `/${word} ${s.name}`,
      description: describe(s.descriptions, s.description, locale),
      usage: "",
      complete: true,
    }));
  }
  return [];
}

/**
 * Should Enter send the line as it is (`true`) instead of accepting the highlighted row?
 * Yes when the text already IS the highlighted row's command and nothing more is needed:
 * `/help` + Enter runs `/help`; `/he` + Enter completes it first.
 */
export function enterSendsAsIs(text: string, item: MenuItem | undefined): boolean {
  if (item === undefined) return true;
  if (!item.complete) return false;
  return text.trimEnd().toLowerCase() === item.insert.trimEnd().toLowerCase();
}
