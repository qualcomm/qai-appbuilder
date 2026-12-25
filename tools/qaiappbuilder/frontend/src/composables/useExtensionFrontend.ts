// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Extension front-end modules.
 *
 * An extension may ship `frontend/index.js`. The host imports it at run time and calls its
 * synchronous `activate(api)` once. `api` is a SUBSET of ModelBuilder's `ExtensionApi`
 * (`frontend/src/extension-sdk/types.ts` there is the standard), so one module runs on both:
 *
 *   api.name, api.host_name ("x_appbuilder")
 *   api.vue                      the HOST's Vue (render functions; never `import "vue"`)
 *   api.i18n                     { locale (ref), merge(messages), t(key, named) };
 *                                keys live under `ext.<snake_name>.`
 *   api.http                     { json(path, init), upload(path, form, onProgress),
 *                                  postForm(path, form, init), sse(path, handler, init) };
 *                                `path` is a full `/api/...`
 *   api.composer                 { fillPrompt(text), submit(text) }
 *   api.overlays                 { register({id, component, when, onAppMounted}), open(id, props) };
 *                                the component gets `open`, `shell` + props, emits `close`
 *   api.composerActions          { register({id, order, component, when}) }
 *   api.settingsSections         { register({id, titleKey, order, icon, component}) }
 *   api.components.useToast
 *   api.modes                    { register(spec), has(id) } -- only `toolbar` is used: it is
 *                                drawn in the composer while the extension is selected (props as on
 *                                MB: tab, shell, exitable, exit, fillPrompt). One toolbar per
 *                                extension (the first); every other field of the spec is ignored
 *
 * Every other MB member is `undefined`. `register*` / `i18n.merge` are only legal while
 * `activate()` runs; ids start with `<name>:`. A panel the host opens itself (slash
 * command `open_panel`, tool `opens_panel`) is the overlay `<name>:<panel id>`.
 *
 * Trust: this is the extension's JavaScript running in the app's own page, with the
 * user's session -- the same trust level as its Python code, not a sandbox.
 *
 * Reload: the browser cannot unload an ES module. A reload loads the new version under a
 * new `?v=` URL and withdraws the old registrations; components clean up in `onUnmounted`.
 */
import * as Vue from "vue";
import { computed, markRaw, reactive, readonly, type Component } from "vue";

import { ApiError, parseApiError } from "@/api/errors";
import { apiJson, apiUpload, type ApiMethod, type ApiRequestOptions } from "@/api/http";
import { apiSSE, type SseHandler } from "@/api/sse";
import { enqueueChatFill, enqueueChatSubmit } from "@/composables/chat/usePendingChatSubmit";
import {
  __resetExtensionRegistryForTests,
  contribute,
  hasRegistration,
  openOverlay,
  removeOwner,
  type ComposerActionEntry,
  type OverlayEntry,
  type SettingsSectionEntry,
  setModeToolbar,
} from "@/composables/extensionRegistry";
import { resolveLocalizedText, type LocalizedText } from "@/composables/extensionText";
import { useToast } from "@/composables/useToast";
import { getAppI18nGlobal } from "@/locales";
import { useUiStore } from "@/stores/ui";

export { resolveLocalizedText, type LocalizedText };

export const HOST_NAME = "x_appbuilder";

const LOCALES = ["en", "zh-CN", "zh-TW"];
const APP_PATH = /^\/(?![\\/])/;

/** url of each running module, by extension name. */
const loaded = reactive(new Map<string, string>());
const errors = reactive(new Map<string, string>());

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

export type ExtensionRegistrationErrorCode = "duplicate" | "prefix" | "phase";

class ExtensionRegistrationError extends Error {
  constructor(
    readonly code: ExtensionRegistrationErrorCode,
    message: string,
  ) {
    super(message);
    this.name = "ExtensionRegistrationError";
  }
}

function appPath(path: unknown): string {
  if (typeof path !== "string" || !APP_PATH.test(path)) {
    throw new TypeError(`http: path must start with a single "/" (got ${JSON.stringify(path)})`);
  }
  return path;
}

interface HttpInit {
  method?: string;
  body?: unknown;
  headers?: ApiRequestOptions["headers"];
  signal?: AbortSignal;
}

/** As MB's `HttpSseHandler`: `onClose` runs when the stream is over, unless the caller aborted. */
type HttpSseHandler = SseHandler & { readonly onClose?: () => void };

function requestOptions(init: HttpInit): ApiRequestOptions {
  return {
    ...(init.headers ? { headers: init.headers } : {}),
    ...(init.signal ? { signal: init.signal } : {}),
  };
}

const HTTP = Object.freeze({
  async json(path: string, init: HttpInit = {}): Promise<unknown> {
    const { body } = init;
    if (body !== undefined && body !== null && typeof body !== "string") {
      throw new TypeError("http.json: body must be a JSON string (use http.upload for FormData)");
    }
    return apiJson(
      (init.method ?? "GET").toUpperCase() as ApiMethod,
      appPath(path),
      body ? (JSON.parse(body) as unknown) : undefined,
      requestOptions(init),
    );
  },
  /** appbuilder has no byte-level progress: `onProgress` is called once, on completion. */
  async upload(
    path: string,
    form: FormData,
    onProgress?: (done: number, total: number) => void,
  ): Promise<unknown> {
    const result = await apiUpload(appPath(path), form);
    if (onProgress) {
      let total = 0;
      for (const value of form.values()) if (value instanceof Blob) total += value.size;
      onProgress(total, total);
    }
    return result;
  },
  async postForm(path: string, form: FormData, init: HttpInit = {}): Promise<unknown> {
    return apiUpload(appPath(path), form, requestOptions(init));
  },
  /**
   * QAI event stream (`progress` / `done` / `error` frames), same contract as MB's `http.sse`:
   * returns the abort function and reports every failure through `handler.onError`. A stream
   * that sends nothing for 120 s is dropped, so a quiet server must send `: ping` comments.
   */
  sse(path: string, handler: HttpSseHandler, init: HttpInit = {}): () => void {
    const url = appPath(path);
    const method = (init.method ?? "GET").toUpperCase();
    if (method !== "GET" && method !== "POST") {
      throw new TypeError(`http.sse: method must be GET or POST (got ${method})`);
    }
    const { body } = init;
    if (body !== undefined && body !== null && typeof body !== "string") {
      throw new TypeError("http.sse: body must be a JSON string");
    }
    const controller = new AbortController();
    if (init.signal?.aborted) controller.abort();
    else init.signal?.addEventListener("abort", () => controller.abort(), { once: true });

    // An `error` frame reaches onError AND rejects; report it once.
    let reported = false;
    const wrapped: SseHandler = {
      ...handler,
      onError: (err) => {
        reported = true;
        handler.onError?.(err);
      },
    };
    void apiSSE(url, wrapped, {
      ...requestOptions(init),
      method,
      signal: controller.signal,
      ...(body ? { body: JSON.parse(body) as unknown } : {}),
    })
      .catch(async (cause: unknown) => {
        if (reported || controller.signal.aborted) return;
        handler.onError?.(cause instanceof ApiError ? cause : await parseApiError(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) handler.onClose?.();
      });
    return () => controller.abort();
  },
});

const COMPOSER = Object.freeze({
  fillPrompt(text: string): void {
    if (typeof text !== "string") throw new TypeError("composer.fillPrompt: text must be a string");
    enqueueChatFill(text);
  },
  submit(text: string, opts?: { files?: readonly File[] }): void {
    if (typeof text !== "string") throw new TypeError("composer.submit: text must be a string");
    if (opts?.files?.length) throw new TypeError("composer.submit: files are not supported here");
    enqueueChatSubmit(text);
  },
});

/** `{a: {b: "x"}}` or `{"a.b": "x"}` -> `a.b`; only string leaves. */
function flatten(value: unknown, path: string, into: Map<string, string>): void {
  if (typeof value === "string") {
    into.set(path, value);
    return;
  }
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError(`i18n message "${path}" must be a string`);
  }
  for (const [key, child] of Object.entries(value)) {
    flatten(child, path === "" ? key : `${path}.${key}`, into);
  }
}

function unflatten(flat: Map<string, string>): Record<string, unknown> {
  const root: Record<string, unknown> = {};
  for (const [key, text] of flat) {
    const segments = key.split(".");
    if (segments.some((s) => s === "" || s === "__proto__")) {
      throw new TypeError(`malformed i18n key "${key}"`);
    }
    const last = segments.pop() as string;
    let node = root;
    for (const segment of segments) node = (node[segment] ??= {}) as Record<string, unknown>;
    node[last] = text;
  }
  return root;
}

/** `activate()` accepts either one component or `{classic, terminal}` (MB); we are "classic". */
function classicOf(component: unknown): Component | null {
  if (component === null || (typeof component !== "object" && typeof component !== "function")) {
    return null;
  }
  const shells = component as { classic?: Component; terminal?: Component };
  if ("classic" in shells || "terminal" in shells) {
    return shells.classic ? markRaw(shells.classic as object) : null;
  }
  return markRaw(component as object);
}

/** The api of one load; registrations are held back until `commit()`. */
function buildApi(name: string) {
  const idPrefix = `${name}:`;
  const keyPrefix = `ext.${name.replaceAll("-", "_")}.`;
  const overlays: OverlayEntry[] = [];
  const composerActions: ComposerActionEntry[] = [];
  const settingsSections: SettingsSectionEntry[] = [];
  const messages: [string, Record<string, unknown>][] = [];
  const ids = new Set<string>();
  const modeIds = new Set<string>();
  const modeKeys = new Set<string>();
  let modeToolbar: Component | null = null;
  let registering = true;

  function assertRegistering(): void {
    if (!registering) {
      throw new ExtensionRegistrationError("phase", `${name}: register only during activate()`);
    }
  }

  function admit(spec: { id?: unknown; component?: unknown; when?: unknown }): {
    id: string;
    component: Component;
  } {
    assertRegistering();
    const { id } = spec;
    if (typeof id !== "string" || !id.startsWith(idPrefix) || id.length === idPrefix.length) {
      throw new ExtensionRegistrationError("prefix", `${name}: id must start with "${idPrefix}"`);
    }
    if (ids.has(id) || hasRegistration(id)) {
      throw new ExtensionRegistrationError("duplicate", `${name}: "${id}" is already registered`);
    }
    const component = classicOf(spec.component);
    if (component === null) throw new TypeError(`${name}: "${id}" needs a component`);
    if (spec.when !== undefined && typeof spec.when !== "function") {
      throw new TypeError(`${name}: "${id}" when must be a function`);
    }
    ids.add(id);
    return { id, component };
  }

  function order(id: string, value: unknown): number {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      throw new TypeError(`${name}: "${id}" order must be a finite number`);
    }
    return value;
  }

  const api = Object.freeze({
    name,
    host_name: HOST_NAME,
    vue: HOST_VUE,
    http: HTTP,
    composer: COMPOSER,
    i18n: Object.freeze({
      // Lazy store access: the store is installed after this module loads.
      locale: readonly(computed(() => useUiStore().locale)),
      t(key: string, named?: Record<string, unknown>): string {
        const target = getAppI18nGlobal();
        if (target === null) return key;
        return named === undefined ? target.t(key) : target.t(key, { ...named });
      },
      merge(byLocale: Record<string, unknown>): void {
        assertRegistering();
        for (const [locale, tree] of Object.entries(byLocale)) {
          if (!LOCALES.includes(locale)) throw new TypeError(`${name}: unsupported locale "${locale}"`);
          const flat = new Map<string, string>();
          flatten(tree, "", flat);
          for (const key of flat.keys()) {
            if (!key.startsWith(keyPrefix) || key.length === keyPrefix.length) {
              throw new ExtensionRegistrationError(
                "prefix",
                `${name}: i18n key "${key}" must start with "${keyPrefix}"`,
              );
            }
          }
          messages.push([locale, unflatten(flat)]);
        }
      },
    }),
    overlays: Object.freeze({
      register(spec: Omit<OverlayEntry, "owner">): void {
        const { id, component } = admit(spec);
        overlays.push({
          id,
          component,
          owner: name,
          when: spec.when,
          onAppMounted: spec.onAppMounted,
          dismissible: spec.dismissible,
        });
      },
      open(id: string, props?: Record<string, unknown>): void {
        openOverlay(id, props);
      },
    }),
    composerActions: Object.freeze({
      register(spec: Omit<ComposerActionEntry, "owner">): void {
        const { id, component } = admit(spec);
        composerActions.push({
          id,
          component,
          owner: name,
          order: order(id, spec.order),
          when: spec.when,
        });
      },
    }),
    settingsSections: Object.freeze({
      register(spec: Omit<SettingsSectionEntry, "owner">): void {
        const { id, component } = admit(spec);
        const { titleKey } = spec;
        if (typeof titleKey !== "string" || !titleKey.startsWith(keyPrefix)) {
          throw new ExtensionRegistrationError(
            "prefix",
            `${name}: titleKey must start with "${keyPrefix}"`,
          );
        }
        settingsSections.push({
          id,
          component,
          titleKey,
          owner: name,
          order: order(id, spec.order),
          ...(spec.icon ? { icon: spec.icon } : {}),
        });
      },
    }),
    components: Object.freeze({ useToast }),
    // MB's `api.modes`, minimally: appbuilder has no modes, so a registration is checked with
    // MB's own rules (so a bad one fails here as it would on MB) and then dropped.
    modes: Object.freeze({
      register(spec: {
        id?: unknown;
        toolbarKey?: unknown;
        labelKey?: unknown;
        toolbar?: unknown;
      }): string {
        assertRegistering();
        const { id, toolbarKey, labelKey } = spec ?? {};
        if (typeof id !== "string" || !/^[a-z][a-z0-9]*(-[a-z0-9]+)*$/.test(id)) {
          throw new TypeError(`${name}: mode id must be kebab-case`);
        }
        if (typeof toolbarKey !== "string" || !/^[a-z][a-z0-9_]*$/.test(toolbarKey)) {
          throw new TypeError(`${name}: mode "${id}" toolbarKey must be snake_case`);
        }
        if (typeof labelKey !== "string" || !labelKey.startsWith(keyPrefix)) {
          throw new ExtensionRegistrationError(
            "prefix",
            `${name}: mode "${id}" labelKey must start with "${keyPrefix}"`,
          );
        }
        if (modeIds.has(id) || modeKeys.has(toolbarKey)) {
          throw new ExtensionRegistrationError("duplicate", `${name}: mode "${id}" is already registered`);
        }
        modeIds.add(id);
        modeKeys.add(toolbarKey);
        modeToolbar ??= classicOf(spec.toolbar);
        return id;
      },
      has(id: string): boolean {
        return modeIds.has(id);
      },
    }),
  });

  return {
    api,
    close(): void {
      registering = false;
    },
    commit(): void {
      const target = getAppI18nGlobal();
      for (const [locale, tree] of messages) target?.mergeLocaleMessage(locale, tree);
      contribute({ overlays, composerActions, settingsSections });
      if (modeToolbar) setModeToolbar(name, modeToolbar);
    },
  };
}

/** Withdraw an extension's registrations. */
export function unloadExtensionFrontend(name: string): void {
  loaded.delete(name);
  errors.delete(name);
  removeOwner(name);
}

/** Load (or reload, when `url` changed) one extension's front-end module. */
export async function loadExtensionFrontend(name: string, url: string): Promise<void> {
  if (loaded.get(name) === url) return; // already running exactly this version
  if (loaded.has(name)) unloadExtensionFrontend(name);
  try {
    // A runtime URL the bundler must not (and cannot) resolve.
    const mod = (await import(/* @vite-ignore */ url)) as { activate?: (api: unknown) => unknown };
    if (typeof mod.activate !== "function") throw new Error("the module has no activate() export");
    // A concurrent sync may have loaded it while the import was in flight.
    if (loaded.has(name)) return;
    const host = buildApi(name);
    let returned: unknown;
    try {
      returned = mod.activate(host.api);
    } finally {
      host.close();
    }
    if (returned !== null && typeof (returned as PromiseLike<unknown>)?.then === "function") {
      (returned as PromiseLike<unknown>).then(undefined, () => {});
      throw new Error("activate() must be synchronous");
    }
    host.commit();
    loaded.set(name, url);
    errors.delete(name);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    errors.set(name, message);
    // Extension Studio keeps it so the assistant can fix what it generated.
    void Promise.resolve(
      apiJson("POST", `/api/ext/extension-studio/frontend-errors/${encodeURIComponent(name)}`, { message }),
    ).catch(() => undefined);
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
    errorOf: (name: string): string => errors.get(name) ?? "",
    isLoaded: (name: string): boolean => loaded.has(name),
  };
}

/** Test helper. */
export function __resetExtensionFrontendForTests(): void {
  loaded.clear();
  errors.clear();
  __resetExtensionRegistryForTests();
}
