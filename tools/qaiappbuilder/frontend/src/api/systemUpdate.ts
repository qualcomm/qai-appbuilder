// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Notify-only update check client.
 *
 *   GET /api/system/update[?force=true][&channel=beta] — is a newer release available?
 *
 * Nothing is downloaded or installed through this endpoint: the browser
 * edition / a source checkout cannot update itself, it only learns that a newer
 * version exists and where to get it. (The installed desktop app updates itself
 * in its own shell and never shows this notice.)
 *
 * `channel`: "stable" (default) = full releases only; "beta" = the highest
 * version of all releases, pre-releases included.
 */

import { apiJson, type ApiRequestOptions } from "./http";

export type UpdateStatus = "available" | "up_to_date" | "unknown";
export type UpdateChannel = "stable" | "beta";

export interface UpdateInfo {
  readonly status: UpdateStatus;
  readonly current: string;
  readonly latest: string | null;
  readonly notes: string;
  readonly url: string;
  readonly checked_at: number;
  readonly can_self_update: boolean;
  readonly channel: UpdateChannel;
  /** `latest` is a pre-release (a beta). */
  readonly prerelease: boolean;
}

export async function fetchUpdateInfo(
  channel: UpdateChannel = "stable",
  force = false,
  opts?: ApiRequestOptions,
): Promise<UpdateInfo> {
  return apiJson<UpdateInfo>("GET", "/api/system/update", undefined, {
    ...opts,
    query: { channel, force: force ? true : undefined },
  });
}
