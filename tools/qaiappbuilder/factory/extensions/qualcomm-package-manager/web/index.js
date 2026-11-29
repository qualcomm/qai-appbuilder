// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause

// The quick-start panel: how to get and save the QSC API key, what the extension
// can do, and examples to click. A click sends the example as the next chat
// message and closes the dialog. All text is fixed, so nothing here asks the model.
// Route A: the host's Vue instance; no bare imports or template compiler.
export function activate(api) {
  const { h, ref, reactive, computed, onMounted } = api.vue;
  const isEnglish = computed(() => String(api.locale || "zh-CN").startsWith("en"));
  const tr = (zh, en) => (isEnglish.value ? en : zh);
  const message = (error) => (error instanceof Error ? error.message : String(error));

  const QSC_URL = "https://softwarecenter.qualcomm.com/";
  const GUIDE_URL = "https://api-docs.qualcomm.com/qualcomm-software-center/getting-started";

  // What it can do. Each `ask` is sent as the user's message when the example is clicked.
  const groups = [
    {
      title: () => tr("查询", "Look up"),
      items: [
        {
          label: () => tr("查一个 CR 的详情和状态", "Details and status of a CR"),
          ask: () =>
            tr(
              "我想查一个 CR 的详情和状态。请先问我 CR 编号。",
              "I want the details and status of a CR. Ask me for the CR number first.",
            ),
        },
        {
          label: () => tr("查一个 ST 的 CR 列表和最新构建、下载链接", "CRs, latest builds and download links of an ST"),
          ask: () =>
            tr(
              "我想查一个 ST 的 CR 列表、最新构建和下载链接。请先问我 ST 编号。",
              "I want the CRs, the latest builds and the download links of an ST. Ask me for the ST number first.",
            ),
        },
        {
          label: () => tr("我的 Standard Request 和每个 CR 的交付状态", "My Standard Requests and the delivery status of their CRs"),
          ask: () =>
            tr(
              "请列出我的 Standard Request，并告诉我怎么看其中每个 CR 的交付状态。",
              "List my Standard Requests and tell me how to see the delivery status of each CR in one.",
            ),
        },
        {
          label: () => tr("查找工具、检查许可证", "Find a tool, check a license"),
          ask: () =>
            tr(
              "我想查找一个工具或检查它的许可证。请先问我工具名。",
              "I want to find a tool or check its license. Ask me for the tool name first.",
            ),
        },
      ],
    },
    {
      title: () => tr("分析（后台运行，稍后取结果）", "Analyse (runs in the background)"),
      items: [
        {
          label: () => tr("某个 CR 是否已在某个构建里", "Is a CR already in a build"),
          ask: () =>
            tr(
              "我想知道某个 CR 是否已经包含在某个构建里。请先问我 CR 编号和构建号。",
              "I want to know whether a CR is already in a build. Ask me for the CR number and the build first.",
            ),
        },
        {
          label: () => tr("两个构建之间的 CR 差异、某版本的已知问题", "CR differences between two builds, known issues of a version"),
          ask: () =>
            tr(
              "我想比较两个构建之间的 CR 差异，或查某个版本的已知问题。请先问我要哪一个以及需要的编号。",
              "I want the CR differences between two builds, or the known issues of a version. Ask me which one and for the numbers you need.",
            ),
        },
      ],
    },
    {
      title: () => tr("Diff 包", "Diff packages"),
      items: [
        {
          label: () => tr("检查两个版本之间的 Diff 是否可用，需要时下载", "Is the Diff between two releases ready; download it"),
          ask: () =>
            tr(
              "我想要两个版本之间的 Diff。请先问我软件产品和两个版本号，先检查 Diff 是否可用，我要求时再下载。",
              "I want the Diff between two releases. Ask me for the software product and the two release tags, check whether the Diff is ready, and only download it if I ask.",
            ),
        },
      ],
    },
  ];

  const box = {
    boxSizing: "border-box",
    minWidth: 0,
    border: "1px solid var(--el-border-color, #ccc)",
    borderRadius: "8px",
    padding: "var(--space-3)",
    marginBottom: "var(--space-3)",
    background: "var(--bg-tertiary)",
  };
  const stepBox = { ...box, display: "flex", gap: "12px", alignItems: "flex-start" };
  const num = {
    flex: "0 0 auto",
    width: "24px",
    height: "24px",
    borderRadius: "50%",
    background: "var(--accent, #3a7bd5)",
    color: "#fff",
    textAlign: "center",
    lineHeight: "24px",
    fontWeight: "bold",
  };
  const muted = { opacity: 0.75, fontSize: "0.9em" };
  // The dialog decides the width; text wraps (long URLs too) instead of being cut off.
  const root = { minWidth: 0, maxWidth: "100%", overflowWrap: "anywhere" };
  // The SSH dialog's form look: small secondary labels over the app's own `config-input`.
  const labelStyle = { fontSize: "var(--text-xs)", color: "var(--text-secondary)", fontWeight: 500 };
  const looksLikeEmail = (value) => /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(String(value).trim());
  const btnStyle = { flex: "0 0 auto", padding: "var(--space-2) var(--space-4)" };
  // A link opens in the system browser: the desktop shell sends every non-app http(s)
  // link there (and a browser tab does it by itself), so a plain <a target=_blank> is enough.
  const link = (href, text, style) =>
    h("a", { href, target: "_blank", rel: "noopener noreferrer", style }, text);

  api.panel({
    id: "guide",
    title: { en: "Get started", "zh-CN": "快速上手", "zh-TW": "快速上手" },
    component: {
      name: "QpmQuickStart",
      setup() {
        const keySet = ref(null); // null = unknown yet
        onMounted(async () => {
          try {
            const status = await api.fetch("status");
            keySet.value = Boolean(status && status.api_key_set);
          } catch {
            keySet.value = null;
          }
        });
        function ask(item) {
          api.sendPrompt(item.ask());
          if (typeof api.closePanel === "function") api.closePanel();
        }

        const flow = () =>
          h(
            "div",
            { style: { ...box, fontWeight: "bold", lineHeight: 1.6 }, "data-testid": "qpm-flow" },
            [
              tr("1 在 QSC 网站获取 key", "1 Get a key on the QSC site"),
              " → ",
              tr("2 在“设置”里保存", "2 Save it in Settings"),
              " → ",
              tr("3 点一个示例或直接提问", "3 Click an example or just ask"),
            ],
          );

        const step1 = () =>
          h("div", { style: stepBox }, [
            h("div", { style: num }, "1"),
            h("div", { style: { flex: "1 1 0", minWidth: 0 } }, [
              h("div", { style: { fontWeight: "bold" } }, tr("获取 QSC API key（只需一次）", "Get your QSC API key (once)")),
              h("ol", { style: { margin: "6px 0", paddingLeft: "20px" } }, [
                h("li", [
                  tr("用高通账号登录 ", "Log in to "),
                  link(QSC_URL, "Qualcomm Software Center", { fontWeight: "bold" }),
                  tr(" 网站（会在浏览器中打开）。", " with your Qualcomm account (opens in your browser)."),
                ]),
                h("li", tr("点右上角的用户名，选 Settings，打开 API Keys 标签。", "Click your username in the top menu, choose Settings, open the API Keys tab.")),
                h("li", tr("点 Generate，再点 key 旁边的复制图标。", "Click Generate, then the copy icon next to the key.")),
              ]),
              h(
                "div",
                { style: muted },
                tr(
                  "新生成的 key 会替换旧的；key 有效期 6 个月。官方说明：",
                  "A new key replaces the old one; a key expires after 6 months. Official steps: ",
                ),
              ),
              link(GUIDE_URL, GUIDE_URL, muted),
            ]),
          ]);

        const step2 = () =>
          h("div", { style: stepBox }, [
            h("div", { style: num }, "2"),
            h("div", { style: { flex: "1 1 0", minWidth: 0 } }, [
              h("div", { style: { fontWeight: "bold" } }, tr("在“设置”里保存 API key", "Save the API key in Settings")),
              h(
                "div",
                { style: { margin: "6px 0" }, "data-testid": "qpm-go-settings" },
                tr(
                  "点输入框下面的“设置”按钮，粘贴 key 并保存。需要列出你自己的 Standard Request 时，也在那里填 QSC 用户 ID（填你的邮箱地址）。",
                  "Click the \"Settings\" button under the chat box, paste the key and save it. To list your own Standard Requests, enter your QSC user ID there too (your e-mail address).",
                ),
              ),
              h(
                "div",
                {
                  style: { fontWeight: "bold", color: keySet.value ? "var(--success, #2a9d5c)" : "var(--danger, #d33)" },
                  "data-testid": "qpm-key-state",
                },
                keySet.value === null
                  ? ""
                  : keySet.value
                    ? tr("✓ API key 已保存", "✓ An API key is saved")
                    : tr("还没有保存 API key，请先去“设置”", "No API key is saved yet: open \"Settings\""),
              ),
            ]),
          ]);
        const step3 = () =>
          h("div", { style: box }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "6px" } }, tr("3 能做什么（点一项就会发给助手）", "3 What it can do (click one to send it)")),
            ...groups.map((group) =>
              h("div", { style: { marginBottom: "8px" } }, [
                h("div", { style: muted }, group.title()),
                ...group.items.map((item) =>
                  h(
                    "button",
                    {
                      type: "button",
                      class: "btn btn-ghost btn-sm",
                      style: { display: "block", textAlign: "left", width: "100%", marginTop: "4px" },
                      "data-testid": "qpm-example",
                      onClick: () => ask(item),
                    },
                    item.label(),
                  ),
                ),
              ]),
            ),
            h(
              "div",
              { style: muted },
              tr(
                "它不能创建 CR，也不能发布版本。要把 CR 加到请求或创建 Standard Request，请点输入框下面的“提交 SR”，在弹窗里填写、检查并确认；助手自己不能提交。",
                "It cannot create a CR or publish a release. To add CRs to a request or create a Standard Request, click \"Submit SR\" under the chat box and fill in, check and confirm there; the assistant cannot submit anything itself.",
              ),
            ),
          ]);

        return () => h("div", { style: root }, [flow(), step1(), step2(), step3()]);
      },
    },
  });

  // ---- the Submit SR dialog -------------------------------------------------------------
  // The only way to change QSC. Form -> "Check" (the extension asks QSC; nothing is sent)
  // -> the result and a summary -> "Confirm" sends it. The assistant has no part in this.
  const KINDS = [
    { id: "add_cr", label: () => tr("添加 CR 到已有 SR", "Add CRs to an SR") },
    { id: "create_sr", label: () => tr("创建新 SR", "Create an SR") },
  ];

  api.panel({
    id: "submit",
    title: { en: "Submit SR", "zh-CN": "提交 SR", "zh-TW": "提交 SR" },
    component: {
      name: "QpmSubmitSr",
      setup() {
        const kind = ref("add_cr");
        const form = reactive({ sr_id: "", sp: "", family: "", cr_ids: "", base_build: "", comments: "" });
        const busy = ref(false);
        const error = ref("");
        const checked = ref(null); // the answer of write/prepare while there is something to confirm
        const done = ref(null); // { ok, message } after Confirm
        const notice = ref(""); // a check that found nothing to submit
        const keySet = ref(null);

        onMounted(async () => {
          try {
            const status = await api.fetch("status");
            keySet.value = Boolean(status && status.api_key_set);
          } catch {
            keySet.value = null;
          }
        });

        const payload = () => ({
          kind: kind.value,
          base_build: form.base_build,
          cr_ids: form.cr_ids,
          ...(kind.value === "add_cr"
            ? { sr_id: form.sr_id }
            : { sp: form.sp, family: form.family, comments: form.comments }),
        });

        // Anything the user edits invalidates the result of the check.
        async function discard() {
          const token = checked.value && checked.value.token;
          checked.value = null;
          if (token) {
            try {
              await api.fetch("write/cancel", { method: "POST", body: { token } });
            } catch {
              /* it expires by itself */
            }
          }
        }
        function edited() {
          done.value = null;
          notice.value = "";
          error.value = "";
          if (checked.value) discard();
        }
        function pick(id) {
          if (busy.value || kind.value === id) return;
          kind.value = id;
          edited();
        }

        async function check() {
          if (busy.value) return;
          busy.value = true;
          error.value = "";
          notice.value = "";
          done.value = null;
          await discard();
          try {
            const r = await api.fetch("write/prepare", { method: "POST", body: payload() });
            if (r.ready) checked.value = r;
            else if (r.ok) notice.value = r.message;
            else error.value = r.message;
          } catch (err) {
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }

        async function confirm() {
          const current = checked.value;
          if (!current || busy.value) return;
          busy.value = true;
          error.value = "";
          try {
            const r = await api.fetch("write/confirm", { method: "POST", body: { token: current.token } });
            checked.value = null; // a token runs once, whatever the outcome
            done.value = { ok: Boolean(r.ok), message: r.message };
            if (r.ok) api.toast.success(tr("已提交到 QSC", "Submitted to QSC"));
            else api.toast.error(tr("提交没有成功，请看结果", "Not submitted; see the result"));
          } catch (err) {
            checked.value = null;
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }

        async function cancel() {
          if (busy.value) return;
          await discard();
        }

        const field = (key, label, hint, opts = {}) =>
          h("label", { style: { display: "flex", flexDirection: "column", gap: "var(--space-1)", minWidth: 0, flex: "1 1 0" } }, [
            h("span", { style: labelStyle }, label),
            h(opts.multiline ? "textarea" : "input", {
              value: form[key],
              rows: opts.multiline ? 2 : undefined,
              placeholder: hint,
              // the copy of the form that is not on screen can be neither typed into nor tabbed to
              disabled: busy.value || opts.shown === false,
              tabindex: opts.shown === false ? -1 : undefined,
              class: "config-input",
              "data-testid": opts.shown === false ? undefined : `qpm-sr-${key}`,
              style: opts.multiline ? { resize: "vertical" } : undefined,
              onInput: (e) => {
                form[key] = e.target.value;
                edited();
              },
            }),
          ]);

        const tabs = () =>
          h(
            "div",
            { style: { display: "flex", gap: "var(--space-2)" }, role: "tablist" },
            KINDS.map((k) =>
              h(
                "button",
                {
                  type: "button",
                  role: "tab",
                  "aria-selected": String(kind.value === k.id),
                  class: kind.value === k.id ? "rename-dialog-btn rename-dialog-btn--confirm" : "rename-dialog-btn rename-dialog-btn--cancel",
                  style: { flex: "1 1 0", minWidth: 0, padding: "var(--space-2) var(--space-3)" },
                  disabled: busy.value,
                  "data-testid": `qpm-tab-${k.id}`,
                  onClick: () => pick(k.id),
                },
                k.label(),
              ),
            ),
          );

        // Stays at the bottom edge of the dialog while the form scrolls, so Check / Confirm are
        // always in reach (the dialog scrolls, not this bar).
        const actionBar = {
          position: "sticky",
          bottom: "calc(-1 * var(--space-4))",
          zIndex: 1,
          display: "flex",
          flexWrap: "wrap",
          gap: "var(--space-2)",
          justifyContent: "flex-end",
          margin: "0 calc(-1 * var(--space-4))",
          padding: "var(--space-3) var(--space-4)",
          background: "var(--bg-secondary)",
          borderTop: "1px solid var(--border)",
        };
        const column = { display: "flex", flexDirection: "column", gap: "var(--space-3)" };
        // The fields of one tab. `shown` false = laid out but invisible (see formView).
        const fieldsFor = (id, shown) =>
          h(
            "div",
            {
              key: id,
              style: { ...column, gridArea: "1 / 1", visibility: shown ? "visible" : "hidden" },
              "aria-hidden": shown ? undefined : "true",
              "data-testid": `qpm-form-${id}`,
            },
            [
              id === "add_cr"
                ? field("sr_id", tr("SR 编号", "SR number"), tr("已有的 Standard Request，例如 12345", "An existing Standard Request, e.g. 12345"), { shown })
                : h("div", { style: { display: "flex", gap: "var(--space-2)" } }, [
                    field("sp", tr("软件产品", "Software product"), tr("例如 SP 名称", "The software product (SP) name"), { shown }),
                    field("family", tr("产品系列（可选）", "Product family (optional)"), "", { shown }),
                  ]),
              field(
                "cr_ids",
                tr("CR 编号", "CR numbers"),
                tr(
                  `用逗号、空格或换行分隔，最多 ${id === "add_cr" ? 30 : 20} 个`,
                  `Separated by commas, spaces or new lines, at most ${id === "add_cr" ? 30 : 20}`,
                ),
                { multiline: true, shown },
              ),
              field(
                "base_build",
                tr("基线构建", "Baseline build"),
                tr("你当前使用的构建号，用来确认这些 CR 还没有被修复", "The build you run now; used to confirm the CRs are not fixed yet"),
                { shown },
              ),
              id === "create_sr"
                ? field("comments", tr("备注（可选）", "Comments (optional)"), "", { multiline: true, shown })
                : null,
            ],
          );

        // Both tabs' forms sit in the same grid cell, so the form is always as tall as the taller
        // one and the dialog keeps one size whichever tab is open. Only the open one is visible,
        // clickable and reachable by keyboard.
        const formView = () =>
          h(
            "div",
            { style: { display: "grid" } },
            KINDS.map((k) => fieldsFor(k.id, kind.value === k.id)),
          );

        const resultBox = (ok, title, text) =>
          h(
            "div",
            {
              role: ok ? "status" : "alert",
              style: { ...box, marginBottom: 0, borderColor: ok ? "var(--success, #2a9d5c)" : "var(--danger, #d33)" },
              "data-testid": "qpm-sr-result",
            },
            [
              h("div", { style: { fontWeight: "bold", marginBottom: "4px" } }, title),
              h("pre", { style: { whiteSpace: "pre-wrap", margin: 0, font: "inherit" } }, text),
            ],
          );

        const checkedView = () =>
          h("div", { style: { ...box, marginBottom: 0 }, "data-testid": "qpm-sr-summary" }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "4px" } }, checked.value.operation),
            h("pre", { style: { whiteSpace: "pre-wrap", margin: 0, font: "inherit" } }, checked.value.summary),
            h(
              "div",
              { style: { ...muted, marginTop: "8px" } },
              tr(
                "这会修改 QSC 里的数据，无法自动撤销。确认前什么都没有发出；检查结果 5 分钟内有效。",
                "This changes data in QSC and cannot be undone automatically. Nothing has been sent yet; the check is valid for 5 minutes.",
              ),
            ),
          ]);

        return () =>
          h("div", { style: { ...root, display: "flex", flexDirection: "column", gap: "var(--space-3)" } }, [
            keySet.value === false
              ? h(
                  "div",
                  { style: { ...box, marginBottom: 0, borderColor: "var(--danger, #d33)" }, role: "alert", "data-testid": "qpm-sr-nokey" },
                  tr("还没有保存 QSC API key。请先打开“快速上手”保存。", "No QSC API key is saved yet. Open \"Get started\" and save it first."),
                )
              : null,
            tabs(),
            formView(),
            error.value ? h("div", { style: { color: "var(--danger, #d33)" }, role: "alert", "data-testid": "qpm-sr-error" }, error.value) : null,
            notice.value ? resultBox(true, tr("无需提交", "Nothing to submit"), notice.value) : null,
            checked.value ? checkedView() : null,
            done.value
              ? resultBox(done.value.ok, done.value.ok ? tr("QSC 的回复", "QSC replied") : tr("没有提交成功", "Not submitted"), done.value.message)
              : null,
            h("div", { style: actionBar, "data-testid": "qpm-sr-actions" }, [
              checked.value
                ? h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--cancel", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-cancel", onClick: cancel }, tr("取消", "Cancel"))
                : null,
              checked.value
                ? h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--confirm", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-confirm", onClick: confirm }, tr("确认提交到 QSC", "Confirm and submit to QSC"))
                : h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--confirm", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-check", onClick: check }, busy.value ? tr("检查中…", "Checking…") : tr("检查", "Check")),
            ]),
          ]);
      },
    },
  });

  // ---- the Settings dialog ----------------------------------------------------------------
  // The API key and the QSC user ID. The key is write-only: the page never gets it back. The
  // user ID is not a secret, so it is shown and can be edited.
  api.panel({
    id: "settings",
    title: { en: "Settings", "zh-CN": "设置", "zh-TW": "設定" },
    component: {
      name: "QpmSettings",
      setup() {
        const keySet = ref(null);
        const key = ref("");
        const userId = ref("");
        const savedUserId = ref("");
        const busyKey = ref(false);
        const busyUser = ref(false);
        const keyError = ref("");
        const userError = ref("");

        onMounted(async () => {
          try {
            const status = await api.fetch("status");
            keySet.value = Boolean(status && status.api_key_set);
            savedUserId.value = String((status && status.user_id) || "");
            userId.value = savedUserId.value;
          } catch (err) {
            keyError.value = message(err);
          }
        });

        async function saveKey() {
          const value = key.value.trim();
          if (!value || busyKey.value) return;
          busyKey.value = true;
          keyError.value = "";
          try {
            await api.fetch("key", { method: "POST", body: { api_key: value } });
            key.value = ""; // never keep the secret in the page
            keySet.value = true;
            api.toast.success(tr("已保存 API key", "API key saved"));
          } catch (err) {
            keyError.value = message(err);
            api.toast.error(keyError.value);
          } finally {
            busyKey.value = false;
          }
        }

        async function saveUser() {
          if (busyUser.value) return;
          busyUser.value = true;
          userError.value = "";
          try {
            const r = await api.fetch("user", { method: "POST", body: { user_id: userId.value } });
            savedUserId.value = String((r && r.user_id) || "");
            userId.value = savedUserId.value;
            api.toast.success(savedUserId.value ? tr("已保存用户 ID", "User ID saved") : tr("已清除用户 ID", "User ID cleared"));
          } catch (err) {
            userError.value = message(err);
            api.toast.error(userError.value);
          } finally {
            busyUser.value = false;
          }
        }

        const row = (children) => h("div", { style: { display: "flex", gap: "var(--space-2)", alignItems: "stretch" } }, children);
        const errorLine = (text, id) =>
          text ? h("div", { style: { color: "var(--danger, #d33)" }, role: "alert", "data-testid": id }, text) : null;

        const keyBox = () =>
          h("div", { style: { display: "flex", flexDirection: "column", gap: "var(--space-1)" } }, [
            h("label", { style: labelStyle, for: "qpm-set-key" }, tr("QSC API key", "QSC API key")),
            row([
              h("input", {
                id: "qpm-set-key",
                class: "config-input",
                type: "password",
                autocomplete: "off",
                value: key.value,
                placeholder:
                  keySet.value === true
                    ? tr("已保存；输入新的 key 可替换", "Saved; enter a new key to replace it")
                    : tr("粘贴 API key", "Paste the API key"),
                disabled: busyKey.value,
                "data-testid": "qpm-set-key",
                style: { flex: "1 1 0", minWidth: 0 },
                onInput: (e) => {
                  key.value = e.target.value;
                },
                onKeydown: (e) => {
                  if (e.key === "Enter") saveKey();
                },
              }),
              h(
                "button",
                {
                  type: "button",
                  class: "rename-dialog-btn rename-dialog-btn--confirm",
                  style: btnStyle,
                  disabled: busyKey.value || key.value.trim() === "",
                  "data-testid": "qpm-set-key-save",
                  onClick: saveKey,
                },
                tr("保存", "Save"),
              ),
            ]),
            h(
              "div",
              { style: muted },
              keySet.value === true
                ? tr("✓ 已保存。加密保存，之后不再显示。", "✓ Saved. Stored encrypted and never shown again.")
                : tr("还没有保存。加密保存，之后不再显示；不要把 key 发到聊天里。怎么获取见“快速上手”。", "Not saved yet. Stored encrypted and never shown again; never paste it into the chat. \"Get started\" shows how to get one."),
            ),
            errorLine(keyError.value, "qpm-set-key-error"),
          ]);

        const userBox = () =>
          h("div", { style: { display: "flex", flexDirection: "column", gap: "var(--space-1)" } }, [
            h("label", { style: labelStyle, for: "qpm-set-user" }, tr("QSC 用户 ID（你的邮箱，可选）", "QSC user ID (your e-mail address, optional)")),
            row([
              h("input", {
                id: "qpm-set-user",
                class: "config-input",
                type: "text",
                autocomplete: "off",
                value: userId.value,
                placeholder: tr("例如 name@company.com", "e.g. name@company.com"),
                disabled: busyUser.value,
                "data-testid": "qpm-set-user",
                style: { flex: "1 1 0", minWidth: 0 },
                onInput: (e) => {
                  userId.value = e.target.value;
                },
                onKeydown: (e) => {
                  if (e.key === "Enter") saveUser();
                },
              }),
              h(
                "button",
                {
                  type: "button",
                  class: "rename-dialog-btn rename-dialog-btn--confirm",
                  style: btnStyle,
                  disabled: busyUser.value || userId.value.trim() === savedUserId.value,
                  "data-testid": "qpm-set-user-save",
                  onClick: saveUser,
                },
                tr("保存", "Save"),
              ),
            ]),
            h(
              "div",
              { style: muted, "data-testid": "qpm-set-user-hint" },
              tr(
                "请填写你登录 QSC 的完整邮箱地址（QSC 里的请求人就是邮箱），不要只填用户名。只用来列出你自己的 Standard Request，不会查别人的。留空并保存会清除。",
                "Enter the full e-mail address you use in QSC (QSC records the requester as an e-mail), not just a user name. Only used to list your own Standard Requests, never anyone else's. Save it empty to clear it.",
              ),
            ),
            // A reminder, not a block: the value is still saved as typed.
            looksLikeEmail(userId.value) || userId.value.trim() === ""
              ? null
              : h(
                  "div",
                  { style: { color: "var(--warning, #b7791f)" }, role: "status", "data-testid": "qpm-set-user-warn" },
                  tr("这看起来不是邮箱地址。QSC 里的请求人是邮箱，只填用户名通常查不到你的 SR。", "This does not look like an e-mail address. QSC records the requester as an e-mail, so a bare user name usually finds nothing."),
                ),
            errorLine(userError.value, "qpm-set-user-error"),
          ]);

        return () =>
          h("div", { style: { ...root, display: "flex", flexDirection: "column", gap: "var(--space-4)" } }, [keyBox(), userBox()]);
      },
    },
  });
}