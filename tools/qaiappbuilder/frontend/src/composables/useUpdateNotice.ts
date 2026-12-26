// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Update notice for the browser edition / source checkout (notify only).
 *
 * - Skipped entirely inside the Tauri desktop shell: the installed app updates
 *   itself there and asks in a native dialog, so a second prompt would only nag.
 * - The background lookup runs a little after start-up and never blocks the UI.
 *   The endpoint needs a signed-in session: when SSO is on and the user has not
 *   signed in yet the lookup is simply retried after sign-in (`retryUpdateCheck`),
 *   it is not given up on.
 * - Two channels. "stable" (default) only ever announces full releases; "beta"
 *   (opt-in, remembered in localStorage) announces the highest version of all
 *   releases, pre-releases included. Switching re-checks at once.
 * - "Check for updates" (`checkForUpdateNow`) is the explicit, user-triggered
 *   check: it bypasses the server cache, ignores a previous "dismiss" and says
 *   what happened (newer / up to date / could not check / sign in first).
 * - "Dismiss" hides the notice for this version only (kept in localStorage); a
 *   still newer release shows it again.
 */
import { computed, ref } from "vue";
import {
  fetchUpdateInfo,
  type UpdateChannel,
  type UpdateInfo,
} from "@/api/systemUpdate";
import { UnauthorizedApiError } from "@/api/errors";
import { askShell } from "@/utils/desktopShell";
import { isDesktopShell } from "@/utils/platform";

const DISMISSED_KEY = "qai-update-dismissed";
const CHANNEL_KEY = "qai-update-channel";
const FIRST_CHECK_DELAY_MS = 5000;

/** What an explicit "Check for updates" found. */
export type CheckOutcome =
  | { readonly kind: "available"; readonly info: UpdateInfo }
  | { readonly kind: "up_to_date"; readonly info: UpdateInfo }
  /** The server could not reach GitHub (offline, rate limited, dev build). */
  | { readonly kind: "unknown"; readonly info: UpdateInfo }
  | { readonly kind: "signin" }
  | { readonly kind: "error" }
  /** Inside the desktop shell: handed to the shell, which answers in a native dialog. */
  | { readonly kind: "desktop" };

const info = ref<UpdateInfo | null>(null);
const dismissed = ref<string | null>(readStorage(DISMISSED_KEY));
const channel = ref<UpdateChannel>(readChannel());
/** An explicit check is running (disables the button). */
const checking = ref(false);
let started = false;
/** The background lookup was refused (not signed in): retry once the user is. */
let needsRetry = false;
/** Bumped on every request so an answer for a channel the user already left is dropped. */
let requestSeq = 0;

function readStorage(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage unavailable: the choice only lasts for this page load */
  }
}

function readChannel(): UpdateChannel {
  return readStorage(CHANNEL_KEY) === "beta" ? "beta" : "stable";
}

/** The channel in use ("stable" unless the user opted into beta). */
export const updateChannel = computed<UpdateChannel>(() => channel.value);

/** True while an explicit "Check for updates" is in flight. */
export const updateChecking = computed<boolean>(() => checking.value);

/** The release to announce, or null when there is nothing to show. */
export const updateNotice = computed<UpdateInfo | null>(() => {
  const i = info.value;
  if (i === null || i.status !== "available" || i.latest === null) return null;
  return dismissed.value === i.latest ? null : i;
});

export function dismissUpdateNotice(): void {
  const i = info.value;
  if (i === null || i.latest === null) return;
  dismissed.value = i.latest;
  writeStorage(DISMISSED_KEY, i.latest);
}

function lookup(): void {
  const seq = ++requestSeq;
  const asked = channel.value;
  void fetchUpdateInfo(asked)
    .then((r) => {
      needsRetry = false;
      if (seq === requestSeq) info.value = r;
    })
    .catch((e: unknown) => {
      // Not signed in yet: remember to ask again after sign-in. Any other
      // failure (offline, backend busy) just means "no notice".
      if (e instanceof UnauthorizedApiError) needsRetry = true;
    });
}

/**
 * Opt in or out of beta versions. Takes effect immediately; a beta that is
 * already installed is never downgraded (the stable channel simply offers
 * nothing until a higher full release exists).
 */
export function setUpdateChannel(next: UpdateChannel): void {
  if (next === channel.value) return;
  channel.value = next;
  writeStorage(CHANNEL_KEY, next);
  info.value = null; // the old channel's answer must not linger
  if (!isDesktopShell()) lookup();
}

/** Start the one-time background lookup (idempotent). */
export function startUpdateCheck(): void {
  if (started || isDesktopShell()) return;
  started = true;
  window.setTimeout(lookup, FIRST_CHECK_DELAY_MS);
}

/**
 * Call after the user has signed in: runs the background lookup again if it was
 * refused earlier for lack of a session. A no-op otherwise.
 */
export function retryUpdateCheck(): void {
  if (!needsRetry || isDesktopShell()) return;
  needsRetry = false;
  lookup();
}

/**
 * The explicit "Check for updates": asks the server again (cache bypassed),
 * shows the notice strip again if a newer version exists (even one dismissed
 * earlier), and reports the outcome so the caller can tell the user.
 */
export async function checkForUpdateNow(): Promise<CheckOutcome> {
  if (isDesktopShell()) {
    askShell("check");
    return { kind: "desktop" };
  }
  if (checking.value) return { kind: "error" };
  checking.value = true;
  const seq = ++requestSeq;
  try {
    const r = await fetchUpdateInfo(channel.value, true);
    if (seq === requestSeq) {
      info.value = r;
      needsRetry = false;
    }
    if (r.status === "available" && r.latest !== null) {
      // the user asked: do not keep hiding a version they dismissed before
      if (dismissed.value === r.latest) dismissed.value = null;
      return { kind: "available", info: r };
    }
    return r.status === "up_to_date"
      ? { kind: "up_to_date", info: r }
      : { kind: "unknown", info: r };
  } catch (e: unknown) {
    return e instanceof UnauthorizedApiError
      ? { kind: "signin" }
      : { kind: "error" };
  } finally {
    checking.value = false;
  }
}

/** Test seam: forget module state. */
export function resetUpdateNoticeForTests(): void {
  started = false;
  needsRetry = false;
  requestSeq = 0;
  checking.value = false;
  info.value = null;
  dismissed.value = readStorage(DISMISSED_KEY);
  channel.value = readChannel();
}
