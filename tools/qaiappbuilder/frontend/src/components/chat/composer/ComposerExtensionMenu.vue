<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->
<script setup lang="ts">
/**
 * Composer "Extension ▾" entry (design doc §3.1-§3.3, route B).
 *
 * - No extension selected: an "Extension ▾" button; its menu lists the
 *   loaded extensions that declare `ui`, plus "Extension settings…".
 * - Buttons an extension's front end registered (`api.composerActions`) are
 *   drawn at the end of the row, whether or not a mode is selected (as on MB).
 * - Selected: a mode tag "<icon> <label> ✕" followed by the extension's
 *   action buttons. ✕ leaves the mode. The conversation is never switched
 *   or cleared.
 * - An action button opens a modal generated from the action's fields
 *   (same field types as the settings card; secrets are never prefilled).
 *   On submit the backend runs the extension's handler; its `message` is
 *   shown, and its optional `prompt` is sent as the next chat message
 *   (`send-prompt` event).
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";

import { ApiError } from "@/api/errors";
import { useToast } from "@/composables/useToast";
import {
  useExtensionModes,
  type ExtensionUiAction,
} from "@/composables/useExtensionModes";
import {
  cancelWaitingOverlay,
  openOverlayWhenReady,
  visibleComposerActions,
} from "@/composables/extensionRegistry";
import { resolveLocalizedText, useExtensionFrontend } from "@/composables/useExtensionFrontend";
import { useUiStore } from "@/stores/ui";

const props = defineProps<{
  tabId: string | null;
  conversationId: string | null;
}>();
const emit = defineEmits<{
  "send-prompt": [prompt: string];
  /** An extension's composer button adds text to the draft. */
  "append-text": [chunk: string];
  /** An extension mode was entered: the parent leaves any built-in mode. */
  entered: [name: string];
}>();

const { t } = useI18n();
const router = useRouter();
const toast = useToast();
const modes = useExtensionModes();

const open = ref(false);
const root = ref<HTMLElement | null>(null);
const current = computed(() => modes.selectedFor(props.tabId));

// The selected extension's front-end module, if it failed to load.
const frontend = useExtensionFrontend();
const panelError = computed(() => (current.value ? frontend.errorOf(current.value.name) : ""));
const ui = useUiStore();
/** The name to show: the text for the UI language when the manifest gave one per
 *  language, else the plain `label`. */
function shown(item: { label: string; labels?: Record<string, string> }): string {
  const labels = item.labels;
  return labels && Object.keys(labels).length > 0
    ? resolveLocalizedText(labels, ui.locale) || item.label
    : item.label;
}
function appendText(chunk: string): void {
  if (typeof chunk === "string" && chunk !== "") emit("append-text", chunk);
}

// A slash command or a finished tool asked for one of the extension's panels: that is the
// overlay `<extension>:<panel>`. Only the tab on screen reacts; the overlay may still be
// loading, so the open waits for it.
watch(
  () => modes.panelRequest.value,
  (request) => {
    if (!request || request.tabId !== props.tabId) return;
    modes.clearPanelRequest();
    openOverlayWhenReady(`${request.extension}:${request.panel}`, request.params ?? {});
  },
);
// Leaving the extension forgets a request that never found its panel.
watch(current, (_now, before) => {
  if (before) cancelWaitingOverlay();
});

async function toggleMenu(): Promise<void> {
  open.value = !open.value;
  if (open.value) await modes.refreshEntries();
}

function pick(name: string): void {
  if (props.tabId) modes.select(props.tabId, name);
  open.value = false;
  emit("entered", name);
}

function exitMode(): void {
  if (props.tabId) modes.clear(props.tabId);
}

function openSettings(): void {
  open.value = false;
  void router.push({ path: "/settings", query: { tab: "extensions" } });
}

function onDocClick(e: MouseEvent): void {
  if (open.value && root.value && !root.value.contains(e.target as Node)) open.value = false;
}
onMounted(() => {
  document.addEventListener("mousedown", onDocClick);
  if (!modes.loaded.value) void modes.refreshEntries();
});
onBeforeUnmount(() => {
  document.removeEventListener("mousedown", onDocClick);
});

// ── Action dialog ─────────────────────────────────────────────────────────
const action = ref<ExtensionUiAction | null>(null);
const values = ref<Record<string, unknown>>({});
const fieldErrors = ref<Record<string, string>>({});
const running = ref(false);

function openAction(a: ExtensionUiAction): void {
  values.value = Object.fromEntries(
    a.fields.map((f) => [
      f.key,
      f.type === "secret" ? "" : (f.default ?? (f.type === "boolean" ? false : "")),
    ]),
  );
  fieldErrors.value = {};
  // Nothing to ask the user: run it at once instead of showing an empty dialog.
  if (a.fields.length === 0) {
    void run(a);
    return;
  }
  action.value = a;
}

/** The dialog's submit (the form handler: it takes no argument of its own). */
function submit(): Promise<void> {
  return action.value ? run(action.value) : Promise.resolve();
}

async function run(a: ExtensionUiAction): Promise<void> {
  const ext = current.value;
  if (!ext || running.value) return;
  const payload: Record<string, unknown> = {};
  for (const f of a.fields) {
    const v = values.value[f.key];
    if (f.type === "number") payload[f.key] = v === "" || v === null ? null : Number(v);
    else payload[f.key] = v === "" ? null : v;
  }
  running.value = true;
  try {
    const r = await modes.runAction(ext.name, a.id, payload, {
      conversationId: props.conversationId,
      tabId: props.tabId,
    });
    if (!r.ok) {
      toast.error(r.message || t("extensions.mode.actionFailed"));
      return;
    }
    action.value = null;
    if (r.message) toast.success(r.message);
    if (r.prompt) emit("send-prompt", r.prompt);
  } catch (err) {
    const fe = err instanceof ApiError ? (err.details?.field_errors as Record<string, string[]> | undefined) : undefined;
    if (fe) {
      fieldErrors.value = Object.fromEntries(Object.entries(fe).map(([k, v]) => [k, v.join(", ")]));
    } else {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  } finally {
    running.value = false;
  }
}
</script>

<template>
  <div
    ref="root"
    class="rit-left ext-mode"
    data-testid="ext-mode"
  >
    <template v-if="current">
      <button
        type="button"
        class="rit-mode-badge ext-mode__tag"
        data-testid="ext-mode-exit"
        :title="t('extensions.mode.exit')"
        @click="exitMode"
      >
        <span
          v-if="current.icon"
          aria-hidden="true"
        >{{ current.icon }}</span>
        <span>{{ shown(current) }}</span>
        <span
          class="rit-close"
          aria-hidden="true"
        >✕</span>
      </button>
      <span
        v-if="current.actions.length"
        class="rit-sep"
      ></span>
      <button
        v-for="a in current.actions"
        :key="a.id"
        type="button"
        class="rit-btn"
        :title="a.description || shown(a)"
        :data-testid="`ext-action-${a.id}`"
        @click="openAction(a)"
      >
        <span>{{ shown(a) }}</span>
      </button>
      <span
        v-if="panelError"
        class="ext-mode__err"
        data-testid="ext-frontend-error"
        :title="panelError"
      >⚠ {{ t("extensions.mode.frontendFailed") }}</span>
    </template>
    <template v-else>
      <!-- Default mode buttons are part of this same left-hand group and
           disappear while an extension mode is selected. -->
      <slot />
      <div class="ext-mode__anchor">
        <button
          type="button"
          class="rit-btn"
          :class="{ 'rit-btn--active': open }"
          data-testid="ext-menu-btn"
          :aria-expanded="open"
          @click="toggleMenu"
        >
          <span aria-hidden="true">🧩</span>
          <span>{{ t("extensions.mode.button") }}</span>
          <span aria-hidden="true">▾</span>
        </button>
        <div
          v-if="open"
          class="ext-mode__menu"
          role="menu"
          data-testid="ext-menu"
        >
          <button
            v-for="e in modes.entries.value"
            :key="e.name"
            type="button"
            role="menuitem"
            class="ext-mode__item"
            :title="e.description"
            :data-testid="`ext-menu-item-${e.name}`"
            @click="pick(e.name)"
          >
            <span
              class="ext-mode__icon"
              aria-hidden="true"
            >{{ e.icon || "🧩" }}</span>
            <span>{{ shown(e) }}</span>
          </button>
          <p
            v-if="modes.entries.value.length === 0"
            class="ext-mode__empty"
          >
            {{ t("extensions.mode.none") }}
          </p>
          <hr class="ext-mode__sep" />
          <button
            type="button"
            role="menuitem"
            class="ext-mode__item"
            @click="openSettings"
          >
            {{ t("extensions.mode.settings") }}
          </button>
        </div>
      </div>
    </template>

    <component
      :is="a.component"
      v-for="a in visibleComposerActions"
      :key="a.id"
      :data-extension-action="a.id"
      shell="classic"
      :append-text="appendText"
      :disabled="false"
    />

    <Teleport to="body">
      <div
        v-if="action && current"
        class="ext-modal-overlay"
        @click.self="action = null"
      >
        <form
          class="ext-modal"
          role="dialog"
          aria-modal="true"
          data-testid="ext-action-dialog"
          @submit.prevent="submit"
          @keydown.esc="action = null"
        >
          <h3 class="ext-modal__title">
            {{ shown(current) }} — {{ shown(action) }}
          </h3>
          <p
            v-if="action.description"
            class="ext-panel__muted"
          >
            {{ action.description }}
          </p>
          <label
            v-for="f in action.fields"
            :key="f.key"
            class="ext-field"
          >
            <span class="ext-field__label">
              {{ shown(f) }}<span
                v-if="f.required"
                class="ext-field__req"
              >*</span>
            </span>
            <input
              v-if="f.type === 'boolean'"
              v-model="values[f.key]"
              type="checkbox"
            />
            <select
              v-else-if="f.type === 'select'"
              v-model="values[f.key]"
              class="input"
            >
              <option value="">—</option>
              <option
                v-for="o in f.options"
                :key="o.value"
                :value="o.value"
              >{{ shown(o) }}</option>
            </select>
            <input
              v-else-if="f.type === 'number'"
              v-model="values[f.key]"
              type="number"
              class="input"
              :min="f.min ?? undefined"
              :max="f.max ?? undefined"
            />
            <input
              v-else
              v-model="values[f.key]"
              :type="f.type === 'secret' ? 'password' : 'text'"
              :autocomplete="f.type === 'secret' ? 'new-password' : 'off'"
              class="input"
              :placeholder="f.placeholder"
              :data-testid="`ext-action-field-${f.key}`"
            />
            <span
              v-if="fieldErrors[f.key]"
              class="ext-field__error"
            >{{ fieldErrors[f.key] }}</span>
          </label>
          <div class="ext-modal__buttons">
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              @click="action = null"
            >
              {{ t("common.cancel") }}
            </button>
            <button
              type="submit"
              class="btn btn-primary btn-sm"
              :disabled="running"
              data-testid="ext-action-submit"
            >
              {{ running ? t("extensions.action.working") : t("extensions.mode.run") }}
            </button>
          </div>
        </form>
      </div>
    </Teleport>
  </div>
</template>

<style>
.ext-mode { position: relative; flex: 1; min-width: 0; flex-wrap: wrap; }
/* Anchor the popover to its button, not the entire left-hand toolbar. */
.ext-mode__anchor { position: relative; display: inline-flex; flex-shrink: 0; }
/* Flatten the default button component into the same flex flow, so narrow
   windows wrap entries instead of pushing the send controls off-screen. */
.ext-mode > .rit-left { display: contents; }
/* The shared .rit-mode-badge and .rit-close rules also style built-in modes. */
.ext-mode__err { color: var(--error); font-size: var(--text-xs); }
/* Wide enough that the longest built-in name ("Qualcomm Package Manager") stays on one line, but
   never wider than the window; a longer name from a user extension is cut with an ellipsis. */
.ext-mode__menu {
  position: absolute; bottom: calc(100% + 6px); left: 0; z-index: 50;
  min-width: min(300px, 94vw); max-width: min(420px, 94vw);
  padding: 4px; border: 1px solid var(--border); border-radius: var(--radius-md, 8px);
  background: var(--bg-secondary); box-shadow: var(--shadow-lg, 0 8px 24px rgba(0, 0, 0, 0.25));
}
.ext-mode__item {
  display: flex; align-items: center; gap: 8px; width: 100%; padding: 6px 10px; border: 0;
  border-radius: var(--radius-sm, 4px); background: transparent; color: var(--text-primary);
  font-size: var(--text-sm); text-align: left; cursor: pointer;
}
.ext-mode__item:hover { background: var(--bg-hover, rgba(127, 127, 127, 0.12)); }
.ext-mode__item > span:not(.ext-mode__icon) { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ext-mode__icon { width: 18px; text-align: center; flex-shrink: 0; }
.ext-mode__empty { margin: 4px 10px; font-size: var(--text-xs); color: var(--text-secondary); }
.ext-mode__sep { margin: 4px 0; border: 0; border-top: 1px solid var(--border); }
.ext-field__error { font-size: var(--text-xs); color: var(--error); }
</style>
