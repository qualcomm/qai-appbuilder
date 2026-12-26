<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->

<script setup lang="ts">
/**
 * "A newer version is available" strip — notify only.
 *
 * Shown in the browser edition / a source checkout (never in the desktop shell,
 * see composables/useUpdateNotice.ts). It links to the release page; it does not
 * download or install anything.
 */
import { onMounted } from "vue";
import { useI18n } from "vue-i18n";
import {
  dismissUpdateNotice,
  startUpdateCheck,
  updateNotice,
} from "@/composables/useUpdateNotice";

const { t } = useI18n();

onMounted(startUpdateCheck);
</script>

<template>
  <div
    v-if="updateNotice"
    class="update-notice"
    role="status"
    data-testid="update-notice"
  >
    <span class="update-notice-text">
      {{ t(updateNotice.prerelease ? "layout.update_available_beta" : "layout.update_available", { latest: updateNotice.latest, current: updateNotice.current }) }}
    </span>
    <a
      class="update-notice-link"
      :href="updateNotice.url"
      target="_blank"
      rel="noopener noreferrer"
      data-testid="update-notice-link"
    >{{ t("layout.update_view") }}</a>
    <button
      type="button"
      class="update-notice-close"
      :title="t('layout.update_dismiss')"
      :aria-label="t('layout.update_dismiss')"
      data-testid="update-notice-dismiss"
      @click="dismissUpdateNotice"
    >
      ×
    </button>
  </div>
</template>

<style scoped>
.update-notice {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 6px 14px;
  font-size: 13px;
  background: var(--accent-soft, rgba(99, 102, 241, 0.12));
  color: var(--text, inherit);
  border-bottom: 1px solid var(--border, rgba(127, 127, 127, 0.25));
}
.update-notice-text {
  flex: 1;
  min-width: 0;
}
.update-notice-link {
  color: var(--accent, #6366f1);
  font-weight: 600;
  white-space: nowrap;
}
.update-notice-close {
  background: none;
  border: 0;
  cursor: pointer;
  font-size: 18px;
  line-height: 1;
  color: inherit;
  opacity: 0.7;
}
.update-notice-close:hover {
  opacity: 1;
}
</style>
