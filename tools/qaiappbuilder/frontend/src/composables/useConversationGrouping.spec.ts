// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

vi.mock("vue-i18n", () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import {
  CONV_GROUP_CAP,
  GROUP_FOLD_STORAGE_KEY,
  useConversationGrouping,
} from "./useConversationGrouping";
import type { HistoryGroup, HistoryGroupKey } from "./useConversationGrouping";
import type { ConversationSummary } from "@/stores/conversations";

/** The group with this key; fails the test (instead of returning undefined) when it is absent. */
function pick(groups: HistoryGroup[], key: HistoryGroupKey): HistoryGroup {
  const g = groups.find((x) => x.key === key);
  if (!g) throw new Error(`no "${key}" group in: ${groups.map((x) => x.key).join(", ")}`);
  return g;
}

const DAY = 86_400_000;

/** A conversation `daysAgo` calendar days back (at midday, so it never straddles a bucket edge). */
function conv(id: string, daysAgo: number, extra: Partial<ConversationSummary> = {}): ConversationSummary {
  const d = new Date();
  d.setHours(12, 0, 0, 0);
  const iso = new Date(d.getTime() - daysAgo * DAY).toISOString();
  return { id, title: id, status: "active", created_at: iso, updated_at: iso, message_count: 1, ...extra };
}

function sample(): ConversationSummary[] {
  // today is "now" (midday may be in the future: clamp to just now so it is in the "today" bucket)
  const now = new Date().toISOString();
  return [
    { ...conv("t1", 0), updated_at: now },
    { ...conv("t2", 0), updated_at: now },
    conv("y1", 1),
    conv("w1", 3),
    conv("m1", 15),
    conv("e1", 90),
    conv("pin", 40, { pinned: true }),
  ];
}

beforeEach(() => localStorage.clear());

describe("useConversationGrouping: folding a whole group", () => {
  it("without `collapsible` nothing folds (unchanged behaviour for other callers)", () => {
    const { groupedConversations, setGroupCollapsed } = useConversationGrouping(ref(sample()));
    setGroupCollapsed("yesterday", true); // ignored
    const g = groupedConversations.value;
    expect(g.every((x) => !x.collapsed && !x.foldable)).toBe(true);
    expect(pick(g, "yesterday").items).toHaveLength(1);
    expect(localStorage.getItem(GROUP_FOLD_STORAGE_KEY)).toBeNull();
  });

  it("by default only today is open; the others are folded to their header with the right count", () => {
    const { groupedConversations } = useConversationGrouping(ref(sample()), { collapsible: true });
    const g = groupedConversations.value;
    expect(pick(g, "today").collapsed).toBe(false);
    expect(pick(g, "today").items.map((c) => c.id).sort()).toEqual(["t1", "t2"]);
    for (const k of ["yesterday", "thisWeek", "thisMonth", "earlier"] as const) {
      expect(pick(g, k).collapsed, k).toBe(true);
      expect(pick(g, k).items, k).toEqual([]);
      expect(pick(g, k).total, k).toBe(1);
      expect(pick(g, k).foldable, k).toBe(true);
    }
  });

  it("the pinned group is never folded and is not foldable", () => {
    const { groupedConversations, setGroupCollapsed } = useConversationGrouping(ref(sample()), { collapsible: true });
    setGroupCollapsed("pinned", true); // ignored
    const pinned = pick(groupedConversations.value, "pinned");
    expect(pinned.collapsed).toBe(false);
    expect(pinned.foldable).toBe(false);
    expect(pinned.items.map((c) => c.id)).toEqual(["pin"]);
  });

  it("opening a folded group shows its items; folding today hides them", () => {
    const { groupedConversations, setGroupCollapsed } = useConversationGrouping(ref(sample()), { collapsible: true });
    setGroupCollapsed("thisWeek", false);
    setGroupCollapsed("today", true);
    const g = groupedConversations.value;
    expect(pick(g, "thisWeek").items.map((c) => c.id)).toEqual(["w1"]);
    expect(pick(g, "today").items).toEqual([]);
    expect(pick(g, "today").total).toBe(2);
  });

  it("remembers the user's choices across reloads, and only for the groups they touched", () => {
    const first = useConversationGrouping(ref(sample()), { collapsible: true });
    first.setGroupCollapsed("yesterday", false);
    first.setGroupCollapsed("today", true);
    expect(JSON.parse(localStorage.getItem(GROUP_FOLD_STORAGE_KEY)!)).toEqual({ yesterday: false, today: true });

    const second = useConversationGrouping(ref(sample()), { collapsible: true }); // a fresh page load
    const g = second.groupedConversations.value;
    expect(pick(g, "yesterday").collapsed).toBe(false);
    expect(pick(g, "today").collapsed).toBe(true);
    expect(pick(g, "thisWeek").collapsed).toBe(true); // untouched: still the default
  });

  it("ignores a corrupt or hostile stored value", () => {
    for (const bad of ["not json", "[1,2]", "null", '{"today": "yes", "earlier": 1}']) {
      localStorage.setItem(GROUP_FOLD_STORAGE_KEY, bad);
      const { groupedConversations } = useConversationGrouping(ref(sample()), { collapsible: true });
      const g = groupedConversations.value;
      expect(pick(g, "today").collapsed, bad).toBe(false);
      expect(pick(g, "earlier").collapsed, bad).toBe(true);
    }
  });

  it("a new conversation in a folded group changes its count but does not unfold it", () => {
    const list = ref(sample());
    const { groupedConversations } = useConversationGrouping(list, { collapsible: true });
    list.value = [...list.value, conv("y2", 1)];
    const y = pick(groupedConversations.value, "yesterday");
    expect(y.total).toBe(2);
    expect(y.collapsed).toBe(true);
  });

  it("an open group still caps at CONV_GROUP_CAP with the 'more' toggle (the two features are independent)", () => {
    const many = Array.from({ length: CONV_GROUP_CAP + 3 }, (_, i) => conv(`w${i}`, 3));
    const { groupedConversations, setGroupCollapsed, toggleGroupExpanded } = useConversationGrouping(ref(many), {
      collapsible: true,
    });
    setGroupCollapsed("thisWeek", false);
    let g = pick(groupedConversations.value, "thisWeek");
    expect(g.items).toHaveLength(CONV_GROUP_CAP);
    expect(g.total).toBe(CONV_GROUP_CAP + 3);
    toggleGroupExpanded("thisWeek", true);
    g = pick(groupedConversations.value, "thisWeek");
    expect(g.items).toHaveLength(CONV_GROUP_CAP + 3);
  });

  it("keeps working when localStorage throws", () => {
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("quota");
    });
    const { groupedConversations, setGroupCollapsed } = useConversationGrouping(ref(sample()), { collapsible: true });
    expect(() => setGroupCollapsed("yesterday", false)).not.toThrow();
    expect(pick(groupedConversations.value, "yesterday").collapsed).toBe(false);
    spy.mockRestore();
  });
});
