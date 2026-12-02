<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->

<!--
  SlashCommandMenu.vue - the `/` hint popover above the chat box.

  Presentation only (the rules are in slashCommandMenu.ts, the state in useSlashCommandMenu.ts).
  Keys are handled by the composer. A row is picked with `mousedown` so the textarea keeps focus.
-->
<script setup lang="ts">
import type { MenuItem } from "@/composables/chat/slashCommandMenu";

defineProps<{
  open: boolean;
  items: readonly MenuItem[];
  activeIndex: number;
  /** The heading ("Commands" / "Subcommands"). */
  heading: string;
}>();

const emit = defineEmits<{
  (e: "pick", index: number): void;
  (e: "hover", index: number): void;
}>();
</script>

<template>
  <div
    v-if="open && items.length > 0"
    class="slash-popover"
    data-testid="slash-menu"
    role="listbox"
    @mousedown.prevent
  >
    <div class="slash-popover-heading">
      {{ heading }}
    </div>
    <button
      v-for="(item, idx) in items"
      :key="item.insert"
      type="button"
      class="slash-popover-item"
      :class="{ 'is-active': idx === activeIndex }"
      :data-testid="`slash-item-${item.label}`"
      role="option"
      :aria-selected="idx === activeIndex"
      @mousedown.prevent="emit('pick', idx)"
      @mouseenter="emit('hover', idx)"
    >
      <span class="slash-popover-name">/{{ item.label }}</span>
      <span
        v-if="item.usage"
        class="slash-popover-usage"
      >{{ item.usage }}</span>
      <span class="slash-popover-desc">{{ item.description }}</span>
    </button>
  </div>
</template>

<style scoped>
.slash-popover {
  position: absolute;
  bottom: 100%;
  left: 0;
  margin-bottom: var(--space-2, 8px);
  min-width: 320px;
  max-width: min(560px, 100%);
  max-height: 280px;
  overflow-y: auto;
  padding: var(--space-1, 4px);
  background: var(--bg-secondary, #1a1a1a);
  border: 1px solid var(--border, #333);
  border-radius: var(--radius, 6px);
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.32);
  z-index: 50;
}

.slash-popover-heading {
  padding: 4px 10px;
  color: var(--text-muted, #888);
  font-size: 0.75em;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.slash-popover-item {
  display: flex;
  align-items: baseline;
  gap: 8px;
  width: 100%;
  padding: 6px 10px;
  background: transparent;
  border: none;
  border-radius: var(--radius-sm, 4px);
  color: var(--text-primary, #eee);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.slash-popover-item:hover,
.slash-popover-item.is-active {
  background: var(--bg-hover, color-mix(in srgb, var(--accent, #7c5cff) 16%, transparent));
}

.slash-popover-name {
  flex: none;
  font-weight: 600;
  color: var(--accent, #7c5cff);
}

.slash-popover-usage {
  flex: none;
  color: var(--warning, #d9a441);
  font-size: 0.9em;
}

.slash-popover-desc {
  margin-left: auto;
  min-width: 0;
  color: var(--text-muted, #888);
  font-size: 0.88em;
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
