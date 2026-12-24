// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Slash commands that extensions declare (`ui.commands[]` in `extension.json`).
 *
 * `useChatCommands` handles its own commands first; a `/name` it does not know comes here. The
 * command list is the one the backend sent with `GET /api/extensions/ui`, so a command exists
 * exactly while its extension is loaded and enabled, whether or not the extension has a front end
 * and whether or not the user ever opened the Extension menu.
 *
 * Running a command = running the action it points at (`POST /api/extensions/{ext}/actions/{id}`)
 * with the text after the name as `arg`. The action's answer decides what the user sees:
 *   - `message`    shown in the chat as the command's reply (display only, never sent to the model);
 *   - `prompt`     sent as the user's next message;
 *   - `open_panel` the extension is selected for this tab (its mode, so its prompt is added to the
 *                  turns that follow) and the panel opens.
 *
 * Name clashes: a name the app uses is refused when the manifest loads, and when two extensions
 * declare the same name the host gives it to the one whose extension name sorts first. The other
 * can still be reached as `/<extension>:<name>`.
 */
import { resolveLocalizedText } from "@/composables/extensionText";
import { useExtensionModes } from "@/composables/useExtensionModes";
import { ApiError } from "@/api/errors";
import { useUiStore } from "@/stores/ui";

export interface ExtensionCommandIo {
  /**
   * Show the typed line in the chat. Called once, as soon as the command is known to be an
   * extension's and BEFORE it runs, so the reply that follows comes after it, like a built-in
   * command. Not called when the text is not an extension command.
   */
  echo: () => void;
  /** Show `text` in the chat as the command's reply. */
  reply: (text: string) => void;
  /** Send `text` as the user's next chat message. */
  sendPrompt: (text: string) => void;
  /** Leave the tab's built-in mode (the extension mode and a built-in mode exclude each other). */
  leaveBuiltInMode: () => void;
  tabId: string;
  conversationId: string | null;
  /** Texts the host app translates (not the extension). */
  text: {
    notAvailable: (name: string) => string;
    failed: (name: string, error: string) => string;
  };
}

/** The command word of a typed line: `/qpm settings` -> `qpm`; `/ext:qpm` -> `ext:qpm`. */
export function commandWord(line: string): string {
  const first = line.trim().split(/\s+/)[0] ?? "";
  return first.replace(/^\//, "").toLowerCase();
}

/** Everything after the command word, trimmed. */
export function commandArg(line: string): string {
  return line.trim().split(/\s+/).slice(1).join(" ").trim();
}

/** `true` when `word` could name an extension command (so it is worth waiting for the list). */
function looksLikeExtensionCommand(word: string): boolean {
  return /^[a-z][a-z0-9_-]{0,63}(:[a-z][a-z0-9_-]{0,23})?$/.test(word);
}

export function useExtensionChatCommands() {
  const modes = useExtensionModes();
  const ui = useUiStore();

  /**
   * Try to run `line` as an extension command. Resolves `true` when it was one (handled: the
   * caller must not send it to the model), `false` when no loaded extension owns that name.
   */
  async function run(line: string, io: ExtensionCommandIo): Promise<boolean> {
    const word = commandWord(line);
    if (!looksLikeExtensionCommand(word)) return false;
    // The list may still be on its way (the page just opened): wait a moment instead of sending
    // the command to the model as if it were a question.
    await modes.ensureLoaded();
    const found = modes.findCommand(word);
    if (found === null) return false;

    const { extension, command } = found;
    io.echo();
    let result;
    try {
      result = await modes.runAction(
        extension,
        command.action,
        {
          conversationId: io.conversationId,
          tabId: io.tabId,
          lang: ui.locale,
          arg: commandArg(line),
        },
      );
    } catch (err) {
      // 404: the extension was disabled or removed after the list was fetched.
      if (err instanceof ApiError && err.status === 404) {
        void modes.refreshEntries();
        io.reply(io.text.notAvailable(command.name));
      } else {
        io.reply(io.text.failed(command.name, err instanceof Error ? err.message : String(err)));
      }
      return true;
    }

    if (result.message) io.reply(result.ok ? result.message : io.text.failed(command.name, result.message));
    if (result.open_panel) {
      modes.openExtensionPanel(io.tabId, extension, result.open_panel, io.leaveBuiltInMode);
    }
    if (result.ok && result.prompt) {
      // A sandboxed extension's tools are only there while the tab has it selected.
      if (modes.entries.value.some((e) => e.name === extension && e.sandbox)) {
        io.leaveBuiltInMode();
        modes.select(io.tabId, extension);
      }
      io.sendPrompt(result.prompt);
    }
    return true;
  }

  /**
   * The `/help` section for extension commands: one line per command, grouped under its extension.
   * `""` when there are none. A name another extension also declared is not listed twice (the host
   * already gave it to one of them).
   */
  function helpText(heading: string): string {
    const lines: string[] = [];
    for (const entry of modes.entries.value) {
      const owner =
        entry.labels && Object.keys(entry.labels).length > 0
          ? resolveLocalizedText(entry.labels, ui.locale) || entry.label
          : entry.label;
      for (const c of entry.commands ?? []) {
        const description =
          c.descriptions && Object.keys(c.descriptions).length > 0
            ? resolveLocalizedText(c.descriptions, ui.locale) || c.description
            : c.description;
        lines.push(`  /${c.name}\n    ${description}  (${owner}; /${entry.name}:${c.name})`);
      }
    }
    return lines.length === 0 ? "" : `${heading}\n\n${lines.join("\n\n")}`;
  }

  return { run, helpText };
}
