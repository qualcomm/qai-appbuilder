<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->
<script setup lang="ts">
/**
 * Settings -> Extensions (design doc §7): list / add / enable / disable /
 * reload / configure / uninstall user extensions.
 *
 * Adding is two-step: the archive or folder is staged and validated by the
 * backend, which returns what the extension would add (tools with their
 * permission group, skills, prompts, MCP servers, whether it runs code); the
 * user confirms before any of its code runs.
 *

 */
import { computed, h, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";

import {
  confirmExtensionInstall,
  discardExtensionInstall,
  listExtensions,
  reloadAllExtensions,
  installExtensionDeps,
  reloadExtension,
  setExtensionEnabled,
  setExtensionSandbox,
  stageExtensionFolderFiles,
  stageExtensionZip,
  uninstallExtension,
  type ExtensionStatus,
  type InstallSummary,
} from "@/api/extensions";
import { ApiError } from "@/api/errors";
import ChannelInfoDialog from "@/components/channels/ChannelInfoDialog.vue";
import ExtensionSettingsForm from "@/components/settings/ExtensionSettingsForm.vue";
import { settingsSectionsOf } from "@/composables/extensionRegistry";
import { renderMarkdown } from "@/composables/markdown";
import { useExtensionModes } from "@/composables/useExtensionModes";
import { useToast } from "@/composables/useToast";
import { EXTENSION_STUDIO, useExtensionStudio } from "@/composables/useExtensionStudio";

// The guide ships inside the app bundle (installed with the frontend), so it opens offline.
const guideSource = import.meta.glob<string>("../../../../factory/extensions/extension-studio/skills/create-extension/references/development-guide.*.md", {
  eager: true,
  query: "?raw",
  import: "default",
});
const guideOpen = ref(false);
const GUIDE_FILENAME = "extension-development-guide.md";

/** Save the guide's Markdown where the user chooses (browser save dialog). */
async function saveGuide(): Promise<void> {
  const raw = Object.values(guideSource)[0] ?? "";
  if (!raw) return;
  const blob = new Blob([raw], { type: "text/markdown;charset=utf-8" });
  const picker = (window as unknown as {
    showSaveFilePicker?: (o: unknown) => Promise<{
      createWritable: () => Promise<{ write: (b: Blob) => Promise<void>; close: () => Promise<void> }>;
    }>;
  }).showSaveFilePicker;
  try {
    if (picker) {
      const handle = await picker({
        suggestedName: GUIDE_FILENAME,
        types: [{ description: "Markdown", accept: { "text/markdown": [".md"] } }],
      });
      const writable = await handle.createWritable();
      await writable.write(blob);
      await writable.close();
    } else {
      // Browsers without the File System Access API: a normal download.
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = GUIDE_FILENAME;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    }
    toast.success(t("extensions.guideSaved"));
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") return; // user cancelled
    toast.error(errText(err));
  }
}
const guideHtml = computed(() => {
  const raw = Object.values(guideSource)[0] ?? "";
  return raw ? renderMarkdown(raw, { markedOptions: { breaks: true } }) : "";
});

// Rendered via a render function rather than a template v-html: the HTML is the bundled
// in-repo guide (not user input) and is sanitised by renderMarkdown (marked + DOMPurify).
const GuideBody = () => h("div", { class: "ext-guide", innerHTML: guideHtml.value });

const { t } = useI18n();
const toast = useToast();
const modes = useExtensionModes();

const extensions = ref<ExtensionStatus[]>([]);
const loading = ref(false);
const busy = ref<string | null>(null);
const openStudio = useExtensionStudio();
const studioReady = computed(() =>
  extensions.value.some((e) => e.name === EXTENSION_STUDIO && e.state === "loaded"),
);
const expanded = ref<Set<string>>(new Set());

function errText(err: unknown): string {
  if (err instanceof ApiError) {
    const fields = err.details?.field_errors as Record<string, string[]> | undefined;
    if (fields && Object.keys(fields).length > 0) {
      return Object.entries(fields)
        .map(([k, v]) => `${k}: ${v.join(", ")}`)
        .join("; ");
    }
    return err.message;
  }
  return err instanceof Error ? err.message : String(err);
}

async function refresh(): Promise<void> {
  loading.value = true;
  try {
    const r = await listExtensions();
    extensions.value = r.extensions;
  } catch (err) {
    toast.error(t("extensions.toast.loadFailed", { error: errText(err) }));
  } finally {
    loading.value = false;
  }
}

function replaceStatus(status: ExtensionStatus): void {
  const i = extensions.value.findIndex((e) => e.name === status.name);
  if (i >= 0) extensions.value.splice(i, 1, status);
  else extensions.value = [...extensions.value, status].sort((a, b) => a.name.localeCompare(b.name));
}

async function run<T>(key: string, op: () => Promise<T>): Promise<T | undefined> {
  if (busy.value) return undefined;
  busy.value = key;
  try {
    const result = await op();
    // Enable / disable / reload / install / uninstall change which extensions are loaded, and with
    // them the slash commands the chat box accepts and the composer's menu: bring both up to date
    // now instead of at the next page load.
    void modes.refreshEntries();
    return result;
  } catch (err) {
    toast.error(errText(err));
    return undefined;
  } finally {
    busy.value = null;
  }
}

function reportStatus(status: ExtensionStatus | undefined, okKey: string): void {
  if (!status) return;
  replaceStatus(status);
  if (status.state === "failed") {
    toast.error(t("extensions.toast.failed", { name: status.name, error: status.error }));
  } else {
    toast.success(t(okKey, { name: status.name }));
  }
}

async function onReloadAll(): Promise<void> {
  const r = await run("*", reloadAllExtensions);
  if (r) {
    extensions.value = r.extensions;
    toast.success(t("extensions.toast.reloadedAll"));
  }
}

async function onReload(ext: ExtensionStatus): Promise<void> {
  reportStatus(await run(ext.name, () => reloadExtension(ext.name)), "extensions.toast.reloaded");
}

async function onInstallDeps(ext: ExtensionStatus): Promise<void> {
  reportStatus(await run(ext.name, () => installExtensionDeps(ext.name)), "extensions.toast.depsInstalled");
}

async function onToggle(ext: ExtensionStatus): Promise<void> {
  const enable = ext.state === "disabled";
  reportStatus(
    await run(ext.name, () => setExtensionEnabled(ext.name, enable)),
    enable ? "extensions.toast.enabled" : "extensions.toast.disabled",
  );
}

async function onSandbox(ext: ExtensionStatus): Promise<void> {
  const enable = !ext.sandbox;
  const done = await run(ext.name, () => setExtensionSandbox(ext.name, enable));
  if (done === undefined) return;
  toast.success(t(enable ? "extensions.toast.sandboxOn" : "extensions.toast.sandboxOff"));
  await refresh();
}

function toggleDetails(name: string): void {
  const next = new Set(expanded.value);
  if (next.has(name)) next.delete(name);
  else next.add(name);
  expanded.value = next;
}

function stateLabel(ext: ExtensionStatus): string {
  if (ext.state === "loaded" && ext.warnings.length > 0) return t("extensions.state.warnings");
  return t(`extensions.state.${ext.state}`);
}

function stateClass(ext: ExtensionStatus): string {
  if (ext.state === "failed") return "ext-dot--err";
  if (ext.state === "disabled") return "ext-dot--off";
  return ext.warnings.length > 0 ? "ext-dot--warn" : "ext-dot--ok";
}

// ── Uninstall ────────────────────────────────────────────────────────────
const removing = ref<ExtensionStatus | null>(null);
const purgeData = ref(false);

function askUninstall(ext: ExtensionStatus): void {
  removing.value = ext;
  purgeData.value = false;
}

async function confirmUninstall(): Promise<void> {
  const ext = removing.value;
  if (!ext) return;
  const done = await run(ext.name, async () => {
    await uninstallExtension(ext.name, purgeData.value);
    return true;
  });
  if (done) {
    extensions.value = extensions.value.filter((e) => e.name !== ext.name);
    toast.success(t("extensions.toast.uninstalled", { name: ext.name }));
  }
  removing.value = null;
}

// ── Settings card ────────────────────────────────────────────────────────
// The form itself (fields, secrets, Clear/Undo, validation, save) is the shared
// <ExtensionSettingsForm>; this panel only opens it and reports the outcome.
const configuring = ref<string | null>(null);

function openSettings(ext: ExtensionStatus): void {
  configuring.value = ext.name;
}

async function onSettingsSaved(): Promise<void> {
  const name = configuring.value;
  configuring.value = null;
  if (name) toast.success(t("extensions.toast.settingsSaved", { name }));
  await refresh(); // MCP servers may have started / stopped
}

/** Settings sections the extension's front end registered (`api.settingsSections`). */
const sections = computed(() => (configuring.value ? settingsSectionsOf(configuring.value) : []));

function onSettingsError(message: string): void {
  toast.error(message);
}
// ── Add (stage -> confirm) ───────────────────────────────────────────────
const fileInput = ref<HTMLInputElement | null>(null);
const folderInput = ref<HTMLInputElement | null>(null);
const staged = ref<InstallSummary | null>(null);

async function onPickZip(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  const summary = await run("+", () => stageExtensionZip(file));
  if (summary) staged.value = summary;
}

async function onPickFolder(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = "";
  if (files.length === 0) return;
  const summary = await run("+", () => stageExtensionFolderFiles(files));
  if (summary) staged.value = summary;
}

async function confirmInstall(): Promise<void> {
  const s = staged.value;
  if (!s) return;
  const status = await run("+", () => confirmExtensionInstall(s.token, s.replaces));
  staged.value = null;
  reportStatus(status, "extensions.toast.installed");
}

async function cancelInstall(): Promise<void> {
  const s = staged.value;
  staged.value = null;
  if (s) {
    try {
      await discardExtensionInstall(s.token);
    } catch {
      // swept by the backend later
    }
  }
}

const groupLabel = (g: string | null): string =>
  g ? t(`extensions.group.${g}`) : t("extensions.group.none");

const empty = computed(() => !loading.value && extensions.value.length === 0);

// Two groups: built-in (ships with the app) and user-added. "Active" = loaded (switched on).
type GroupKey = "builtin" | "user";
const groups = computed(() =>
  (["builtin", "user"] as const).map((key: GroupKey) => {
    const items = extensions.value.filter((e) => (key === "builtin") === !!e.builtin);
    return { key, items, active: items.filter((e) => e.state === "loaded").length };
  }),
);
const collapsedGroups = ref<Set<GroupKey>>(new Set());
function toggleGroup(key: GroupKey): void {
  const next = new Set(collapsedGroups.value);
  if (!next.delete(key)) next.add(key);
  collapsedGroups.value = next;
}

onMounted(refresh);
</script>

<template>
  <div
    class="ext-panel"
    data-testid="extensions-panel"
  >
    <ChannelInfoDialog
      :open="guideOpen"
      icon="📘"
      :title="t('extensions.guideLink')"
      subtitle=""
      wide
      @close="guideOpen = false"
    >
      <GuideBody />
      <template #footer>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          data-testid="ext-guide-save"
          @click="saveGuide"
        >
          {{ t("extensions.guideSave") }}
        </button>
      </template>
    </ChannelInfoDialog>
    <header class="ext-panel__head">
      <div>
        <h3 class="ext-panel__title">
          {{ t("extensions.title") }}
        </h3>
        <p class="ext-panel__subtitle">
          {{ t("extensions.subtitle") }}
        </p>
        <p class="ext-panel__subtitle">
          {{ t("extensions.guidePrefix") }}
          <a
            href="#"
            data-testid="ext-guide-link"
            @click.prevent="guideOpen = true"
          >{{ t("extensions.guideLink") }}</a><template v-if="studioReady">
            {{ t("extensions.guideOr") }}
            <a
              href="#"
              data-testid="ext-studio-link"
              @click.prevent="openStudio(t('extensions.studio.prefill'))"
            >{{ t("extensions.studio.name") }}</a>
          </template>
        </p>
      </div>
      <div class="ext-panel__actions">
        <input
          ref="fileInput"
          type="file"
          accept=".zip,application/zip"
          class="ext-hidden"
          data-testid="ext-zip-input"
          @change="onPickZip"
        />
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :disabled="!!busy"
          @click="fileInput?.click()"
        >
          {{ t("extensions.action.addZip") }}
        </button>
        <input
          ref="folderInput"
          type="file"
          webkitdirectory
          multiple
          class="ext-hidden"
          data-testid="ext-folder-input"
          @change="onPickFolder"
        />
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :disabled="!!busy"
          @click="folderInput?.click()"
        >
          {{ t("extensions.action.addFolder") }}
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          :disabled="!!busy"
          @click="onReloadAll"
        >
          {{ t("extensions.action.reloadAll") }}
        </button>
      </div>
    </header>

    <p
      v-if="loading && extensions.length === 0"
      class="ext-panel__muted"
    >
      {{ t("common.loading") }}
    </p>
    <div
      v-else-if="empty"
      class="ext-panel__empty"
    >
      <p>{{ t("extensions.empty.title") }}</p>
      <p class="ext-panel__muted">
        {{ t("extensions.empty.hint") }}
      </p>
      <button
        v-if="studioReady"
        type="button"
        class="btn btn-primary btn-sm"
        @click="openStudio(t('extensions.studio.prefill'))"
      >
        {{ t("extensions.studio.name") }}
      </button>
    </div>

    <div
      v-else
      class="ext-groups"
    >
      <section
        v-for="g in groups"
        :key="g.key"
        class="ext-group"
        :data-testid="`ext-group-${g.key}`"
      >
        <button
          type="button"
          class="ext-group__head"
          :aria-expanded="!collapsedGroups.has(g.key)"
          :data-testid="`ext-group-toggle-${g.key}`"
          @click="toggleGroup(g.key)"
        >
          <span class="ext-group__arrow">{{ collapsedGroups.has(g.key) ? "▸" : "▾" }}</span>
          <span class="ext-group__title">{{ t(`extensions.group_${g.key}`) }}</span>
          <span class="ext-group__count">{{ t("extensions.groupCount", { total: g.items.length, active: g.active }) }}</span>
        </button>
        <p
          v-if="!collapsedGroups.has(g.key) && g.items.length === 0"
          class="ext-panel__muted"
        >
          {{ t(`extensions.groupEmpty_${g.key}`) }}
        </p>
        <ul
          v-if="!collapsedGroups.has(g.key) && g.items.length > 0"
          class="ext-list"
        >
          <li
            v-for="ext in g.items"
            :key="ext.name"
            class="ext-card"
            :class="{ 'ext-card--off': ext.state === 'disabled' }"
            :data-testid="`ext-card-${ext.name}`"
          >
            <div class="ext-card__main">
              <span
                class="ext-dot"
                :class="stateClass(ext)"
              />
              <div class="ext-card__info">
                <div class="ext-card__name-row">
                  <span class="ext-card__name">{{ ext.name }}</span>
                  <span
                    v-if="ext.version"
                    class="ext-badge"
                  >v{{ ext.version }}</span>
                  <span
                    v-if="ext.builtin"
                    class="ext-badge ext-badge--builtin"
                    :data-testid="`ext-builtin-${ext.name}`"
                    :title="t('extensions.builtinHint')"
                  >{{ t("extensions.builtin") }}</span>
                  <span
                    class="ext-badge"
                    :class="`ext-badge--${ext.state}`"
                  >{{ stateLabel(ext) }}</span>
                </div>
                <div class="ext-card__summary">
                  <span v-if="ext.tools.length">{{ t("extensions.count.tools", { n: ext.tools.length }) }}</span>
                  <span v-if="ext.skills.length">{{ t("extensions.count.skills", { n: ext.skills.length }) }}</span>
                  <span v-if="ext.mcp_servers.length">{{ t("extensions.count.mcp", { n: ext.mcp_servers.length }) }}</span>
                  <span v-if="Object.keys(ext.prompts).length">{{ t("extensions.count.prompts") }}</span>
                </div>
                <p
                  v-if="ext.error"
                  class="ext-card__error"
                >
                  {{ ext.error }}
                </p>
                <div
                  v-if="expanded.has(ext.name)"
                  class="ext-card__details"
                >
                  <div v-if="ext.tools.length">
                    <b>{{ t("extensions.detail.tools") }}</b> {{ ext.tools.join(", ") }}
                  </div>
                  <div v-if="ext.skills.length">
                    <b>{{ t("extensions.detail.skills") }}</b> {{ ext.skills.join(", ") }}
                  </div>
                  <div v-if="ext.mcp_servers.length">
                    <b>{{ t("extensions.detail.mcp") }}</b> {{ ext.mcp_servers.join(", ") }}
                  </div>
                  <ul
                    v-if="ext.warnings.length"
                    class="ext-card__warnings"
                  >
                    <li
                      v-for="(w, i) in ext.warnings"
                      :key="i"
                    >
                      {{ w }}
                    </li>
                  </ul>
                </div>
              </div>
            </div>
            <div class="ext-card__actions">
              <!-- Row 1: same controls as a built-in extension. -->
              <div class="ext-card__row">
                <label
                  class="ext-card__sandbox"
                  :title="t('extensions.sandbox.hint')"
                >
                  <input
                    type="checkbox"
                    :checked="!!ext.sandbox"
                    :disabled="!!busy"
                    :data-testid="`ext-sandbox-${ext.name}`"
                    @change="onSandbox(ext)"
                  />
                  {{ t("extensions.sandbox.label") }}
                </label>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  @click="toggleDetails(ext.name)"
                >
                  {{ expanded.has(ext.name) ? t("extensions.action.less") : t("extensions.action.details") }}
                </button>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  :disabled="!!busy"
                  :data-testid="`ext-settings-${ext.name}`"
                  @click="openSettings(ext)"
                >
                  {{ t("extensions.action.settings") }}
                </button>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  :disabled="!!busy"
                  :data-testid="`ext-toggle-${ext.name}`"
                  @click="onToggle(ext)"
                >
                  {{ ext.state === "disabled" ? t("extensions.action.enable") : t("extensions.action.disable") }}
                </button>
                <button
                  v-if="ext.missing_python?.length"
                  type="button"
                  class="btn btn-ghost btn-sm"
                  :disabled="!!busy"
                  :title="ext.missing_python.join(', ')"
                  :data-testid="`ext-install-deps-${ext.name}`"
                  @click="onInstallDeps(ext)"
                >
                  {{ busy === ext.name ? t("extensions.action.working") : t("extensions.action.installDeps") }}
                </button>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  :disabled="!!busy || ext.state === 'disabled'"
                  @click="onReload(ext)"
                >
                  {{ busy === ext.name ? t("extensions.action.working") : t("extensions.action.reload") }}
                </button>
              </div>
              <!-- Row 2: only for user-added extensions. -->
              <div
                v-if="!ext.builtin"
                class="ext-card__row"
              >
                <template v-if="studioReady">
                  <button
                    type="button"
                    class="btn btn-ghost btn-sm"
                    :data-testid="`ext-ai-edit-${ext.name}`"
                    @click="openStudio(t('extensions.studio.editPrefill', { name: ext.name }))"
                  >
                    {{ t("extensions.studio.edit") }}
                  </button>
                  <button
                    type="button"
                    class="btn btn-ghost btn-sm"
                    @click="openStudio(t('extensions.studio.restorePrefill', { name: ext.name }))"
                  >
                    {{ t("extensions.studio.restore") }}
                  </button>
                  <a
                    class="btn btn-ghost btn-sm"
                    :href="`/api/ext/extension-studio/export/${encodeURIComponent(ext.name)}`"
                    :download="`${ext.name}.zip`"
                  >{{ t("extensions.studio.export") }}</a>
                </template>
                <button
                  type="button"
                  class="btn btn-ghost btn-sm ext-danger"
                  :disabled="!!busy"
                  :data-testid="`ext-remove-${ext.name}`"
                  @click="askUninstall(ext)"
                >
                  {{ t("extensions.action.uninstall") }}
                </button>
              </div>
            </div>
          </li>
        </ul>
      </section>
    </div>

    <!-- Install confirmation: what the extension adds (nothing ran yet). -->
    <Teleport to="body">
      <div
        v-if="staged"
        class="ext-modal-overlay"
        @click.self="cancelInstall"
      >
        <div
          class="ext-modal"
          role="dialog"
          aria-modal="true"
          data-testid="ext-install-dialog"
        >
          <h3 class="ext-modal__title">
            {{ staged.replaces ? t("extensions.install.titleUpdate") : t("extensions.install.title") }}
          </h3>
          <p class="ext-modal__name">
            <b>{{ staged.name }}</b> v{{ staged.version }}
            <span v-if="staged.installed_version"> ({{ t("extensions.install.replaces", { v: staged.installed_version }) }})</span>
          </p>
          <p class="ext-panel__muted">
            {{ staged.description }}
          </p>
          <p
            v-if="staged.runs_code"
            class="ext-modal__warn"
          >
            {{ t("extensions.install.runsCode") }}
          </p>
          <p
            v-if="staged.runs_frontend_code"
            class="ext-modal__warn"
            data-testid="ext-install-frontend-warning"
          >
            {{ t("extensions.install.runsFrontendCode") }}
          </p>
          <dl class="ext-modal__caps">
            <template v-if="staged.tools.length">
              <dt>{{ t("extensions.detail.tools") }}</dt>
              <dd>
                <span
                  v-for="tool in staged.tools"
                  :key="tool.name"
                  class="ext-chip"
                >
                  {{ tool.name }} · {{ groupLabel(tool.group) }}
                </span>
              </dd>
            </template>
            <template v-if="staged.skills.length">
              <dt>{{ t("extensions.detail.skills") }}</dt>
              <dd>{{ staged.skills.join(", ") }}</dd>
            </template>
            <template v-if="staged.mcp_servers.length">
              <dt>{{ t("extensions.detail.mcp") }}</dt>
              <dd>
                <div
                  v-for="m in staged.mcp_servers"
                  :key="m.name"
                >
                  {{ m.name }} — <code>{{ m.command || m.url }}</code>
                </div>
              </dd>
            </template>
            <template v-if="staged.prompts.length">
              <dt>{{ t("extensions.detail.prompts") }}</dt>
              <dd>{{ staged.prompts.join(", ") }}</dd>
            </template>
            <template v-if="staged.settings.length">
              <dt>{{ t("extensions.detail.settings") }}</dt>
              <dd>{{ staged.settings.map((s) => s.label).join(", ") }}</dd>
            </template>
          </dl>
          <ul
            v-if="staged.warnings.length"
            class="ext-card__warnings"
          >
            <li
              v-for="(w, i) in staged.warnings"
              :key="i"
            >
              {{ w }}
            </li>
          </ul>
          <p class="ext-panel__muted">
            {{ t("extensions.install.trust") }}
          </p>
          <div class="ext-modal__buttons">
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              @click="cancelInstall"
            >
              {{ t("common.cancel") }}
            </button>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="!!busy"
              data-testid="ext-install-confirm"
              @click="confirmInstall"
            >
              {{ staged.replaces ? t("extensions.action.update") : t("extensions.action.install") }}
            </button>
          </div>
        </div>
      </div>

      <!-- Settings card -->
      <div
        v-if="configuring"
        class="ext-modal-overlay"
        @click.self="configuring = null"
      >
        <div
          class="ext-modal"
          role="dialog"
          aria-modal="true"
          data-testid="ext-settings-dialog"
        >
          <h3 class="ext-modal__title">
            {{ t("extensions.settings.title", { name: configuring }) }}
          </h3>
          <ExtensionSettingsForm
            :key="configuring"
            :extension="configuring"
            cancellable
            @saved="onSettingsSaved"
            @cancel="configuring = null"
            @error="onSettingsError"
          />
          <section
            v-for="s in sections"
            :key="s.id"
            :data-testid="`ext-settings-section-${s.id}`"
          >
            <h4>{{ t(s.titleKey) }}</h4>
            <component :is="s.component" />
          </section>
        </div>
      </div>
      <!-- Uninstall -->
      <div
        v-if="removing"
        class="ext-modal-overlay"
        @click.self="removing = null"
      >
        <div
          class="ext-modal"
          role="dialog"
          aria-modal="true"
          data-testid="ext-uninstall-dialog"
        >
          <h3 class="ext-modal__title">
            {{ t("extensions.uninstall.title", { name: removing.name }) }}
          </h3>
          <p>{{ t("extensions.uninstall.message") }}</p>
          <label class="ext-check">
            <input
              v-model="purgeData"
              type="checkbox"
              data-testid="ext-purge"
            />
            {{ t("extensions.uninstall.purge") }}
          </label>
          <div class="ext-modal__buttons">
            <button
              type="button"
              class="btn btn-ghost btn-sm"
              @click="removing = null"
            >
              {{ t("common.cancel") }}
            </button>
            <button
              type="button"
              class="btn btn-danger btn-sm"
              :disabled="!!busy"
              data-testid="ext-uninstall-confirm"
              @click="confirmUninstall"
            >
              {{ t("extensions.action.uninstall") }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style>
.ext-guide { line-height: 1.6; overflow-wrap: anywhere; }
.ext-guide pre { overflow: auto; }
.ext-guide table { display: block; overflow: auto; }
.ext-panel { display: flex; flex-direction: column; gap: var(--space-4); }
.ext-card__sandbox { display: inline-flex; align-items: center; gap: var(--space-1); font-size: var(--text-sm); color: var(--text-secondary); cursor: pointer; }
.ext-panel__head { display: flex; justify-content: space-between; gap: var(--space-4); flex-wrap: wrap; }
.ext-panel__title { margin: 0; font-size: var(--text-lg); color: var(--text-primary); }
.ext-panel__subtitle, .ext-panel__muted { margin: var(--space-1) 0 0; font-size: var(--text-sm); color: var(--text-secondary); }
.ext-panel__actions { display: flex; gap: var(--space-2); align-items: flex-start; flex-wrap: wrap; }
.ext-panel__empty { padding: var(--space-6); text-align: center; border: 1px dashed var(--border); border-radius: var(--radius-md, 8px); }
.ext-hidden { display: none; }
.ext-groups { display: flex; flex-direction: column; gap: var(--space-4); }
.ext-group { display: flex; flex-direction: column; gap: var(--space-2); }
.ext-group__head { display: flex; align-items: center; gap: var(--space-2); width: 100%; padding: var(--space-1) 0; background: none; border: none; cursor: pointer; text-align: left; color: var(--text-primary); }
.ext-group__arrow { width: 1em; color: var(--text-secondary); }
.ext-group__title { font-weight: 600; font-size: var(--text-md, 1rem); }
.ext-group__count { font-size: var(--text-sm); color: var(--text-secondary); }
.ext-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: var(--space-2); }
.ext-card { display: flex; justify-content: space-between; gap: var(--space-3); padding: var(--space-3); border: 1px solid var(--border); border-radius: var(--radius-md, 8px); background: var(--bg-secondary); flex-wrap: wrap; }
.ext-card--off { opacity: 0.65; }
.ext-card__main { display: flex; gap: var(--space-3); min-width: 0; flex: 1; }
.ext-card__info { min-width: 0; flex: 1; }
.ext-card__name-row { display: flex; align-items: center; gap: var(--space-2); flex-wrap: wrap; }
.ext-card__name { font-weight: 600; color: var(--text-primary); }
.ext-card__summary { display: flex; gap: var(--space-3); font-size: var(--text-sm); color: var(--text-secondary); margin-top: var(--space-1); }
.ext-card__error { color: var(--error); font-size: var(--text-sm); margin: var(--space-1) 0 0; white-space: pre-wrap; }
.ext-card__details { margin-top: var(--space-2); font-size: var(--text-sm); display: flex; flex-direction: column; gap: var(--space-1); }
.ext-card__warnings { margin: var(--space-1) 0 0; padding-left: var(--space-5); color: var(--warning, #b7791f); font-size: var(--text-sm); }
.ext-card__actions { display: flex; flex-direction: column; gap: var(--space-1); align-items: flex-end; }
.ext-card__row { display: flex; gap: var(--space-1); align-items: center; justify-content: flex-end; flex-wrap: wrap; }
.ext-danger { color: var(--error); }
.ext-dot { width: 10px; height: 10px; border-radius: 50%; margin-top: 6px; flex: 0 0 auto; background: var(--text-secondary); }
.ext-dot--ok { background: var(--success, #2f9e44); }
.ext-dot--warn { background: var(--warning, #f59f00); }
.ext-dot--err { background: var(--error); }
.ext-badge { font-size: var(--text-xs); padding: 0 var(--space-2); border: 1px solid var(--border); border-radius: var(--radius-sm, 4px); color: var(--text-secondary); }
.ext-badge--failed { color: var(--error); border-color: var(--error); }
.ext-badge--builtin { color: var(--accent); border-color: var(--accent); }
.ext-chip { display: inline-block; margin: 0 var(--space-1) var(--space-1) 0; padding: 0 var(--space-2); border-radius: var(--radius-sm, 4px); background: var(--bg-tertiary, var(--bg-primary)); font-size: var(--text-xs); }
.ext-check { display: flex; align-items: center; gap: var(--space-2); font-size: var(--text-sm); }
</style>
