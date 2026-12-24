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
  /** appbuilder only. `false`: it places itself and stays open until it closes itself. */
  dismissible?: boolean;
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
  anchor?: OverlayAnchor;
}

const overlays = shallowReactive(new Map<string, OverlayEntry>());
const overlayStates = shallowReactive(new Map<string, OverlayState>());
const composerActions = shallowReactive(new Map<string, ComposerActionEntry>());
const settingsSections = shallowReactive(new Map<string, SettingsSectionEntry>());
/** MB `api.modes`: only the toolbar is used (keyed by the owning extension). */
const modeToolbars = shallowReactive(new Map<string, Component>());

/** The toolbar the extension's mode registered, `null` when it has none. */
export function modeToolbarOf(owner: string): Component | null {
  return modeToolbars.get(owner) ?? null;
}

export function setModeToolbar(owner: string, toolbar: Component): void {
  modeToolbars.set(owner, toolbar);
}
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

/** Where an overlay opened from a composer button goes: the button's left edge, and the
 *  distance from the viewport bottom to the button's top. */
export interface OverlayAnchor {
  x: number;
  bottom: number;
}

/** The composer button just clicked. Short-lived, so a later open (a slash command, a finished
 *  tool) is not attached to it; long enough for a handler that awaits a request first. */
let clicked: { anchor: OverlayAnchor; at: number } | null = null;
const ANCHOR_TTL_MS = 2000;

export function noteComposerClick(button: Element): void {
  const rect = button.getBoundingClientRect();
  clicked = { anchor: { x: rect.left, bottom: window.innerHeight - rect.top }, at: Date.now() };
}

/** Open overlay `id` with `props` (replacing earlier ones). Unknown id: a no-op (`false`). */
export function openOverlay(id: string, props: Record<string, unknown> = {}): boolean {
  const entry = overlays.get(id);
  if (!entry) return false;
  const anchor = entry.dismissible !== false && clicked && Date.now() - clicked.at < ANCHOR_TTL_MS ? clicked.anchor : undefined;
  clicked = null;
  // One window above the toolbar at a time: the owner's others would sit under this one.
  if (anchor) {
    for (const [other, state] of [...overlayStates]) {
      if (other !== id && state.anchor && overlays.get(other)?.owner === entry.owner) {
        closeOverlay(other);
      }
    }
  }
  overlayStates.set(id, { open: true, props: Object.freeze({ ...props }), anchor });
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
  if (state) overlayStates.set(id, { ...state, open: false });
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
  modeToolbars.delete(owner);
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
  clicked = null;
  composerActions.clear();
  modeToolbars.clear();
  settingsSections.clear();
  waiting = null;
}
