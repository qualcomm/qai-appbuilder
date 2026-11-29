// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause

// The quick-start panel: how to get and save the QSC API key, what the extension
// can do, and examples to click. A click sends the example as the next chat
// message and closes the dialog. All text is fixed, so nothing here asks the model.
// Route A: the host's Vue instance; no bare imports or template compiler.
export function activate(api) {
  const { h, ref, computed, onMounted } = api.vue;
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
    {
      title: () => tr("修改 QSC（需要你点确认）", "Change QSC (you must confirm)"),
      items: [
        {
          label: () => tr("把 CR 加到一个请求，或创建 Standard Request", "Add CRs to a request, or create a Standard Request"),
          ask: () =>
            tr(
              "我想把 CR 加到一个请求，或创建一个 Standard Request。请先问我需要的信息，只做准备，不要提交。",
              "I want to add CRs to a request or create a Standard Request. Ask me for what you need and only prepare it; do not submit.",
            ),
        },
      ],
    },
  ];

  const box = {
    border: "1px solid var(--el-border-color, #ccc)",
    borderRadius: "8px",
    padding: "12px",
    marginBottom: "12px",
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
  // A link opens in the system browser: the desktop shell sends every non-app http(s)
  // link there (and a browser tab does it by itself), so a plain <a target=_blank> is enough.
  const link = (href, text, style) =>
    h("a", { href, target: "_blank", rel: "noopener noreferrer", style }, text);

  api.panel({
    title: { en: "Get started", "zh-CN": "快速上手", "zh-TW": "快速上手" },
    component: {
      name: "QpmQuickStart",
      setup() {
        const keySet = ref(null); // null = unknown yet
        const key = ref("");
        const saving = ref(false);
        const error = ref("");

        async function refresh() {
          try {
            const status = await api.fetch("status");
            keySet.value = Boolean(status && status.api_key_set);
          } catch (err) {
            keySet.value = null;
            error.value = message(err);
          }
        }
        onMounted(refresh);

        async function save() {
          const value = key.value.trim();
          if (!value || saving.value) return;
          saving.value = true;
          error.value = "";
          try {
            await api.fetch("key", { method: "POST", body: { api_key: value } });
            key.value = ""; // never keep the secret in the page
            keySet.value = true;
            api.toast.success(tr("已保存 API key", "API key saved"));
          } catch (err) {
            error.value = message(err);
            api.toast.error(error.value);
          } finally {
            saving.value = false;
          }
        }

        function ask(item) {
          api.sendPrompt(item.ask());
          if (typeof api.closePanel === "function") api.closePanel();
        }

        const flow = () =>
          h(
            "div",
            { style: { ...box, textAlign: "center", fontWeight: "bold" }, "data-testid": "qpm-flow" },
            [
              tr("1 在 QSC 网站获取 key", "1 Get a key on the QSC site"),
              " → ",
              tr("2 在下面保存", "2 Save it below"),
              " → ",
              tr("3 点一个示例或直接提问", "3 Click an example or just ask"),
            ],
          );

        const step1 = () =>
          h("div", { style: stepBox }, [
            h("div", { style: num }, "1"),
            h("div", [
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
            h("div", { style: { flex: "1 1 auto" } }, [
              h(
                "div",
                { style: { fontWeight: "bold" } },
                keySet.value === true
                  ? tr("保存 API key（已设置，可重新输入替换）", "Save the API key (already set; enter a new one to replace it)")
                  : tr("保存 API key（尚未设置）", "Save the API key (not set yet)"),
              ),
              h("div", { style: { display: "flex", gap: "8px", marginTop: "6px" } }, [
                h("input", {
                  type: "password",
                  autocomplete: "off",
                  value: key.value,
                  placeholder: tr("粘贴 API key", "Paste the API key"),
                  "data-testid": "qpm-key-input",
                  style: { flex: "1 1 auto", minWidth: "0" },
                  onInput: (e) => {
                    key.value = e.target.value;
                  },
                  onKeydown: (e) => {
                    if (e.key === "Enter") save();
                  },
                }),
                h(
                  "button",
                  {
                    type: "button",
                    class: "btn btn-primary btn-sm",
                    disabled: saving.value || key.value.trim() === "",
                    "data-testid": "qpm-key-save",
                    onClick: save,
                  },
                  tr("保存", "Save"),
                ),
              ]),
              h(
                "div",
                { style: muted },
                tr(
                  "加密保存，之后不再显示。不要把 key 发到聊天里。用户 ID 是可选的，在扩展卡片的设置里填。",
                  "Stored encrypted and never shown again. Never paste the key into the chat. The user ID is optional: set it on the extension card's Settings.",
                ),
              ),
              error.value ? h("div", { style: { color: "var(--danger, #d33)" }, role: "alert" }, error.value) : null,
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
                "它不能创建 CR，也不能发布版本。改 QSC 之前只会先准备，要你点输入框下面的“确认提交到 QSC”才会真正提交（5 分钟内有效）。",
                "It cannot create a CR or publish a release. Before changing QSC it only prepares the change; nothing is sent until you click \"Confirm QSC write\" under the chat box (valid for 5 minutes).",
              ),
            ),
          ]);

        return () => h("div", { style: { minWidth: "min(560px, 80vw)" } }, [flow(), step1(), step2(), step3()]);
      },
    },
  });
}
