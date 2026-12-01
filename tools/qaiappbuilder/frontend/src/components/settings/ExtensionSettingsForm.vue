<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->
<script setup lang="ts">
/**
 * The settings form of ONE extension, built from its manifest `settings[]`.
 *
 * One component for every place that edits an extension's settings:
 *   - Settings > Extensions > Configure (the host dialog), and
 *   - an extension's own panel under the chat box, through
 *     `api.components.SettingsForm` (see `useExtensionFrontend.ts`).
 * So the look, the languages, the validation and the way a secret is handled are the
 * same everywhere, and an extension never has to draw its own inputs.
 *
 * Field types follow the manifest: `text` / `secret` / `bool` / `number` / `select`.
 *   - A secret is write-only: the server only says `is_set`. An empty box means "keep it".
 *     Clear marks it for removal (the box empties and says so; Undo takes it back).
 *   - A secret with `reveal` (a user name) is shown back as plain text; emptying it clears it.
 *
 * Buttons of the extension (e.g. "Test connection"): declared in the manifest as
 * `ui.actions[]` with `"in_settings": true`, handled by `ctx.register_action(id, handler)`.
 * The form shows them next to Save, runs the handler through the same route the chat
 * box's action buttons use, and shows the handler's `message` on ONE line (an error
 * when `ok` is false). `requires_saved` switches a button off while there are unsaved
 * changes. The result's `prompt` is ignored: a settings form has no conversation.
 * So an extension needs no front-end code at all for its settings and their buttons.
 *
 * Slots / events (this is the whole contract an extension can rely on):
 *   - default slot ......... extra content between the fields and the buttons
 *   - `actions` slot ....... EXTRA buttons drawn by the extension's own front-end code,
 *                            shown after the declared ones; slot props `{ busy, dirty }`
 *   - `@saved` ............. after a successful save (the dialog closes, or stays open)
 *   - `@cancel` ............ the Cancel button (only shown when `cancellable`)
 *   - `@loaded` ............ the fields were read (`{ fields }`)
 *   - `@error` ............. a load or save failed (`message`)
 *   - `defineExpose({ reload, save })` lets the parent trigger either.
 */
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";

import {
  getExtensionSettings,
  getExtensionSettingsActions,
  runExtensionAction,
  saveExtensionSettings,
  type ExtensionSetting,
  type ExtensionSettingsAction,
} from "@/api/extensions";
import { ApiError } from "@/api/errors";
import { resolveLocalizedText } from "@/composables/extensionText";
import { useUiStore } from "@/stores/ui";

const props = withDefaults(
  defineProps<{
    /** The extension whose settings are edited. */
    extension: string;
    /** Show a Cancel button (the host dialog does; an extension panel usually does not). */
    cancellable?: boolean;
    /** The Save button's label key override; defaults to `common.save`. */
    saveLabel?: string;
  }>(),
  { cancellable: false, saveLabel: "" },
);

const emit = defineEmits<{
  (e: "saved", fields: ExtensionSetting[]): void;
  (e: "cancel"): void;
  (e: "loaded", fields: ExtensionSetting[]): void;
  (e: "error", message: string): void;
}>();

const { t } = useI18n();
const ui = useUiStore();

const fields = ref<ExtensionSetting[]>([]);
const actions = ref<ExtensionSettingsAction[]>([]);
const running = ref("");
/** The last button result: one line, and whether it was a success. */
const result = ref<{ ok: boolean; message: string } | null>(null);
const draft = ref<Record<string, unknown>>({});
const clearSecrets = ref<Set<string>>(new Set());
const loading = ref(false);
const saving = ref(false);
const loaded = ref(false);
const errorText = ref("");
/** What each field held when it was read: `dirty` and `reveal` compare against it. */
const original = ref<Record<string, unknown>>({});

function fieldErrors(err: unknown): string {
  if (err instanceof ApiError) {
    const fe = err.details?.field_errors as Record<string, string[]> | undefined;
    if (fe && Object.keys(fe).length > 0) {
      return Object.entries(fe)
        .map(([k, v]) => `${k}: ${v.join(", ")}`)
        .join("; ");
    }
    return err.message;
  }
  return err instanceof Error ? err.message : String(err);
}

function initialValue(f: ExtensionSetting): unknown {
  if (f.type === "secret" && !f.reveal) return "";
  return f.value ?? (f.type === "bool" ? false : "");
}

function adopt(next: ExtensionSetting[]): void {
  fields.value = next;
  draft.value = Object.fromEntries(next.map((f) => [f.key, initialValue(f)]));
  original.value = { ...draft.value };
  clearSecrets.value = new Set();
}

async function reload(): Promise<void> {
  loading.value = true;
  errorText.value = "";
  try {
    adopt(await getExtensionSettings(props.extension));
    try {
      actions.value = await getExtensionSettingsActions(props.extension);
    } catch {
      actions.value = []; // the fields still work without the buttons
    }
    result.value = null;
    loaded.value = true;
    emit("loaded", fields.value);
  } catch (err) {
    errorText.value = fieldErrors(err);
    emit("error", errorText.value);
  } finally {
    loading.value = false;
  }
}

onMounted(reload);
watch(() => props.extension, reload);

/** A setting's label / hint in the UI language when the manifest gave one per language. */
function textOf(f: ExtensionSetting, which: "label" | "description"): string {
  const per = which === "label" ? f.labels : f.descriptions;
  const plain = which === "label" ? f.label : f.description;
  return per && Object.keys(per).length > 0 ? resolveLocalizedText(per, ui.locale) || plain : plain;
}

function toggleClear(key: string): void {
  const next = new Set(clearSecrets.value);
  if (next.has(key)) next.delete(key);
  else {
    next.add(key);
    draft.value[key] = ""; // anything typed is dropped: Clear means "remove the stored value"
  }
  clearSecrets.value = next;
}

/** The body of `PUT .../settings`: only what changes, nothing for an untouched secret. */
function collect(): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const f of fields.value) {
    const v = draft.value[f.key];
    if (f.type === "secret") {
      if (f.reveal) {
        const next = typeof v === "string" ? v.trim() : "";
        if (next !== String(original.value[f.key] ?? "")) values[f.key] = next === "" ? null : next;
      } else if (clearSecrets.value.has(f.key)) values[f.key] = null;
      else if (typeof v === "string" && v !== "") values[f.key] = v; // empty = keep
    } else if (f.type === "number") {
      values[f.key] = v === "" || v === null || v === undefined ? null : Number(v);
    } else if (f.type === "text" || f.type === "select") {
      values[f.key] = v === "" ? null : v;
    } else {
      values[f.key] = v;
    }
  }
  return values;
}

/** A button's text in the UI language (`labels`), else its plain `label`. */
function actionText(a: ExtensionSettingsAction): string {
  return a.labels && Object.keys(a.labels).length > 0
    ? resolveLocalizedText(a.labels, ui.locale) || a.label
    : a.label;
}

async function runAction(a: ExtensionSettingsAction): Promise<void> {
  if (running.value || saving.value || !loaded.value) return;
  running.value = a.id;
  result.value = null;
  try {
    const r = await runExtensionAction(props.extension, a.id, ui.locale);
    result.value = { ok: r.ok, message: r.message || (r.ok ? t("extensions.settings.actionDone") : "") };
  } catch (err) {
    result.value = { ok: false, message: fieldErrors(err) };
    emit("error", result.value.message);
  } finally {
    running.value = "";
  }
}

/** Something would change on Save (a typed secret, a Clear, an edited plain value). */
const dirty = computed(() => {
  for (const f of fields.value) {
    const v = draft.value[f.key];
    if (f.type === "secret" && !f.reveal) {
      if (clearSecrets.value.has(f.key) || (typeof v === "string" && v !== "")) return true;
    } else if (String(v ?? "") !== String(original.value[f.key] ?? "")) {
      return true;
    }
  }
  return false;
});

async function save(): Promise<boolean> {
  if (saving.value || !loaded.value) return false;
  saving.value = true;
  errorText.value = "";
  try {
    const next = await saveExtensionSettings(props.extension, collect());
    adopt(next); // secrets: the box empties and `is_set` is fresh
    emit("saved", next);
    return true;
  } catch (err) {
    errorText.value = fieldErrors(err);
    emit("error", errorText.value);
    return false;
  } finally {
    saving.value = false;
  }
}

defineExpose({ reload, save, dirty });

const busy = computed(() => loading.value || saving.value || running.value !== "");
</script>

<template>
  <form
    class="ext-settings-form"
    data-testid="ext-settings-form"
    @submit.prevent="save"
  >
    <p
      v-if="loaded && fields.length === 0"
      class="ext-panel__muted"
    >
      {{ t("extensions.settings.none") }}
    </p>
    <label
      v-for="f in fields"
      :key="f.key"
      class="ext-field"
    >
      <span class="ext-field__label">
        {{ textOf(f, "label") }}<span
          v-if="f.required"
          class="ext-field__req"
        >*</span>
      </span>
      <input
        v-if="f.type === 'bool'"
        v-model="draft[f.key]"
        type="checkbox"
        :disabled="busy"
        :data-testid="`ext-field-${f.key}`"
      />
      <select
        v-else-if="f.type === 'select'"
        v-model="draft[f.key]"
        class="svc-cfg-select"
        :disabled="busy"
        :data-testid="`ext-field-${f.key}`"
      >
        <option value="">—</option>
        <option
          v-for="o in f.options"
          :key="o"
          :value="o"
        >{{ o }}</option>
      </select>
      <input
        v-else-if="f.type === 'number'"
        v-model="draft[f.key]"
        type="number"
        class="svc-cfg-input"
        :min="f.min ?? undefined"
        :max="f.max ?? undefined"
        :disabled="busy"
        :data-testid="`ext-field-${f.key}`"
      />
      <!-- A `reveal` secret (a user name) is shown as plain text and is cleared by emptying
           the field; any other secret stays hidden, with its Clear button to the right. -->
      <input
        v-else-if="f.type === 'secret' && f.reveal"
        v-model="draft[f.key]"
        type="text"
        class="svc-cfg-input"
        autocomplete="off"
        :disabled="busy"
        :placeholder="t('extensions.settings.secretUnset')"
        :data-testid="`ext-secret-${f.key}`"
      />
      <div
        v-else-if="f.type === 'secret'"
        class="ext-field__secret"
      >
        <input
          v-model="draft[f.key]"
          type="password"
          class="svc-cfg-input"
          autocomplete="new-password"
          :disabled="busy || clearSecrets.has(f.key)"
          :placeholder="clearSecrets.has(f.key)
            ? t('extensions.settings.willClear')
            : f.is_set ? '********' : t('extensions.settings.secretUnset')"
          :title="f.is_set ? t('extensions.settings.secretKeep') : ''"
          :data-testid="`ext-secret-${f.key}`"
        />
        <button
          v-if="f.is_set"
          type="button"
          class="btn btn-ghost btn-sm ext-field__clear"
          :disabled="busy"
          :data-testid="`ext-secret-clear-${f.key}`"
          @click="toggleClear(f.key)"
        >
          {{ clearSecrets.has(f.key) ? t("extensions.settings.undo") : t("extensions.settings.clear") }}
        </button>
      </div>
      <input
        v-else
        v-model="draft[f.key]"
        type="text"
        class="svc-cfg-input"
        :disabled="busy"
        :data-testid="`ext-field-${f.key}`"
      />
      <span
        v-if="textOf(f, 'description')"
        class="ext-field__hint"
      >{{ textOf(f, "description") }}</span>
    </label>

    <slot />

    <p
      v-if="errorText"
      class="ext-field__error"
      role="alert"
      data-testid="ext-settings-error"
    >
      {{ errorText }}
    </p>

    <p
      v-if="result && result.message"
      class="ext-settings-form__result"
      :class="result.ok ? 'ext-settings-form__result--ok' : 'ext-field__error'"
      :role="result.ok ? 'status' : 'alert'"
      data-testid="ext-action-result"
    >
      {{ result.message }}
    </p>

    <div class="ext-modal__buttons ext-settings-form__buttons">
      <button
        v-for="a in actions"
        :key="a.id"
        type="button"
        class="btn btn-ghost btn-sm"
        :disabled="busy || (a.requires_saved && dirty)"
        :title="a.requires_saved && dirty ? t('extensions.settings.saveFirst') : a.description"
        :data-testid="`ext-action-${a.id}`"
        @click="runAction(a)"
      >
        {{ actionText(a) }}
      </button>
      <slot
        name="actions"
        :busy="busy"
        :dirty="dirty"
      />
      <button
        v-if="cancellable"
        type="button"
        class="btn btn-ghost btn-sm"
        @click="emit('cancel')"
      >
        {{ t("common.cancel") }}
      </button>
      <button
        v-if="fields.length"
        type="submit"
        class="btn btn-primary btn-sm"
        :disabled="busy || !dirty"
        data-testid="ext-settings-save"
      >
        {{ saveLabel || t("common.save") }}
      </button>
    </div>
  </form>
</template>
