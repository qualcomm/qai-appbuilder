// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// @vitest-environment happy-dom

// The "sign-in expired" strip on the chat page.

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createI18n } from "vue-i18n";

import ServiceLoginBanner from "@/components/chat/ServiceLoginBanner.vue";
import LoginPrompt from "@/components/layout/LoginPrompt.vue";
import en from "@/locales/en";
import { useAuthStore } from "@/stores/auth";

const fetchAuthMe = vi.fn();
const popupLogin = vi.fn();
const silentLogin = vi.fn();
vi.mock("@/api/auth", () => ({
  fetchAuthMe: () => fetchAuthMe(),
  popupLogin: (opts: unknown) => popupLogin(opts),
  renewSession: vi.fn(),
  silentLogin: () => silentLogin(),
  redirectToLogin: vi.fn(),
}));

const me = (expired: boolean) => ({
  auth_enabled: true,
  authenticated: true,
  user: null,
  service_session_expired: expired,
});

function open() {
  const auth = useAuthStore();
  auth.authEnabled = true;
  auth.authenticated = true;
  return mount(ServiceLoginBanner, {
    global: {
      plugins: [createI18n({ legacy: false, locale: "en", messages: { en } })],
    },
  });
}

describe("service login banner", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    fetchAuthMe.mockReset();
    popupLogin.mockReset().mockResolvedValue(undefined);
  });

  it("is absent while the token is valid", async () => {
    fetchAuthMe.mockResolvedValue(me(false));
    const w = open();
    await flushPromises();
    expect(w.find('[data-testid="service-login-banner"]').exists()).toBe(false);
    w.unmount();
  });

  it("signs in through the popup and then goes away", async () => {
    fetchAuthMe.mockResolvedValueOnce(me(true)).mockResolvedValue(me(false));
    const w = open();
    await flushPromises();
    await w.get('[data-testid="service-login-banner-go"]').trigger("click");
    await flushPromises();
    expect(popupLogin).toHaveBeenCalledWith({ reexchange: true });
    expect(w.find('[data-testid="service-login-banner"]').exists()).toBe(false);
    w.unmount();
  });
});

describe("login prompt", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    fetchAuthMe.mockReset();
    popupLogin.mockReset().mockResolvedValue(undefined);
    silentLogin.mockReset().mockResolvedValue(undefined);
  });

  it.each([
    [true, 0],
    [false, 1],
  ])("token expired %s: %i silent attempt(s)", async (expired, silent) => {
    fetchAuthMe.mockResolvedValue({ ...me(expired), authenticated: false });
    const auth = useAuthStore();
    auth.authEnabled = true;
    const w = mount(LoginPrompt, {
      global: {
        plugins: [createI18n({ legacy: false, locale: "en", messages: { en } })],
        stubs: { teleport: true },
      },
    });
    auth.showLoginPrompt = true;
    await flushPromises();
    await w.get('[data-testid="login-prompt-signin"]').trigger("click");
    await flushPromises();
    expect(silentLogin).toHaveBeenCalledTimes(silent);
    expect(popupLogin).toHaveBeenCalledTimes(1 - silent);
    w.unmount();
  });
});
