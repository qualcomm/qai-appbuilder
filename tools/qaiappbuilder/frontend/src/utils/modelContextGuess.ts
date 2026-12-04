// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * Guess a cloud model's context window from its id, for prefilling the
 * "Add cloud model" form.
 *
 * Mirrors the backend table in ``qai/chat/domain/model_profiles.py``
 * (``_CONTEXT_LIMITS`` / ``_CONTEXT_PREFIX_BUCKETS``): strip any
 * ``provider::`` prefix, lowercase, then take the first (most specific)
 * needle the id contains. Keep the two tables in step.
 */

/** Used when the id matches nothing (same as the backend's unknown bucket). */
export const DEFAULT_CONTEXT_LENGTH = 200_000;

// Most specific first; the generic "claude" family entry comes last.
const BUCKETS: ReadonlyArray<readonly [string, number]> = [
  ["gpt-4o-mini", 128_000],
  ["gpt-4o", 128_000],
  ["gpt-4.1", 1_000_000],
  ["gpt-5", 1_000_000],
  ["claude-sonnet-4", 200_000],
  ["sonnet-4", 200_000],
  ["claude-opus-4", 200_000],
  ["opus-4", 200_000],
  ["claude-haiku-4", 200_000],
  ["haiku-4", 200_000],
  ["gemini-2.5", 1_000_000],
  ["gemini-2-5", 1_000_000],
  ["qwen2.5", 128_000],
  ["qwen3", 32_768],
  ["llama-3.1", 131_072],
  ["llama-3", 8_192],
  ["deepseek-v3", 65_536],
  ["glm-4", 128_000],
  ["claude", 200_000],
];

/** The known context window for *modelId*, or ``null`` when it is not recognised. */
export function guessContextLength(modelId: string | null | undefined): number | null {
  let s = (modelId ?? "").trim().toLowerCase();
  if (s.includes("::")) s = s.split("::").pop() ?? "";
  if (!s) return null;
  for (const [needle, limit] of BUCKETS) {
    if (s.includes(needle)) return limit;
  }
  return null;
}
