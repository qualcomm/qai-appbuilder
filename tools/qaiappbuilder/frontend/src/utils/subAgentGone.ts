// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/**
 * "The sub-agent's session does not exist" (HTTP 404) vs every other failure of a sub-agent request.
 *
 * Ported from the internal edition (`frontend/src/utils/subAgentGone.ts`). A 404 is an answer, not an
 * outage: retrying it forever is what kept a card spinning - with a Stop button that also answered 404 -
 * for a sub-agent that failed before its session was ever written. A network blip / 5xx stays retryable.
 * Duck-typed on `status` / `code` (not `instanceof ApiError`) because the store lazy-loads the api module.
 */

/** Backend codes for a missing sub-agent session: the HTTP detail / interrupt routes answer 404 +
 *  `chat.sub_agent_session_not_found`; the SSE/WS stream's error frame carries `chat.subagent_not_found`. */
const SUBAGENT_NOT_FOUND_CODES: ReadonlySet<string> = new Set([
  "chat.sub_agent_session_not_found",
  "chat.subagent_not_found",
]);

export function isSubAgentGoneError(err: unknown): boolean {
  if (err === null || typeof err !== "object") return false;
  const e = err as { status?: unknown; code?: unknown };
  return e.status === 404 || (typeof e.code === "string" && SUBAGENT_NOT_FOUND_CODES.has(e.code));
}
