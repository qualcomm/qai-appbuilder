// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

const TEXT = {
  en: {
    "ext.tpl_ext.mode": "Tpl Title",
    "ext.tpl_ext.open": "My notes",
    "ext.tpl_ext.empty": "No notes yet. Ask the assistant to keep one.",
    "ext.tpl_ext.close": "Close",
  },
  "zh-CN": {
    "ext.tpl_ext.mode": "Tpl Title",
    "ext.tpl_ext.open": "查看便签",
    "ext.tpl_ext.empty": "还没有便签，让助手帮你记一条。",
    "ext.tpl_ext.close": "关闭",
  },
};

const BOX = {
  position: "fixed", left: "50%", top: "50%", transform: "translate(-50%, -50%)", zIndex: 1000,
  width: "min(420px, 92vw)", maxHeight: "70vh", overflowY: "auto", padding: "16px",
  background: "var(--bg-secondary)", color: "var(--text-primary)",
  border: "1px solid var(--border)", borderRadius: "12px",
};

export function activate(api) {
  const { h, ref, watch, defineComponent } = api.vue;
  const t = (key) => api.i18n.t(key);
  api.i18n.merge(TEXT);

  const Notes = defineComponent({
    name: "NotePadList",
    props: { open: { type: Boolean, default: false }, note_id: { type: String, default: "" } },
    emits: ["close"],
    setup(props, { emit }) {
      const notes = ref([]);
      const load = async () => {
        if (!props.open) return;
        const r = await api.http.json("/api/ext/tpl-ext/notes");
        notes.value = r.notes;
      };
      watch(() => [props.open, props.note_id], load, { immediate: true });
      return () =>
        props.open
          ? h("div", { role: "dialog", style: BOX }, [
              notes.value.length === 0 ? h("p", t("ext.tpl_ext.empty")) : null,
              h("ul", notes.value.map((n) => h("li", { key: n.id }, n.text))),
              h("button", { type: "button", class: "rit-btn", onClick: () => emit("close") }, t("ext.tpl_ext.close")),
            ])
          : null;
    },
  });
  api.overlays.register({ id: "tpl-ext:list", component: Notes });

  const Toolbar = defineComponent({
    name: "NotePadToolbar",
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
            ? h("button", { type: "button", class: "rit-mode-badge", onClick: () => props.exit() }, t("ext.tpl_ext.mode") + " ✕")
            : null,
          h("button", { type: "button", class: "rit-btn", onClick: () => api.overlays.open("tpl-ext:list") }, t("ext.tpl_ext.open")),
        ]);
    },
  });
  api.modes.register({
    id: "tpl-ext",
    toolbarKey: "tpl_ext",
    labelKey: "ext.tpl_ext.mode",
    toolbar: { classic: Toolbar },
  });
}
