// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { flushPromises, mount } from "@vue/test-utils";
import { createI18n } from "vue-i18n";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api", () => ({ apiJson: (...a: unknown[]) => apiJson(...a) }));

const push = vi.fn();
vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));

import enSecurity from "@/locales/en/security";
import zhCnSecurity from "@/locales/zh-CN/security";
import FileGuardBanner from "../FileGuardBanner.vue";

const KEY = "qai.fileGuard.bannerDismissed.v1";
const tid = (id: string) => `[data-testid="${id}"]`;

function i18n(locale: "en" | "zh-CN" = "en") {
  return createI18n({
    legacy: false,
    locale,
    fallbackLocale: "en",
    messages: { en: { security: enSecurity }, "zh-CN": { security: zhCnSecurity } },
  });
}

async function mountBanner(guardEnabled: boolean | "error", locale: "en" | "zh-CN" = "en") {
  if (guardEnabled === "error") {
    apiJson.mockRejectedValue(new Error("boom"));
  } else {
    apiJson.mockResolvedValue({ file_guard_enabled: guardEnabled, native_file_guard_enabled: guardEnabled });
  }
  const w = mount(FileGuardBanner, { global: { plugins: [i18n(locale)] } });
  await flushPromises();
  return w;
}

beforeEach(() => {
  apiJson.mockReset();
  push.mockReset();
  localStorage.clear();
});

describe("FileGuardBanner", () => {
  it("shows while FileGuard is off", async () => {
    const w = await mountBanner(false);
    expect(w.find(tid("file-guard-banner")).exists()).toBe(true);
    expect(w.get(tid("file-guard-banner-text")).text()).toContain("FileGuard is currently OFF");
  });

  it("is hidden when FileGuard is on", async () => {
    const w = await mountBanner(true);
    expect(w.find(tid("file-guard-banner")).exists()).toBe(false);
  });

  it("is hidden when the config could not be read (no false alarm)", async () => {
    const w = await mountBanner("error");
    expect(w.find(tid("file-guard-banner")).exists()).toBe(false);
  });

  it("keeps showing on every visit until the user closes it", async () => {
    let w = await mountBanner(false);
    w.unmount();
    w = await mountBanner(false);
    expect(w.find(tid("file-guard-banner")).exists()).toBe(true);
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it("closing it is permanent: stored in localStorage and not shown again", async () => {
    let w = await mountBanner(false);
    await w.get(tid("file-guard-banner-dismiss")).trigger("click");
    expect(w.find(tid("file-guard-banner")).exists()).toBe(false);
    expect(localStorage.getItem(KEY)).toBe("1");
    w.unmount();

    apiJson.mockClear();
    w = await mountBanner(false);
    expect(w.find(tid("file-guard-banner")).exists()).toBe(false);
    expect(apiJson).not.toHaveBeenCalled(); // no request needed once dismissed
  });

  it("the action opens the Security page", async () => {
    const w = await mountBanner(false);
    await w.get(tid("file-guard-banner-go")).trigger("click");
    expect(push).toHaveBeenCalledWith("/security");
  });

  it("renders in Chinese", async () => {
    const w = await mountBanner(false, "zh-CN");
    expect(w.get(tid("file-guard-banner-text")).text()).toContain("FileGuard 当前已关闭");
  });

  it("survives a broken localStorage", async () => {
    const spy = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("denied");
    });
    const w = await mountBanner(false);
    await w.get(tid("file-guard-banner-dismiss")).trigger("click");
    expect(w.find(tid("file-guard-banner")).exists()).toBe(false); // still closed for this view
    spy.mockRestore();
  });
});
