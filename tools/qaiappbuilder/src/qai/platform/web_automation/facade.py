# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------
"""In-page JavaScript facade + DOM-walk scripts for the browser tool.

Two page-side script builders, both run via ``page.evaluate``:

* :func:`observe_script` — walks the live DOM, tags every actionable element
  with a stable ``data-<ns>-ref="eN"`` attribute, and returns a compact list of
  ``{id, role, name, tag, value, states}`` entries the model can act on with
  ``ref/eN`` selectors. Version-stable (pure DOM; no removed accessibility API).

* :func:`run_wrapper` — wraps a model-authored JS ``code`` body in an async IIFE
  that exposes a ``tab`` facade (DOM-scoped: query/click/fill/type/text/observe)
  plus ``display(x)``. The body runs in the PAGE context, so it can drive the
  DOM but cannot reach the host filesystem, network, or other tools (the safety
  boundary — host capabilities live in the ``read``/``web_fetch``/``exec``/
  ``agent`` tools instead). The wrapper returns ``{value, displays}``.

The ``data-<ns>-ref`` attribute namespace is the project's own ``qai`` token —
deliberately neutral (no forbidden vendor keyword).
"""

# ruff: noqa: E501 -- the embedded JavaScript is kept one statement per line.
from __future__ import annotations

import json

__all__ = [
    "CODE_ONLY_TAB_METHODS",
    "OP_ONLY_METHODS",
    "REF_ATTR",
    "TAB_CODE_METHODS",
    "observe_script",
    "run_wrapper",
]

#: Methods of the in-page ``tab`` object available inside ``code``. Every
#: ``op`` that can run in the page has the SAME name and argument order here
#: (``tests/unit/platform/web_automation`` pins that), so a model can move an
#: action between ``op=...`` and ``code`` without relearning it.
TAB_CODE_METHODS: tuple[str, ...] = (
    "url", "title", "query", "queryAll", "text", "extract", "click", "fill",
    "type", "check", "select", "press", "scroll", "scroll_into_view",
    "wait_for_selector", "wait_for_url", "wait_for_load_state", "observe",
)

#: ``tab`` methods that exist only inside ``code`` (read-a-list helpers whose
#: result feeds the next line of the code body; not worth a standalone ``op``).
CODE_ONLY_TAB_METHODS: tuple[str, ...] = ("url", "title", "query", "queryAll", "text", "check")

#: ``op`` actions that need the host-side browser driver and therefore cannot
#: run in the page: navigating destroys the page context, and the rest use
#: browser-level capabilities (screenshots, file chooser, mouse drag, the
#: accessibility tree). Calling one as ``tab.X`` raises a pointer to ``op``.
OP_ONLY_METHODS: tuple[str, ...] = (
    "goto", "screenshot", "upload_file", "drag", "aria_snapshot",
)

#: Common mistakes (Playwright / DOM habits) -> what to do instead.
_TAB_HINTS: dict[str, str] = {
    "evaluate": "code already runs in the page: write plain JavaScript",
    "locator": "use a selector string: tab.click('css/...'), tab.queryAll('...')",
    "querySelector": "use tab.query(sel) (returns the element name) or document.querySelector",
    "querySelectorAll": "use tab.queryAll(sel) or document.querySelectorAll",
    "waitForSelector": "use tab.wait_for_selector(sel)",
    "waitForTimeout": "use: await new Promise(r => setTimeout(r, ms))",
    "innerText": "use tab.text(sel)",
    "textContent": "use tab.text(sel)",
    "selectOption": "use tab.select(sel, value)",
    "getAttribute": "use document.querySelector(...).getAttribute(...)",
}

#: Data-attribute used to tag observed elements for ``ref/eN`` resolution.
REF_ATTR = "data-qai-ref"

# Shared JS: role inference + actionable-element predicate + name extraction.
_DOM_HELPERS = r"""
const REF_ATTR = "%(ref_attr)s";
const roleOf = (el) => {
  const explicit = el.getAttribute && el.getAttribute("role");
  if (explicit) return explicit;
  const tag = el.tagName ? el.tagName.toLowerCase() : "";
  if (tag === "a" && el.hasAttribute("href")) return "link";
  if (tag === "button") return "button";
  if (tag === "select") return "combobox";
  if (tag === "textarea") return "textbox";
  if (tag === "input") {
    const t = (el.getAttribute("type") || "text").toLowerCase();
    if (t === "checkbox") return "checkbox";
    if (t === "radio") return "radio";
    if (t === "submit" || t === "button" || t === "reset") return "button";
    if (t === "hidden") return "";
    return "textbox";
  }
  return tag;
};
const nameOf = (el) => {
  const aria = el.getAttribute && el.getAttribute("aria-label");
  if (aria) return aria.trim();
  const labelledby = el.getAttribute && el.getAttribute("aria-labelledby");
  if (labelledby) {
    const ref = document.getElementById(labelledby);
    if (ref && ref.textContent) return ref.textContent.trim();
  }
  if (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT") {
    if (el.id) {
      const lab = document.querySelector('label[for="' + el.id + '"]');
      if (lab && lab.textContent) return lab.textContent.trim();
    }
    const ph = el.getAttribute("placeholder");
    if (ph) return ph.trim();
    const nm = el.getAttribute("name");
    if (nm) return nm.trim();
  }
  const txt = (el.textContent || "").trim().replace(/\s+/g, " ");
  return txt.length > 120 ? txt.slice(0, 117) + "..." : txt;
};
const isActionable = (el) => {
  const tag = el.tagName ? el.tagName.toLowerCase() : "";
  if (["a", "button", "input", "select", "textarea"].includes(tag)) {
    if (tag === "input" && (el.getAttribute("type") || "").toLowerCase() === "hidden") {
      return false;
    }
    return true;
  }
  if (el.hasAttribute && (el.hasAttribute("onclick") || el.hasAttribute("role")
      || el.hasAttribute("tabindex") || el.isContentEditable)) {
    return true;
  }
  return false;
};
const isVisible = (el) => {
  const style = window.getComputedStyle(el);
  if (!style || style.visibility === "hidden" || style.display === "none") return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
};
const statesOf = (el) => {
  const s = [];
  if (el.disabled) s.push("disabled");
  if (el.checked) s.push("checked");
  if (el.required) s.push("required");
  if (el.readOnly) s.push("readonly");
  if (el.getAttribute && el.getAttribute("aria-expanded")) {
    s.push("expanded=" + el.getAttribute("aria-expanded"));
  }
  return s;
};
"""

_OBSERVE_BODY = r"""
(() => {
  %(helpers)s
  document.querySelectorAll("[" + REF_ATTR + "]").forEach((el) => el.removeAttribute(REF_ATTR));
  const out = [];
  let n = 0;
  const all = document.querySelectorAll("*");
  for (const el of all) {
    if (!isActionable(el)) continue;
    if (%(viewport_only)s && !isVisible(el)) continue;
    n += 1;
    const id = "e" + n;
    el.setAttribute(REF_ATTR, id);
    const role = roleOf(el);
    if (!role) continue;
    const entry = { id: id, role: role, tag: el.tagName.toLowerCase(), name: nameOf(el) };
    const val = (el.value !== undefined && el.value !== null) ? String(el.value) : "";
    if (val) entry.value = val.length > 80 ? val.slice(0, 77) + "..." : val;
    const st = statesOf(el);
    if (st.length) entry.states = st;
    out.push(entry);
  }
  return out;
})()
"""

_RUN_BODY = r"""
async () => {
  %(helpers)s
  const __displays = [];
  const display = (x) => { __displays.push(x); };
  const __resolveEl = (sel) => {
    if (typeof sel !== "string") throw new Error("selector must be a string");
    const s = sel.trim();
    const bare = s.match(/^@?(e\d+)$/);
    if (bare) return document.querySelector("[" + REF_ATTR + '="' + bare[1] + '"]');
    if (s.startsWith("ref/")) {
      const refId = s.slice(4).trim();
      if (!/^e\d+$/.test(refId)) throw new Error("bad ref id: " + refId);
      return document.querySelector("[" + REF_ATTR + '="' + refId + '"]');
    }
    if (s.startsWith("text/")) {
      const needle = s.slice(5);
      const nodes = document.querySelectorAll("a,button,[role],input,textarea,select,span,div,li");
      for (const el of nodes) {
        if ((el.textContent || "").includes(needle)) return el;
      }
      return null;
    }
    if (s.startsWith("xpath/")) {
      const r = document.evaluate(s.slice(6), document, null,
        XPathResult.FIRST_ORDERED_NODE_TYPE, null);
      return r.singleNodeValue;
    }
    if (s.startsWith("css/")) return document.querySelector(s.slice(4));
    if (s.startsWith("pierce/")) return document.querySelector(s.slice(7));
    return document.querySelector(s);
  };
  const __sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const __resolveAll = (sel) => {
    if (typeof sel !== "string") throw new Error("selector must be a string");
    const s = sel.trim();
    if (s.startsWith("text/")) {
      const needle = s.slice(5);
      return Array.from(document.querySelectorAll("a,button,[role],input,textarea,select,span,div,li"))
        .filter((el) => (el.textContent || "").includes(needle));
    }
    if (s.startsWith("xpath/")) {
      const it = document.evaluate(s.slice(6), document, null,
        XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
      const out = [];
      for (let i = 0; i < it.snapshotLength; i++) out.push(it.snapshotItem(i));
      return out;
    }
    if (s.startsWith("css/")) return Array.from(document.querySelectorAll(s.slice(4)));
    if (s.startsWith("pierce/")) return Array.from(document.querySelectorAll(s.slice(7)));
    if (s.startsWith("ref/") || /^@?e\d+$/.test(s)) {
      const el = __resolveEl(s);
      return el ? [el] : [];
    }
    return Array.from(document.querySelectorAll(s));
  };
  const __need = (el, what, sel) => {
    if (!el) throw new Error(what + ": no element matches " + sel);
    return el;
  };
  const __poll = async (check, timeoutS, what) => {
    const deadline = Date.now() + (timeoutS === undefined || timeoutS === null ? 8 : timeoutS) * 1000;
    for (;;) {
      const v = await check();
      if (v) return v;
      if (Date.now() >= deadline) throw new Error(what + ": timed out");
      await __sleep(50);
    }
  };
  const __tab = {
    url: () => window.location.href,
    title: () => document.title,
    query: (sel) => { const el = __resolveEl(sel); return el ? nameOf(el) : null; },
    text: (sel) => {
      const el = sel ? __resolveEl(sel) : document.body;
      return el ? (el.innerText || el.textContent || "") : "";
    },
    click: (sel) => {
      const el = __resolveEl(sel);
      if (!el) throw new Error("click: no element matches " + sel);
      el.click(); return true;
    },
    fill: (sel, value) => {
      const el = __resolveEl(sel);
      if (!el) throw new Error("fill: no element matches " + sel);
      el.focus(); el.value = ""; el.value = String(value);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    },
    type: (sel, value) => tab.fill(sel, value),
    check: (sel) => {
      const el = __resolveEl(sel);
      if (!el) throw new Error("check: no element matches " + sel);
      el.checked = true;
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    },
    observe: () => {
      document.querySelectorAll("[" + REF_ATTR + "]").forEach((el) => el.removeAttribute(REF_ATTR));
      const out = []; let n = 0;
      for (const el of document.querySelectorAll("*")) {
        if (!isActionable(el)) continue;
        n += 1; const id = "e" + n; el.setAttribute(REF_ATTR, id);
        const role = roleOf(el); if (!role) continue;
        out.push({ id: id, role: role, tag: el.tagName.toLowerCase(), name: nameOf(el) });
      }
      return out;
    },
    // Same name / argument order as the ``op`` of the same name.
    queryAll: (sel) => __resolveAll(sel).map((el) => ({
      tag: el.tagName.toLowerCase(), role: roleOf(el), name: nameOf(el),
      text: (el.innerText || el.textContent || "").trim().slice(0, 120),
    })),
    extract: (sel) => tab.text(sel),
    select: (sel, ...values) => {
      const el = __need(__resolveEl(sel), "select", sel);
      if (el.tagName !== "SELECT") throw new Error("select: " + sel + " is not a <select>");
      const wanted = values.flat().map(String);
      if (!wanted.length) throw new Error("select: no value given");
      const opts = Array.from(el.options);
      for (const w of wanted) {
        if (!opts.some((o) => o.value === w || o.label === w || o.text === w)) {
          throw new Error("select: no option matches " + JSON.stringify(w));
        }
      }
      opts.forEach((o) => { o.selected = wanted.includes(o.value) || wanted.includes(o.label) || wanted.includes(o.text); });
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return Array.from(el.selectedOptions).map((o) => o.value);
    },
    // Dispatches synthetic keyboard events (key like "Enter" or "Control+a").
    press: (key, sel) => {
      const target = sel ? __need(__resolveEl(sel), "press", sel) : (document.activeElement || document.body);
      if (sel) target.focus();
      const parts = String(key).split("+");
      const k = parts.pop();
      const init = {
        key: k, bubbles: true, cancelable: true,
        ctrlKey: parts.includes("Control"), shiftKey: parts.includes("Shift"),
        altKey: parts.includes("Alt"), metaKey: parts.includes("Meta"),
      };
      target.dispatchEvent(new KeyboardEvent("keydown", init));
      target.dispatchEvent(new KeyboardEvent("keyup", init));
      return true;
    },
    scroll: (dx, dy) => { window.scrollBy(Number(dx) || 0, Number(dy) || 0); return true; },
    scroll_into_view: (sel) => {
      __need(__resolveEl(sel), "scroll_into_view", sel).scrollIntoView({ block: "center" });
      return true;
    },
    wait_for_selector: async (sel, state, timeoutS) => {
      const st = state || "visible";
      await __poll(() => {
        const el = __resolveEl(sel);
        if (st === "attached") return !!el;
        if (st === "detached") return !el;
        if (st === "hidden") return !el || !isVisible(el);
        return !!el && isVisible(el);
      }, timeoutS, "wait_for_selector " + sel);
      return true;
    },
    wait_for_url: async (pattern, timeoutS) => {
      const re = new RegExp("^" + String(pattern).split("*").map((p) => p.replace(/[.+?^$()|[\]\\{}]/g, "\\$&")).join(".*") + "$");
      await __poll(() => re.test(window.location.href) || window.location.href.includes(pattern),
        timeoutS, "wait_for_url " + pattern);
      return window.location.href;
    },
    wait_for_load_state: async (state, timeoutS) => {
      const done = state === "domcontentloaded" ? ["interactive", "complete"] : ["complete"];
      await __poll(() => done.includes(document.readyState), timeoutS, "wait_for_load_state");
      return true;
    },
  };
  const __tabMethods = %(tab_methods)s;
  const __opOnly = %(op_only)s;
  const __hints = %(tab_hints)s;
  // Unknown member -> an error that says what to do instead of a bare
  // "is not a function" (the page-side object is NOT Playwright).
  const tab = new Proxy(__tab, {
    get: (t, p) => {
      if (typeof p === "symbol" || p === "then" || p in t) return t[p];
      return () => {
        if (__opOnly.includes(p)) {
          throw new Error("tab." + p + " is not available inside code: call browser(action='run', op='" + p + "') instead");
        }
        throw new Error("tab." + p + " does not exist. tab has only: " + __tabMethods.join(", ")
          + (__hints[p] ? ". Instead: " + __hints[p] : ". For anything else use plain DOM (document.*) or an op"));
      };
    },
  });
  const __run = async () => { %(code)s };
  const __value = await __run();
  return { value: __value === undefined ? null : __value, displays: __displays };
}
"""


def observe_script(*, viewport_only: bool = False) -> str:
    """Return the ``page.evaluate`` expression that tags + lists actionable nodes."""
    body = _OBSERVE_BODY % {
        "helpers": _DOM_HELPERS % {"ref_attr": REF_ATTR},
        "viewport_only": "true" if viewport_only else "false",
    }
    return body


def run_wrapper(code: str) -> str:
    """Wrap model JS ``code`` in the page-context ``tab`` facade IIFE.

    The wrapped function returns ``{value, displays}``; ``code`` may ``return`` a
    value and call ``display(x)`` / use the ``tab`` DOM facade. Runs in the page
    context only — no host access.
    """
    # ``code`` is embedded as a function body; it is model-authored JS that runs
    # in the sandboxed page context (not host Python). json.dumps is NOT used
    # because the body must be live JS, not a string literal.
    return _RUN_BODY % {
        "helpers": _DOM_HELPERS % {"ref_attr": REF_ATTR},
        "tab_methods": json.dumps(list(TAB_CODE_METHODS)),
        "op_only": json.dumps(list(OP_ONLY_METHODS)),
        "tab_hints": json.dumps(_TAB_HINTS),
        "code": code,
    }
