// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { mount } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { beforeEach, describe, expect, it } from "vitest";

import enIndex from "@/locales/en/index";
import ModeFrameVlaSimulation from "@/components/chat/toolbar-modes/ModeFrameVlaSimulation.vue";
import VlaSimulationViewport from "@/components/pipeline/VlaSimulationViewport.vue";
import { useVlaSimulation } from "@/composables/useVlaSimulation";

const i18n = createI18n({
  legacy: false,
  locale: "en",
  messages: { en: { index: enIndex, toolbar: { exitMode: "Exit {mode}" } } },
});

beforeEach(() => {
  localStorage.clear();
  useVlaSimulation().setChatCollapsed(true);
});

describe("Robot Builder chat folding", () => {
  it("toggles the chat from the mode bar and labels the next action", async () => {
    const bar = mount(ModeFrameVlaSimulation, { global: { plugins: [i18n] } });
    const toggle = bar.get('[data-testid="vla-chat-toggle"]');

    expect(toggle.text()).toBe("Show chat");
    await toggle.trigger("click");
    expect(useVlaSimulation().chatCollapsed.value).toBe(false);
    expect(toggle.text()).toBe("Hide chat");
    await toggle.trigger("click");
    expect(useVlaSimulation().chatCollapsed.value).toBe(true);
  });

  it("lets the embedded page take the whole height only while the chat is folded", () => {
    const folded = mount(VlaSimulationViewport, { props: { fill: true }, global: { plugins: [i18n] } });
    const shared = mount(VlaSimulationViewport, { props: { fill: false }, global: { plugins: [i18n] } });

    expect(folded.get('[data-testid="vla-simulation-viewport"]').classes()).toContain("vla-viewport--fill");
    expect(shared.get('[data-testid="vla-simulation-viewport"]').classes()).not.toContain("vla-viewport--fill");
  });
});
