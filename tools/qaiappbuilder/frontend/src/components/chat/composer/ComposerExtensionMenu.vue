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
 * - Selected: the extension's own toolbar (`api.modes`, as on MB), or just a
 *   mode tag "<icon> <label> ✕" when it has none. ✕ leaves the mode. The
 *   conversation is never switched or cleared.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";

import { useExtensionModes } from "@/composables/useExtensionModes";
import { EXTENSION_STUDIO, useExtensionStudio } from "@/composables/useExtensionStudio";
import {
  cancelWaitingOverlay,
  modeToolbarOf,
  noteComposerClick,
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
  /** An extension's composer button adds text to the draft. */
  "append-text": [chunk: string];
  /** An extension mode was entered: the parent leaves any built-in mode. */
  entered: [name: string];
}>();

const { t } = useI18n();
const router = useRouter();
const modes = useExtensionModes();

const open = ref(false);
const openStudio = useExtensionStudio();
// The studio is a tool for making extensions: it sits with "Extension settings", below the line.
const listed = computed(() => modes.entries.value.filter((e) => e.name !== EXTENSION_STUDIO));
const studio = computed(() => modes.entries.value.find((e) => e.name === EXTENSION_STUDIO));
function enterStudio(): void {
  open.value = false;
  void openStudio(t("extensions.studio.prefill"));
}
const root = ref<HTMLElement | null>(null);
const current = computed(() => modes.selectedFor(props.tabId));
// The extension's own MB-style toolbar replaces the tag.
const toolbar = computed(() => (current.value ? modeToolbarOf(current.value.name) : null));
const toolbarTab = computed(() => ({ id: props.tabId, conversationId: props.conversationId }));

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
// A panel opened by a button in this row appears above that button (ExtensionOverlayHost).
function onRowClick(e: MouseEvent): void {
  const button = e.target instanceof Element ? e.target.closest("button") : null;
  if (button) noteComposerClick(button);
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

</script>

<template>
  <div
    ref="root"
    class="rit-left ext-mode"
    data-testid="ext-mode"
    @click.capture="onRowClick"
  >
    <component
      :is="toolbar"
      v-if="current && toolbar"
      :key="current.name"
      :tab="toolbarTab"
      shell="classic"
      :exitable="true"
      :exit="exitMode"
      :fill-prompt="appendText"
    />
    <template v-else-if="current">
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
            v-for="e in listed"
            :key="e.name"
            type="button"
            role="menuitem"
            class="ext-mode__item"
            :title="e.description"
            :data-testid="`ext-menu-item-${e.name}`"
            @click="pick(e.name)"
          >
            <span>{{ shown(e) }}</span>
          </button>
          <p
            v-if="listed.length === 0"
            class="ext-mode__empty"
          >
            {{ t("extensions.mode.none") }}
          </p>
          <hr class="ext-mode__sep" />
          <button
            v-if="studio"
            type="button"
            role="menuitem"
            class="ext-mode__item"
            :title="studio.description"
            data-testid="ext-menu-studio"
            @click="enterStudio"
          >
            {{ shown(studio) }}
          </button>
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
.ext-mode__item > span { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ext-mode__empty { margin: 4px 10px; font-size: var(--text-xs); color: var(--text-secondary); }
.ext-mode__sep { margin: 4px 0; border: 0; border-top: 1px solid var(--border); }
</style>
