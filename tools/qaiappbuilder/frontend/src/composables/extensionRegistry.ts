// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * What extension front ends have registered: overlays, composer actions and settings
 * sections (the subset of ModelBuilder's registries appbuilder implements).
 *
 * Written only by `useExtensionFrontend.ts` (after an `activate()` succeeded) and read by
 * the host components. Kept apart from it so a component can read the registries without
 * importing the module loader.
 */
import { computed, shallowReactive, type Component } from "vue";

export interface OverlayEntry {
  id: string;
  owner: string;
  component: Component;
  when?: (ctx: { activeMode: string | null }) => boolean;
  onAppMounted?: () => Promise<void> | void;
}

export interface ComposerActionEntry {
  id: string;
  owner: string;
  order: number;
  component: Component;
  when?: () => boolean;
}

export interface SettingsSectionEntry {
  id: string;
  owner: string;
  titleKey: string;
  order: number;
  icon?: string;
  component: Component;
}

interface OverlayState {
  open: boolean;
  props: Readonly<Record<string, unknown>>;
}

const overlays = shallowReactive(new Map<string, OverlayEntry>());
const overlayStates = shallowReactive(new Map<string, OverlayState>());
const composerActions = shallowReactive(new Map<string, ComposerActionEntry>());
const settingsSections = shallowReactive(new Map<string, SettingsSectionEntry>());
/** An open the host asked for before the overlay's module had finished loading. */
let waiting: { id: string; props: Record<string, unknown> } | null = null;

/** A throwing `when` of an extension hides its entry, never breaks the host's render. */
function visible(check: (() => boolean) | undefined): boolean {
  if (check === undefined) return true;
  try {
    return check();
  } catch {
    return false;
  }
}

const byOrder = <T extends { order: number; id: string }>(a: T, b: T): number =>
  a.order - b.order || a.id.localeCompare(b.id);

export function hasRegistration(id: string): boolean {
  return overlays.has(id) || composerActions.has(id) || settingsSections.has(id);
}

/** Open overlay `id` with `props` (replacing earlier ones). Unknown id: a no-op (`false`). */
export function openOverlay(id: string, props: Record<string, unknown> = {}): boolean {
  if (!overlays.has(id)) return false;
  overlayStates.set(id, { open: true, props: Object.freeze({ ...props }) });
  return true;
}

/** Like `openOverlay`, but remembered (the last one only) until the overlay is registered. */
export function openOverlayWhenReady(id: string, props: Record<string, unknown> = {}): void {
  waiting = openOverlay(id, props) ? null : { id, props };
}

export function cancelWaitingOverlay(): void {
  waiting = null;
}

export function closeOverlay(id: string): void {
  const state = overlayStates.get(id);
  if (state) overlayStates.set(id, { open: false, props: state.props });
}

/** Make the registrations of one successful `activate()` live. */
export function contribute(batch: {
  overlays: OverlayEntry[];
  composerActions: ComposerActionEntry[];
  settingsSections: SettingsSectionEntry[];
}): void {
  for (const e of batch.overlays) overlays.set(e.id, e);
  for (const e of batch.composerActions) composerActions.set(e.id, e);
  for (const e of batch.settingsSections) settingsSections.set(e.id, e);
  if (waiting && openOverlay(waiting.id, waiting.props)) waiting = null;
}

/** Withdraw everything one extension registered (unload / reload). */
export function removeOwner(owner: string): void {
  for (const [id, e] of [...overlays]) {
    if (e.owner !== owner) continue;
    overlays.delete(id);
    overlayStates.delete(id);
  }
  for (const map of [composerActions, settingsSections]) {
    for (const [id, e] of [...map]) if (e.owner === owner) map.delete(id);
  }
}

/** Overlays to mount, with their open state; reactive. */
export function visibleOverlays(activeMode: string | null): (OverlayEntry & OverlayState)[] {
  return [...overlays.values()]
    .filter((e) => {
      const when = e.when;
      return visible(when && (() => when({ activeMode })));
    })
    .map((e) => ({ ...e, ...(overlayStates.get(e.id) ?? { open: false, props: {} }) }));
}

export const visibleComposerActions = computed(() =>
  [...composerActions.values()].filter((e) => visible(e.when)).sort(byOrder),
);

export function settingsSectionsOf(owner: string): SettingsSectionEntry[] {
  return [...settingsSections.values()].filter((e) => e.owner === owner).sort(byOrder);
}

export function __resetExtensionRegistryForTests(): void {
  overlays.clear();
  overlayStates.clear();
  composerActions.clear();
  settingsSections.clear();
  waiting = null;
}
