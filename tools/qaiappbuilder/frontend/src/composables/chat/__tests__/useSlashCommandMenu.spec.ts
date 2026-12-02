// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// The popover state (arrows, accept, Esc, Enter) and the popup component.

import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
vi.mock("@/composables/useExtensionFrontend", () => ({
  syncExtensionFrontends: vi.fn(async () => undefined),
}));

import SlashCommandMenu from "@/components/chat/SlashCommandMenu.vue";
import {
  __resetExtensionModesForTests,
  useExtensionModes,
} from "@/composables/useExtensionModes";
import { useSlashCommandMenu } from "../useSlashCommandMenu";

const EXT = {
  name: "pkg",
  label: "Pkg",
  icon: "",
  description: "",
  actions: [],
  commands: [
    {
      name: "qpm",
      action: "a",
      description: "Open",
      subcommands: [
        { name: "settings", description: "Settings" },
        { name: "submit", description: "Submit" },
      ],
    },
  ],
};

beforeEach(async () => {
  setActivePinia(createPinia());
  apiJson.mockReset();
  apiJson.mockResolvedValue({ extensions: [EXT] });
  __resetExtensionModesForTests();
  await useExtensionModes().refreshEntries();
});

describe("useSlashCommandMenu", () => {
  it("is closed for ordinary text and opens on a slash", () => {
    const m = useSlashCommandMenu();
    m.update("hello", 5);
    expect(m.open.value).toBe(false);
    m.update("/", 1);
    expect(m.open.value).toBe(true);
    m.update("", 0);
    expect(m.open.value).toBe(false);
  });

  it("narrows with each character and closes when nothing matches", () => {
    const m = useSlashCommandMenu();
    m.update("/", 1);
    const all = m.items.value.length;
    m.update("/q", 2);
    expect(m.items.value.map((i) => i.label)).toEqual(["qpm"]);
    expect(all).toBeGreaterThan(1);
    m.update("/qx", 3);
    expect(m.open.value).toBe(false);
  });

  it("arrow keys wrap around", () => {
    const m = useSlashCommandMenu();
    m.update("/", 1);
    const n = m.items.value.length;
    m.move(-1);
    expect(m.activeIndex.value).toBe(n - 1);
    m.move(1);
    expect(m.activeIndex.value).toBe(0);
  });

  it("accepting a command with subcommands inserts a space, which opens the second list", () => {
    const m = useSlashCommandMenu();
    m.update("/q", 2);
    expect(m.accept()).toEqual({ text: "/qpm ", caret: 5 });
    m.update("/qpm ", 5);
    expect(m.items.value.map((i) => i.label)).toEqual(["settings", "submit"]);
    m.move(1);
    expect(m.accept()).toEqual({ text: "/qpm submit", caret: 11 });
  });

  it("Esc closes it until the text changes", () => {
    const m = useSlashCommandMenu();
    m.update("/he", 3);
    expect(m.open.value).toBe(true);
    m.close();
    expect(m.open.value).toBe(false);
    m.update("/he", 3); // the caret moved, the text did not
    expect(m.open.value).toBe(false);
    m.update("/hel", 4);
    expect(m.open.value).toBe(true);
  });

  it("typing resets the highlight to the first row", () => {
    const m = useSlashCommandMenu();
    m.update("/", 1);
    m.move(1);
    m.move(1);
    m.update("/h", 2);
    expect(m.activeIndex.value).toBe(0);
  });

  it("hovering sets the highlight; an out-of-range index is ignored", () => {
    const m = useSlashCommandMenu();
    m.update("/", 1);
    m.setActive(2);
    expect(m.activeIndex.value).toBe(2);
    m.setActive(999);
    expect(m.activeIndex.value).toBe(2);
  });

  it("Enter sends a complete command but completes a partial one", () => {
    const m = useSlashCommandMenu();
    m.update("/help", 5);
    expect(m.enterShouldSend()).toBe(true);
    m.update("/he", 3);
    expect(m.enterShouldSend()).toBe(false);
  });

  it("follows the extension list: a command disappears when its extension is disabled", async () => {
    const m = useSlashCommandMenu();
    m.update("/q", 2);
    expect(m.open.value).toBe(true);
    apiJson.mockResolvedValue({ extensions: [] });
    await useExtensionModes().refreshEntries();
    expect(m.open.value).toBe(false);
  });

  it("accept with nothing showing does nothing", () => {
    const m = useSlashCommandMenu();
    m.update("hello", 5);
    expect(m.accept()).toBeNull();
  });
});

describe("the keyboard rules (onKey)", () => {
  const key = (k: string, extra: object = {}) => ({
    key: k,
    shiftKey: false,
    ctrlKey: false,
    metaKey: false,
    ...extra,
  });

  it("does nothing while the popover is closed (Enter sends, arrows recall history)", () => {
    const m = useSlashCommandMenu();
    m.update("hello", 5);
    for (const k of ["Enter", "Tab", "ArrowUp", "ArrowDown", "Escape"]) {
      expect(m.onKey(key(k))).toBeNull();
    }
  });

  it("arrows move and Esc closes", () => {
    const m = useSlashCommandMenu();
    m.update("/", 1);
    expect(m.onKey(key("ArrowDown"))).toBe("handled");
    expect(m.activeIndex.value).toBe(1);
    expect(m.onKey(key("ArrowUp"))).toBe("handled");
    expect(m.activeIndex.value).toBe(0);
    expect(m.onKey(key("Escape"))).toBe("handled");
    expect(m.open.value).toBe(false);
    expect(m.onKey(key("ArrowDown"))).toBeNull(); // closed: not ours any more
  });

  it("Tab always accepts the highlighted row", () => {
    const m = useSlashCommandMenu();
    m.update("/help", 5);
    expect(m.onKey(key("Tab"))).toBe("accept");
  });

  it("Enter sends a complete command and accepts a partial one", () => {
    const m = useSlashCommandMenu();
    m.update("/help", 5);
    expect(m.onKey(key("Enter"))).toBeNull(); // the composer sends /help
    m.update("/he", 3);
    expect(m.onKey(key("Enter"))).toBe("accept");
    m.update("/model", 6);
    expect(m.onKey(key("Enter"))).toBe("accept"); // needs an argument: complete it, do not send
  });

  it("leaves Shift / Ctrl / Meta combinations to the composer", () => {
    const m = useSlashCommandMenu();
    m.update("/he", 3);
    for (const mod of ["shiftKey", "ctrlKey", "metaKey"]) {
      expect(m.onKey(key("Enter", { [mod]: true }))).toBeNull();
      expect(m.onKey(key("Tab", { [mod]: true }))).toBeNull();
    }
  });

  it("never acts during IME composition", () => {
    const m = useSlashCommandMenu();
    m.update("/he", 3);
    expect(m.onKey(key("Enter", { isComposing: true }))).toBeNull();
    expect(m.onKey(key("Enter", { keyCode: 229 }))).toBeNull();
    expect(m.onKey(key("ArrowDown", { isComposing: true }))).toBeNull();
  });

  it("ignores other keys", () => {
    const m = useSlashCommandMenu();
    m.update("/he", 3);
    expect(m.onKey(key("a"))).toBeNull();
  });
});

describe("SlashCommandMenu.vue", () => {
  const items = [
    { label: "model", insert: "/model ", description: "Switch model", usage: "<n>", complete: false },
    { label: "models", insert: "/models", description: "List models", usage: "", complete: true },
  ];

  it("renders the heading, the rows, the usage hint and the description", () => {
    const w = mount(SlashCommandMenu, { props: { open: true, items, activeIndex: 0, heading: "Commands" } });
    expect(w.get('[data-testid="slash-menu"]').text()).toContain("Commands");
    const row = w.get('[data-testid="slash-item-model"]');
    expect(row.text()).toContain("/model");
    expect(row.text()).toContain("<n>");
    expect(row.text()).toContain("Switch model");
    expect(w.get('[data-testid="slash-item-models"]').text()).not.toContain("<");
    expect(row.classes()).toContain("is-active");
    expect(w.get('[data-testid="slash-item-models"]').classes()).not.toContain("is-active");
  });

  it("renders nothing when closed or empty", () => {
    expect(mount(SlashCommandMenu, { props: { open: false, items, activeIndex: 0, heading: "" } }).html()).toBe("<!--v-if-->");
    expect(mount(SlashCommandMenu, { props: { open: true, items: [], activeIndex: 0, heading: "" } }).html()).toBe("<!--v-if-->");
  });

  it("emits pick on mousedown (so the textarea keeps focus) and hover on enter", async () => {
    const w = mount(SlashCommandMenu, { props: { open: true, items, activeIndex: 0, heading: "C" } });
    await w.get('[data-testid="slash-item-models"]').trigger("mouseenter");
    expect(w.emitted("hover")).toEqual([[1]]);
    const ev = new MouseEvent("mousedown", { bubbles: true, cancelable: true });
    w.get('[data-testid="slash-item-models"]').element.dispatchEvent(ev);
    expect(w.emitted("pick")).toEqual([[1]]);
    expect(ev.defaultPrevented).toBe(true); // no blur of the textarea
  });
});
