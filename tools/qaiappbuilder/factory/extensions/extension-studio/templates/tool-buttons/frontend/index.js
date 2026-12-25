// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// Plain ES module: no imports, the host's Vue via api.vue.
const TEXT = {
  en: {
    "ext.tpl_ext.mode": "Tpl Title",
    "ext.tpl_ext.sample": "Count sample",
    "ext.tpl_ext.promptSample": "Use the tpl_ext_count tool to count the words in: hello extension world",
  },
  "zh-CN": {
    "ext.tpl_ext.mode": "Tpl Title",
    "ext.tpl_ext.sample": "统计示例",
    "ext.tpl_ext.promptSample": "请用 tpl_ext_count 工具统计这句话的词数：hello extension world",
  },
};

function makeToolbar(api) {
  const h = api.vue.h;
  const t = (key) => api.i18n.t(key);
  return api.vue.defineComponent({
    name: "DemoKitToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      return () =>
        h("div", { class: "rit-left" }, [
          props.exitable
            ? h("button", { type: "button", class: "rit-mode-badge", onClick: () => props.exit() }, [
                h("span", t("ext.tpl_ext.mode")),
                h("span", { class: "rit-close" }, "✕"),
              ])
            : null,
          h("span", { class: "rit-sep" }),
          h("button", { type: "button", class: "rit-btn", onClick: () => api.composer.submit(t("ext.tpl_ext.promptSample")) },
            t("ext.tpl_ext.sample")),
        ]);
    },
  });
}

export function activate(api) {
  api.i18n.merge(TEXT);
  const Toolbar = makeToolbar(api);
  api.modes.register({
    id: "tpl-ext",
    toolbarKey: "tpl_ext",
    labelKey: "ext.tpl_ext.mode",
    toolbar: { classic: Toolbar },
  });
}
