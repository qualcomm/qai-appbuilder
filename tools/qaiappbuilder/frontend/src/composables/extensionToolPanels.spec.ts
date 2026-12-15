// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// A tool the extension manifest marks with `opens_panel` opens that panel, but only after the
// assistant's turn is over: once per draft, never on an error or a stopped turn, never for a tool
// without the declaration.

import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api/http", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));
vi.mock("@/composables/useExtensionFrontend", () => ({
  syncExtensionFrontends: vi.fn(async () => undefined),
}));

import {
  __resetExtensionToolPanelsForTests,
  dropQueuedPanel,
  openQueuedPanel,
  queuePanelForToolResult,
  resultValue,
} from "@/composables/extensionToolPanels";
import {
  __resetExtensionModesForTests,
  useExtensionModes,
} from "@/composables/useExtensionModes";

const ID = "a5bf3103b1bb48808acb3045fd8cba5b";
const SAVED = `Draft saved.\ndraft_id: ${ID}\nPass this draft_id on EVERY later save.`;
const TOOL = "case_save_draft";

const entry = (tool_panels: unknown[]) => ({
  name: "qualcomm-case-manager",
  label: "Case",
  icon: "",
  description: "",
  actions: [],
  commands: [],
  tool_panels,
});

async function load(
  tool_panels: unknown[] = [{ tool: TOOL, panel: "submit", key: "draft_id" }],
) {
  apiJson.mockResolvedValue({ extensions: [entry(tool_panels)] });
  await useExtensionModes().refreshEntries();
}

const queue = (tab: string, out: string, failed = false, leave = vi.fn()) =>
  queuePanelForToolResult(tab, TOOL, out, failed, leave);

beforeEach(() => {
  apiJson.mockReset();
  __resetExtensionModesForTests();
  __resetExtensionToolPanelsForTests();
});

describe("resultValue", () => {
  it("reads the value on a `key: value` line", () => {
    expect(resultValue(SAVED, "draft_id")).toBe(ID);
  });
  // The rule the extension guide (§4.2) documents for the `<key>: <value>` line.
  it.each([
    ["Saved.\nnote_id: abc123\nmore", "abc123"], // anywhere in the result, on its own line
    ["note_id:abc", "abc"], // no space needed after the colon
    ["note_id:\tabc", "abc"], // a tab is fine
    ["note_id: abc   ", "abc"], // trailing blanks are ignored
    ["note_id: abc def", ""], // the value is ONE word: a second word makes the line not match
    ["  note_id: abc", ""], // must start at column 1
    ["see note_id: abc", ""], // must start at column 1
    ["note_id: first\nnote_id: second", "first"], // the first matching line wins
    ["Saved.\r\nnote_id: abc\r\n", "abc"], // CRLF line ends
    ["note_id: a-b_c.d", "a-b_c.d"], // - _ . are part of a value
    ["note_id:", ""], // no value
    ["note_id_x: abc", ""], // another key that starts the same
    ["Note_id: abc", ""], // case matters
  ])("the line rule: %j -> %j", (text, expected) => {
    expect(resultValue(text, "note_id")).toBe(expected);
  });

  it("is empty when the line is missing or the key is not a plain key", () => {
    expect(resultValue("ERROR: nope", "draft_id")).toBe("");
    expect(resultValue(SAVED, "draft_id) | (x")).toBe("");
    expect(resultValue("see draft_id: abc in text", "draft_id")).toBe("");
  });
});

describe("the panel opens when the turn is over, not when the tool returns", () => {
  it("only queues while the turn runs; opens (and selects the extension) at the end", async () => {
    await load();
    const leave = vi.fn();
    expect(queue("t1", SAVED, false, leave)).toBe(true);
    const modes = useExtensionModes();
    expect(modes.panelRequest.value).toBeNull(); // nothing opened yet: the closing words are safe
    expect(modes.selectedFor("t1")).toBeNull();

    expect(openQueuedPanel("t1")).toBe(true);
    expect(modes.panelRequest.value).toMatchObject({
      tabId: "t1",
      extension: "qualcomm-case-manager",
      panel: "submit",
      params: { draft_id: ID },
    });
    expect(modes.selectedFor("t1")?.name).toBe("qualcomm-case-manager");
    expect(leave).toHaveBeenCalledTimes(1);
  });

  it("opens the request only once; a second end of turn has nothing to open", async () => {
    await load();
    queue("t1", SAVED);
    expect(openQueuedPanel("t1")).toBe(true);
    expect(openQueuedPanel("t1")).toBe(false);
  });

  it("a turn that was stopped or failed drops the request", async () => {
    await load();
    queue("t1", SAVED);
    dropQueuedPanel("t1");
    expect(openQueuedPanel("t1")).toBe(false);
    expect(useExtensionModes().panelRequest.value).toBeNull();
  });

  it("the newest draft of the turn wins when the assistant saved two", async () => {
    await load();
    const other = "f".repeat(32);
    queue("t1", SAVED);
    queue("t1", SAVED.replace(ID, other));
    openQueuedPanel("t1");
    expect(useExtensionModes().panelRequest.value?.params).toEqual({ draft_id: other });
  });

  it("each tab has its own request", async () => {
    await load();
    queue("t1", SAVED);
    expect(openQueuedPanel("t2")).toBe(false);
    expect(openQueuedPanel("t1")).toBe(true);
  });
});

describe("what is never queued", () => {
  it("the same draft again after it was opened; another draft; another tab", async () => {
    await load();
    queue("t1", SAVED);
    openQueuedPanel("t1");
    expect(queue("t1", SAVED)).toBe(false); // the assistant saved the same draft again
    expect(queue("t1", SAVED.replace(ID, "f".repeat(32)))).toBe(true); // a different draft
    expect(queue("t2", SAVED)).toBe(true); // another tab
  });

  it("a failed run, or a result without the key", async () => {
    await load();
    expect(queue("t1", SAVED, true)).toBe(false);
    expect(queue("t1", "ERROR: The draft was NOT saved.")).toBe(false);
    expect(openQueuedPanel("t1")).toBe(false);
  });

  it("a tool no manifest marked, or before the extensions are listed", async () => {
    await load();
    expect(queuePanelForToolResult("t1", "case_query", SAVED, false, vi.fn())).toBe(false);
    __resetExtensionModesForTests();
    expect(queue("t1", SAVED)).toBe(false);
  });

  it("a failed attempt does not use up the once-per-draft allowance", async () => {
    await load();
    expect(queue("t1", "ERROR: x")).toBe(false);
    expect(queue("t1", SAVED)).toBe(true);
    expect(openQueuedPanel("t1")).toBe(true);
  });
});
