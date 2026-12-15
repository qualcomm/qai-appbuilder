<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->

<!--
  FileGuardBanner — thin strip at the top of the chat page.

  FileGuard ships OFF for new installs, so this strip reminds the user that file access by the
  AI is not being checked, and links to the Security page where the switch lives. It never
  blocks the chat.

  Dismissal is PERMANENT (localStorage): once the user closes it, it is never shown again on
  this browser. Unlike the QAIRT-SDK strip (BuilderEnvBanner, sessionStorage) it does not come
  back on the next visit. If the user does not close it, it stays for as long as FileGuard is
  off. It hides by itself once FileGuard is turned on, and it is not shown until the runtime
  config has actually been read (no flash, no false alarm when the API call fails).
-->
<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";

import { useRuntimeConfig } from "@/composables/useRuntimeConfig";

const { t } = useI18n();
const router = useRouter();
const runtime = useRuntimeConfig();

/** localStorage flag: set when the user closes the strip; never cleared by the app. */
const DISMISS_KEY = "qai.fileGuard.bannerDismissed.v1";

// `localStorage` may be a non-conformant stub (happy-dom, privacy mode): guard on the
// method itself and swallow errors so setup never throws.
function readDismissed(): boolean {
  try {
    if (typeof localStorage !== "undefined" && typeof localStorage.getItem === "function") {
      return localStorage.getItem(DISMISS_KEY) === "1";
    }
  } catch {
    // storage unavailable: treat as not dismissed
  }
  return false;
}

const dismissed = ref(readDismissed());
/** True only after a successful read of the runtime config. */
const loaded = ref(false);

onMounted(async () => {
  if (dismissed.value) return; // nothing to decide: skip the request
  await runtime.fetchConfig();
  loaded.value = runtime.error.value === null;
});

const visible = computed(
  () => loaded.value && !dismissed.value && runtime.config.value.file_guard_enabled === false,
);

function dismiss(): void {
  dismissed.value = true;
  try {
    if (typeof localStorage !== "undefined" && typeof localStorage.setItem === "function") {
      localStorage.setItem(DISMISS_KEY, "1");
    }
  } catch {
    // storage unavailable: dismissal lasts until this component is destroyed
  }
}

function go(): void {
  void router.push("/security");
}
</script>

<template>
  <transition name="scroll-btn-fade">
    <div
      v-if="visible"
      class="file-guard-banner"
      data-testid="file-guard-banner"
      role="status"
    >
      <span
        class="file-guard-banner__icon"
        aria-hidden="true"
      >⚠</span>
      <span
        class="file-guard-banner__text"
        data-testid="file-guard-banner-text"
      >{{ t("security.fileGuardBanner.text") }}</span>
      <button
        type="button"
        class="file-guard-banner__go"
        data-testid="file-guard-banner-go"
        @click="go"
      >
        {{ t("security.fileGuardBanner.open") }}
      </button>
      <button
        type="button"
        class="file-guard-banner__dismiss"
        :aria-label="t('security.fileGuardBanner.dismiss')"
        :title="t('security.fileGuardBanner.dismiss')"
        data-testid="file-guard-banner-dismiss"
        @click="dismiss"
      >
        ×
      </button>
    </div>
  </transition>
</template>

<style scoped>
/* Same strip geometry / tone as BuilderEnvBanner (warn). */
.file-guard-banner {
  display: flex;
  align-items: center;
  gap: var(--space-2, 8px);
  padding: var(--space-2, 8px) var(--space-3, 12px);
  margin: 0;
  font-size: var(--text-sm, 13px);
  flex-shrink: 0;
  position: relative;
  z-index: 1;
  border-bottom: 1px solid var(--border-subtle, rgb(255 255 255 / 8%));
  background: var(--banner-warn-bg);
  color: var(--warning);
}

.file-guard-banner__icon {
  font-size: 14px;
}

.file-guard-banner__text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-guard-banner__go {
  background: none;
  border: 1px solid currentcolor;
  border-radius: var(--radius-sm, 4px);
  padding: 2px 8px;
  color: inherit;
  cursor: pointer;
  font-size: var(--text-xs, 12px);
}

.file-guard-banner__go:hover {
  background: rgb(127 127 127 / 15%);
}

.file-guard-banner__dismiss {
  background: none;
  border: none;
  color: inherit;
  cursor: pointer;
  font-size: 16px;
  line-height: 1;
}
</style>
