// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * State of the `/` hint popover in the chat box (the rules are in `slashCommandMenu.ts`).
 *
 * Same shape as `useMentionAutocomplete` so the composer wires both the same way: `update` on every
 * input / caret move, `move` for the arrow keys, `accept` for Tab / Enter, `close` for Esc / blur.
 */
import { computed, ref } from "vue";

import { enterSendsAsIs, menuItems, slashContext, type MenuItem } from "@/composables/chat/slashCommandMenu";
import { useExtensionModes } from "@/composables/useExtensionModes";
import { useUiStore } from "@/stores/ui";

export function useSlashCommandMenu() {
  const modes = useExtensionModes();
  const ui = useUiStore();

  const text = ref("");
  const caret = ref(0);
  /** Esc closes it until the text changes again. */
  const dismissed = ref(false);
  const activeIndex = ref(0);

  const items = computed<MenuItem[]>(() => {
    if (dismissed.value) return [];
    return menuItems(slashContext(text.value, caret.value), modes.entries.value, ui.locale);
  });
  const open = computed(() => items.value.length > 0);

  function update(nextText: string, nextCaret: number): void {
    if (nextText !== text.value) {
      dismissed.value = false;
      activeIndex.value = 0;
    }
    text.value = nextText;
    caret.value = nextCaret;
    if (activeIndex.value >= items.value.length) activeIndex.value = 0;
  }

  function close(): void {
    dismissed.value = true;
  }

  function move(delta: 1 | -1): void {
    const n = items.value.length;
    if (n === 0) return;
    activeIndex.value = (activeIndex.value + delta + n) % n;
  }

  function setActive(index: number): void {
    if (index >= 0 && index < items.value.length) activeIndex.value = index;
  }

  /** The text the input becomes when the highlighted row is accepted (`null`: nothing to accept). */
  function accept(): { text: string; caret: number } | null {
    const item = items.value[activeIndex.value];
    if (item === undefined) return null;
    return { text: item.insert, caret: item.insert.length };
  }

  /** Enter sends the line as typed (a complete command), instead of completing the row. */
  function enterShouldSend(): boolean {
    return enterSendsAsIs(text.value, items.value[activeIndex.value]);
  }

  /**
   * The keyboard rules, for the composer's keydown handler. Returns what to do with the key:
   * `"accept"` (put the highlighted row in the box), `"handled"` (it moved or closed the popover),
   * or `null` (not ours: let the composer treat it as usual, e.g. Enter sends).
   * Never acts while an IME is composing, and leaves Shift / Ctrl / Meta combinations alone.
   */
  function onKey(ev: {
    key: string;
    shiftKey: boolean;
    ctrlKey: boolean;
    metaKey: boolean;
    isComposing?: boolean;
    keyCode?: number;
  }): "accept" | "handled" | null {
    if (!open.value || ev.isComposing || ev.keyCode === 229) return null;
    switch (ev.key) {
      case "ArrowDown":
        move(1);
        return "handled";
      case "ArrowUp":
        move(-1);
        return "handled";
      case "Escape":
        close();
        return "handled";
      case "Tab":
        return ev.shiftKey || ev.ctrlKey || ev.metaKey ? null : "accept";
      case "Enter":
        if (ev.shiftKey || ev.ctrlKey || ev.metaKey) return null;
        return enterShouldSend() ? null : "accept";
      default:
        return null;
    }
  }

  return {
    open,
    items,
    activeIndex: computed(() => activeIndex.value),
    update,
    close,
    move,
    setActive,
    accept,
    enterShouldSend,
    onKey,
  };
}
