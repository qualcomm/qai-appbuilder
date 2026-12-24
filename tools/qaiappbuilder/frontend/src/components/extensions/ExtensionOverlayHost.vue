<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->
<script setup lang="ts">
/**
 * Mounts the overlays extensions registered through `api.overlays` (same contract as
 * ModelBuilder): every overlay gets `open`, `shell` and the props of the last
 * `overlays.open(id, props)`, draws its own window, and emits `close`.
 *
 * appbuilder only: an overlay opened from a composer button is placed just above that button
 * instead of where the extension centred it. This applies to a window that is the overlay's
 * root element and has `role="dialog"`; anything else (a full-screen backdrop) is left alone.
 * Such a panel behaves like a menu: a click outside it, Esc, or switching page or chat tab closes
 * it (hidden, not unmounted, so what was typed is kept). Panels opened by a slash command or a
 * tool result are not dismissed this way: the user did not open them.
 */
import { computed, onBeforeUnmount, onMounted, watch } from "vue";
import { useRoute } from "vue-router";

import { closeOverlay, visibleOverlays, type OverlayEntry } from "@/composables/extensionRegistry";
import { useChatTabsStore } from "@/stores/chatTabs";
import { useUiStore } from "@/stores/ui";

const ui = useUiStore();
const overlays = computed(() => visibleOverlays(ui.activeToolMode ?? null));

function dismissAnchored(): void {
  for (const o of overlays.value) {
    if (o.open && o.anchor) closeOverlay(o.id);
  }
}

function onPointerDown(e: Event): void {
  const inside = e
    .composedPath()
    .some((n) => n instanceof Element && n.classList.contains("ext-overlay"));
  if (!inside) dismissAnchored();
}

function onKeyDown(e: KeyboardEvent): void {
  if (e.key === "Escape" && !e.isComposing) dismissAnchored();
}

// Capture, so a page that stops propagation cannot keep the panel open.
onMounted(() => {
  document.addEventListener("pointerdown", onPointerDown, true);
  document.addEventListener("keydown", onKeyDown, true);
});
onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onPointerDown, true);
  document.removeEventListener("keydown", onKeyDown, true);
});

// Page or chat tab switched without a click (keyboard shortcut, a link, a notification).
const route = useRoute();
const tabs = useChatTabsStore();
watch([() => route?.fullPath, () => tabs.activeTabId], dismissAnchored);

/** `onAppMounted` runs once per registration (a reload registers a new entry). */
const started = new WeakSet<object>();
watch(
  overlays,
  (list) => {
    for (const o of list) {
      const hook: OverlayEntry["onAppMounted"] = o.onAppMounted;
      if (!hook || started.has(o.component)) continue;
      started.add(o.component);
      void Promise.resolve()
        .then(hook)
        .catch((err: unknown) => console.warn("[extension %s] onAppMounted failed", o.owner, err));
    }
  },
  { immediate: true },
);
</script>

<template>
  <div
    v-for="o in overlays"
    :key="o.id"
    class="ext-overlay"
    :class="{ 'ext-overlay--anchored': o.anchor }"
    :style="o.anchor && { '--ext-anchor-x': `${o.anchor.x}px`, '--ext-anchor-bottom': `${o.anchor.bottom}px` }"
  >
    <component
      :is="o.component"
      v-bind="o.props"
      :open="o.open"
      shell="classic"
      @close="closeOverlay(o.id)"
    />
  </div>
</template>

<style>
.ext-overlay { display: contents; }
/* `!important` beats the extension's inline styles. The translate keeps a wide window on screen
   when the button is near the right edge (`100%` there is the window's own width). */
.ext-overlay--anchored > [role="dialog"] {
  position: fixed !important;
  top: auto !important;
  right: auto !important;
  bottom: calc(var(--ext-anchor-bottom) + 8px) !important;
  left: var(--ext-anchor-x) !important;
  transform: translateX(min(0px, calc(100vw - var(--ext-anchor-x) - 100% - 8px))) !important;
  max-height: min(70vh, calc(100vh - var(--ext-anchor-bottom) - 16px)) !important;
  overflow: auto;
}
</style>
