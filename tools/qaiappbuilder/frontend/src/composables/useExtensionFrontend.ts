// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Extension front-end modules (design doc route A).
 *
 * An extension may ship an ES module (`ui.module` in its manifest). The host
 * imports it at run time (`import(url)`), calls its `activate(api)` ONCE and
 * hands it `api` -- the extension's whole view of the host:
 *
 *   api.name              the extension's name
 *   api.locale            the active UI locale (`en`, `zh-CN`, or `zh-TW`)
 *   api.vue               the HOST's Vue (h, ref, computed, ...). The module must NOT
 *                         `import "vue"`: a bare specifier does not resolve in the
 *                         browser, and a second Vue copy would break reactivity.
 *                         Use render functions (no template compiler).
 *   api.fetch(path, init) fetch `/api/ext/<name>/<path>` (the extension's own HTTP
 *                         routes) with the session + CSRF handled by the host
 *   api.upload(path, file) POST raw ZIP bytes to an extension route
 *   api.mcpStatus()       read the global MCP status
 *   api.setMcpEnabled(on) update the global MCP enabled switch
 *   api.settings.get()    the user's non-secret settings (`GET .../settings`)
 *   api.components.SettingsForm
 *                         the host's settings form for THIS extension's `settings[]`
 *                         (same look and rules as Settings > Extensions). Put it in a panel
 *                         with `h(api.components.SettingsForm, props, { actions })`; the
 *                         `actions` slot holds the extension's own buttons.
 *   api.panel(spec)       register a panel (`{id?, title, component}`): one button under
 *                         the input box and one dialog per panel. `id` defaults to
 *                         `default`; registering the same `id` again replaces it.
 *   api.toast.success|error(text)
 *   api.sendPrompt(text)  send `text` as the user's next chat message
 *   api.closePanel()      close the extension's panel dialog (it stays open after
 *                         `sendPrompt` unless the panel closes it)
 *   api.onDispose(fn)     run `fn` when the extension is unloaded / reloaded
 *
 * Trust: this is the extension's JavaScript running in the app's own page, with
 * the user's session -- the same trust level as its Python code (design doc §8),
 * not a sandbox. The install dialog says so.
 *
 * Reload: the browser cannot unload an ES module. A reload loads the new
 * version under a new `?v=` URL, runs the old version's `onDispose` callbacks
 * and drops its registrations; the old code stays in memory until the page is
 * reloaded (only visible while developing an extension).
 */
import * as Vue from "vue";
import { markRaw, reactive, type Component } from "vue";

import { apiBytes, apiJson } from "@/api/http";
import ExtensionSettingsForm from "@/components/settings/ExtensionSettingsForm.vue";
import { resolveLocalizedText, type LocalizedText } from "@/composables/extensionText";
import { useToast } from "@/composables/useToast";
import { useUiStore } from "@/stores/ui";


export { resolveLocalizedText, type LocalizedText };

/** The id of a panel registered without one. */
export const DEFAULT_PANEL_ID = "default";
/** At most this many panels per extension (one button each under the input box). */
export const MAX_PANELS = 8;

const PANEL_ID_RE = /^[a-z][a-z0-9_-]{0,31}$/;

export interface ExtensionPanelSpec {
  /** Identifies the panel inside the extension (`a-z`, digits, `_`, `-`; default `default`). */
  id?: string;
  /** Shown in the panel header and on the composer button. */
  title: LocalizedText;
  /** A component built with the host Vue's render functions. */
  component: Component;
}

/** A registered panel: the spec with its id resolved. */
export interface ExtensionPanel extends ExtensionPanelSpec {
  id: string;
}

interface Loaded {
  version: string; // the module URL (carries ?v=)
  /** In registration order (a Map keeps it; replacing an id keeps its place). */
  panels: Map<string, ExtensionPanel>;
  dispose: (() => void)[];
}

/** Everything the host gives an extension to build components with. */
const HOST_VUE = Object.freeze({
  h: Vue.h,
  ref: Vue.ref,
  shallowRef: Vue.shallowRef,
  reactive: Vue.reactive,
  computed: Vue.computed,
  watch: Vue.watch,
  watchEffect: Vue.watchEffect,
  onMounted: Vue.onMounted,
  onUnmounted: Vue.onUnmounted,
  nextTick: Vue.nextTick,
  defineComponent: Vue.defineComponent,
  Fragment: Vue.Fragment,
  Teleport: Vue.Teleport,
  Transition: Vue.Transition,
  withModifiers: Vue.withModifiers,
  withKeys: Vue.withKeys,
});

function isLocalizedText(value: unknown): value is LocalizedText {
  if (typeof value === "string") return value.trim() !== "";
  return (
    value !== null &&
    typeof value === "object" &&
    Object.values(value).some((v) => typeof v === "string" && v.trim() !== "")
  );
}

const loaded = reactive(new Map<string, Loaded>());
const errors = reactive(new Map<string, string>());
let sendPromptHandler: ((text: string) => void) | null = null;
let closePanelHandler: (() => void) | null = null;

/** The composer registers how to send an extension-originated prompt. */
export function setExtensionPromptSender(fn: ((text: string) => void) | null): void {
  sendPromptHandler = fn;
}

/** The composer registers how to close the open extension panel. */
export function setExtensionPanelCloser(fn: (() => void) | null): void {
  closePanelHandler = fn;
}

/**
 * The host settings form, bound to ONE extension: an extension gets the form for its own
 * `settings[]` and cannot point it at another extension (a passed `extension` is ignored).
 * Props, slots and events are those of `ExtensionSettingsForm`; `ref` gives `reload()`,
 * `save()` and `dirty`.
 */
function boundSettingsForm(name: string) {
  return Vue.markRaw(
    Vue.defineComponent({
      name: "ExtensionSettingsFormBound",
      inheritAttrs: false,
      setup(_props, { attrs, slots, expose }) {
        const inner = Vue.ref<InstanceType<typeof ExtensionSettingsForm> | null>(null);
        expose({
          reload: () => inner.value?.reload(),
          save: () => inner.value?.save() ?? Promise.resolve(false),
          get dirty() {
            return inner.value?.dirty ?? false;
          },
        });
        return () =>
          Vue.h(ExtensionSettingsForm, { ...attrs, extension: name, ref: inner }, slots);
      },
    }),
  );
}

function buildApi(name: string, entry: Loaded) {
  const toast = useToast();
  const settingsForm = boundSettingsForm(name);
  const base = `/api/ext/${encodeURIComponent(name)}/`;
  return Object.freeze({
    name,
    get locale() {
      return useUiStore().locale;
    },
    vue: HOST_VUE,
    async fetch(path: string, init: { method?: string; body?: unknown } = {}): Promise<unknown> {
      const clean = path.replace(/^\/+/, "");
      if (clean.split("/").includes("..")) throw new Error("path must stay inside the extension");
      const method = (init.method ?? "GET").toUpperCase() as
        | "GET"
        | "POST"
        | "PUT"
        | "PATCH"
        | "DELETE";
      return apiJson(method, base + clean, init.body);
    },
    async upload(path: string, file: Blob): Promise<unknown> {
      const clean = path.replace(/^\/+/, "");
      if (clean.split("/").includes("..")) throw new Error("path must stay inside the extension");
      return apiBytes(base + clean, file);
    },
    mcpStatus: (): Promise<unknown> => apiJson("GET", "/api/chat/mcp/servers"),
    setMcpEnabled: (enabled: boolean): Promise<unknown> =>
      apiJson("PATCH", "/api/chat/mcp/enabled", { enabled }),
    settings: Object.freeze({
      get: async (): Promise<Record<string, unknown>> => {
        const r = await apiJson<{ settings: { key: string; type: string; value?: unknown }[] }>(
          "GET",
          `/api/extensions/${encodeURIComponent(name)}/settings`,
        );
        return Object.fromEntries(
          r.settings.filter((s) => s.type !== "secret").map((s) => [s.key, s.value ?? null]),
        );
      },
    }),
    /** Host components an extension can put in its panels (built with `api.vue.h`). */
    components: Object.freeze({ SettingsForm: settingsForm }),
    panel(spec: ExtensionPanelSpec): void {
      if (!spec || !isLocalizedText(spec.title) || !spec.component) {
        throw new Error("panel({ title, component }) needs a title and a component");
      }
      const id = spec.id ?? DEFAULT_PANEL_ID;
      if (typeof id !== "string" || !PANEL_ID_RE.test(id)) {
        throw new Error("panel id must be lowercase letters, digits, '_' or '-' (max 32)");
      }
      if (!entry.panels.has(id) && entry.panels.size >= MAX_PANELS) {
        throw new Error(`an extension can register at most ${MAX_PANELS} panels`);
      }
      entry.panels.set(id, { id, title: spec.title, component: markRaw(spec.component) });
    },
    toast: Object.freeze({
      success: (text: string) => toast.success(String(text)),
      error: (text: string) => toast.error(String(text)),
    }),
    sendPrompt(text: string): void {
      if (typeof text === "string" && text.trim() !== "" && sendPromptHandler !== null) {
        sendPromptHandler(text);
      }
    },
    closePanel(): void {
      closePanelHandler?.();
    },
    onDispose(fn: () => void): void {
      if (typeof fn === "function") entry.dispose.push(fn);
    },
  });
}

/** Drop an extension's registrations and run its dispose callbacks. */
export function unloadExtensionFrontend(name: string): void {
  const entry = loaded.get(name);
  loaded.delete(name);
  errors.delete(name);
  for (const fn of entry?.dispose ?? []) {
    try {
      fn();
    } catch (err) {
      console.warn('[extension %s] dispose failed', name, err);
    }
  }
}

/** Load (or reload, when `url` changed) one extension's front-end module. */
export async function loadExtensionFrontend(name: string, url: string): Promise<void> {
  const current = loaded.get(name);
  if (current?.version === url) return; // already running exactly this version
  if (current) unloadExtensionFrontend(name);
  const entry: Loaded = { version: url, panels: new Map(), dispose: [] };
  try {
    // A runtime URL the bundler must not (and cannot) resolve.
    const mod = (await import(/* @vite-ignore */ url)) as { activate?: (api: unknown) => unknown };
    if (typeof mod.activate !== "function") throw new Error("the module has no activate() export");
    await mod.activate(buildApi(name, entry));
    loaded.set(name, entry);
    errors.delete(name);
  } catch (err) {
    for (const fn of entry.dispose) {
      try {
        fn();
      } catch {
        /* the module failed anyway */
      }
    }
    errors.set(name, err instanceof Error ? err.message : String(err));
  }
}

/** Bring the running modules in line with `GET /api/extensions/ui`. */
export async function syncExtensionFrontends(
  entries: { name: string; module?: string | null }[],
): Promise<void> {
  const wanted = new Map(entries.filter((e) => e.module).map((e) => [e.name, e.module as string]));
  for (const name of [...loaded.keys()]) {
    if (!wanted.has(name)) unloadExtensionFrontend(name);
  }
  for (const name of [...errors.keys()]) {
    if (!wanted.has(name)) errors.delete(name);
  }
  await Promise.all([...wanted].map(([name, url]) => loadExtensionFrontend(name, url)));
}

export function useExtensionFrontend() {
  return {
    /** Every panel an extension registered, in order (`[]` when none / it failed). */
    panelsOf: (name: string): ExtensionPanel[] => [...(loaded.get(name)?.panels.values() ?? [])],
    /** One panel by id (`null` when absent). */
    panelOf: (name: string, id: string = DEFAULT_PANEL_ID): ExtensionPanel | null =>
      loaded.get(name)?.panels.get(id) ?? null,
    errorOf: (name: string): string => errors.get(name) ?? "",
    isLoaded: (name: string): boolean => loaded.has(name),
  };
}

/** Test helper. */
export function __resetExtensionFrontendForTests(): void {
  for (const name of [...loaded.keys()]) unloadExtensionFrontend(name);
  loaded.clear();
  errors.clear();
  sendPromptHandler = null;
  closePanelHandler = null;
}
