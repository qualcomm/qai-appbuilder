// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Service Pinia store.
 *
 * S5 PR-055: wraps /api/system/* routes.
 * Exposes: health status, reboot action.
 */
import { defineStore } from "pinia";
import { ref } from "vue";
import { apiJson } from "@/api";
import type { components } from "@/types/api";

type HealthResponse = components["schemas"]["interfaces__http__routes__system__HealthResponse"];
type RebootResponse = components["schemas"]["RebootResponse"];

export const useServiceStore = defineStore("service", () => {
  const health = ref<HealthResponse | null>(null);
  const loading = ref(false);
  const error = ref<string | null>(null);
  const rebooting = ref(false);

  async function fetchHealth(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      health.value = await apiJson<HealthResponse>("GET", "/api/system/health");
    } catch (e) {
      error.value = e instanceof Error ? e.message : "Unknown error";
    } finally {
      loading.value = false;
    }
  }

  async function reboot(): Promise<RebootResponse | null> {
    rebooting.value = true;
    error.value = null;
    try {
      const res = await apiJson<RebootResponse>("POST", "/api/system/reboot");
      return res;
    } catch (e) {
      error.value = e instanceof Error ? e.message : "Unknown error";
      return null;
    } finally {
      rebooting.value = false;
    }
  }

  return {
    health,
    loading,
    error,
    rebooting,
    fetchHealth,
    reboot,
  };
});
