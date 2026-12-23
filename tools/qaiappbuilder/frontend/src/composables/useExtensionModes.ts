// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Extension modes in the composer (design doc §3.1-§3.3, route B).
 *
 * - `entries`: the Extension menu (`GET /api/extensions/ui`), refreshed when
 *   the menu opens.
 * - The selected extension is per chat tab (a mode is UI state of the
 *   conversation view, design doc §3.2) and does NOT switch or clear the
 *   conversation. It is kept in memory only: reloading the page leaves the
 *   mode, like closing it.
 * - Built-in tool modes (App Builder, Model Builder, Coding, ...) and an
 *   extension mode are mutually exclusive per tab: entering a built-in mode
 *   leaves the extension mode (`clearExtensionMode`, called by the tabs
 *   store), and selecting an extension leaves the built-in mode (the menu
 *   only shows when no built-in mode is active; `activeExtensionsFor` sends
 *   nothing while one is).
 * - `activeExtensionsFor(tabId)` is what the transport sends with each turn
 *   (`active_extensions`), so the backend adds that extension's "active"
 *   prompt fragments to the turn's context.
 *
 * Module-level state (singleton), like the other composer composables.
 */
import { computed, reactive, ref } from "vue";

import type { ExtensionSettingOption, SettingType } from "@/api/extensions";
import { apiJson } from "@/api/http";
import { syncExtensionFrontends } from "@/composables/useExtensionFrontend";

export interface ExtensionUiField {
  key: string;
  type: SettingType;
  label: string;
  labels?: Record<string, string>;
  placeholder?: string;
  required: boolean;
  options?: ExtensionSettingOption[];
  min?: number | null;
  max?: number | null;
  default?: unknown;
}

export interface ExtensionUiAction {
  id: string;
  label: string;
  /** One text per UI locale, when the manifest gave them (else absent / empty). */
  labels?: Record<string, string>;
  description: string;
  fields: ExtensionUiField[];
}

/** A slash command an extension declared (`ui.commands[]`); only the ones it owns and can run. */
export interface ExtensionUiCommand {
  /** Typed as `/<name>`. */
  name: string;
  /** The `ui.actions[].id` it runs. */
  action: string;
  description: string;
  /** One text per UI locale, when the manifest gave them (else absent / empty). */
  descriptions?: Record<string, string>;
  /** Words offered after the name in the input hint (`/name <word>`); a hint only. */
  subcommands?: { name: string; description: string; descriptions?: Record<string, string> }[];
}

export interface ExtensionUiEntry {
  name: string;
  label: string;
  /** One text per UI locale, when the manifest gave them (else absent / empty). */
  labels?: Record<string, string>;
  icon: string;
  description: string;
  actions: ExtensionUiAction[];
  /** Slash commands this extension owns (empty when none, or all taken by another extension). */
  commands?: ExtensionUiCommand[];
  /** URL of the extension's front-end ES module (route A), `null` when it has none. */
  module?: string | null;
  /** Tools whose success opens one of the extension's panels (`tools[].opens_panel`). */
  tool_panels?: { tool: string; panel: string; key: string }[];
}

export interface ActionRunResult {
  ok: boolean;
  message: string;
  prompt: string;
  /** The id of one of the extension's front-end panels to open (`""` / absent: none). */
  open_panel?: string;
}

const entries = ref<ExtensionUiEntry[]>([]);
/** The list has been fetched (or the fetch failed): commands can be looked up. Does NOT wait for
 *  the extensions' front-end modules to download. */
const loaded = ref(false);
/** tab id -> selected extension name. */
const selected = reactive(new Map<string, string>());

async function refreshEntries(): Promise<void> {
  try {
    const r = await apiJson<{ extensions: ExtensionUiEntry[] }>("GET", "/api/extensions/ui");
    entries.value = r.extensions;
    // The commands are known now; the front-end modules below may take longer.
    loaded.value = true;
    // A selected extension that went away (uninstalled / disabled) ends its mode.
    const names = new Set(r.extensions.map((e) => e.name));
    for (const [tab, name] of [...selected.entries()]) {
      if (!names.has(name)) selected.delete(tab);
    }
    // Route A: (re)load the front-end modules that changed, drop the ones that went away.
    await syncExtensionFrontends(r.extensions);
  } catch {
    entries.value = [];
    loaded.value = true;
    await syncExtensionFrontends([]);
  }
}

function select(tabId: string, name: string): void {
  selected.set(tabId, name);
}

function clear(tabId: string): void {
  selected.delete(tabId);
}

/** Leave the tab's extension mode (a built-in mode was entered: the two are
 *  mutually exclusive). Called by the chat tabs store. */
export function clearExtensionMode(tabId: string): void {
  selected.delete(tabId);
}

function selectedFor(tabId: string | null | undefined): ExtensionUiEntry | null {
  if (!tabId) return null;
  const name = selected.get(tabId);
  return name ? (entries.value.find((e) => e.name === name) ?? null) : null;
}

/** Names to send as `active_extensions` for a turn in `tabId` ([] = none). */
export function activeExtensionsFor(tabId: string | null | undefined): string[] {
  if (!tabId) return [];
  const name = selected.get(tabId);
  return name ? [name] : [];
}

async function runAction(
  extension: string,
  actionId: string,
  values: Record<string, unknown>,
  ctx: {
    conversationId?: string | null;
    tabId?: string | null;
    /** The UI language, for a message the extension writes itself. */
    lang?: string;
    /** A slash command's text after its name. */
    arg?: string;
  } = {},
): Promise<ActionRunResult> {
  return apiJson<ActionRunResult>(
    "POST",
    `/api/extensions/${encodeURIComponent(extension)}/actions/${encodeURIComponent(actionId)}`,
    {
      values,
      conversation_id: ctx.conversationId ?? "",
      tab_id: ctx.tabId ?? "",
      ...(ctx.lang ? { lang: ctx.lang } : {}),
      ...(ctx.arg ? { arg: ctx.arg } : {}),
    },
  );
}

/**
 * A request to open one of an extension's panels, made outside the composer (a slash command's
 * `open_panel`). The composer's extension menu owns the dialog, so it watches this, opens the
 * panel and clears it. `seq` makes two identical requests in a row both count.
 */
const panelRequest = ref<{
  tabId: string;
  extension: string;
  panel: string;
  /** What the tool result said (e.g. `{ draft_id }`), `null` for a slash command. */
  params: Record<string, string> | null;
  seq: number;
} | null>(null);
let panelSeq = 0;

/**
 * Select `extension` for `tabId` (its mode: the toolbar shows its buttons and its `active` prompt
 * is added to every turn from now on) and ask for its panel to open. A built-in mode is left,
 * like picking the extension from the menu. Returns `false` when the extension is not loaded.
 */
function openExtensionPanel(
  tabId: string,
  extension: string,
  panel: string,
  leaveBuiltInMode: () => void,
  params: Record<string, string> | null = null,
): boolean {
  if (!entries.value.some((e) => e.name === extension)) return false;
  leaveBuiltInMode();
  selected.set(tabId, extension);
  panelSeq += 1;
  panelRequest.value = { tabId, extension, panel, params, seq: panelSeq };
  return true;
}

/** The first load in flight (shared), so a command typed at once waits for it. */
let firstLoad: Promise<void> | null = null;

/**
 * Resolve once the extension list has been fetched at least once (or failed), but never wait
 * longer than `timeoutMs`: a slash command typed right after the page opened must not be sent to
 * the model just because the list is still on its way. Starts the fetch when nobody did.
 */
async function ensureLoaded(timeoutMs = 3000): Promise<void> {
  if (loaded.value) return;
  firstLoad ??= refreshEntries().finally(() => {
    firstLoad = null;
  });
  await Promise.race([firstLoad, new Promise<void>((resolve) => setTimeout(resolve, timeoutMs))]);
}

/** Every slash command of every loaded extension, with the extension that owns it. */
function commandList(): { extension: string; extensionLabel: string; command: ExtensionUiCommand }[] {
  return entries.value.flatMap((e) =>
    (e.commands ?? []).map((command) => ({ extension: e.name, extensionLabel: e.label, command })),
  );
}

/**
 * Find `/<name>` (or `/<extension>:<name>`, which always names one extension). `null` when no
 * loaded extension owns it. A bare name is owned by at most one extension: the host decides.
 */
function findCommand(typed: string): { extension: string; command: ExtensionUiCommand } | null {
  const raw = typed.replace(/^\//, "").toLowerCase();
  const colon = raw.indexOf(":");
  const only = colon >= 0 ? raw.slice(0, colon) : "";
  const name = colon >= 0 ? raw.slice(colon + 1) : raw;
  for (const e of entries.value) {
    if (only && e.name !== only) continue;
    const command = (e.commands ?? []).find((c) => c.name === name);
    if (command) return { extension: e.name, command };
  }
  return null;
}

/** The panel a successful run of `tool` opens, from the extension manifests; `null` when none. */
function toolPanelFor(tool: string): { extension: string; panel: string; key: string } | null {
  for (const e of entries.value) {
    const hit = (e.tool_panels ?? []).find((t) => t.tool === tool);
    if (hit) return { extension: e.name, panel: hit.panel, key: hit.key };
  }
  return null;
}

export function useExtensionModes() {
  return {
    entries: computed(() => entries.value),
    loaded: computed(() => loaded.value),
    refreshEntries,
    ensureLoaded,
    commandList,
    findCommand,
    toolPanelFor,
    panelRequest: computed(() => panelRequest.value),
    clearPanelRequest: (): void => {
      panelRequest.value = null;
    },
    openExtensionPanel,
    select,
    clear,
    selectedFor,
    runAction,
  };
}

/** Test helper. */
export function __resetExtensionModesForTests(): void {
  entries.value = [];
  loaded.value = false;
  firstLoad = null;
  panelRequest.value = null;
  panelSeq = 0;
  selected.clear();
}
