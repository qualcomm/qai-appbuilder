// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/** Open Extension Studio: a NEW conversation in the studio's mode, with a draft request. */
import { useRouter } from "vue-router";

import { enqueueChatFill } from "@/composables/chat/usePendingChatSubmit";
import { useExtensionModes } from "@/composables/useExtensionModes";
import { useChatTabsStore } from "@/stores/chatTabs";

export const EXTENSION_STUDIO = "extension-studio";

export function useExtensionStudio(): (prefill: string) => Promise<void> {
  const router = useRouter();
  const tabs = useChatTabsStore();
  const modes = useExtensionModes();
  return async (prefill: string) => {
    const tab = tabs.openTab({});
    await modes.ensureLoaded();
    modes.select(tab.id, EXTENSION_STUDIO);
    await router.push({ path: "/chat" });
    enqueueChatFill(prefill);
  };
}
