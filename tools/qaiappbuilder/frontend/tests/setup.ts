// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

/** Shared Vitest setup. */
import { Window } from "happy-dom";

// Node >= 25 ships its own experimental Web Storage. Without
// `--localstorage-file` its `globalThis.localStorage` getter returns
// `undefined`, and vitest's happy-dom environment does not override it
// (`localStorage` is not in its key list), so specs that call
// `localStorage.clear()` throw "Cannot read properties of undefined".
// Give the globals a real happy-dom Storage instead (no-op on older Node,
// where the environment already provides one).
const storageWindow = new Window({ url: "http://localhost:3000" });
for (const name of ["localStorage", "sessionStorage"] as const) {
  if (globalThis[name] === undefined) {
    Object.defineProperty(globalThis, name, {
      value: storageWindow[name],
      configurable: true,
      writable: true,
    });
  }
}

export {};
