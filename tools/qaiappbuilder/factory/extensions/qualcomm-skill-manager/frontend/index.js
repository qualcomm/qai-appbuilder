// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause

// Runs on appbuilder and on ModelBuilder: use only the shared `api` subset, the host's
// Vue, and no regex literals or division (ModelBuilder refuses them).

// MCP servers installed from a skill package are named with this prefix.
const PREFIX = "qskill-";
const ID = "qualcomm-skill-manager:";
const SERVERS = "/api/chat/mcp/servers";
// appbuilder only: keeps the file as it is and answers with its full path.
const UPLOAD = "/api/uploads/model";
// The skill documents shown in Quick start; edit the JSON file to change the list.
const DOCS_URL = new URL("./skill-docs.json", import.meta.url).href;

export function activate(api) {
  const { h, ref, computed, watch } = api.vue;
  const isEnglish = () => String(api.i18n.locale.value).startsWith("en");
  const tr = (zh, en) => (isEnglish() ? en : zh);
  // Only appbuilder can install from the chat (it has the mcp_manage tool).
  const canInstall = api.host_name === "x_appbuilder";
  const message = (error) => (error instanceof Error ? error.message : String(error));

  const windowStyle = {
    position: "fixed",
    top: "12vh",
    left: "50%",
    transform: "translateX(-50%)",
    width: "min(640px, 92vw)",
    maxHeight: "70vh",
    overflow: "auto",
    zIndex: 1000,
    padding: "0 16px 16px",
    background: "var(--bg-secondary, #fff)",
    color: "var(--text-primary, inherit)",
    border: "1px solid var(--border, #ccc)",
    borderRadius: "10px",
    boxShadow: "0 8px 32px rgba(0, 0, 0, 0.25)",
  };
  const row = { display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" };
  const card = {
    border: "1px solid var(--border, #ccc)",
    borderRadius: "8px",
    padding: "10px",
    marginBottom: "8px",
  };
  const button = (label, onClick, disabled) =>
    h("button", { type: "button", class: "btn btn-ghost btn-sm", disabled, onClick }, label);
  const frame = (title, emit, children) =>
    h("div", { role: "dialog", "aria-label": title, style: windowStyle }, [
      h("div", { style: { ...row, justifyContent: "space-between" } }, [
        h("h3", title),
        button("✕", () => emit("close")),
      ]),
      ...children,
    ]);

  const Guide = {
    name: "QualcommSkillQuickStart",
    props: ["open", "shell"],
    emits: ["close"],
    setup(props, { emit }) {
      const query = ref("");
      const list = ref([]);
      const failed = ref(false);
      let loading = false;

      async function load() {
        if (loading || list.value.length) return;
        loading = true;
        failed.value = false;
        try {
          const response = await fetch(DOCS_URL, { cache: "no-cache" });
          if (!response.ok) throw new Error("HTTP " + response.status);
          list.value = await response.json();
        } catch (err) {
          failed.value = true;
        } finally {
          loading = false;
        }
      }

      watch(
        () => props.open,
        (open) => {
          if (open) load();
        },
        { immediate: true },
      );

      const entry = (d) =>
        h("li", { key: d.dcn, style: { marginBottom: "4px" } }, [
          d.dcn + ": " + d.name,
          String(d.url || "").startsWith("https://")
            ? h(
                "a",
                { href: d.url, target: "_blank", rel: "noopener noreferrer", style: { marginLeft: "8px" } },
                tr("下载", "Download"),
              )
            : null,
        ]);

      const docs = computed(() => {
        // Every space-separated term must appear in the name or the DCN.
        const terms = query.value.toLowerCase().split(" ").filter(Boolean);
        return list.value.filter((d) => {
          const text = (d.name + " " + d.dcn).toLowerCase();
          return terms.every((t) => text.includes(t));
        });
      });
      return () => {
        if (!props.open) return null;
        return frame(tr("快速上手", "Quick start"), emit, [
          h("p", [
            tr(
              "Qualcomm Qraft Skill 以 ZIP 包形式发布。点“下载”（需要有文档访问权限的账号），或按文档编号（DCN）搜索，然后在“技能包”面板里安装：",
              "Qualcomm Qraft Skills are published as ZIP packages. Click Download (your account needs access to the document) or search for the document number (DCN), then install the ZIP from the Skill packages panel: ",
            ),
            h(
              "a",
              { href: "https://docs.qualcomm.com", target: "_blank", rel: "noopener noreferrer" },
              "docs.qualcomm.com",
            ),
          ]),
          h("input", {
            type: "text",
            class: "config-input",
            value: query.value,
            placeholder: tr("搜索文档名称或 DCN", "Search document name or DCN"),
            onInput: (event) => {
              query.value = event.target.value;
            },
            style: { width: "100%", boxSizing: "border-box", margin: "8px 0" },
          }),
          failed.value
            ? h("p", { role: "alert" }, tr("读取技能清单失败。", "Could not read the skill list."))
            : docs.value.length
              ? h("ul", docs.value.map(entry))
              : list.value.length
                ? h("p", tr("没有匹配的文档。", "No matching documents."))
                : null,
        ]);
      };
    },
  };

  const Packages = {
    name: "QualcommSkillPackages",
    props: ["open", "shell"],
    emits: ["close"],
    setup(props, { emit }) {
      const servers = ref([]);
      const mcpOn = ref(true);
      const loaded = ref(false);
      const busy = ref(false);
      const error = ref("");
      const path = ref("");
      const removing = ref("");

      async function run(action) {
        if (busy.value) return;
        busy.value = true;
        error.value = "";
        try {
          await action();
        } catch (err) {
          error.value = message(err);
        } finally {
          busy.value = false;
        }
      }

      // A browser does not tell a page where a picked file is, so it is copied to the app
      // and the copy is installed.
      function pick(event) {
        const input = event.target;
        const file = input.files && input.files[0];
        input.value = "";
        if (!file) return;
        run(async () => {
          const form = new FormData();
          form.append("file", file);
          const saved = await api.http.upload(UPLOAD, form);
          path.value = saved.path;
        });
      }

      async function load() {
        const response = await api.http.json(SERVERS);
        servers.value = response.servers.filter((s) => s.name.startsWith(PREFIX));
        mcpOn.value = response.enabled;
        loaded.value = true;
      }

      const patch = (url, enabled) =>
        run(async () => {
          await api.http.json(url, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ enabled }),
          });
          await load();
        });

      function install() {
        const zip = path.value.trim();
        if (!zip) return;
        api.composer.submit(
          tr(
            "请用 qualcomm-skill-import 技能安装这个高通技能包：",
            "Install this Qualcomm skill package with the qualcomm-skill-import skill: ",
          ) + zip,
        );
        path.value = "";
        emit("close");
      }

      function remove(server) {
        removing.value = "";
        if (canInstall) {
          // mcp_manage also removes the installed wheel and unpacked files; the HTTP API does not.
          api.composer.submit(
            tr(
              "请用 mcp_manage 删除这个技能包对应的 MCP 服务：",
              "Remove this skill package's MCP server with mcp_manage: ",
            ) + server.name,
          );
          emit("close");
          return;
        }
        run(async () => {
          await api.http.json(SERVERS + "/" + encodeURIComponent(server.name), { method: "DELETE" });
          await load();
        });
      }

      watch(
        () => props.open,
        (open) => {
          if (open) run(load);
        },
        { immediate: true },
      );

      const state = (s) => {
        if (!s.enabled) return tr("已停用", "Disabled");
        if (s.connected) return tr("已连接，工具数：", "Connected, tools: ") + s.tool_count;
        return tr("未连接", "Not connected") + (s.error ? " - " + s.error : "");
      };

      const item = (s) =>
        h("article", { key: s.name, style: card }, [
          h("div", { style: { fontWeight: 600 } }, s.name.slice(PREFIX.length)),
          h("div", state(s)),
          h("div", { style: row }, [
            button(
              s.enabled ? tr("停用", "Disable") : tr("启用", "Enable"),
              () => patch(SERVERS + "/" + encodeURIComponent(s.name), !s.enabled),
              busy.value,
            ),
            removing.value === s.name
              ? button(tr("确认删除", "Confirm delete"), () => remove(s), busy.value)
              : button(tr("删除", "Delete"), () => (removing.value = s.name), busy.value),
          ]),
        ]);

      return () => {
        if (!props.open) return null;
        return frame(tr("技能包", "Skill packages"), emit, [
          canInstall
            ? h("div", { style: row }, [
                h("input", {
                  type: "text",
                  class: "config-input",
                  value: path.value,
                  placeholder: tr("选择文件，或粘贴技能包 ZIP 的完整路径", "Browse, or paste the full path of the skill package ZIP"),
                  onInput: (event) => {
                    path.value = event.target.value;
                  },
                  style: { flex: 1, minWidth: "240px" },
                }),
                h("label", { class: "btn btn-ghost btn-sm" }, [
                  busy.value ? tr("请稍候…", "Please wait…") : tr("浏览…", "Browse…"),
                  h("input", {
                    type: "file",
                    accept: ".zip",
                    disabled: busy.value,
                    onChange: pick,
                    style: { display: "none" },
                  }),
                ]),
                button(tr("在对话中安装", "Install in chat"), install, !path.value.trim()),
              ])
            : h(
                "p",
                tr(
                  "当前应用不支持在这里安装技能包，只能查看、启停和删除。",
                  "This app cannot install skill packages here; you can view, switch and delete them.",
                ),
              ),
          mcpOn.value
            ? null
            : h("p", { style: row }, [
                tr("MCP 总开关已关闭，技能包不会运行。", "The MCP master switch is off."),
                button(tr("打开", "Turn on"), () => patch("/api/chat/mcp/enabled", true), busy.value),
              ]),
          error.value ? h("p", { role: "alert" }, error.value) : null,
          h("div", { style: { ...row, justifyContent: "space-between" } }, [
            h("h4", tr("已安装", "Installed")),
            button(tr("刷新", "Refresh"), () => run(load), busy.value),
          ]),
          loaded.value && !servers.value.length
            ? h("p", tr("还没有安装技能包。", "No skill packages installed."))
            : null,
          ...servers.value.map(item),
        ]);
      };
    },
  };

  api.overlays.register({ id: ID + "guide", component: Guide });
  api.overlays.register({ id: ID + "packages", component: Packages });

  // The mode toolbar, the same on appbuilder and on ModelBuilder: two buttons that open the panels.
  api.i18n.merge({
    en: { "ext.qualcomm_skill_manager.mode": "Qualcomm Skill Manager" },
    "zh-CN": { "ext.qualcomm_skill_manager.mode": "高通 Skill 管理" },
    "zh-TW": { "ext.qualcomm_skill_manager.mode": "高通 Skill 管理" },
  });
  const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>';
  const Toolbar = {
    name: "QualcommSkillToolbar",
    props: ["tab", "shell", "exitable", "exit", "fillPrompt"],
    setup(props) {
      return () => {
        const classic = props.shell === "classic";
        const toolButton = (panel, label) =>
          h(
            "button",
            {
              type: "button",
              class: classic ? "rit-btn" : "sub-btn",
              "data-testid": "qskill-open-" + panel,
              onClick: () => api.overlays.open(ID + panel),
            },
            label,
          );
        return h("div", { class: classic ? "rit-left" : "sub-wrap" }, [
          props.exitable
            ? h("button", { type: "button", class: classic ? "rit-mode-badge" : "sub-btn", onClick: () => props.exit() }, [
                h("span", api.i18n.t("ext.qualcomm_skill_manager.mode")),
                h("span", { class: "rit-close" }, "✕"),
              ])
            : null,
          h("span", { class: "rit-sep" }),
          toolButton("guide", tr("快速上手", "Quick start")),
          toolButton("packages", tr("技能包", "Skill packages")),
        ]);
      };
    },
  };
  api.modes.register({
    id: "qualcomm-skill-manager",
    toolbarKey: "qualcomm_skill_manager",
    labelKey: "ext.qualcomm_skill_manager.mode",
    icon: { classic: ICON, terminal: ICON },
    toolbar: { classic: Toolbar, terminal: Toolbar },
  });
}
