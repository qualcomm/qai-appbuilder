// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

import { computed, ref } from "vue";

const STORAGE_KEY = "qai_vla_simulation_settings";

function normalizeServerUrl(value: string): string | null {
  const trimmed = value.trim();
  if (trimmed === "") return "";

  try {
    const url = new URL(trimmed);
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    return url.toString();
  } catch {
    return null;
  }
}

interface StoredSettings {
  serverUrl: string;
  // Chat welcome page + input box start collapsed: in Robot Builder the
  // embedded page is the work surface and chat is secondary.
  chatCollapsed: boolean;
}

function readSettings(): StoredSettings {
  const fallback: StoredSettings = { serverUrl: "", chatCollapsed: true };
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === null) return fallback;
    const parsed: unknown = JSON.parse(raw);
    if (parsed === null || typeof parsed !== "object") return fallback;
    const record = parsed as Record<string, unknown>;
    const url = record["serverUrl"];
    const collapsed = record["chatCollapsed"];
    return {
      serverUrl: typeof url === "string" ? normalizeServerUrl(url) ?? "" : "",
      chatCollapsed: typeof collapsed === "boolean" ? collapsed : true,
    };
  } catch {
    return fallback;
  }
}

const _settings = ref<StoredSettings>(readSettings());

function persist(): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(_settings.value));
  } catch {
    // The in-memory setting remains usable when browser storage is unavailable.
  }
}

export function useVlaSimulation() {
  function saveServerUrl(value: string): boolean {
    const normalized = normalizeServerUrl(value);
    if (normalized === null) return false;

    _settings.value = { ..._settings.value, serverUrl: normalized };
    persist();
    return true;
  }

  function setChatCollapsed(value: boolean): void {
    _settings.value = { ..._settings.value, chatCollapsed: value };
    persist();
  }

  return {
    serverUrl: computed(() => _settings.value.serverUrl),
    chatCollapsed: computed(() => _settings.value.chatCollapsed),
    saveServerUrl,
    setChatCollapsed,
  };
}

export { normalizeServerUrl };
