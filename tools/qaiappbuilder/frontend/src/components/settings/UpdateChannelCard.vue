<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->

<script setup lang="ts">
/**
 * "Receive beta versions" switch.
 *
 * Browser edition / source checkout: the choice lives in this browser and only
 * changes what the page announces.
 *
 * Desktop shell: the choice belongs to the shell (the same setting as the tray's
 * check box), so it is read from and written to the shell.
 */
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import {
  setUpdateChannel,
  updateChannel,
} from "@/composables/useUpdateNotice";
import { askShell, SHELL_UPDATE_EVENT } from "@/utils/desktopShell";
import { isDesktopShell } from "@/utils/platform";

const { t } = useI18n();
const desktop = isDesktopShell();
const shellBeta = ref(false);

const beta = computed({
  get: () => (desktop ? shellBeta.value : updateChannel.value === "beta"),
  set: (on: boolean) => {
    if (desktop) {
      shellBeta.value = on;
      askShell(on ? "channel/beta" : "channel/stable");
    } else {
      setUpdateChannel(on ? "beta" : "stable");
    }
  },
});

function onShellStatus(event: Event): void {
  const detail = (event as CustomEvent<{ channel?: string }>).detail;
  shellBeta.value = detail?.channel === "beta";
}

onMounted(() => {
  if (!desktop) return;
  window.addEventListener(SHELL_UPDATE_EVENT, onShellStatus);
  askShell("status");
});
onBeforeUnmount(() => {
  window.removeEventListener(SHELL_UPDATE_EVENT, onShellStatus);
});
</script>

<template>
  <section
    class="update-channel-card"
    :aria-label="t('settings.update_channel_title')"
    data-testid="update-channel-card"
  >
    <label class="update-channel-row">
      <input
        v-model="beta"
        type="checkbox"
        data-testid="update-channel-beta"
      />
      <span>
        <strong>{{ t("settings.update_channel_title") }}</strong>
        <small>{{ t("settings.update_channel_hint") }}</small>
      </span>
    </label>
  </section>
</template>

<style scoped>
.update-channel-card {
  margin: 12px 0;
  padding: 12px 14px;
  border: 1px solid var(--border, rgba(127, 127, 127, 0.25));
  border-radius: 8px;
}
.update-channel-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  cursor: pointer;
}
.update-channel-row span {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.update-channel-row small {
  color: var(--text-muted, inherit);
}
</style>
