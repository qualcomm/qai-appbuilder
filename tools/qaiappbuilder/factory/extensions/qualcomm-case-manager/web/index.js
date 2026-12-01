// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause

// Three dialogs: Get started (fixed text, clickable examples), Review & submit (the only way a case is
// created or changed: pick a draft -> Check -> read the summary -> Confirm) and Settings
// (service account). The assistant has no part in Review & submit. Uses the host's Vue via `api.vue`.
export function activate(api) {
  const { h, ref, computed, onMounted } = api.vue;
  const isEnglish = computed(() => String(api.locale || "zh-CN").startsWith("en"));
  const tr = (zh, en) => (isEnglish.value ? en : zh);
  const message = (error) => (error instanceof Error ? error.message : String(error));
  // The server renders its messages in the UI language: send it with every request that can fail.
  const lang = () => String(api.locale || "zh-CN");
  const post = (path, body = {}) => api.fetch(path, { method: "POST", body: { ...body, lang: lang() } });
  const get = (path) => api.fetch(path + (path.includes("?") ? "&" : "?") + "lang=" + encodeURIComponent(lang()));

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
    flex: "0 0 auto", width: "24px", height: "24px", borderRadius: "50%",
    background: "var(--accent, #3a7bd5)", color: "#fff", textAlign: "center",
    lineHeight: "24px", fontWeight: "bold",
  };
  const muted = { opacity: 0.75, fontSize: "0.9em" };
  const root = { minWidth: 0, maxWidth: "100%", overflowWrap: "anywhere" };
  const labelStyle = { fontSize: "var(--text-xs)", color: "var(--text-secondary)", fontWeight: 500 };
  const btnStyle = { flex: "0 0 auto", padding: "var(--space-2) var(--space-4)" };
  const okBtn = "rename-dialog-btn rename-dialog-btn--confirm";
  const cancelBtn = "rename-dialog-btn rename-dialog-btn--cancel";
  const danger = "var(--danger, #d33)";
  const success = "var(--success, #2a9d5c)";

  const examples = [
    {
      label: () => tr("把刚才的问题整理成高通 case 草稿", "Turn the problem we just discussed into a Qualcomm case draft"),
      ask: () => tr(
        "请把刚才的问题整理成高通 case 草稿并保存。已有信息直接使用；项目、分类、优先级这些我在“审阅并提交”里选，不要在对话里逐项问我。",
        "Turn the problem we just discussed into a Qualcomm case draft and save it. Reuse what is known; I will pick project, category and priority in \"Review & submit\", so do not ask me for them one by one in the chat.",
      ),
    },
    {
      label: () => tr("查看一个已有 case", "Look at an existing case"),
      ask: () => tr("我想查看一个已有的高通 case。请先问我 case 编号。", "I want to look at an existing Qualcomm case. Ask me for the case number first."),
    },
    {
      label: () => tr("给已有 case 补充评论或附件", "Add a comment or files to an existing case"),
      ask: () => tr(
        "我想给一个已有的高通 case 补充评论或附件。请先问我 case 编号，再根据我给的内容保存草稿；其余的我在“审阅并提交”里补。",
        "I want to add a comment or files to an existing Qualcomm case. Ask me for the case number, save a draft from what I give you, and I will complete the rest in \"Review & submit\".",
      ),
    },
    {
      label: () => tr("列出我账号可用的项目和问题分类", "List the projects and problem areas my account can use"),
      ask: () => tr("请列出我的账号可用的客户项目和问题分类。", "List the customer projects and problem areas my account can use."),
    },
  ];

  // ---- Get started ----------------------------------------------------------------------
  api.panel({
    id: "guide",
    title: { en: "Get started", "zh-CN": "快速上手", "zh-TW": "快速上手" },
    component: {
      name: "CaseQuickStart",
      setup() {
        const set = ref(null);
        onMounted(async () => {
          try {
            const s = await get("status");
            set.value = Boolean(s && s.credentials_set);
          } catch {
            set.value = null;
          }
        });
        function ask(item) {
          api.sendPrompt(item.ask());
          if (typeof api.closePanel === "function") api.closePanel();
        }
        const flow = () =>
          h("div", { style: { ...box, fontWeight: "bold", lineHeight: 1.6 } }, [
            tr("1 向 TAM 申请服务账号", "1 Get a service account from your TAM"), " → ",
            tr("2 在“设置”里保存", "2 Save it in Settings"), " → ",
            tr("3 描述问题，在“审阅并提交”里确认", "3 Describe the problem, confirm in \"Review & submit\""),
          ]);
        const step1 = () =>
          h("div", { style: stepBox }, [
            h("div", { style: num }, "1"),
            h("div", { style: { flex: "1 1 0", minWidth: 0 } }, [
              h("div", { style: { fontWeight: "bold" } }, tr("申请 Case API 服务账号（只需一次）", "Get a Case API service account (once)")),
              h("div", { style: { margin: "6px 0" } }, tr(
                "需要开通了 QCCASE_API_USER 角色的专用服务账号，请联系你的 Qualcomm TAM。普通的门户登录账号不能用。",
                "You need a dedicated service account with the QCCASE_API_USER role; ask your Qualcomm TAM. A normal portal login does not work.",
              )),
            ]),
          ]);
        const step2 = () =>
          h("div", { style: stepBox }, [
            h("div", { style: num }, "2"),
            h("div", { style: { flex: "1 1 0", minWidth: 0 } }, [
              h("div", { style: { fontWeight: "bold" } }, tr("在“设置”里保存账号", "Save the account in Settings")),
              h("div", { style: { margin: "6px 0" } }, tr(
                "点输入框下面的“设置”，填入用户名和密码并保存，再点“测试连接”。密码加密保存，不会发给模型。",
                "Click \"Settings\" under the chat box, enter the user name and password, save, then click \"Test connection\". The password is stored encrypted and never sent to the model.",
              )),
              h("div", {
                style: { fontWeight: "bold", color: set.value ? success : danger },
                "data-testid": "case-cred-state",
              }, set.value === null ? "" : set.value
                ? tr("✓ 账号已保存", "✓ An account is saved")
                : tr("还没有保存账号，请先去“设置”", "No account saved yet: open \"Settings\"")),
            ]),
          ]);
        const step3 = () =>
          h("div", { style: box }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "6px" } }, tr("3 能做什么（点一项就会发给助手）", "3 What it can do (click one to send it)")),
            ...examples.map((item) =>
              h("button", {
                type: "button", class: "btn btn-ghost btn-sm",
                style: { display: "block", textAlign: "left", width: "100%", marginTop: "4px" },
                "data-testid": "case-example", onClick: () => ask(item),
              }, item.label())),
            h("div", { style: { ...muted, marginTop: "8px" } }, tr(
              "助手只负责写标题和描述并保存草稿，不能提交。项目、分类、优先级、case 类型在“审阅并提交”里用下拉选择；建单、补评论、传附件都要在那里由你检查并确认。它不能关闭 case、改优先级或升级，也不会通知你高通的回复。",
              "The assistant writes the subject and description and saves a draft; it cannot submit. You pick the project, category, priority and case type from dropdowns in \"Review & submit\", and creating a case, adding a comment and uploading files all happen there after you check and confirm. It cannot close a case, change its priority or escalate, and it does not notify you of Qualcomm's replies.",
            )),
          ]);
        return () => h("div", { style: root }, [flow(), step1(), step2(), step3()]);
      },
    },
  });

  // ---- Review & submit ---------------------------------------------------------------------------
  // The list of drafts -> a form (dropdowns for what the account offers) -> Check -> Confirm.
  // The assistant saves what it knows; the user completes the rest here instead of being asked
  // in the chat. Nothing is sent until Confirm.
  const FIELD_LABELS = {
    subject: () => tr("标题", "Subject"),
    description: () => tr("描述", "Description"),
    CustomerProjectId: () => tr("客户项目", "Customer project"),
    ProblemArea1: () => tr("问题分类 1", "Problem area 1"),
    ProblemArea2: () => tr("问题分类 2", "Problem area 2"),
    ProblemArea3: () => tr("问题分类 3", "Problem area 3"),
    priority: () => tr("优先级", "Priority"),
    CaseType: () => tr("Case 类型", "Case type"),
    ContactEmail: () => tr("联系人邮箱", "Contact e-mail"),
    AMSSDMSSBuildID: () => tr("软件 Build ID", "Software build ID"),
    CustomerTrackingNumber: () => tr("客户跟踪号（可选）", "Customer tracking number (optional)"),
    FieldTest: () => "FieldTest",
    TelAFReleaseID: () => "TelAFReleaseID",
    TestCase: () => "TestCase",
    project_type: () => tr("项目类型", "Project type"),
    case_number: () => tr("Case 编号", "Case number"),
    comment_or_attachments: () => tr("评论或附件", "A comment or attachments"),
    contact_email: () => tr("联系人邮箱", "Contact e-mail"),
  };
  const labelOf = (key) => (FIELD_LABELS[key] ? FIELD_LABELS[key]() : key);
  const WIRELESS_PA1 = ["Modem Software", "RF Software"];
  const TELAF_PA2 = ["TelAF", "TelAF (Telematics Application Framework)"];

  api.panel({
    id: "submit",
    title: { en: "Review & submit", "zh-CN": "审阅并提交", "zh-TW": "審閱並提交" },
    component: {
      name: "CaseSubmit",
      setup() {
        const credsSet = ref(null);
        const list = ref([]); // the drafts loaded so far (one page at a time, "show more" appends)
        const listInfo = ref({ total: 0, has_more: false, counts: { all: 0, unsubmitted: 0, submitted: 0 } });
        const filter = ref("all"); // all | unsubmitted | submitted
        const finished = ref(null); // the result of an update that deleted its draft: { ok, message }
        const search = ref("");
        const confirmId = ref(""); // the draft whose delete is waiting for a second click
        const loadingMore = ref(false);
        const PAGE = 10;
        const options = ref(null); // the dropdown choices; null until loaded
        const draft = ref(null); // the draft being edited: { id, mode, fields, ... }
        const dirty = ref(false); // edited since the last save
        const busy = ref(false);
        const error = ref("");
        const saveError = ref("");
        const checked = ref(null);
        const done = ref(null);
        const failedCheck = ref(null);
        // The attachments: what the user picked with the system dialog (or pasted as a path).
        // Each is { path, name, size, purpose, problem }; the files stay where they are.
        const files = ref([]);
        const pasteText = ref(""); // fallback: full paths, one per line
        const pickProblems = ref([]); // files the dialog returned that cannot be added, and why
        // No size limit; only the number of files is capped, and big files get a warning.
        const limits = ref({ available: true, max_files: 10, big_mb: 100 });
        const MB = 1024 * 1024;
        const baseName = (p) => String(p).split(/[\\/]/).pop();
        const sizeText = (n) => (n >= MB ? `${(n / MB).toFixed(n >= 10 * MB ? 0 : 1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} B`);

        const listQuery = (offset, limit) =>
          `drafts?offset=${offset}&limit=${limit}&status=${filter.value}&q=${encodeURIComponent(search.value.trim())}`;
        function applyPage(r, append) {
          const page = (r && r.drafts) || [];
          list.value = append ? [...list.value, ...page] : page;
          listInfo.value = { total: r.total ?? list.value.length, has_more: Boolean(r.has_more), counts: r.counts || listInfo.value.counts };
        }
        // Reload from the top, keeping as many rows as the user had already opened.
        async function refresh() {
          try {
            const s = await get("status");
            credsSet.value = Boolean(s && s.credentials_set);
            applyPage(await get(listQuery(0, Math.max(PAGE, list.value.length))), false);
          } catch (err) {
            error.value = message(err);
          }
        }
        async function showMore() {
          if (loadingMore.value || !listInfo.value.has_more) return;
          loadingMore.value = true;
          try {
            applyPage(await get(listQuery(list.value.length, PAGE)), true);
          } catch (err) {
            error.value = message(err);
          } finally {
            loadingMore.value = false;
          }
        }
        async function setFilter(name) {
          if (filter.value === name) return;
          filter.value = name; confirmId.value = ""; list.value = [];
          await refresh();
        }
        let searchTimer = null;
        function onSearch(value) {
          search.value = value;
          clearTimeout(searchTimer);
          searchTimer = setTimeout(() => { list.value = []; refresh(); }, 300);
        }
        async function deleteFromList(id) {
          if (busy.value) return;
          if (confirmId.value !== id) { confirmId.value = id; return; } // the second click deletes
          busy.value = true; confirmId.value = "";
          try {
            const r = await post("drafts/delete", { id });
            if (!r.ok) error.value = r.message;
            await refresh();
          } catch (err) {
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }
        // Fill a NEW draft with everything in the open one. Nothing is stored: the copy has no id and
        // no status until the user presses Save draft (and is simply dropped by Back or Delete).
        async function useAsTemplate() {
          if (busy.value || !draft.value) return;
          await discard();
          resetMessages();
          const source = draft.value;
          const copy = JSON.parse(JSON.stringify({
            mode: source.mode, label: source.label || "", project_type: source.project_type || "",
            require_test_case: Boolean(source.require_test_case), fields: source.fields || {},
            case_number: source.case_number || "", comment: source.comment || "", contact_email: source.contact_email || "",
            missing: source.missing || [],
          }));
          const attachments = files.value.map((f) => ({ path: f.path, size: f.size || 0, purpose: f.purpose || "" }));
          adopt({ ...copy, id: "", status: "unsubmitted", submitted_case: "", attachments });
          dirty.value = true; // not saved yet
          api.toast.success(tr("已把内容填入新草稿，点“保存草稿”后才会保存", "The content was copied into a new draft; it is saved only when you click Save draft"));
        }
        const timeText = (seconds) => {
          if (!seconds) return "";
          const d = new Date(seconds * 1000);
          return Number.isNaN(d.getTime()) ? "" : d.toLocaleString(isEnglish.value ? "en-GB" : "zh-CN", { hour12: false });
        };
        async function loadOptions(force = false) {
          try {
            options.value = await get("options" + (force ? "?refresh=1" : ""));
          } catch (err) {
            error.value = message(err);
          }
        }
        async function loadLimits() {
          try {
            limits.value = { ...limits.value, ...(await get("attachments/limits")) };
          } catch { /* the defaults stand; the server enforces the real limits anyway */ }
        }
        onMounted(async () => {
          await refresh();
          loadOptions();
          loadLimits();
        });

        async function discard() {
          const token = checked.value && checked.value.token;
          checked.value = null;
          if (token) {
            try { await post("write/cancel", { token }); } catch { /* expires */ }
          }
        }
        function resetMessages() {
          done.value = null; error.value = ""; saveError.value = ""; failedCheck.value = null; finished.value = null;
        }
        function adopt(d) {
          draft.value = {
            ...d,
            fields: { ...(d.fields || {}) },
            attachments: d.attachments || [],
            project_type: d.project_type || "",
            missing: d.missing || [],
          };
          files.value = (d.attachments || []).map((a) => ({
            path: a.path, name: baseName(a.path), size: a.size || 0, purpose: a.purpose || "", problem: "",
          }));
          pasteText.value = "";
          pickProblems.value = [];
          dirty.value = false;
        }
        async function open(id) {
          if (busy.value) return;
          await discard();
          resetMessages();
          try {
            adopt(await get("drafts/" + id));
          } catch (err) {
            error.value = message(err);
          }
        }
        function newDraft(mode) {
          resetMessages();
          adopt({ mode, fields: {}, attachments: [], project_type: "", case_number: "", comment: "", contact_email: "" });
          dirty.value = true;
        }
        async function back() {
          if (busy.value) return;
          await discard();
          draft.value = null; dirty.value = false; resetMessages();
          refresh();
        }
        function edited() {
          dirty.value = true;
          done.value = null; failedCheck.value = null; saveError.value = "";
          if (checked.value) discard(); // an edit withdraws the earlier check
        }

        function payload() {
          const d = draft.value;
          const attachments = files.value.map((f) => ({ path: f.path, purpose: f.purpose || "" }));
          const label = d.label || "";
          return d.mode === "new"
            ? { id: d.id || "", label, mode: "new", project_type: d.project_type, require_test_case: Boolean(d.require_test_case), fields: d.fields, attachments }
            : { id: d.id || "", label, mode: "existing", case_number: d.case_number, comment: d.comment, contact_email: d.contact_email, attachments };
        }
        // Returns true when the draft is stored; the server rejects only wrong values, not gaps.
        async function save() {
          saveError.value = "";
          const r = await post("drafts/save", payload());
          if (!r.ok) {
            saveError.value = r.message;
            return false;
          }
          adopt(r.draft);
          return true;
        }
        async function saveClick() {
          if (busy.value) return;
          busy.value = true;
          try {
            if (await save()) api.toast.success(tr("草稿已保存", "Draft saved"));
          } catch (err) {
            saveError.value = message(err);
          } finally {
            busy.value = false;
          }
        }
        async function removeDraft() {
          if (busy.value || !draft.value) return;
          busy.value = true;
          try {
            if (draft.value.id) await post("drafts/delete", { id: draft.value.id });
            draft.value = null; dirty.value = false; resetMessages();
            await refresh();
          } catch (err) {
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }
        async function check() {
          if (busy.value || !draft.value) return;
          busy.value = true; resetMessages();
          await discard();
          try {
            if (!(await save())) return;
            const r = await post("write/prepare", { draft_id: draft.value.id });
            if (r.ready) checked.value = r;
            else failedCheck.value = r;
          } catch (err) {
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }
        async function confirm() {
          const current = checked.value;
          if (!current || busy.value) return;
          busy.value = true; error.value = "";
          try {
            const r = await post("write/confirm", { token: current.token });
            checked.value = null; // a token runs once, whatever the outcome
            if (r.draft_deleted) {
              // An update to an existing case is not kept as a draft: it is gone, show only the result.
              draft.value = null; dirty.value = false; files.value = [];
              finished.value = { ok: true, message: r.message };
              api.toast.success(tr("已更新 case", "Case updated"));
              await refresh();
              return;
            }
            done.value = { ok: Boolean(r.ok), message: r.message };
            if (draft.value.mode === "new") { // the draft is submitted exactly when a case number came back
              draft.value = { ...draft.value, status: r.case_number ? "submitted" : "unsubmitted", submitted_case: r.case_number || "" };
            }
            if (r.ok) api.toast.success(tr("已提交", "Submitted"));
            else api.toast.error(r.case_number ? tr("case 已创建，但有附件没上传", "Case created, but an attachment failed") : tr("没有提交成功", "Not submitted"));
          } catch (err) {
            checked.value = null;
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }

        // ---- ask the assistant for a draft when there is none -----------------------------
        function askForDraft() {
          api.sendPrompt(tr(
            "请帮我整理一份高通 case 草稿。已有的信息直接使用，整理好后保存为草稿；不要在对话里逐项问我，缺少的项我在“审阅并提交”里填写。",
            "Help me prepare a Qualcomm case draft. Reuse what is already known and save it as a draft. Do not ask me field by field in the chat; I will fill in what is missing in \"Review & submit\".",
          ));
          if (typeof api.closePanel === "function") api.closePanel();
        }

        // ---- small view helpers ------------------------------------------------------------
        const pre = (text) => h("pre", { style: { whiteSpace: "pre-wrap", margin: 0, font: "inherit" } }, text);
        const resultBox = (ok, title, text, id) =>
          h("div", { role: ok ? "status" : "alert", "data-testid": id,
            style: { ...box, marginBottom: 0, borderColor: ok ? success : danger } }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "4px" } }, title), pre(text),
          ]);
        const btn = (cls, text, onClick, testid, disabled) =>
          h("button", { type: "button", class: cls, style: btnStyle, disabled: Boolean(disabled) || busy.value, "data-testid": testid, onClick }, text);
        const actionBar = {
          position: "sticky", bottom: "calc(-1 * var(--space-4))", zIndex: 1, display: "flex",
          flexWrap: "wrap", gap: "var(--space-2)", justifyContent: "flex-end",
          margin: "0 calc(-1 * var(--space-4))", padding: "var(--space-3) var(--space-4)",
          background: "var(--bg-secondary)", borderTop: "1px solid var(--border)",
        };
        const col = { display: "flex", flexDirection: "column", gap: "var(--space-1)", minWidth: 0 };
        const needMark = (key) => (draft.value.missing || []).includes(key) && !(draft.value.fields || {})[key];
        const lab = (key, required = true) =>
          h("span", { style: { ...labelStyle, color: needMark(key) ? danger : labelStyle.color } },
            labelOf(key) + (required ? " *" : ""));

        const textField = (key, { multiline = false, required = true, placeholder = "", ph } = {}) =>
          h("label", { style: col }, [
            lab(key, required),
            h(multiline ? "textarea" : "input", {
              value: draft.value.fields[key] || "",
              rows: multiline ? 8 : undefined,
              placeholder: ph || placeholder,
              class: "config-input",
              disabled: busy.value,
              "data-testid": `case-f-${key}`,
              style: multiline ? { resize: "vertical" } : undefined,
              onInput: (e) => { draft.value.fields[key] = e.target.value; edited(); },
            }),
          ]);

        // A dropdown. Choices: [{ value, label }]. A value the list does not know (an old or a
        // typed one) stays selectable, so loading a draft never silently changes it.
        const selectField = (label, current, choices, onChange, testid, { required = true, empty = null, disabled = false } = {}) => {
          const known = choices.some((c) => c.value === current);
          const all = known || !current ? choices : [{ value: current, label: current }, ...choices];
          return h("label", { style: col }, [
            h("span", { style: { ...labelStyle, color: required && !current ? danger : labelStyle.color } }, label + (required ? " *" : "")),
            h("select", {
              class: "config-input", value: current || "", disabled: busy.value || disabled, "data-testid": testid,
              onChange: (e) => { onChange(e.target.value); edited(); },
            }, [
              h("option", { value: "" }, empty || tr("请选择…", "Choose…")),
              ...all.map((c) => h("option", { value: c.value, selected: c.value === current }, c.label)),
            ]),
          ]);
        };

        const problemAreas = () => (options.value && options.value.problem_areas) || {};
        const pa2Choices = () => Object.keys(problemAreas()[draft.value.fields.ProblemArea1] || {}).sort();
        const pa3Choices = () => ((problemAreas()[draft.value.fields.ProblemArea1] || {})[draft.value.fields.ProblemArea2] || []).slice().sort();
        const asChoices = (items) => items.map((v) => ({ value: v, label: v }));

        function setPa(level, value) {
          const f = draft.value.fields;
          f[`ProblemArea${level}`] = value;
          // a changed level clears the levels below it: a combination must come from one row
          for (let i = level + 1; i <= 3; i += 1) delete f[`ProblemArea${i}`];
        }

        const unloaded = () => options.value && options.value.loaded === false;
        const optionsNote = () => {
          if (!options.value) return h("div", { style: muted }, tr("正在读取你账号可用的项目和分类…", "Loading the projects and categories of your account…"));
          if (!unloaded()) return null;
          return h("div", { role: "alert", "data-testid": "case-options-failed", style: { ...box, marginBottom: 0, borderColor: danger } }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "4px" } }, tr("没能读取项目和分类的列表，下面的项目和分类暂时无法选择", "The project and category lists could not be loaded, so those fields cannot be chosen yet")),
            options.value.message ? pre(options.value.message) : null,
            h("div", { style: { marginTop: "6px" } }, [
              h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: busy.value, "data-testid": "case-options-retry", onClick: () => loadOptions(true) }, tr("重试", "Retry")),
            ]),
          ]);
        };

        const projectChoices = () => ((options.value && options.value.projects) || []).map((p) => ({ value: p.id, label: p.name ? `${p.name} (${p.id})` : p.id }));
        const fixed = (key) => asChoices((options.value && options.value[key]) || []);

        const newForm = () => {
          const f = draft.value.fields;
          const wireless = draft.value.project_type === "wireless-device";
          const needsFieldTest = wireless && WIRELESS_PA1.includes(f.ProblemArea1);
          const needsTelAF = wireless && TELAF_PA2.includes(f.ProblemArea2);
          return [
            textField("subject"),
            textField("description", { multiline: true }),
            selectField(labelOf("CustomerProjectId"), f.CustomerProjectId, projectChoices(), (v) => { f.CustomerProjectId = v; }, "case-f-CustomerProjectId", { disabled: unloaded() }),
            selectField(labelOf("project_type"), draft.value.project_type, (fixedTypes()), (v) => { draft.value.project_type = v; }, "case-f-project_type"),
            h("div", { style: { ...muted, marginTop: "-4px" } }, tr("无线设备（Wireless Device）项目选“wireless-device”，其它选“other”。", "Choose \"wireless-device\" for a Wireless Device project, otherwise \"other\".")),
            selectField(labelOf("ProblemArea1"), f.ProblemArea1, asChoices(Object.keys(problemAreas()).sort()), (v) => setPa(1, v), "case-f-ProblemArea1", { disabled: unloaded() }),
            selectField(labelOf("ProblemArea2"), f.ProblemArea2, asChoices(pa2Choices()), (v) => setPa(2, v), "case-f-ProblemArea2", { disabled: !f.ProblemArea1 }),
            selectField(labelOf("ProblemArea3"), f.ProblemArea3, asChoices(pa3Choices()), (v) => setPa(3, v), "case-f-ProblemArea3", { disabled: !f.ProblemArea2 }),
            needsFieldTest ? textField("FieldTest", { ph: tr("例如 No / Yes（按你的情况填写）", "As it applies to you, e.g. No / Yes") }) : null,
            needsTelAF ? textField("TelAFReleaseID") : null,
            h("label", { style: { ...col, flexDirection: "row", alignItems: "center", gap: "var(--space-2)" } }, [
              h("input", { type: "checkbox", checked: Boolean(draft.value.require_test_case), disabled: busy.value, "data-testid": "case-f-require_test_case",
                onChange: (e) => { draft.value.require_test_case = e.target.checked; edited(); } }),
              h("span", { style: labelStyle }, tr("这个分类要求填写 TestCase（门户或 TAM 告知时再勾选）", "This category requires a TestCase (tick only if the portal or your TAM says so)")),
            ]),
            draft.value.require_test_case ? textField("TestCase") : null,
            selectField(labelOf("priority"), f.priority, fixed("priorities"), (v) => { f.priority = v; }, "case-f-priority"),
            selectField(labelOf("CaseType"), f.CaseType, fixed("case_types"), (v) => { f.CaseType = v; }, "case-f-CaseType"),
            textField("ContactEmail", { ph: "name@company.com" }),
            textField("AMSSDMSSBuildID", { ph: tr("你使用的 Qualcomm 软件 Build ID，最多 75 个字符", "The Qualcomm software build ID you use, at most 75 characters") }),
            textField("CustomerTrackingNumber", { required: false }),
          ];
        };
        const fixedTypes = () => (((options.value && options.value.project_types) || ["other", "wireless-device"]).map((v) => ({ value: v, label: v })));

        const existingForm = () => [
          h("label", { style: col }, [
            h("span", { style: { ...labelStyle, color: !draft.value.case_number ? danger : labelStyle.color } }, labelOf("case_number") + " *"),
            h("input", { value: draft.value.case_number || "", class: "config-input", disabled: busy.value, placeholder: tr("保留前导零，例如 03668327", "Keep leading zeros, e.g. 03668327"), "data-testid": "case-f-case_number",
              onInput: (e) => { draft.value.case_number = e.target.value.trim(); edited(); } }),
          ]),
          h("label", { style: col }, [
            h("span", { style: labelStyle }, tr("评论（最多 4000 个字符，可留空）", "Comment (at most 4000 characters, may be empty)")),
            h("textarea", { value: draft.value.comment || "", rows: 8, class: "config-input", disabled: busy.value, style: { resize: "vertical" }, "data-testid": "case-f-comment",
              onInput: (e) => { draft.value.comment = e.target.value; edited(); } }),
          ]),
          h("label", { style: col }, [
            h("span", { style: { ...labelStyle, color: draft.value.comment && !draft.value.contact_email ? danger : labelStyle.color } },
              tr("联系人邮箱（有评论时必填）", "Contact e-mail (needed with a comment)")),
            h("input", { value: draft.value.contact_email || "", class: "config-input", disabled: busy.value, placeholder: "name@company.com", "data-testid": "case-f-contact_email",
              onInput: (e) => { draft.value.contact_email = e.target.value.trim(); edited(); } }),
          ]),
        ];

        // ---- attachments -------------------------------------------------------------------
        const hasFile = (path) => files.value.some((f) => f.path.toLowerCase() === path.toLowerCase());
        const totalBytes = () => files.value.reduce((n, f) => n + (f.size || 0), 0);
        const tooMany = ref(0); // how many files were left out because of the cap, for the last pick
        function addFile(f) {
          if (hasFile(f.path)) return;
          if (files.value.length >= limits.value.max_files) { tooMany.value += 1; return; }
          files.value.push({ path: f.path, name: f.name || baseName(f.path), size: f.size || 0, purpose: "", problem: "" });
        }
        function removeFile(path) {
          files.value = files.value.filter((f) => f.path !== path);
          edited();
        }
        // The system dialog opens on this computer; only the path and size come back. An empty file is
        // listed with the reason instead of being added. There is no size limit.
        async function chooseFiles() {
          if (busy.value) return;
          busy.value = true; pickProblems.value = []; tooMany.value = 0;
          try {
            const r = await post("attachments/pick");
            limits.value = { ...limits.value, available: r.available !== false, max_files: r.max_files ?? limits.value.max_files, big_mb: r.big_mb ?? limits.value.big_mb };
            if (!r.ok && r.message) pickProblems.value = [{ name: "", problem: r.message }];
            for (const f of r.files || []) {
              if (f.problem) pickProblems.value.push({ name: f.name, problem: f.problem });
              else addFile(f);
            }
            if ((r.files || []).some((f) => !f.problem)) edited();
          } catch (err) {
            pickProblems.value = [{ name: "", problem: message(err) }];
          } finally {
            busy.value = false;
          }
        }
        // Fallback when the dialog cannot be used: paste full paths. The server looks the files up
        // and reports a path that does not exist when the draft is saved.
        function addPasted() {
          const paths = pasteText.value.split(/\r?\n/).map((s) => s.trim().replace(/^"|"$/g, "")).filter(Boolean);
          tooMany.value = 0;
          for (const p of paths) addFile({ path: p, name: baseName(p), size: 0 });
          pasteText.value = "";
          if (paths.length) edited();
        }
        const attachmentsBox = () => {
          const total = totalBytes();
          return h("div", { style: col, "data-testid": "case-attachments" }, [
            h("span", { style: labelStyle }, tr("附件（可留空）", "Attachments (optional)")),
            h("div", { style: { display: "flex", flexWrap: "wrap", gap: "var(--space-2)", alignItems: "center" } }, [
              h("button", { type: "button", class: okBtn, style: btnStyle, disabled: busy.value || !limits.value.available, "data-testid": "case-pick-files", onClick: chooseFiles },
                tr("选择文件…", "Choose files…")),
              h("span", { style: muted }, tr(
                `最多 ${limits.value.max_files} 个文件，大小不限。文件不会被复制，确认后直接从原位置上传。`,
                `Up to ${limits.value.max_files} files, any size. Files are not copied; they are uploaded from where they are once you confirm.`)),
            ]),
            ...files.value.map((f) =>
              h("div", { key: f.path, "data-testid": "case-file", style: { display: "flex", gap: "var(--space-2)", alignItems: "center", ...{ borderBottom: "1px solid var(--border)", paddingBottom: "4px" } } }, [
                h("div", { style: { flex: "1 1 0", minWidth: 0 } }, [
                  h("div", { style: { fontWeight: "bold" } }, f.name),
                  h("div", { style: muted, title: f.path }, `${f.path}${f.size ? "  ·  " + sizeText(f.size) : ""}`),
                  f.size >= limits.value.big_mb * MB
                    ? h("div", { style: { color: danger, fontSize: "0.9em" }, "data-testid": "case-file-big" }, tr("文件较大，上传可能需要较长时间，请保持网络畅通。", "This file is large; uploading may take a while. Keep the network connection up."))
                    : null,
                ]),
                h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: busy.value, "data-testid": "case-file-remove", onClick: () => removeFile(f.path) }, tr("移除", "Remove")),
              ])),
            files.value.length
              ? h("div", { style: muted, "data-testid": "case-files-total" },
                  tr(`共 ${files.value.length} 个文件，${total ? sizeText(total) : "大小待确认"}`, `${files.value.length} file(s), ${total ? sizeText(total) : "size to be confirmed"}`))
              : null,
            tooMany.value
              ? h("div", { role: "alert", style: { color: danger }, "data-testid": "case-too-many" },
                  tr(`最多只能添加 ${limits.value.max_files} 个文件，有 ${tooMany.value} 个没有添加。可以先移除一些，或压缩成一个文件。`,
                     `At most ${limits.value.max_files} files can be attached; ${tooMany.value} were not added. Remove some first, or compress them into one file.`))
              : null,
            ...pickProblems.value.map((p) =>
              h("div", { role: "alert", style: { color: danger }, "data-testid": "case-pick-problem" }, (p.name ? p.name + "：" : "") + p.problem)),
            h("details", { open: !limits.value.available, "data-testid": "case-paste" }, [
              h("summary", { style: muted }, tr("选择文件窗口用不了时，可以粘贴文件的完整路径", "If the file dialog does not work, paste full file paths")),
              h("textarea", { value: pasteText.value, rows: 2, class: "config-input", disabled: busy.value, style: { resize: "vertical", width: "100%" },
                placeholder: "C:\\work\\issue\\logs.zip", "data-testid": "case-f-attachments",
                onInput: (e) => { pasteText.value = e.target.value; } }),
              h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: busy.value || !pasteText.value.trim(), "data-testid": "case-paste-add", onClick: addPasted }, tr("添加", "Add")),
            ]),
            h("span", { style: muted }, tr("上传前请去掉密码、令牌和无关的个人信息。只会上传这里列出的文件。", "Remove passwords, tokens and unrelated personal data first. Only the files listed here are uploaded.")),
          ]);
        };

        const gapsNote = () => {
          const gaps = (draft.value.missing || []).filter((k) => !dirty.value || true);
          if (!gaps.length || checked.value || done.value) return null;
          return h("div", { style: { ...muted, color: danger }, "data-testid": "case-gaps" },
            tr("还缺少：", "Still missing: ") + gaps.map(labelOf).join(tr("、", ", ")));
        };

        const statusText = (status) => (status === "submitted" ? tr("已提交", "Submitted") : tr("未提交", "Not submitted"));
        const statusColor = (status) => (status === "submitted" ? success : "inherit");
        // A draft that became a case (a case number came back) cannot be sent again, so its form is
        // read only and the one way on is the template. Any other outcome leaves the draft editable.
        const isSent = () => Boolean(draft.value && draft.value.id && draft.value.status === "submitted");
        const sentNote = () => {
          const s = draft.value.status;
          if (!isSent()) return null;
          const number = draft.value.submitted_case ? ` ${draft.value.submitted_case}` : "";
          return h("div", { role: "status", "data-testid": "case-sent-note", style: { ...box, marginBottom: 0, borderColor: statusColor(s) } }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "4px" } },
              tr(`这份草稿已提交（case${number}）`, `This draft was submitted (case${number})`)),
            h("div", tr(
              "这份草稿不能再修改或提交，以免重复建 case。要建新的 case，点“以此为模板新建”：这份草稿的所有内容会填入一份新草稿，改好后点“保存草稿”才会保存。",
              "This draft can no longer be edited or sent, so a case is not created twice. To open a new case click \"New from this template\": everything in this draft is copied into a new draft, which is saved only when you click Save draft.")),
          ]);
        };
        const nameField = () =>
          h("label", { style: col }, [
            h("span", { style: labelStyle }, tr("草稿名称（可留空，用来在列表里认出它，也可以当模板名）", "Draft name (optional; identifies it in the list, or names a template)")),
            h("input", { value: draft.value.label || "", maxlength: 60, class: "config-input", disabled: busy.value, "data-testid": "case-f-label",
              placeholder: tr("例如：Modem 问题模板", "e.g. Modem issue template"),
              onInput: (e) => { draft.value.label = e.target.value; edited(); } }),
          ]);

        // Which kind of draft this is, so a leftover update is not mistaken for a new case.
        const kindNote = () =>
          h("div", { "data-testid": "case-kind-note", style: { ...box, marginBottom: 0, fontWeight: "bold" } }, draft.value.mode === "existing"
            ? tr(`更新已有 case${draft.value.case_number ? " " + draft.value.case_number : ""}（只在失败时保留，成功后会自动删除）`, `Update of existing case${draft.value.case_number ? " " + draft.value.case_number : ""} (kept only when it fails; deleted automatically once it succeeds)`)
            : tr("新建 case", "New case"));
        const formView = () => [
          kindNote(),
          sentNote(),
          // a <fieldset disabled> switches off every control inside it, so a sent draft is read only
          h("fieldset", { disabled: isSent(), "data-testid": "case-form",
            style: { border: 0, margin: 0, padding: 0, minWidth: 0, display: "flex", flexDirection: "column", gap: "var(--space-3)" } }, [
            nameField(),
            h("div", { style: muted }, draft.value.mode === "new"
              ? tr("带 * 的是必填项。点“检查”时会先保存，再向高通核对项目、分类和联系人，确认前不会发送。", "Fields marked * are required. Check saves the draft, then verifies project, category and contact with Qualcomm; nothing is sent before you confirm.")
              : tr("补充已有 case：评论和附件至少填一项。", "Adding to an existing case: fill in a comment, attachments, or both.")),
            optionsNote(),
            ...(draft.value.mode === "new" ? newForm() : existingForm()),
            attachmentsBox(),
          ]),
          gapsNote(),
          saveError.value ? resultBox(false, tr("无法保存", "Could not save"), saveError.value, "case-save-error") : null,
          failedCheck.value
            ? resultBox(false, tr("检查未通过", "Check failed"),
                failedCheck.value.message + (failedCheck.value.uncertain ? "\n" + tr("结果可能未知，请先核对。", "The outcome may be unknown: check first.") : ""),
                "case-check-failed")
            : null,
          checked.value
            ? h("div", { style: { ...box, marginBottom: 0 }, "data-testid": "case-summary" }, [
                h("div", { style: { fontWeight: "bold", marginBottom: "4px" } }, checked.value.operation),
                pre(checked.value.summary),
                h("div", { style: { ...muted, marginTop: "8px" } }, tr(
                  "这会在高通 Case 系统里创建或修改数据，无法自动撤销。确认前什么都没有发出；检查结果 5 分钟内有效。",
                  "This creates or changes data in the Qualcomm Case system and cannot be undone automatically. Nothing has been sent yet; the check is valid for 5 minutes.")),
              ])
            : null,
          done.value
            ? resultBox(done.value.ok, done.value.ok ? tr("提交结果", "Result") : tr("没有完全成功", "Not fully successful"), done.value.message, "case-result")
            : null,
          h("div", { style: actionBar, "data-testid": "case-actions" }, [
            btn(cancelBtn, tr("返回列表", "Back"), back, "case-back"),
            btn(cancelBtn, tr("删除草稿", "Delete draft"), removeDraft, "case-delete", checked.value),
            // A sent draft: delete or start a new one from it. Anything else: save (and check) it.
            ...(isSent()
              ? [btn(okBtn, tr("以此为模板新建", "New from this template"), useAsTemplate, "case-template")]
              : [
                  btn(cancelBtn, dirty.value ? tr("保存草稿", "Save draft") : tr("已保存", "Saved"), saveClick, "case-save", !dirty.value || checked.value),
                  checked.value ? btn(cancelBtn, tr("取消", "Cancel"), discard, "case-cancel") : null,
                  checked.value
                    ? btn(okBtn, tr("确认提交", "Confirm and submit"), confirm, "case-confirm")
                    : btn(okBtn, busy.value ? tr("检查中…", "Checking…") : tr("检查", "Check"), check, "case-check", Boolean(done.value) || credsSet.value === false),
                ]),
          ]),
        ];

        // ---- the list --------------------------------------------------------------------------
        const emptyView = () =>
          h("div", { "data-testid": "case-no-drafts" }, [
            h("div", { style: { ...box, fontWeight: "bold", lineHeight: 1.6 } }, tr(
              "助手整理好的草稿会出现在这里。项目、分类、优先级这些固定选项，你在表单里用下拉选择，不用在对话里回答。",
              "Drafts the assistant prepared appear here. Project, category and priority are dropdowns in the form; you do not answer them in the chat.")),
            h("div", { style: box }, [
              h("div", { style: { fontWeight: "bold", marginBottom: "6px" } }, tr("开始的两种方式", "Two ways to start")),
              h("ol", { style: { margin: "6px 0", paddingLeft: "20px", lineHeight: 1.7 } }, [
                h("li", tr("点“让助手帮我整理草稿”：助手根据对话里已有的内容写好标题和描述并保存，不会逐项提问。", "Click \"Ask the assistant to prepare a draft\": it writes the subject and description from what is already in the conversation and saves them, without asking field by field.")),
                h("li", tr("或点“新建 case 草稿”，自己直接填写表单。", "Or click \"New case draft\" and fill in the form yourself.")),
              ]),
            ]),
          ]);

        const FILTERS = [
          ["all", () => tr("全部", "All")],
          ["unsubmitted", () => tr("未提交", "Not submitted")],
          ["submitted", () => tr("已提交", "Submitted")],
        ];
        const filterBar = () =>
          h("div", { style: { display: "flex", flexWrap: "wrap", gap: "var(--space-2)", alignItems: "center" }, "data-testid": "case-filters" }, [
            ...FILTERS.map(([key, name]) =>
              h("button", { type: "button", class: filter.value === key ? okBtn : cancelBtn, style: { ...btnStyle, padding: "var(--space-1) var(--space-3)" },
                "data-testid": `case-filter-${key}`, onClick: () => setFilter(key) }, `${name()} ${listInfo.value.counts[key] ?? 0}`)),
            h("input", { value: search.value, class: "config-input", "data-testid": "case-search", style: { flex: "1 1 140px", minWidth: 0 },
              placeholder: tr("搜索名称、标题或 case 编号", "Search name, subject or case number"),
              onInput: (e) => onSearch(e.target.value) }),
          ]);
        const draftRow = (d) => {
          const update = d.mode === "existing";
          const name = d.label || d.title || tr("（还没有标题）", "(no subject yet)");
          const asking = confirmId.value === d.id;
          return h("div", { key: d.id, "data-testid": "case-draft-row", style: { ...box, marginBottom: 0, display: "flex", gap: "var(--space-2)", alignItems: "center" } }, [
            h("button", { type: "button", class: "btn btn-ghost btn-sm", "data-testid": "case-draft", style: { flex: "1 1 0", minWidth: 0, textAlign: "left" }, onClick: () => open(d.id) }, [
              h("div", { style: { fontWeight: "bold" } }, name),
              h("div", { style: { ...muted, display: "flex", flexWrap: "wrap", gap: "0 var(--space-3)" } }, [
                // the kind of draft: a new case, or an update of an existing one (a leftover of a failed update)
                h("span", { "data-testid": "case-draft-kind", style: { fontWeight: "bold", opacity: 1 } },
                  update ? tr(`更新 case${d.target_case ? " " + d.target_case : ""}`, `Update case${d.target_case ? " " + d.target_case : ""}`) : tr("新建 case", "New case")),
                // only a new case can be "submitted"; an update draft that is still here has not gone through
                update ? null : h("span", { "data-testid": "case-draft-status", style: { color: statusColor(d.status), fontWeight: "bold", opacity: 1 } },
                  statusText(d.status) + (d.case ? ` (${d.case})` : "")),
                h("span", { "data-testid": "case-draft-time" }, timeText(d.updated_at)),
              ]),
            ]),
            h("button", { type: "button", class: asking ? okBtn : cancelBtn, style: { ...btnStyle, color: asking ? undefined : danger, padding: "var(--space-1) var(--space-2)", flex: "0 0 auto" }, disabled: busy.value,
              "data-testid": "case-draft-delete", title: asking ? tr("再点一次删除", "Click again to delete") : tr("删除", "Delete"),
              "aria-label": tr("删除草稿", "Delete draft"), onClick: () => deleteFromList(d.id) }, asking ? "✓" : "🗑"),
          ]);
        };
        const hasAnyDraft = () => listInfo.value.counts.all > 0;
        const listView = () => [
          finished.value
            ? resultBox(true, tr("case 已更新，这份草稿不再保留", "Case updated; this draft is not kept"), finished.value.message, "case-finished")
            : null,
          !hasAnyDraft() && credsSet.value !== null && !error.value ? emptyView() : null,
          hasAnyDraft()
            ? h("div", { style: { display: "flex", flexDirection: "column", gap: "var(--space-2)" } }, [
                h("div", { style: muted }, tr("点开一份草稿，补全并检查。确认前不会发送任何内容。已提交的草稿可以“以此为模板新建”，把常用的内容直接带到新草稿。", "Open a draft to complete and check it. Nothing is sent before you confirm. A submitted draft can be used as a template (\"New from this template\") to carry its content into a new draft.")),
                filterBar(),
                ...list.value.map(draftRow),
                list.value.length === 0 ? h("div", { style: muted, "data-testid": "case-no-match" }, tr("没有符合条件的草稿。", "No draft matches.")) : null,
                h("div", { style: { ...muted, display: "flex", gap: "var(--space-3)", alignItems: "center", justifyContent: "center" }, "data-testid": "case-paging" }, [
                  h("span", tr(`已显示 ${list.value.length} / ${listInfo.value.total}`, `Showing ${list.value.length} of ${listInfo.value.total}`)),
                  listInfo.value.has_more
                    ? h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: loadingMore.value, "data-testid": "case-more", onClick: showMore },
                        loadingMore.value ? tr("加载中…", "Loading…") : tr("显示更多", "Show more"))
                    : null,
                ]),
              ])
            : null,
          h("div", { style: { display: "flex", flexWrap: "wrap", gap: "var(--space-2)", justifyContent: "flex-end" } }, [
            btn(cancelBtn, tr("补充已有 case", "Add to an existing case"), () => newDraft("existing"), "case-new-existing"),
            btn(cancelBtn, tr("新建 case 草稿", "New case draft"), () => newDraft("new"), "case-new"),
            h("button", { type: "button", class: okBtn, style: btnStyle, "data-testid": "case-ask-draft", disabled: credsSet.value === false || busy.value, onClick: askForDraft },
              tr("让助手帮我整理草稿", "Ask the assistant to prepare a draft")),
          ]),
        ];

        return () =>
          h("div", { style: { ...root, display: "flex", flexDirection: "column", gap: "var(--space-3)" } }, [
            credsSet.value === false
              ? h("div", { role: "alert", "data-testid": "case-nocreds",
                  style: { ...box, marginBottom: 0, borderColor: danger, fontWeight: "bold", color: danger } }, [
                  h("div", tr("还没有配置高通 Case 账号，现在无法检查或提交。", "No Qualcomm Case account is configured, so nothing can be checked or submitted yet.")),
                  h("div", { style: { fontWeight: "normal", color: "inherit", marginTop: "4px" } }, tr(
                    "请点输入框下面的“设置”，填入用户名和密码并保存（账号需向 Qualcomm TAM 申请，带 QCCASE_API_USER 角色）。",
                    "Click \"Settings\" under the chat box and save the user name and password (the account comes from your Qualcomm TAM and needs the QCCASE_API_USER role).")),
                ])
              : null,
            error.value ? h("div", { role: "alert", style: { color: danger }, "data-testid": "case-error" }, error.value) : null,
            ...(draft.value ? formView() : listView()),
          ]);
      },
    },
  });

  // ---- Settings -------------------------------------------------------------------------
  api.panel({
    id: "settings",
    title: { en: "Settings", "zh-CN": "设置", "zh-TW": "設定" },
    component: {
      name: "CaseSettings",
      setup() {
        const set = ref(null);
        const user = ref("");
        const savedUser = ref("");
        const pass = ref("");
        const busy = ref(false);
        const error = ref("");
        const test = ref(null);
        // request timeout in seconds: the same value as the extension's card in Settings > Extensions
        const timeout = ref("60");
        const savedTimeout = ref("60");

        onMounted(async () => {
          try {
            const s = await get("status");
            set.value = Boolean(s && s.credentials_set);
            savedUser.value = String((s && s.username) || "");
            user.value = savedUser.value;
          } catch (err) {
            error.value = message(err);
          }
          try {
            const v = await api.settings.get();
            if (v && v.timeout != null) { timeout.value = String(v.timeout); savedTimeout.value = timeout.value; }
          } catch (_err) { /* keep the default shown */ }
        });

        const timeoutChanged = () => timeout.value.trim() !== savedTimeout.value;
        const canSave = () => Boolean(user.value.trim() || pass.value || timeoutChanged());

        async function save() {
          if (busy.value || !canSave()) return;
          const seconds = Number(timeout.value);
          if (timeoutChanged() && !(Number.isInteger(seconds) && seconds >= 5 && seconds <= 600)) {
            error.value = tr("超时必须是 5 到 600 之间的整数（秒）。", "The timeout must be a whole number of seconds from 5 to 600.");
            return;
          }
          busy.value = true; error.value = ""; test.value = null;
          try {
            if (user.value.trim() || pass.value) {
              const r = await post("credentials", { username: user.value.trim(), password: pass.value });
              pass.value = ""; // never keep the secret in the page
              set.value = Boolean(r && r.credentials_set);
              savedUser.value = String((r && r.username) || "");
            }
            if (timeoutChanged()) {
              await api.settings.set({ timeout: seconds });
              savedTimeout.value = String(seconds);
              timeout.value = savedTimeout.value;
            }
            api.toast.success(tr("已保存", "Saved"));
          } catch (err) {
            error.value = message(err);
            api.toast.error(error.value);
          } finally {
            busy.value = false;
          }
        }
        async function testConn() {
          if (busy.value) return;
          busy.value = true; error.value = ""; test.value = null;
          try {
            test.value = await post("credentials/test");
          } catch (err) {
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }

        const input = (id, value, type, ph, onInput) =>
          h("input", {
            id, class: "config-input", type, autocomplete: "off", value, placeholder: ph,
            disabled: busy.value, "data-testid": id, style: { minWidth: 0 },
            onInput: (e) => onInput(e.target.value),
            onKeydown: (e) => { if (e.key === "Enter") save(); },
          });
        const field = (label, el) =>
          h("div", { style: { display: "flex", flexDirection: "column", gap: "var(--space-1)" } }, [h("label", { style: labelStyle }, label), el]);

        return () =>
          h("div", { style: { ...root, display: "flex", flexDirection: "column", gap: "var(--space-3)" } }, [
            field(tr("服务账号用户名", "Service account user name"),
              input("case-set-user", user.value, "text", tr("Case API 用户名", "Case API user name"), (v) => { user.value = v; })),
            field(tr("密码", "Password"),
              input("case-set-pass", pass.value, "password",
                set.value ? tr("已保存；输入新密码可替换", "Saved; enter a new password to replace it") : tr("输入密码", "Enter the password"),
                (v) => { pass.value = v; })),
            field(tr("请求超时（秒）", "Request timeout (s)"),
              h("input", {
                id: "case-set-timeout", class: "config-input", type: "number", min: 5, max: 600, step: 1,
                value: timeout.value, disabled: busy.value, "data-testid": "case-set-timeout", style: { minWidth: 0 },
                onInput: (e) => { timeout.value = e.target.value; },
                onKeydown: (e) => { if (e.key === "Enter") save(); },
              })),
            h("div", { style: muted }, tr(
              "等待 Case 服务回应一次请求的最长时间，默认 60 秒；网络慢时可调大。上传文件到存储服务时，至少允许 300 秒无数据，不受此项限制。",
              "How long to wait for the Case service to answer one request (default 60 s). Raise it on a slow network. Uploading a file to storage always allows at least 300 s of silence.")),
            h("div", { style: muted }, tr(
              "账号需开通 QCCASE_API_USER 角色（联系 Qualcomm TAM）。加密保存，密码之后不再显示；不要把它发到聊天里。联系人邮箱可以和登录账号不同，提交时单独指定。",
              "The account needs the QCCASE_API_USER role (ask your Qualcomm TAM). Stored encrypted; the password is never shown again; never paste it into the chat. The contact e-mail of a case may differ from the login and is set per case.")),
            h("div", { style: { fontWeight: "bold", color: set.value ? success : danger }, "data-testid": "case-set-state" },
              set.value === null ? "" : set.value ? tr("✓ 已保存账号", "✓ Account saved") : tr("还没有保存完整的账号", "No complete account saved yet")),
            h("div", { style: { display: "flex", gap: "var(--space-2)", justifyContent: "flex-end" } }, [
              h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: busy.value || !set.value, "data-testid": "case-set-test", onClick: testConn }, tr("测试连接", "Test connection")),
              h("button", { type: "button", class: okBtn, style: btnStyle, disabled: busy.value || !canSave(), "data-testid": "case-set-save", onClick: save }, tr("保存", "Save")),
            ]),
            test.value
              ? h("div", { role: test.value.ok ? "status" : "alert", "data-testid": "case-set-test-result",
                  style: { ...box, marginBottom: 0, borderColor: test.value.ok ? success : danger } },
                  test.value.ok
                    ? tr(`连接正常，可见 ${test.value.projects} 个项目。`, `Connected; ${test.value.projects} project(s) visible.`)
                      + (test.value.remaining_api_calls != null ? ` ${tr("剩余调用次数", "Remaining calls")}: ${test.value.remaining_api_calls}` : "")
                    : String(test.value.message || ""))
              : null,
            error.value ? h("div", { role: "alert", style: { color: danger }, "data-testid": "case-set-error" }, error.value) : null,
          ]);
      },
    },
  });
}
