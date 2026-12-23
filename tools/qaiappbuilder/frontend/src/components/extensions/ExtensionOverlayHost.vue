<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->
<script setup lang="ts">
/**
 * Mounts the overlays extensions registered through `api.overlays` (same contract as
 * ModelBuilder): every overlay gets `open`, `shell` and the props of the last
 * `overlays.open(id, props)`, draws its own window, and emits `close`.
 */
import { computed, watch } from "vue";

import { closeOverlay, visibleOverlays, type OverlayEntry } from "@/composables/extensionRegistry";
import { useUiStore } from "@/stores/ui";

const ui = useUiStore();
const overlays = computed(() => visibleOverlays(ui.activeToolMode ?? null));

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
  <component
    :is="o.component"
    v-for="o in overlays"
    :key="o.id"
    v-bind="o.props"
    :open="o.open"
    shell="classic"
    @close="closeOverlay(o.id)"
  />
</template>
