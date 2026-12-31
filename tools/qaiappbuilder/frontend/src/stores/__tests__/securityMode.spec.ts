// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

const apiJson = vi.fn();
vi.mock("@/api", () => ({
  apiJson: (...args: unknown[]) => apiJson(...args),
}));

import { useSecurityStore, type SecurityMode } from "@/stores/security";

function policyResponse(securityMode: SecurityMode) {
  return {
    version: 1,
    updated_at: "2026-01-01T00:00:00+00:00",
    rules: [],
    enabled: securityMode !== "disabled",
    mode: "enforce",
    dynamic_authorization: true,
    no_ui_channels: [],
    needs_reboot: false,
    security_mode: securityMode,
  };
}

describe("security master-switch mode", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    apiJson.mockReset();
  });

  it.each<SecurityMode>(["enforcing", "permissive", "disabled"])(
    "shows %s after a page reload when that is what the backend runs",
    async (mode) => {
      apiJson.mockResolvedValue(policyResponse(mode));
      const store = useSecurityStore();

      await store.fetchPolicy();

      expect(store.securityMode).toBe(mode);
    },
  );

  it("follows a mode change made in another window", async () => {
    const store = useSecurityStore();
    apiJson.mockResolvedValueOnce(policyResponse("permissive"));
    await store.fetchPolicy();
    apiJson.mockResolvedValueOnce(policyResponse("enforcing"));

    await store.fetchPolicy();

    expect(store.securityMode).toBe("enforcing");
  });
});
