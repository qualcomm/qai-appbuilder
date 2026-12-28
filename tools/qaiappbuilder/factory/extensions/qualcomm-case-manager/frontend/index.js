// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause

// Qualcomm Case Manager front end, on appbuilder and on ModelBuilder.
//
// Three windows: Get started (fixed text, clickable examples), Review & submit (the only way a
// case is created or changed: pick a draft -> Check -> read the summary -> Confirm) and Settings
// (service account), plus the mode toolbar that opens them. All are centred. Review & submit is
// filled in while reading the chat, so it can be minimised and keeps its input until closed.
// Plain ES module: no imports, synchronous activate(api), host Vue via api.vue.

const EXT = "qualcomm-case-manager";
const ROUTES = "/api/ext/qualcomm-case-manager";
const CONFIG = "/api/extensions/qualcomm-case-manager/config";

export function activate(host) {
  const vue = host.vue;
  const { h, ref, reactive, computed, watch, onMounted, onUnmounted, defineComponent, Teleport } = vue;
  api_i18n(host);
  const locale = host.i18n.locale;
  const isEnglish = computed(() => String(locale.value || "zh-CN").startsWith("en"));
  const tr = (zh, en) => (isEnglish.value ? en : zh);
  const toast = host.components.useToast();

  // Which windows exist: at most one of Get started / Settings (`side`), and the delivery form,
  // which may stay minimised (`tucked`) behind them.
  const ui = reactive({ side: "", form: false, tucked: false, at: {} });
  // Where a window goes: just above its toolbar button (centred when there is no button).
  const place = (id) => {
    const button = document.querySelector('[data-testid="case-open-' + id + '"]');
    const rect = button && button.getBoundingClientRect();
    ui.at[id] = rect ? { left: Math.round(rect.left), bottom: Math.round(window.innerHeight - rect.top + 8) } : null;
  };
  const above = (at) =>
    at
      ? {
          position: "fixed",
          left: at.left + "px",
          bottom: at.bottom + "px",
          // keeps a wide window on screen when the button is near the right edge
          transform: "translateX(min(0px, calc(100vw - " + at.left + "px - 100% - 8px)))",
          maxHeight: "min(76vh, calc(100vh - " + (at.bottom + 8) + "px))",
        }
      : {};
  const panels = [];
  const isOpen = (id) => (id === "submit" ? ui.form : ui.side === id);
  const isShown = (id) => isOpen(id) && !(id === "submit" && ui.tucked);
  const close = (id) => {
    if (id === "submit") {
      ui.form = false;
      ui.tucked = false;
    } else if (ui.side === id) {
      ui.side = "";
    }
  };
  const closeAll = () => panels.forEach((panel) => close(panel.id));
  // Put a window on screen; only one is visible at a time.
  const reveal = (id) => {
    place(id);
    if (id === "submit") {
      ui.side = "";
      ui.form = true;
      ui.tucked = false;
    } else {
      ui.side = id;
      if (ui.form) ui.tucked = true;
    }
  };
  // The toolbar button: open; press again to close (the delivery form: to minimise).
  const press = (id) => {
    if (isShown(id)) {
      if (id === "submit") ui.tucked = true;
      else close(id);
      return;
    }
    reveal(id);
    host.overlays.open(EXT + ":" + id);
  };

  // What the three forms below use.
  const panels_api = (spec) => panels.push(spec);
  const api = {
    panel: panels_api,
    get locale() {
      return locale.value;
    },
    fetch: (path, init) => {
      const options = { ...(init || {}) };
      if (options.body !== undefined) options.body = JSON.stringify(options.body);
      return host.http.json(ROUTES + "/" + path, options);
    },
    sendPrompt: (text) => host.composer.submit(text),
    closePanel: close,
    toast,
  };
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
  const root = { minWidth: 0, maxWidth: "100%", flexShrink: 0, overflowWrap: "anywhere" };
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
        "请用 case-create 技能把刚才的问题整理成高通 case 草稿并立即保存。已有信息直接使用，缺的项不要提问，也不要弹 question 窗口；保存后“审阅并提交”窗口会自动打开，我在表单里补全。",
        "Use the case-create skill to turn the problem we just discussed into a Qualcomm case draft and save it right away. Use what is known; do not ask for the missing values and do not open a question popup: the Review & submit form opens by itself after saving and I will complete it there.",
      ),
    },
    {
      label: () => tr("查看一个已有 case", "Look at an existing case"),
      ask: () => tr(
        "我想查看一个已有的高通 case。请用 question 弹窗问我 case 编号（文本输入，保留前导零），再查询。",
        "I want to look at an existing Qualcomm case. Ask me for the case number in a question popup (free text, keep leading zeros), then look it up.",
      ),
    },
    {
      label: () => tr("给已有 case 补充评论或附件", "Add a comment or files to an existing case"),
      ask: () => tr(
        "我想给一个已有的高通 case 补充评论或附件。请用一个 question 弹窗问我 case 编号和要补充的评论（评论可留空，联系人邮箱也在这里问），再保存草稿；附件我在“审阅并提交”里选。",
        "I want to add a comment or files to an existing Qualcomm case. Ask me in one question popup for the case number and the comment (the comment may be left blank; also the contact e-mail), then save a draft; I will choose the attachments in \"Review & submit\".",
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
    title: () => tr("快速上手", "Get started"),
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
          if (typeof api.closePanel === "function") api.closePanel("guide");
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
              "助手负责写标题和描述、用弹窗问齐缺的信息并保存草稿，不能提交。没回答的项可以在“审阅并提交”（或输入 /case）里补选；建单、补评论、传附件都要在那里由你检查并确认。它不能关闭 case、改优先级或升级，也不会通知你高通的回复。",
              "The assistant writes the subject and description, asks for missing values in a popup and saves a draft; it cannot submit. Anything you left unanswered you can complete in \"Review & submit\" (or type /case); creating a case, adding a comment and uploading files all happen there after you check and confirm. It cannot close a case, change its priority or escalate, and it does not notify you of Qualcomm's replies.",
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
    CustomerTrackingNumber: () => tr("客户跟踪号", "Customer tracking number"),
    FieldTest: () => "FieldTest",
    TelAFReleaseID: () => "TelAFReleaseID",
    TestCase: () => "TestCase",
    project_type: () => tr("项目类型", "Project type"),
    case_number: () => tr("Case 编号", "Case number"),
    comment_or_attachments: () => tr("评论或附件", "A comment or attachments"),
    contact_email: () => tr("联系人邮箱", "Contact e-mail"),
  };
  const labelOf = (key) => (FIELD_LABELS[key] ? FIELD_LABELS[key]() : key);
  // The text behind the small (i) next to the field: what the number is for, and what is filled in.
  const TRACKING_HINT = () => tr(
    "客户跟踪号是客户内部问题跟踪系统里的编号，可以用来跟踪高通的 case。选填；没有就留空，发送时自动填 None。如果你有真实的内部编号，请填真实值。",
    "The customer tracking number is the number in the customer's own issue-tracking system and can be used to follow the Qualcomm case. Optional: leave it empty and None is sent. If you have a real internal number, enter it.",
  );
  const WIRELESS_PA1 = ["Modem Software", "RF Software"];
  const TELAF_PA2 = ["TelAF", "TelAF (Telematics Application Framework)"];

  api.panel({
    id: "submit",
    title: () => tr("审阅并提交", "Review & submit"),
    component: {
      name: "CaseSubmit",
      // `draft_id`: set when the assistant just saved a draft and the host opened this panel for it.
      props: { draft_id: { type: String, default: "" } },
      setup(props) {
        const credsSet = ref(null);
        const accountName = ref(""); // the saved Case API user name (never the password)
        const quota = ref(null); // the last remaining-call count the service reported (see case_ext/quota.py)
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
        const touched = ref(false); // the user typed something since the draft was loaded or saved
        const newer = ref(null); // the stored draft, when it changed behind this form
        let base = ""; // what was stored when the form was loaded or saved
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
        const baseName = (p) => String(p).split("\\").join("/").split("/").pop();
        const sizeText = (n) => (n >= MB ? "" + (n * Math.pow(MB, -1)).toFixed(n >= 10 * MB ? 0 : 1) + " MB" : n >= 1024 ? "" + Math.round(n * Math.pow(1024, -1)) + " KB" : "" + n + " B");

        const listQuery = (offset, limit) =>
          "drafts?offset=" + offset + "&limit=" + limit + "&status=" + filter.value + "&q=" + encodeURIComponent(search.value.trim());
        function applyPage(r, append) {
          const page = (r && r.drafts) || [];
          list.value = append ? [...list.value, ...page] : page;
          listInfo.value = { total: r.total ?? list.value.length, has_more: Boolean(r.has_more), counts: r.counts || listInfo.value.counts };
        }
        // Also called after a check or a submit: those are the calls that use up the quota.
        async function refreshQuota() {
          try {
            const s = await get("status");
            credsSet.value = Boolean(s && s.credentials_set);
            accountName.value = String((s && s.username) || "");
            quota.value = (s && s.quota) || null;
          } catch { /* the line just keeps its old value */ }
        }
        const ageText = (sec) => (sec < 90 ? tr("刚刚", "just now") : sec < 5400 ? tr("" + Math.round(sec * Math.pow(60, -1)) + " 分钟前", "" + Math.round(sec * Math.pow(60, -1)) + " min ago") : tr("" + Math.round(sec * Math.pow(3600, -1)) + " 小时前", "" + Math.round(sec * Math.pow(3600, -1)) + " h ago"));
        const quotaLine = () => {
          const q = quota.value;
          if (!q || credsSet.value === false) return null;
          const bad = q.level === "limited" || q.level === "low";
          let text;
          if (q.level === "limited") {
            text = tr("今日 API 调用次数可能已用完（服务返回 429），请稍后再试" + (q.retry_after ? "（服务建议等待：" + q.retry_after + "）" : ""),
              "The daily API quota may be used up (the service answered 429); try again later" + (q.retry_after ? " (the service says wait: " + q.retry_after + ")" : ""));
          } else if (q.remaining === null || q.remaining === undefined) {
            return null; // not known yet: show nothing rather than a line that explains why
          } else {
            text = tr("剩余 API 调用次数：" + q.remaining + "（" + ageText(q.age_seconds) + "读到）" + (q.level === "low" ? "，快用完了" : ""),
              "Remaining API calls: " + q.remaining + " (read " + ageText(q.age_seconds) + ")" + (q.level === "low" ? ", running low" : ""));
          }
          return h("div", { style: { ...muted, color: bad ? danger : undefined, fontWeight: bad ? "bold" : undefined }, "data-testid": "case-quota", "data-level": q.level }, text);
        };
        // Reload from the top, keeping as many rows as the user had already opened.
        async function refresh() {
          try {
            await refreshQuota();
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
          // A new case does not inherit the template's tracking number (left empty, it becomes "None").
          if (copy.mode === "new") delete copy.fields.CustomerTrackingNumber;
          const attachments = files.value.map((f) => ({ path: f.path, size: f.size || 0, purpose: f.purpose || "" }));
          adopt({ ...copy, id: "", status: "unsubmitted", submitted_case: "", attachments });
          dirty.value = true; // not saved yet
          touched.value = true;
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
          // Straight into the draft the assistant prepared; the user completes what is still empty.
          const id = props.draft_id || (await latest());
          if (id) await open(id);
        });
        watch(() => props.draft_id, (id) => {
          if (id) show(id);
        });
        // Back from being minimised.
        watch(
          () => ui.tucked,
          async (tucked) => {
            if (tucked || !ui.form) return;
            await refresh(); // the account may have been saved, the drafts changed
            if (!options.value || options.value.loaded === false) loadOptions();
            const id = await latest();
            if (id) await show(id);
            else await syncDraft();
          },
        );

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
          touched.value = false;
          newer.value = null;
          base = snapshot(d);
        }
        const snapshot = (d) => {
          const fields = d.fields || {};
          return JSON.stringify([
            d.label || "", d.mode, d.project_type || "", Boolean(d.require_test_case),
            Object.keys(fields).sort().map((key) => [key, fields[key]]),
            (d.attachments || []).map((a) => [a.path, a.purpose || ""]),
            d.case_number || "", d.comment || "", d.contact_email || "",
          ]);
        };
        // The assistant may save this draft while the form is open or minimised. An untouched
        // form takes the new version; otherwise the user chooses. false: the user has to choose.
        async function syncDraft() {
          const id = draft.value && draft.value.id;
          if (!id) return true;
          let stored;
          try {
            stored = await get("drafts/" + id);
          } catch {
            return true; // gone, or not readable: the save reports it
          }
          if (!stored || !stored.id || !draft.value || draft.value.id !== id || snapshot(stored) === base) return true;
          await discard(); // the checked summary is out of date
          if (touched.value) {
            newer.value = stored;
            return false;
          }
          adopt(stored);
          return true;
        }
        function loadNewer() {
          const next = newer.value;
          resetMessages();
          adopt(next);
        }
        function keepMine() {
          base = snapshot(newer.value);
          newer.value = null;
        }
        const newerNote = () =>
          newer.value
            ? h("div", { role: "alert", "data-testid": "case-newer", style: { ...box, marginBottom: 0, borderColor: "var(--accent, #3a7bd5)" } }, [
                h("div", { style: { marginBottom: "6px" } }, tr("助手更新了这份草稿，你在这里还有没保存的修改。", "The assistant updated this draft, and you have unsaved changes here.")),
                h("div", { style: { display: "flex", gap: "var(--space-2)", flexWrap: "wrap" } }, [
                  btn(okBtn, tr("载入新版", "Load the new version"), loadNewer, "case-load-newer"),
                  btn(cancelBtn, tr("保留我的修改", "Keep mine"), keepMine, "case-keep-mine"),
                ]),
              ])
            : null;
        // The assistant saved a draft: show it. The one being edited is saved first.
        async function show(id) {
          if (draft.value && draft.value.id === id) {
            await syncDraft();
            return;
          }
          if (draft.value && touched.value) {
            try {
              if (!(await save())) return;
            } catch (err) {
              saveError.value = message(err);
              return;
            }
          }
          await open(id);
        }
        // ModelBuilder cannot name the draft when it opens the window: ask for the newest one.
        async function latest() {
          if (host.host_name === "x_appbuilder") return "";
          try {
            const r = await get("drafts-latest");
            return (r && r.draft_id) || "";
          } catch {
            return "";
          }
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
          touched.value = true;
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
          if (!(await syncDraft())) return false;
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
            await refreshQuota();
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
            try {
              const stored = await get("drafts/" + draft.value.id);
              if (stored && stored.id) base = snapshot(stored);
            } catch { /* nothing stored */ }
            if (draft.value.mode === "new") { // the draft is submitted exactly when a case number came back
              draft.value = { ...draft.value, status: r.case_number ? "submitted" : "unsubmitted", submitted_case: r.case_number || "" };
            }
            if (r.ok) api.toast.success(tr("已提交", "Submitted"));
            else api.toast.error(r.case_number ? tr("case 已创建，但有附件没上传", "Case created, but an attachment failed") : tr("没有提交成功", "Not submitted"));
            await refreshQuota();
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
            "请用 case-create 技能帮我整理一份高通 case 草稿并立即保存。已有的信息直接使用，缺的项不要提问，也不要弹 question 窗口；保存后“审阅并提交”窗口会自动打开，我在表单里补全。",
            "Use the case-create skill to prepare a Qualcomm case draft for me and save it right away. Use what is already known; do not ask for the missing values and do not open a question popup: the Review & submit form opens by itself after saving and I will complete it there.",
          ));
          if (typeof api.closePanel === "function") api.closePanel("submit");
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
          margin: "0 calc(-1 * var(--space-4)) calc(-1 * var(--space-4))", padding: "var(--space-3) var(--space-4)",
          background: "var(--bg-secondary)", borderTop: "1px solid var(--border)",
        };
        const col = { display: "flex", flexDirection: "column", gap: "var(--space-1)", minWidth: 0 };
        const needMark = (key) => (draft.value.missing || []).includes(key) && !(draft.value.fields || {})[key];
        // `hint` adds a small ⓘ after the label; hovering it (or the label) shows the text.
        const lab = (key, required = true, hint = "") =>
          h("span", { style: { ...labelStyle, color: needMark(key) ? danger : labelStyle.color }, title: hint || undefined }, [
            labelOf(key) + (required ? " *" : ""),
            hint ? h("span", { "data-testid": "case-hint-" + key, "aria-label": hint, tabindex: 0,
              style: { marginLeft: "6px", cursor: "help", color: "var(--accent, #3a7bd5)", fontWeight: "bold" } }, "ⓘ") : null,
          ]);

        const textField = (key, { multiline = false, required = true, placeholder = "", ph, hint = "" } = {}) =>
          h("label", { style: col }, [
            lab(key, required, hint),
            h(multiline ? "textarea" : "input", {
              value: draft.value.fields[key] || "",
              rows: multiline ? 8 : undefined,
              placeholder: ph || placeholder,
              class: "config-input",
              disabled: busy.value,
              "data-testid": "case-f-" + key,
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
          f["ProblemArea" + level] = value;
          // a changed level clears the levels below it: a combination must come from one row
          for (let i = level + 1; i <= 3; i += 1) delete f["ProblemArea" + i];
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

        // Projects are shown by NAME only; the id is what is stored. Two projects can share a name,
        // so a repeated name gets its id appended to tell them apart.
        const projectList = () => {
          const all = (options.value && options.value.projects) || [];
          const count = {};
          all.forEach((p) => { count[p.name || p.id] = (count[p.name || p.id] || 0) + 1; });
          return all.map((p) => {
            const base = p.name || p.id;
            return { id: p.id, label: count[base] > 1 ? "" + base + " (" + p.id + ")" : base };
          });
        };
        const projectLabelOf = (id) => (projectList().find((p) => p.id === id) || {}).label || id || "";
        const projectTyped = ref(null); // what the user is typing; null = show the chosen project
        // A filter box: typing narrows the list (the browser's list matches any part of the name),
        // and a typed name that is exactly one project's name sets it.
        const projectField = () => {
          const f = draft.value.fields;
          const list = projectList();
          const shown = projectTyped.value !== null ? projectTyped.value : projectLabelOf(f.CustomerProjectId);
          const listId = "case-project-list";
          return h("label", { style: col }, [
            h("span", { style: { ...labelStyle, color: !f.CustomerProjectId ? danger : labelStyle.color } }, labelOf("CustomerProjectId") + " *"),
            h("input", {
              value: shown, list: listId, class: "config-input", disabled: busy.value || unloaded(),
              placeholder: tr("输入关键字过滤，再选择项目…", "Type to filter, then choose a project…"),
              "data-testid": "case-f-CustomerProjectId", autocomplete: "off",
              onInput: (e) => {
                const text = e.target.value;
                const hit = list.find((p) => p.label === text);
                if (hit) { f.CustomerProjectId = hit.id; projectTyped.value = null; } else { projectTyped.value = text; if (!text) delete f.CustomerProjectId; }
                edited();
              },
              // leaving the box with text that matches no project drops it, so a half-typed word
              // never stays behind as if it were the choice
              onBlur: () => { projectTyped.value = null; },
            }),
            h("datalist", { id: listId }, list.map((p) => h("option", { key: p.id, value: p.label }))),
            projectTyped.value !== null && projectTyped.value !== ""
              ? h("span", { style: muted }, tr("还没选定：请从列表里点选一个项目", "Not chosen yet: pick one project from the list"))
              : null,
          ]);
        };
        const fixed = (key) => asChoices((options.value && options.value[key]) || []);

        const newForm = () => {
          const f = draft.value.fields;
          const wireless = draft.value.project_type === "wireless-device";
          const needsFieldTest = wireless && WIRELESS_PA1.includes(f.ProblemArea1);
          const needsTelAF = wireless && TELAF_PA2.includes(f.ProblemArea2);
          return [
            textField("subject"),
            textField("description", { multiline: true }),
            projectField(),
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
            textField("CustomerTrackingNumber", { required: false, placeholder: "None", hint: TRACKING_HINT() }),
          ];
        };
        const fixedTypes = () => (((options.value && options.value.project_types) || ["other", "wireless-device"]).map((v) => ({ value: v, label: v })));

        const COMMENT_MAX_BYTES = 4000; // the same limit as payload.py, counted in UTF-8
        const commentBytes = () => new TextEncoder().encode(draft.value.comment || "").length;

        const existingForm = () => [
          h("label", { style: col }, [
            h("span", { style: { ...labelStyle, color: !draft.value.case_number ? danger : labelStyle.color } }, labelOf("case_number") + " *"),
            h("input", { value: draft.value.case_number || "", class: "config-input", disabled: busy.value, placeholder: tr("保留前导零，例如 03668327", "Keep leading zeros, e.g. 03668327"), "data-testid": "case-f-case_number",
              onInput: (e) => { draft.value.case_number = e.target.value.trim(); edited(); } }),
          ]),
          h("label", { style: col }, [
            h("span", { style: labelStyle }, tr("评论（最多 4000 字节，约 1300 个汉字，可留空）", "Comment (at most 4000 bytes, about 1300 Chinese characters, may be empty)")),
            h("textarea", { value: draft.value.comment || "", rows: 8, class: "config-input", disabled: busy.value, style: { resize: "vertical" }, "data-testid": "case-f-comment",
              onInput: (e) => { draft.value.comment = e.target.value; edited(); } }),
            h("span", { style: { ...muted, color: commentBytes() > COMMENT_MAX_BYTES ? danger : muted.color }, "data-testid": "case-comment-bytes" },
              commentBytes() + " / " + COMMENT_MAX_BYTES + " " + tr("字节", "bytes")),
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
        const unquote = (s) => {
          const from = s.startsWith('"') ? 1 : 0;
          return s.slice(from, s.length > from && s.endsWith('"') ? -1 : undefined);
        };
        function addPasted() {
          const paths = pasteText.value.split("\n").map((s) => unquote(s.trim())).filter(Boolean);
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
                "最多 " + limits.value.max_files + " 个文件，大小不限。文件不会被复制，确认后直接从原位置上传。",
                "Up to " + limits.value.max_files + " files, any size. Files are not copied; they are uploaded from where they are once you confirm.")),
            ]),
            ...files.value.map((f) =>
              h("div", { key: f.path, "data-testid": "case-file", style: { display: "flex", gap: "var(--space-2)", alignItems: "center", ...{ borderBottom: "1px solid var(--border)", paddingBottom: "4px" } } }, [
                h("div", { style: { flex: "1 1 0", minWidth: 0 } }, [
                  h("div", { style: { fontWeight: "bold" } }, f.name),
                  h("div", { style: muted, title: f.path }, "" + f.path + (f.size ? "  ·  " + sizeText(f.size) : "")),
                  f.size >= limits.value.big_mb * MB
                    ? h("div", { style: { color: danger, fontSize: "0.9em" }, "data-testid": "case-file-big" }, tr("文件较大，上传可能需要较长时间，请保持网络畅通。", "This file is large; uploading may take a while. Keep the network connection up."))
                    : null,
                ]),
                h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: busy.value, "data-testid": "case-file-remove", onClick: () => removeFile(f.path) }, tr("移除", "Remove")),
              ])),
            files.value.length
              ? h("div", { style: muted, "data-testid": "case-files-total" },
                  tr("共 " + files.value.length + " 个文件，" + (total ? sizeText(total) : "大小待确认"), "" + files.value.length + " file(s), " + (total ? sizeText(total) : "size to be confirmed")))
              : null,
            tooMany.value
              ? h("div", { role: "alert", style: { color: danger }, "data-testid": "case-too-many" },
                  tr("最多只能添加 " + limits.value.max_files + " 个文件，有 " + tooMany.value + " 个没有添加。可以先移除一些，或压缩成一个文件。",
                     "At most " + limits.value.max_files + " files can be attached; " + tooMany.value + " were not added. Remove some first, or compress them into one file."))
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
          const number = draft.value.submitted_case ? " " + draft.value.submitted_case : "";
          return h("div", { role: "status", "data-testid": "case-sent-note", style: { ...box, marginBottom: 0, borderColor: statusColor(s) } }, [
            h("div", { style: { fontWeight: "bold", marginBottom: "4px" } },
              tr("这份草稿已提交（case" + number + "）", "This draft was submitted (case" + number + ")")),
            h("div", tr(
              "这份草稿不能再修改或提交，以免重复建 case。要建新的 case，点“以此为模板新建”：这份草稿的所有内容会填入一份新草稿，改好后点“保存草稿”才会保存。",
              "This draft can no longer be edited or sent, so a case is not created twice. To open a new case click \"New from this template\": everything in this draft is copied into a new draft, which is saved only when you click Save draft.")),
          ]);
        };
        // The name a draft shows when the user gave none. Never stored: it follows the subject (new
        // case) or the case number (update), so it cannot go out of date.
        const defaultName = (mode, subject, caseNumber) =>
          mode === "existing"
            ? tr("更新 case" + (caseNumber ? " " + caseNumber : ""), "Update case" + (caseNumber ? " " + caseNumber : ""))
            : (subject || "").trim();
        const nameField = () =>
          h("label", { style: col }, [
            h("span", { style: labelStyle }, tr("草稿名称（可留空，留空时自动用标题或“更新 case 编号”；也可以当模板名）", "Draft name (optional; left empty it is the subject, or \"Update case <number>\"; or name a template)")),
            h("input", { value: draft.value.label || "", maxlength: 60, class: "config-input", disabled: busy.value, "data-testid": "case-f-label",
              placeholder: defaultName(draft.value.mode, (draft.value.fields || {}).subject, draft.value.case_number)
                || tr("例如：Modem 问题模板", "e.g. Modem issue template"),
              onInput: (e) => { draft.value.label = e.target.value; edited(); } }),
          ]);

        // Which kind of draft this is, so a leftover update is not mistaken for a new case.
        const kindNote = () =>
          h("div", { "data-testid": "case-kind-note", style: { ...box, marginBottom: 0, fontWeight: "bold" } }, draft.value.mode === "existing"
            ? tr("更新已有 case" + (draft.value.case_number ? " " + draft.value.case_number : "") + "（只在失败时保留，成功后会自动删除）", "Update of existing case" + (draft.value.case_number ? " " + draft.value.case_number : "") + " (kept only when it fails; deleted automatically once it succeeds)")
            : tr("新建 case", "New case"));
        const formView = () => [
          newerNote(),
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
              "助手整理好的草稿会出现在这里。缺的项目、分类、优先级等，助手会用一个弹窗一次问齐；没回答的，你也可以在表单里用下拉补选。",
              "Drafts the assistant prepared appear here. The assistant asks for what is missing (project, category, priority ...) in one popup; anything left unanswered you can still pick in the form.")),
            h("div", { style: box }, [
              h("div", { style: { fontWeight: "bold", marginBottom: "6px" } }, tr("开始的两种方式", "Two ways to start")),
              h("ol", { style: { margin: "6px 0", paddingLeft: "20px", lineHeight: 1.7 } }, [
                h("li", tr("点“让助手帮我整理草稿”：助手根据对话里已有的内容写好标题和描述，缺的项用一个弹窗问齐，然后保存草稿。", "Click \"Ask the assistant to prepare a draft\": it writes the subject and description from what is already in the conversation, asks for what is missing in one popup, then saves the draft.")),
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
                "data-testid": "case-filter-" + key, onClick: () => setFilter(key) }, "" + name() + " " + (listInfo.value.counts[key] ?? 0))),
            h("input", { value: search.value, class: "config-input", "data-testid": "case-search", style: { flex: "1 1 140px", minWidth: 0 },
              placeholder: tr("搜索草稿", "Search drafts"),
              title: tr("按名称、标题或 case 编号搜索", "Search by name, subject or case number"),
              onInput: (e) => onSearch(e.target.value) }),
          ]);
        const draftRow = (d) => {
          const update = d.mode === "existing";
          const name = d.label || (update ? defaultName("existing", "", d.target_case) : d.title) || tr("（还没有标题）", "(no subject yet)");
          const asking = confirmId.value === d.id;
          // A long subject is cut to one line with an ellipsis (the full text is the tooltip); the
          // delete button keeps its place on the right and the row never gets wider than the dialog.
          return h("div", { key: d.id, "data-testid": "case-draft-row", style: { ...box, marginBottom: 0, display: "flex", gap: "var(--space-2)", alignItems: "center", overflow: "hidden" } }, [
            h("button", { type: "button", class: "btn btn-ghost btn-sm", "data-testid": "case-draft", title: name,
              style: { flex: "1 1 0", minWidth: 0, maxWidth: "100%", textAlign: "left", display: "block", overflow: "hidden", whiteSpace: "normal", height: "auto" }, onClick: () => open(d.id) }, [
              h("div", { style: { fontWeight: "bold", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }, name),
              h("div", { style: { ...muted, display: "flex", flexWrap: "wrap", gap: "0 var(--space-3)" } }, [
                // the kind of draft: a new case, or an update of an existing one (a leftover of a failed update)
                h("span", { "data-testid": "case-draft-kind", style: { fontWeight: "bold", opacity: 1 } },
                  update ? tr("更新 case" + (d.target_case ? " " + d.target_case : ""), "Update case" + (d.target_case ? " " + d.target_case : "")) : tr("新建 case", "New case")),
                // only a new case can be "submitted"; an update draft that is still here has not gone through
                update ? null : h("span", { "data-testid": "case-draft-status", style: { color: statusColor(d.status), fontWeight: "bold", opacity: 1 } },
                  statusText(d.status) + (d.case ? " (" + d.case + ")" : "")),
                h("span", { "data-testid": "case-draft-time" }, timeText(d.updated_at)),
              ]),
            ]),
            h("button", { type: "button", class: asking ? okBtn : cancelBtn, style: { ...btnStyle, color: asking ? undefined : danger, padding: "var(--space-1) var(--space-2)", flex: "0 0 auto", marginLeft: "auto" }, disabled: busy.value,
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
                  h("span", tr("已显示 " + list.value.length + " / " + listInfo.value.total, "Showing " + list.value.length + " of " + listInfo.value.total)),
                  listInfo.value.has_more
                    ? h("button", { type: "button", class: cancelBtn, style: btnStyle, disabled: loadingMore.value, "data-testid": "case-more", onClick: showMore },
                        loadingMore.value ? tr("加载中…", "Loading…") : tr("显示更多", "Show more"))
                    : null,
                ]),
              ])
            : null,
          // Pinned to the bottom edge of the window (like the form's bar), so a long list of drafts
          // scrolls above it instead of pushing these buttons out of view.
          h("div", { style: actionBar, "data-testid": "case-list-actions" }, [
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
            quotaLine(),
            ...(draft.value ? formView() : listView()),
          ]);
      },
    },
  });

  // ---- Settings -------------------------------------------------------------------------
  // The account goes through this extension's own route (the password is write-only; the user
  // name is shown back), the timeout through the app's config route.
  api.panel({
    id: "settings",
    title: () => tr("设置", "Settings"),
    component: {
      name: "CaseSettings",
      setup() {
        const set = ref(null);
        const error = ref("");
        const busy = ref(false);
        const result = ref(null); // { ok, message } of Test connection
        const values = reactive({ username: "", password: "", timeout: "60" });
        const saved = reactive({ username: "", password: "", timeout: "60" });
        const dirty = computed(() => Object.keys(values).some((key) => values[key] !== saved[key]));

        async function load() {
          try {
            const status = await get("status");
            set.value = Boolean(status && status.credentials_set);
            const config = await host.http.json(CONFIG);
            const stored = (config && config.values) || {};
            saved.username = String((status && status.username) || "");
            saved.password = "";
            saved.timeout = String(stored.timeout == null ? 60 : stored.timeout);
            for (const key of Object.keys(values)) values[key] = saved[key];
          } catch (err) {
            error.value = message(err);
          }
        }
        onMounted(load);

        async function run(work) {
          if (busy.value) return;
          busy.value = true;
          error.value = "";
          result.value = null;
          try {
            await work();
          } catch (err) {
            error.value = message(err);
          } finally {
            busy.value = false;
          }
        }
        const save = () =>
          run(async () => {
            if (values.timeout !== saved.timeout) {
              const timeout = values.timeout === "" ? null : Number(values.timeout);
              await host.http.json(CONFIG, { method: "PUT", body: JSON.stringify({ values: { timeout } }) });
            }
            if (values.username !== saved.username || values.password) {
              await post("credentials", { username: values.username.trim(), password: values.password });
            }
            toast.success(tr("已保存", "Saved"));
            await load();
          });
        const clear = () =>
          run(async () => {
            await post("credentials", { clear: true });
            toast.success(tr("已清除账号", "Account removed"));
            await load();
          });
        const test = () =>
          run(async () => {
            result.value = await post("test");
          });

        const field = (key, type, label, hint) =>
          h("label", { style: { display: "flex", flexDirection: "column", gap: "var(--space-1)" } }, [
            h("span", { style: labelStyle }, label),
            h("input", {
              class: "config-input",
              type,
              autocomplete: type === "password" ? "new-password" : "off",
              placeholder: key === "password" && set.value ? tr("已保存，留空则保持不变", "Saved; leave empty to keep it") : "",
              value: values[key],
              disabled: busy.value,
              "data-testid": "case-set-" + key,
              onInput: (e) => {
                values[key] = e.target.value;
                result.value = null;
              },
            }),
            h("span", { style: muted }, hint),
          ]);
        const button = (testid, label, onClick, disabled, primary) =>
          h("button", { type: "button", class: primary ? okBtn : cancelBtn, style: btnStyle, disabled: busy.value || disabled, "data-testid": testid, onClick }, label);

        return () =>
          h("div", { style: { ...root, display: "flex", flexDirection: "column", gap: "var(--space-3)" } }, [
            field("username", "text", tr("Case API 用户名", "Case API username"), tr("你专用的 Qualcomm Case API 服务账号。", "Your dedicated Qualcomm Case API service account.")),
            field("password", "password", tr("Case API 密码", "Case API password"), tr("服务账号的密码。加密保存，之后不再显示。", "Password of the service account. Stored encrypted, never shown again.")),
            field("timeout", "number", tr("请求超时（秒）", "Request timeout (s)"), tr("等待 Case 服务回应一次请求的最长时间。网络较慢时可调大。上传文件到存储服务时，始终至少允许 300 秒没有数据。", "How long to wait for the Case service to answer one request. Raise it on a slow network. Uploading a file to storage always allows at least 300 s of silence.")),
            h("div", { style: muted }, tr(
              "账号需开通 QCCASE_API_USER 角色（联系 Qualcomm TAM）。不要把密码发到聊天里。联系人邮箱可以和登录账号不同，提交时单独指定。",
              "The account needs the QCCASE_API_USER role (ask your Qualcomm TAM). Never paste the password into the chat. The contact e-mail of a case may differ from the login and is set per case.")),
            h("div", { style: { fontWeight: "bold", color: set.value ? success : danger }, "data-testid": "case-set-state" },
              set.value === null ? "" : set.value ? tr("✓ 已保存账号", "✓ Account saved") : tr("还没有保存完整的账号", "No complete account saved yet")),
            error.value ? h("div", { role: "alert", style: { color: danger }, "data-testid": "case-set-error" }, error.value) : null,
            result.value
              ? h("div", { role: "status", style: { color: result.value.ok ? success : danger }, "data-testid": "case-set-result" }, result.value.message)
              : null,
            h("div", { style: { display: "flex", flexWrap: "wrap", justifyContent: "flex-end", gap: "var(--space-2)" } }, [
              saved.username || set.value ? button("case-set-clear", tr("清除账号", "Remove account"), clear, false) : null,
              button("case-set-test", tr("测试连接", "Test connection"), test, dirty.value),
              button("case-set-cancel", tr("取消", "Cancel"), () => close("settings"), false),
              button("case-set-save", tr("保存", "Save"), save, !dirty.value, true),
            ]),
          ]);
      },
    },
  });

  // ---- the window frame ------------------------------------------------------------------
  const layer = {
    position: "fixed", inset: "0", zIndex: 1000, display: "flex", alignItems: "center",
    justifyContent: "center", padding: "var(--space-4)", pointerEvents: "none",
  };
  const windowStyle = {
    pointerEvents: "auto", boxSizing: "border-box", width: "min(520px, 94vw)", maxHeight: "76vh",
    overflowY: "auto", padding: "var(--space-4)", display: "flex", flexDirection: "column",
    gap: "var(--space-3)", background: "var(--bg-secondary)", color: "var(--text-primary)",
    borderRadius: "var(--radius-lg, 10px)",
    boxShadow: "0 8px 32px rgba(0, 0, 0, 0.35), 0 0 0 1px var(--border)",
  };
  const headerStyle = {
    position: "sticky", top: "calc(-1 * var(--space-4))", zIndex: 1, display: "flex", alignItems: "center",
    gap: "var(--space-2)", margin: "calc(-1 * var(--space-4)) calc(-1 * var(--space-4)) 0",
    padding: "var(--space-3) var(--space-4)", background: "var(--bg-secondary)", fontWeight: "bold",
  };
  const headerButton = (testid, title, label, onClick, style) =>
    h(
      "button",
      { type: "button", class: "btn btn-ghost btn-sm", style, title, "aria-label": title, "data-testid": testid, onClick },
      label,
    );

  function frameOf(panel) {
    return defineComponent({
      name: "CaseWindow",
      props: { open: { type: Boolean, default: false }, draft_id: { type: String, default: "" } },
      emits: ["close"],
      setup(props, { emit }) {
        // Rebuilt for every new opening, so a closed window starts empty again.
        const round = ref(0);
        const draftId = ref("");
        // The app opened it (a finished tool, a slash command) rather than the toolbar.
        watch(
          () => [props.open, props.draft_id],
          () => {
            if (!props.open) return;
            if (props.draft_id && props.draft_id !== draftId.value) {
              draftId.value = props.draft_id;
              reveal(panel.id);
            } else if (!isOpen(panel.id)) {
              reveal(panel.id);
            }
          },
          { immediate: true },
        );
        // Closed by any route: tell the host, and start empty next time.
        watch(
          () => isOpen(panel.id),
          (mine) => {
            if (mine) return;
            draftId.value = "";
            round.value += 1;
            emit("close");
          },
        );
        // The button moves with the page size.
        const moved = () => {
          if (isShown(panel.id)) place(panel.id);
        };
        onMounted(() => window.addEventListener("resize", moved));
        onUnmounted(() => window.removeEventListener("resize", moved));
        // Esc works without a click into the window first.
        const box = ref(null);
        watch(
          () => isShown(panel.id),
          (shown) => {
            if (shown && box.value) box.value.focus();
          },
          { flush: "post" },
        );
        const focusBox = (el) => {
          const fresh = el && el !== box.value;
          box.value = el;
          if (fresh) queueMicrotask(() => el.isConnected && el.focus());
        };
        if (panel.id === "guide") {
          const outside = (e) => {
            if (!isOpen(panel.id) || !box.value || box.value.contains(e.target)) return;
            // Its own toolbar button closes it through press().
            if (e.target.closest && e.target.closest('[data-testid="case-open-guide"]')) return;
            close(panel.id);
          };
          onMounted(() => document.addEventListener("mousedown", outside, true));
          onUnmounted(() => document.removeEventListener("mousedown", outside, true));
        }
        return () =>
          !isOpen(panel.id)
            ? null
            : h(Teleport, { to: "body" }, [
                h("div", { style: { ...layer, display: isShown(panel.id) ? "flex" : "none" } }, [
                  h(
                    "div",
                    {
                      ref: focusBox,
                      role: "dialog",
                      "aria-label": panel.title(),
                      tabindex: -1,
                      style: { ...windowStyle, ...above(ui.at[panel.id]) },
                      "data-testid": "case-window-" + panel.id,
                      onKeydown: (e) => {
                        if (e.key === "Escape" && !e.isComposing) close(panel.id);
                      },
                    },
                    [
                      h("div", { style: headerStyle }, [
                        h("span", panel.title()),
                        panel.id === "submit"
                          ? headerButton("case-window-minimize", tr("最小化", "Minimise"), "\u2212", () => (ui.tucked = true), { marginLeft: "auto" })
                          : null,
                        headerButton("case-window-close", tr("关闭", "Close"), "\u2715", () => close(panel.id),
                          panel.id === "submit" ? undefined : { marginLeft: "auto" }),
                      ]),
                      h(panel.component, { key: round.value, ...(panel.id === "submit" ? { draft_id: draftId.value } : {}) }),
                    ],
                  ),
                ]),
              ]);
      },
    });
  }

  for (const panel of panels) host.overlays.register({ id: EXT + ":" + panel.id, component: frameOf(panel), dismissible: false });

  // ---- the mode toolbar --------------------------------------------------------------------
  const Toolbar = defineComponent({
    name: "CaseToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      // Leaving the extension closes its windows.
      onUnmounted(closeAll);
      return () => {
        const classic = props.shell === "classic";
        return h("div", { class: classic ? "rit-left" : "sub-wrap", "data-testid": "mode-frame-case" }, [
          props.exitable
            ? h(
                "button",
                {
                  type: "button", class: classic ? "rit-mode-badge" : "sub-btn", "data-testid": "mode-frame-exit",
                  onClick: () => {
                    closeAll();
                    props.exit();
                  },
                },
                [h("span", host.i18n.t("ext.qualcomm_case_manager.mode")), h("span", { class: "rit-close" }, "\u2715")],
              )
            : null,
          h("span", { class: "rit-sep" }),
          ...panels.map((panel) =>
            h(
              "button",
              {
                type: "button",
                class: classic ? "rit-btn" : "sub-btn",
                style: isOpen(panel.id) && !isShown(panel.id) ? { borderStyle: "dashed", borderColor: "var(--accent, #3a7bd5)" } : undefined,
                "aria-pressed": String(isShown(panel.id)),
                "data-testid": "case-open-" + panel.id,
                onClick: () => press(panel.id),
              },
              panel.title(),
            ),
          ),
        ]);
      };
    },
  });

  host.modes.register({
    id: EXT,
    toolbarKey: "qualcomm_case_manager",
    labelKey: "ext.qualcomm_case_manager.mode",
    icon: { classic: ICON, terminal: ICON },
    toolbar: { classic: Toolbar, terminal: Toolbar },
  });
}

const ICON =
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 8a2 2 0 012-2h14a2 2 0 012 2v2a2 2 0 000 4v2a2 2 0 01-2 2H5a2 2 0 01-2-2v-2a2 2 0 000-4z"/><path d="M14 6v12"/></svg>';

function api_i18n(host) {
  host.i18n.merge({
    en: { "ext.qualcomm_case_manager.mode": "Qualcomm Case Manager" },
    "zh-CN": { "ext.qualcomm_case_manager.mode": "高通 Case 管理" },
    "zh-TW": { "ext.qualcomm_case_manager.mode": "高通 Case 管理" },
  });
}

export default { id: EXT, activate };
