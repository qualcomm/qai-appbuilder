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
              "我想查一个 CR 的详情和状态。请用 question 工具弹窗向我询问 CR 编号。",
              "I want the details and status of a CR. Use the question tool to ask me for the CR number.",
            ),
        },
        {
          label: () => tr("查一个 ST 的 CR 列表和最新构建、下载链接", "CRs, latest builds and download links of an ST"),
          ask: () =>
            tr(
              "我想查一个 ST 的 CR 列表、最新构建和下载链接。请用 question 工具弹窗向我询问 ST 编号。",
              "I want the CRs, the latest builds and the download links of an ST. Use the question tool to ask me for the ST number.",
            ),
        },
        {
          label: () => tr("查一个 ST 的详情（主题、基线构建、负责人），或列出 ST", "Details of an ST (subject, base build, owners), or list STs"),
          ask: () =>
            tr(
              "我想查一个 ST 的详情，或按软件产品、主题列出 ST。请用 question 工具弹窗先问我要哪一个（可选项），再询问 ST 编号，或软件产品和主题关键字（可选）。",
              "I want the details of an ST, or a list of STs filtered by software product or subject. Use the question tool to ask me which one (with options), then for the ST number, or the software product and subject keyword (optional).",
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
              "我想查找一个工具或检查它的许可证。请用 question 工具弹窗向我询问工具名。",
              "I want to find a tool or check its license. Use the question tool to ask me for the tool name.",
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
              "我想知道某个 CR 是否已经包含在某个构建里。请用 question 工具弹窗逐项向我询问 CR 编号和构建号。",
              "I want to know whether a CR is already in a build. Use the question tool to ask me for the CR number and the build.",
            ),
        },
        {
          label: () => tr("两个构建之间的 CR 差异、某版本的已知问题", "CR differences between two builds, known issues of a version"),
          ask: () =>
            tr(
              "我想比较两个构建之间的 CR 差异，或查某个版本的已知问题。请用 question 工具弹窗先问我要哪一个（可选项），再询问需要的编号。",
              "I want the CR differences between two builds, or the known issues of a version. Use the question tool to ask me which one (with options), then for the numbers you need.",
            ),
        },
      ],
    },
    {
      title: () => tr("修改 QSC（先检查，你确认后才提交）", "Change QSC (checked first, sent only after you confirm)"),
      items: [
        {
          label: () => tr("把 CR 添加到一个 ST", "Add CRs to an ST"),
          ask: () =>
            tr(
              "我想把一些 CR 添加到一个 ST。请用 question 工具弹窗逐项向我询问（ST 编号、CR 编号、基线构建），收齐后用 qpm_check_write 检查；检查不通过就告诉我原因，通过后把摘要给我，我明确回复确认后再提交。",
              "I want to add CRs to an ST. Use the question tool to ask me for each item (the ST number, the CR numbers, the baseline build). Once I have answered, run qpm_check_write; if it fails tell me why, and if it passes show me the summary and submit only after I clearly confirm.",
            ),
        },
        {
          label: () => tr("创建一个 Standard Request (SR)", "Create a Standard Request (SR)"),
          ask: () =>
            tr(
              "我想创建一个 Standard Request。请用 question 工具弹窗逐项向我询问（软件产品、CR 编号、基线构建，备注可选），收齐后用 qpm_check_write 检查；检查不通过就告诉我原因，通过后把摘要给我，我明确回复确认后再提交。",
              "I want to create a Standard Request. Use the question tool to ask me for each item (the software product, the CR numbers, the baseline build, optional comments). Once I have answered, run qpm_check_write; if it fails tell me why, and if it passes show me the summary and submit only after I clearly confirm.",
            ),
        },
        {
          label: () => tr("创建一个 ST", "Create an ST"),
          ask: () =>
            tr(
              "我想创建一个 ST。这是 ST（Service Task / Service Request），不是 Standard Request。请不要先问我问题，立即用 qpm_draft_st（kind=create_st）保存表单（我已说的值先填上，其余留空）。它会打开“申请 CR 交付”弹窗，我在弹窗里补全、检查并确认。",
              "I want to create an ST. This is an ST (Service Task / Service Request), not a Standard Request. Do not ask me questions first: call qpm_draft_st (kind=create_st) at once with whatever I have said and leave the rest empty. It opens the Request CR delivery window, where I complete, check and confirm.",
            ),
        },
        {
          label: () => tr("修改一个 ST 的主题", "Change the subject of an ST"),
          ask: () =>
            tr(
              "我想修改一个 ST 的主题。请不要先问我问题，立即用 qpm_draft_st（kind=update_st）保存表单（我已说的值先填上）。它会打开“申请 CR 交付”弹窗，我在弹窗里检查并确认。",
              "I want to change the subject of an ST. Do not ask me questions first: call qpm_draft_st (kind=update_st) at once with whatever I have said. It opens the Request CR delivery window, where I check and confirm.",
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
              "我想要两个版本之间的 Diff。请用 question 工具弹窗逐项向我询问软件产品和两个版本号，先检查 Diff 是否可用，我要求时再下载。",
              "I want the Diff between two releases. Use the question tool to ask me for the software product and the two release tags, check whether the Diff is ready, and only download it if I ask.",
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
                  "点输入框下面的“设置”按钮，粘贴 key 并保存。需要列出你自己的 Standard Request 时，也在那里填 QSC 用户 ID。",
                  "Click the \"Settings\" button under the chat box, paste the key and save it. To list your own Standard Requests, enter your QSC user ID there too.",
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
                "它不能创建 CR，也不能发布版本。要把 CR 加到 Service Task、创建 Standard Request，或创建 / 修改 ST，请点输入框下面的“申请 CR 交付”，在弹窗里填写、检查并确认；助手自己不能提交。",
                "It cannot create a CR or publish a release. To add CRs to a Service Task, create a Standard Request, or create / update an ST, click \"Request CR delivery\" under the chat box and fill in, check and confirm there; the assistant cannot submit anything itself.",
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
    { id: "add_cr", label: () => tr("添加 CR 到 ST", "Add CRs to ST") },
    { id: "create_sr", label: () => tr("创建 SR", "Create SR") },
    { id: "create_st", label: () => tr("创建 ST", "Create ST") },
    { id: "update_st", label: () => tr("修改 ST", "Update ST") },
  ];
  const ST_KINDS = ["create_st", "update_st"];

  api.panel({
    id: "submit",
    title: { en: "Request CR delivery", "zh-CN": "申请 CR 交付", "zh-TW": "申請 CR 交付" },
    component: {
      name: "QpmSubmitSr",
      // `form_id`: set when the assistant just saved an ST form and the host opened this panel for it.
      props: { form_id: { type: String, default: "" } },
      setup(props) {
        const kind = ref("add_cr");
        const form = reactive({
          st_id: "", sp: "", family: "", cr_ids: "", base_build: "", comments: "",
          base_build_tag: "", base_build_spf: "", base_build_spf_tag: "", subject: "", customer_case_id: "",
        });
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
          // The assistant saved an ST form: fill the dialog with it. The user still has to check and confirm.
          if (props.form_id) {
            try {
              const r = await api.fetch(`forms/${encodeURIComponent(props.form_id)}`);
              const saved = (r && r.form) || {};
              if (ST_KINDS.includes(saved.kind)) kind.value = saved.kind;
              for (const key of Object.keys(form)) if (saved[key] != null) form[key] = String(saved[key]);
            } catch (err) {
              error.value = message(err);
            }
          }
        });

        const payload = () => {
          if (kind.value === "create_st") {
            const { st_id, family, comments, base_build, ...st } = form; // eslint-disable-line no-unused-vars
            return { kind: kind.value, base_build, ...st };
          }
          if (kind.value === "update_st") return { kind: kind.value, st_id: form.st_id, subject: form.subject };
          return {
            kind: kind.value,
            base_build: form.base_build,
            cr_ids: form.cr_ids,
            ...(kind.value === "add_cr"
              ? { st_id: form.st_id }
              : { sp: form.sp, family: form.family, comments: form.comments }),
          };
        };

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
            else api.toast.error(tr("请检查提交和验证状态", "Check submission and verification status"));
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
          bottom: 0,
          zIndex: 1,
          display: "flex",
          flexWrap: "wrap",
          gap: "var(--space-2)",
          justifyContent: "flex-end",
          margin: "0 calc(-1 * var(--space-4)) calc(-1 * var(--space-4))",
          padding: "var(--space-3) var(--space-4)",
          background: "var(--bg-secondary)",
          borderTop: "1px solid var(--border)",
        };
        const column = { display: "flex", flexDirection: "column", gap: "var(--space-3)" };
        // The fields of one tab. `shown` false = laid out but invisible (see formView).
        const fieldsFor = (id, shown) =>
          id === "create_st"
            ? h("div", { key: id, style: { ...column, gridArea: "1 / 1", visibility: shown ? "visible" : "hidden" }, "aria-hidden": shown ? undefined : "true", "data-testid": `qpm-form-${id}` }, [
                h("div", { style: { display: "flex", gap: "var(--space-2)" } }, [
                  field("sp", tr("软件产品", "Software product"), "", { shown }),
                  field("base_build", tr("基线构建", "Base build"), tr("或填下面的 tag", "Or give a tag below"), { shown }),
                ]),
                h("div", { style: { display: "flex", gap: "var(--space-2)" } }, [
                  field("base_build_tag", tr("构建 tag", "Base build tag"), "", { shown }),
                  field("base_build_spf_tag", tr("SPF tag", "Base SPF tag"), "", { shown }),
                ]),
                field("base_build_spf", tr("SPF（可选）", "Base SPF (optional)"), "", { shown }),
                field("subject", tr("主题（可选）", "Subject (optional)"), "", { shown }),
                field("customer_case_id", tr("客户 Case ID（可选）", "Customer case ID (optional)"), "", { shown }),
                field("cr_ids", tr("CR 编号（可选）", "CR numbers (optional)"), tr("用逗号、空格或换行分隔，最多 30 个", "Separated by commas, spaces or new lines, at most 30"), { multiline: true, shown }),
              ])
            : id === "update_st"
              ? h("div", { key: id, style: { ...column, gridArea: "1 / 1", visibility: shown ? "visible" : "hidden" }, "aria-hidden": shown ? undefined : "true", "data-testid": `qpm-form-${id}` }, [
                  field("st_id", tr("ST 编号", "ST number"), "", { shown }),
                  field("subject", tr("新主题", "New subject"), "", { shown }),
                ])
              : h(
            "div",
            {
              key: id,
              style: { ...column, gridArea: "1 / 1", visibility: shown ? "visible" : "hidden" },
              "aria-hidden": shown ? undefined : "true",
              "data-testid": `qpm-form-${id}`,
            },
            [
              id === "add_cr"
                ? field("st_id", tr("ST 编号", "ST number"), tr("Service Request / Task 编号，不是 Standard Request ID", "Service Request / Task ID, not a Standard Request ID"), { shown })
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
              ? resultBox(done.value.ok, done.value.ok ? tr("QSC 的回复", "QSC replied") : tr("提交 / 验证结果需检查", "Check submission / verification outcome"), done.value.message)
              : null,
            h("div", { style: actionBar, "data-testid": "qpm-sr-actions" }, [
              checked.value
                ? h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--cancel", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-cancel", onClick: cancel }, tr("取消", "Cancel"))
                : // Before a check nothing is pending: Cancel just closes the window.
                  h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--cancel", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-close", onClick: () => api.closePanel() }, tr("取消", "Cancel")),
              checked.value
                ? h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--confirm", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-confirm", onClick: confirm }, tr("确认提交到 QSC", "Confirm and submit to QSC"))
                : h("button", { type: "button", class: "rename-dialog-btn rename-dialog-btn--confirm", style: btnStyle, disabled: busy.value, "data-testid": "qpm-sr-check", onClick: check }, busy.value ? tr("检查中…", "Checking…") : tr("检查", "Check")),
            ]),
          ]);
      },
    },
  });

  // ---- the Settings dialog ----------------------------------------------------------------
  // Everything here is the host's own settings form, the same one as Settings > Extensions >
  // Configure: the fields (API key, user ID, timeout), saving, and the "Test connection" button
  // (declared in extension.json as an action with "in_settings", handled in Python). The key is
  // write-only: the page never gets it back. The user ID is not a secret, so it is shown.
  // This panel only adds the "key saved?" line and a Cancel button.
  api.panel({
    id: "settings",
    title: { en: "Settings", "zh-CN": "设置", "zh-TW": "設定" },
    component: {
      name: "QpmSettings",
      setup() {
        const SettingsForm = api.components.SettingsForm;
        const keySet = ref(null);
        const error = ref("");

        async function loadStatus() {
          try {
            const status = await api.fetch("status");
            keySet.value = Boolean(status && status.api_key_set);
          } catch (err) {
            error.value = message(err);
          }
        }
        onMounted(loadStatus);

        function onSaved() {
          error.value = "";
          api.toast.success(tr("已保存", "Saved"));
          loadStatus();
        }

        return () =>
          h("div", { style: { ...root, display: "flex", flexDirection: "column", gap: "var(--space-3)" } }, [
            // Cancel closes this dialog; nothing unsaved is kept (the form re-reads when reopened).
            h(SettingsForm, { onSaved, cancellable: true, onCancel: () => api.closePanel() }, {
              default: () => [
                h(
                  "div",
                  {
                    style: { fontWeight: "bold", color: keySet.value ? "var(--success, #2a9d5c)" : "var(--danger, #d33)" },
                    "data-testid": "qpm-key-state",
                  },
                  keySet.value === null
                    ? ""
                    : keySet.value
                      ? tr("✓ 已保存 API key", "✓ API key saved")
                      : tr("还没有保存 API key。不要把 key 发到聊天里；怎么获取见“快速上手”。", "No API key saved yet. Never paste the key into the chat; \"Get started\" shows how to get one."),
                ),
              ],
            }),
            error.value ? h("div", { style: { color: "var(--danger, #d33)" }, role: "alert", "data-testid": "qpm-set-error" }, error.value) : null,
          ]);
      },
    },
  });
}