// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// System Info front end: the mode toolbar, on appbuilder and on ModelBuilder.
// Draws the mode toolbar like the built-in SSH one: an exit badge, a separator and two
// quick-prompt buttons (clicking sends the prompt right away).
// Plain ES module: no imports, synchronous activate(api), host Vue via api.vue.

const TEXT = {
  en: {
    "ext.system_info.mode": "System Info",
    "ext.system_info.overview": "Overview",
    "ext.system_info.overviewHint": "Ask the assistant for a summary of this computer",
    "ext.system_info.exposedPorts": "Exposed ports",
    "ext.system_info.exposedPortsHint": "Ask the assistant which ports this computer exposes to the network",
    "ext.system_info.promptOverview":
      "Give me an overview of this computer: CPU, memory, disk space and network status. Use the system_info tool and keep it short; point out anything that looks tight (high memory use, a nearly full drive).",
    "ext.system_info.promptExposedPorts":
      "Which ports on this computer are open to the network? Use the system_info tool with the listening section, group them by process, and say which ones are only local.",
  },
  "zh-CN": {
    "ext.system_info.mode": "本机信息",
    "ext.system_info.overview": "概览",
    "ext.system_info.overviewHint": "让助手概括本机情况",
    "ext.system_info.exposedPorts": "对外端口",
    "ext.system_info.exposedPortsHint": "询问本机对网络开放了哪些端口",
    "ext.system_info.promptOverview":
      "概览一下这台电脑：CPU、内存、磁盘空间和网络状态。请使用 system_info 工具，保持简短，并指出看起来吃紧的地方（内存占用高、磁盘快满）。",
    "ext.system_info.promptExposedPorts":
      "这台电脑有哪些端口对网络开放？请使用 system_info 工具的 listening 部分，按进程分组，并说明哪些只在本机可访问。",
  },
  "zh-TW": {
    "ext.system_info.mode": "本機資訊",
    "ext.system_info.overview": "總覽",
    "ext.system_info.overviewHint": "讓助手概括本機情況",
    "ext.system_info.exposedPorts": "對外連接埠",
    "ext.system_info.exposedPortsHint": "詢問本機對網路開放了哪些連接埠",
    "ext.system_info.promptOverview":
      "概覽一下這台電腦：CPU、記憶體、磁碟空間與網路狀態。請使用 system_info 工具，保持簡短，並指出看起來吃緊的地方（記憶體占用高、磁碟快滿）。",
    "ext.system_info.promptExposedPorts":
      "這台電腦有哪些連接埠對網路開放？請使用 system_info 工具的 listening 部分，依行程分組，並說明哪些只在本機可存取。",
  },
};

const ICON =
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg>';

function svg(vue, inner) {
  return vue.h("svg", {
    width: 13, height: 13, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
    innerHTML: inner,
  });
}

function makeToolbar(api) {
  const vue = api.vue;
  const t = (key) => api.i18n.t(key);
  return vue.defineComponent({
    name: "SystemInfoToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      return () => {
        const classic = props.shell === "classic";
        const btn = classic ? "rit-btn" : "sub-btn";
        const button = (testid, titleKey, labelKey, promptKey, icon) =>
          vue.h("button", {
            type: "button", class: btn, "data-testid": testid, title: t(titleKey),
            onClick: () => api.composer.submit(t(promptKey)),
          }, [svg(vue, icon), vue.h("span", t(labelKey))]);
        return vue.h("div", { class: classic ? "rit-left" : "sub-wrap", "data-testid": "mode-frame-system-info" }, [
          props.exitable
            ? vue.h("button", {
                type: "button", class: classic ? "rit-mode-badge" : "sub-btn", "data-testid": "mode-frame-exit",
                title: t("ext.system_info.mode"), onClick: () => props.exit(),
              }, [
                svg(vue, '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>'),
                vue.h("span", t("ext.system_info.mode")),
                vue.h("span", { class: "rit-close" }, "✕"),
              ])
            : null,
          vue.h("span", { class: "rit-sep" }),
          button("system-info-overview", "ext.system_info.overviewHint", "ext.system_info.overview",
            "ext.system_info.promptOverview",
            '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>'),
          button("system-info-exposed-ports", "ext.system_info.exposedPortsHint", "ext.system_info.exposedPorts",
            "ext.system_info.promptExposedPorts",
            '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/><circle cx="12" cy="16" r="1.5"/>'),
        ]);
      };
    },
  });
}

export function activate(api) {
  api.i18n.merge(TEXT);
  const Toolbar = makeToolbar(api);
  api.modes.register({
    id: "system-info",
    toolbarKey: "system_info",
    labelKey: "ext.system_info.mode",
    icon: { classic: ICON, terminal: ICON },
    toolbar: { classic: Toolbar, terminal: Toolbar },
  });
}

export default { id: "system-info", activate };
