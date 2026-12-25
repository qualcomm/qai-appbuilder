// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// Extension Studio: the install window and the toolbar with example requests.
const EN = {
  "ext.extension_studio.mode": "Extension Studio",
  "ext.extension_studio.example1": "Example: word count",
  "ext.extension_studio.prompt1": "Make an extension that counts the words of a text.",
  "ext.extension_studio.example2": "Example: notes",
  "ext.extension_studio.prompt2": "Make an extension that keeps short notes, with a button that shows them.",
  "ext.extension_studio.example3": "Example: writing rules",
  "ext.extension_studio.prompt3": "Make an extension that teaches the assistant how I write weekly reports.",
  "ext.extension_studio.review": "Review and install",
  "ext.extension_studio.title": "Install the generated extension",
  "ext.extension_studio.update": "Update the extension",
  "ext.extension_studio.byAi": "Written by AI. It runs with the same rights as the app; nothing has run yet.",
  "ext.extension_studio.tools": "Tools",
  "ext.extension_studio.skills": "Skills",
  "ext.extension_studio.settings": "Settings",
  "ext.extension_studio.packages": "Files (click to read)",
  "ext.extension_studio.noText": "(not shown: too large or not text)",
  "ext.extension_studio.scope": "Where is it used?",
  "ext.extension_studio.inside": "Only inside the extension (pick it from the Extension menu)",
  "ext.extension_studio.everywhere": "In all chats",
  "ext.extension_studio.install": "Install",
  "ext.extension_studio.cancel": "Cancel",
  "ext.extension_studio.working": "Working...",
  "ext.extension_studio.done": "Installed. Open the Extension menu to use it.",
  "ext.extension_studio.requires": "Python packages it needs",
  "ext.extension_studio.shared": "They go into the app's own Python, shared by the app and all extensions: a version may replace the one in use, and uninstalling the extension keeps them.",
  "ext.extension_studio.needDeps": "Installed, but it cannot load until these packages are installed:",
  "ext.extension_studio.installDeps": "Install packages",
  "ext.extension_studio.later": "Later",
};
const ZH = {
  "ext.extension_studio.mode": "扩展工坊",
  "ext.extension_studio.example1": "示例：统计词数",
  "ext.extension_studio.prompt1": "做一个统计文本词数的扩展。",
  "ext.extension_studio.example2": "示例：便签",
  "ext.extension_studio.prompt2": "做一个记便签的扩展，带一个查看便签的按钮。",
  "ext.extension_studio.example3": "示例：写作规范",
  "ext.extension_studio.prompt3": "做一个扩展，让助手按我的习惯写周报。",
  "ext.extension_studio.review": "查看并安装",
  "ext.extension_studio.title": "安装生成的扩展",
  "ext.extension_studio.update": "更新扩展",
  "ext.extension_studio.byAi": "这是 AI 生成的代码，安装后与应用权限相同。目前什么都还没有运行。",
  "ext.extension_studio.tools": "工具",
  "ext.extension_studio.skills": "技能",
  "ext.extension_studio.settings": "设置项",
  "ext.extension_studio.packages": "文件（点开查看）",
  "ext.extension_studio.noText": "（文件过大或不是文本，未显示）",
  "ext.extension_studio.scope": "这个扩展在哪里使用？",
  "ext.extension_studio.inside": "仅在扩展内使用（从“扩展”菜单选中后生效）",
  "ext.extension_studio.everywhere": "所有对话通用",
  "ext.extension_studio.install": "安装",
  "ext.extension_studio.cancel": "取消",
  "ext.extension_studio.working": "处理中…",
  "ext.extension_studio.done": "已安装。打开“扩展”菜单即可使用。",
  "ext.extension_studio.requires": "需要的 Python 包",
  "ext.extension_studio.shared": "会装进应用自己的 Python 环境，应用和所有扩展共用；可能替换正在使用的版本，卸载扩展后这些包仍保留。",
  "ext.extension_studio.needDeps": "扩展已安装，但装好下列依赖后才能加载：",
  "ext.extension_studio.installDeps": "安装依赖",
  "ext.extension_studio.later": "稍后",
};

const OVERLAY = "extension-studio:install";
const BASE = "/api/ext/extension-studio";
const BACK = {
  position: "fixed", left: 0, top: 0, width: "100vw", height: "100vh", zIndex: 1000,
  display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(0,0,0,0.45)",
};
const BOX = {
  width: "min(640px, 94vw)", maxHeight: "85vh", overflowY: "auto", padding: "20px",
  background: "var(--bg-secondary)", color: "var(--text-primary)",
  border: "1px solid var(--border)", borderRadius: "12px",
};
const CODE = {
  maxHeight: "240px", overflow: "auto", whiteSpace: "pre", fontSize: "12px",
  background: "var(--bg-primary)", padding: "8px", borderRadius: "6px",
};

export function activate(api) {
  const { h, ref, watch, defineComponent } = api.vue;
  const t = (key) => api.i18n.t("ext.extension_studio." + key);
  const flat = { en: EN, "zh-CN": ZH, "zh-TW": ZH };
  api.i18n.merge(flat);
  // The last request seen, so a closed window can be opened again from the toolbar.
  const last = ref("");
  const toast = api.components.useToast();
  const post = (path, body, method) =>
    api.http.json(path, { method: method || "POST", body: JSON.stringify(body || {}) });

  const Install = defineComponent({
    name: "ExtensionStudioInstall",
    props: { open: { type: Boolean, default: false }, install_request: { type: String, default: "" } },
    emits: ["close"],
    setup(props, { emit }) {
      const summary = ref(null);
      const error = ref("");
      const scope = ref("inside");
      const busy = ref(false);
      // Set after an install whose Python packages are missing: { name, packages }.
      const pending = ref(null);
      const name = () => props.install_request.split("@")[0];

      const load = async () => {
        if (!props.open || !name()) return;
        last.value = props.install_request;
        summary.value = null;
        pending.value = null;
        error.value = "";
        scope.value = "inside";
        try {
          const r = await post(BASE + "/drafts/" + encodeURIComponent(name()) + "/stage");
          if (r.ok) summary.value = r;
          else error.value = r.message;
        } catch (err) {
          error.value = String(err.message || err);
        }
      };
      watch(() => [props.open, props.install_request], load, { immediate: true });

      const report = (installed, message) =>
        post(BASE + "/drafts/" + encodeURIComponent(name()) + "/outcome", { installed, error: message || "" });

      const cancel = async () => {
        const s = summary.value;
        emit("close");
        if (!s) return;
        try {
          await api.http.json("/api/extensions/install/" + s.token, { method: "DELETE" });
          await report(false, "The user cancelled the install.");
        } catch (err) {
          error.value = String(err.message || err);
        }
      };

      // The install happened; say what is left to do.
      const finish = async (extension, status) => {
        const missing = status.missing_python || [];
        if (missing.length) {
          pending.value = { name: extension, packages: missing };
          await report(true, "Python packages are not installed yet (the user decides; not a code error): "
            + missing.join(", "));
          return;
        }
        const failed = status.state === "failed";
        pending.value = null;
        await report(!failed, failed ? status.error : "");
        if (failed) error.value = status.error;
        else {
          toast.success(t("done"));
          last.value = "";
          emit("close");
        }
      };

      const installDeps = async () => {
        const p = pending.value;
        if (!p || busy.value) return;
        busy.value = true;
        error.value = "";
        try {
          await finish(p.name, await post("/api/extensions/" + encodeURIComponent(p.name) + "/install-deps"));
        } catch (err) {
          error.value = String(err.message || err);
        } finally {
          busy.value = false;
        }
      };

      const install = async () => {
        const s = summary.value;
        if (!s || busy.value) return;
        busy.value = true;
        try {
          const status = await post("/api/extensions/install/" + s.token, { replace: s.replaces });
          // An update keeps the choice the user made earlier.
          if (!s.replaces) {
            await post("/api/extensions/" + encodeURIComponent(s.name) + "/sandbox",
              { enabled: scope.value === "inside" }, "PUT");
          }
          await finish(s.name, status);
          summary.value = null;
        } catch (err) {
          error.value = String(err.message || err);
        } finally {
          busy.value = false;
        }
      };

      const list = (label, items) =>
        items.length ? h("p", [h("b", label + ": "), items.join(", ")]) : null;

      const radio = (value, label) =>
        h("label", { style: { display: "block" } }, [
          h("input", { type: "radio", name: "ext-studio-scope", checked: scope.value === value,
            onChange: () => { scope.value = value; } }),
          " " + label,
        ]);

      const body = (s) => [
        h("p", [h("b", s.name), " v" + s.version]),
        h("p", s.description),
        list(t("tools"), s.tools.map((x) => x.name)),
        list(t("skills"), s.skills),
        list(t("settings"), s.settings.map((x) => x.label)),
        s.requires_python.length
          ? h("div", [list(t("requires"), s.requires_python), h("p", t("shared"))])
          : null,
        s.warnings.length ? h("ul", s.warnings.map((w) => h("li", { key: w }, w))) : null,
        h("p", h("b", t("packages"))),
        s.sources.map((f) =>
          h("details", { key: f.path }, [
            h("summary", f.path),
            h("pre", { style: CODE }, f.text === null ? t("noText") : f.text),
          ])),
        s.replaces ? null : h("fieldset", { style: { margin: "12px 0" } }, [
          h("legend", t("scope")),
          radio("inside", t("inside")),
          radio("all", t("everywhere")),
        ]),
      ];

      return () => {
        if (!props.open) return null;
        const s = summary.value;
        const need = pending.value;
        return h("div", { style: BACK }, [
          h("div", { role: "dialog", "aria-modal": "true", style: BOX, "data-testid": "ext-studio-install" }, [
            h("h3", s && s.replaces ? t("update") : t("title")),
            need ? null : h("p", t("byAi")),
            error.value ? h("p", { style: { color: "var(--error)", whiteSpace: "pre-wrap" } }, error.value) : null,
            need
              ? h("div", [h("p", t("needDeps")), h("ul", need.packages.map((x) => h("li", { key: x }, x))),
                  h("p", t("shared")), busy.value ? h("p", t("working")) : null])
              : s ? body(s) : error.value ? null : h("p", t("working")),
            h("div", { style: { display: "flex", gap: "8px", justifyContent: "flex-end" } }, [
              h("button", { type: "button", class: "btn btn-ghost btn-sm", onClick: cancel }, need ? t("later") : t("cancel")),
              need ? h("button", { type: "button", class: "btn btn-primary btn-sm", disabled: busy.value,
                "data-testid": "ext-studio-deps", onClick: installDeps }, t("installDeps")) : null,
              s ? h("button", { type: "button", class: "btn btn-primary btn-sm", disabled: busy.value,
                "data-testid": "ext-studio-confirm", onClick: install }, t("install")) : null,
            ]),
          ]),
        ]);
      };
    },
  });
  api.overlays.register({ id: OVERLAY, component: Install, dismissible: false });

  const Toolbar = defineComponent({
    name: "ExtensionStudioToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      const button = (label, onClick) => h("button", { type: "button", class: "rit-btn", onClick }, label);
      return () =>
        h("div", { class: "rit-left" }, [
          props.exitable
            ? h("button", { type: "button", class: "rit-mode-badge", onClick: () => props.exit() }, [
                h("span", t("mode")),
                h("span", { class: "rit-close" }, "✕"),
              ])
            : null,
          h("span", { class: "rit-sep" }),
          ["1", "2", "3"].map((n) => button(t("example" + n), () => api.composer.fillPrompt(t("prompt" + n)))),
          last.value
            ? button(t("review"), () => api.overlays.open(OVERLAY, { install_request: last.value }))
            : null,
        ]);
    },
  });
  api.modes.register({
    id: "extension-studio",
    toolbarKey: "extension_studio",
    labelKey: "ext.extension_studio.mode",
    toolbar: { classic: Toolbar },
  });
}
