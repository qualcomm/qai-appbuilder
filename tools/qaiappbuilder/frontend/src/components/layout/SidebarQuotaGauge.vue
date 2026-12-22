<!--
  Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
  SPDX-License-Identifier: BSD-3-Clause
-->
<script setup lang="ts">
/**
 * SidebarQuotaGauge — QAI Service token-pool quota readout.
 *
 * Answers "how much have I got left?" while a qai-service model is selected:
 * a single per-user token pool, rendered as one bar. Any OTHER provider (a
 * user's own gateway) renders NOTHING: we have no way to read its quota, and
 * an empty or zeroed bar would just invite "why is my quota 0?". The widget
 * also hides when no balance is known and when the rail is collapsed.
 *
 * Data flow (no polling): `stores/quota.ts` is seeded at mount, then updated
 * for free by the `quota_usage` stream frame on every answer.
 */
import { computed } from "vue";
import { useI18n } from "vue-i18n";

import { fmtTokenCount } from "@/utils/contextBadge";
import { useChatTabsStore } from "@/stores/chatTabs";
import { useQuotaStore } from "@/stores/quota";

const props = defineProps<{
  /** True while the sidebar is in its icon-only rail state. */
  collapsed?: boolean;
}>();

const { t, locale } = useI18n();

const quota = useQuotaStore();
const tabs = useChatTabsStore();

/** Provider slug of the selected model; drives which shape (if any) renders. */
const provider = computed(() => tabs.activeTab?.modelProvider ?? "");

/**
 * Provider genuinely unknown — NOT the same as "a third-party provider".
 *
 * `modelProvider` is empty in routine states, not just transiently: the
 * persisted tab layout does not carry it (`chatTabs.restoreLayout` restores
 * only conversationId / title / sessionToolOverride), and the watcher that
 * backfills it lives in the composer, which is not mounted outside `/chat`.
 * This gauge sits in the sidebar, so it renders on every route.
 *
 * Treating "" as "hide" would therefore delete the qai-service bar after any
 * refresh and on every non-chat route — a regression, since before this
 * feature the bar rendered whenever a balance was known. `quota.available`
 * already self-certifies that the token pool is in play, so an unknown
 * provider falls back to that older, weaker condition.
 */
const providerUnknown = computed(() => provider.value === "");

const isQaiService = computed(() => provider.value === "qai-service");

const showQaiService = computed(
  () =>
    (isQaiService.value || providerUnknown.value) &&
    quota.available &&
    props.collapsed !== true,
);

/**
 * Severity of the remaining share, driving the bar colour.
 *
 * Thresholds are about *actionability*, not aesthetics: at 20 % a user still
 * has room to finish what they are doing but should plan (amber); at 5 % the
 * next long turn may well fail mid-answer, which is worth alarming about
 * (red).
 */
function severityOf(remainingPercent: number): "ok" | "low" | "critical" {
  if (remainingPercent <= 5) return "critical";
  if (remainingPercent <= 20) return "low";
  return "ok";
}

const severity = computed(() => severityOf(quota.remainingPercent));

/**
 * Compact token count — `694K`, `13.6M`.
 *
 * Shares the dialog's formatter: the gauge tooltip and the table it opens show
 * the same numbers, and rendering them two ways would read as two facts.
 */
function formatTokens(value: number): string {
  return fmtTokenCount(value);
}


const remainingText = computed(() =>
  formatTokens(quota.balance?.remaining ?? 0),
);
const allocatedText = computed(() =>
  formatTokens(quota.balance?.allocated ?? 0),
);

/**
 * Tooltip: the numbers plus the reset instant when the broker supplies one.
 * `reset_at` is the only place the *period* becomes concrete, so it is worth
 * surfacing — a user seeing "5 % left" wants to know whether that is until
 * tomorrow or until next month.
 */
const tooltip = computed(() => {
  const base = t("quota.tooltip", {
    remaining: remainingText.value,
    allocated: allocatedText.value,
  });
  const resetAt = quota.balance?.reset_at;
  if (typeof resetAt !== "string" || resetAt === "") return base;
  const parsed = new Date(resetAt);
  if (Number.isNaN(parsed.getTime())) return base;
  return `${base}\n${t("quota.resetsAt", { when: parsed.toLocaleString(locale.value) })}`;
});
</script>

<template>
  <!-- qai-service: one pool, one bar (unchanged shape). -->
  <div
    v-if="showQaiService"
    class="sidebar-quota"
    :title="tooltip"
    data-testid="sidebar-quota-gauge"
  >
    <div class="sidebar-quota-head">
      <span class="sidebar-quota-label">{{ t("quota.label") }}</span>
      <span class="sidebar-quota-nums">
        <span data-testid="sidebar-quota-remaining">{{ remainingText }}</span>
        <span class="sidebar-quota-sep">/</span>
        <span>{{ allocatedText }}</span>
      </span>
    </div>
    <div
      class="sidebar-quota-bar"
      role="progressbar"
      :aria-label="t('quota.label')"
      :aria-valuenow="Math.round(quota.remainingPercent)"
      aria-valuemin="0"
      aria-valuemax="100"
    >
      <div
        class="sidebar-quota-fill"
        :class="`is-${severity}`"
        :style="{ width: `${quota.remainingPercent}%` }"
      />
    </div>
  </div>
</template>

<style scoped>
.sidebar-quota {
  display: flex;
  flex-direction: column;
  gap: var(--space-1);
  /* Sits inside .sidebar-footer, which already owns the top border + padding;
     only a little breathing room from the control row below is needed. */
  padding-bottom: var(--space-1);
}

.sidebar-quota-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--space-2);
}

.sidebar-quota-label {
  font-size: 0.68rem;
  font-weight: 650;
  letter-spacing: 0.03em;
  text-transform: uppercase;
  color: var(--text-secondary);
  white-space: nowrap;
}

.sidebar-quota-nums {
  font-family: var(--font-mono);
  font-size: 0.7rem;
  color: var(--text-secondary);
  white-space: nowrap;
}

.sidebar-quota-sep {
  margin: 0 2px;
  color: var(--text-muted);
}

.sidebar-quota-bar {
  height: 4px;
  border-radius: 2px;
  background: var(--bg-tertiary);
  overflow: hidden;
}

.sidebar-quota-fill {
  height: 100%;
  border-radius: 2px;
  background: var(--success);
  /* Width animates as each answer spends tokens; colour animates on a
     threshold crossing so the change reads as deliberate, not a flicker. */
  transition: width 0.3s ease, background-color 0.3s ease;
}

.sidebar-quota-fill.is-low {
  background: var(--warning);
}

.sidebar-quota-fill.is-critical {
  background: var(--error);
}

@media (prefers-reduced-motion: reduce) {
  .sidebar-quota-fill {
    transition: none;
  }
}
</style>
