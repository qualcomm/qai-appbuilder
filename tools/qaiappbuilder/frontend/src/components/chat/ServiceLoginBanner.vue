<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->

<!--
  ServiceLoginBanner — the QAI Service sign-in expired.

  The local session outlives the service token, so without this strip the app looks signed in
  until a message fails. It does not block the page (local and own cloud models still work)
  and has no close button. The button opens the sign-in popup; the backend makes Okta ask for
  the credentials again.
-->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";

import { popupLogin } from "@/api/auth";
import { useToast } from "@/composables/useToast";
import { useAuthStore } from "@/stores/auth";

/** How often to ask the backend whether the token has expired. */
const CHECK_INTERVAL_MS = 60_000;

const { t } = useI18n();
const toast = useToast();
const auth = useAuthStore();
const busy = ref(false);
const visible = computed(
  () => auth.authEnabled && auth.authenticated && auth.serviceExpired,
);

function check(): void {
  if (!document.hidden) void auth.checkServiceSession();
}

let timer: ReturnType<typeof setInterval> | null = null;
onMounted(() => {
  check();
  timer = setInterval(check, CHECK_INTERVAL_MS);
  document.addEventListener("visibilitychange", check);
});
onBeforeUnmount(() => {
  if (timer !== null) clearInterval(timer);
  document.removeEventListener("visibilitychange", check);
});

async function signIn(): Promise<void> {
  if (busy.value) return;
  busy.value = true;
  auth.beginLogin();
  try {
    await popupLogin({ reexchange: true });
  } catch {
    toast.warning(t("auth.serviceExpired.failed"));
  } finally {
    auth.endLogin();
    busy.value = false;
  }
  await auth.checkServiceSession();
}
</script>

<template>
  <div
    v-if="visible"
    class="service-login-banner"
    data-testid="service-login-banner"
    role="alert"
  >
    <span aria-hidden="true">⚠</span>
    <span class="service-login-banner__text">{{ t("auth.serviceExpired.text") }}</span>
    <button
      type="button"
      class="service-login-banner__go"
      data-testid="service-login-banner-go"
      :disabled="busy"
      @click="signIn"
    >
      {{ t("auth.serviceExpired.signIn") }}
    </button>
  </div>
</template>

<style scoped>
/* Same strip geometry / tone as FileGuardBanner (warn). */
.service-login-banner {
  display: flex;
  align-items: center;
  gap: var(--space-2, 8px);
  padding: var(--space-2, 8px) var(--space-3, 12px);
  font-size: var(--text-sm, 13px);
  flex-shrink: 0;
  position: relative;
  z-index: 1;
  border-bottom: 1px solid var(--border-subtle, rgb(255 255 255 / 8%));
  background: var(--banner-warn-bg);
  color: var(--warning);
}

.service-login-banner__text {
  flex: 1;
  min-width: 0;
}

.service-login-banner__go {
  background: none;
  border: 1px solid currentcolor;
  border-radius: var(--radius-sm, 4px);
  padding: 2px 8px;
  color: inherit;
  cursor: pointer;
  font-size: var(--text-xs, 12px);
}

.service-login-banner__go:hover {
  background: rgb(127 127 127 / 15%);
}
</style>
