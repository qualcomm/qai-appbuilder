// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Per-language texts of an extension (a menu name, a panel title, a setting's label).
 *
 * Kept apart from `useExtensionFrontend.ts` so a component that needs it (the shared
 * settings form) does not have to import the module that imports the component.
 */

/** A fixed label or one label per UI locale (`en`, `zh-CN`, `zh-TW`). */
export type LocalizedText = string | Readonly<Record<string, string>>;

/** Resolve an extension label for the active UI locale. */
export function resolveLocalizedText(value: LocalizedText, locale: string): string {
  if (typeof value === "string") return value;
  const pick = (key: string): string | undefined => {
    const text = value[key];
    return typeof text === "string" && text.trim() !== "" ? text : undefined;
  };
  return (
    pick(locale) ??
    (locale.startsWith("zh") ? (pick("zh-CN") ?? pick("zh-TW")) : undefined) ??
    pick("en") ??
    Object.values(value).find((text) => typeof text === "string" && text.trim() !== "") ??
    ""
  );
}
