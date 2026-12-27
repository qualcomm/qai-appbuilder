// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// Model Hub: search the public AI Hub models, download packages, hand files to AI Hub.

const BASE = "/api/ext/public-models";
const CONFIG = "/api/extensions/public-models/config";
const PANEL = "public-models:panel";
const PREFIX = "ext.public_models.";
const TABS = ["models", "tasks", "settings"];
// what the AI Hub extension accepts from a local file
const COMPILABLE = [".onnx"];
const PROFILABLE = [".onnx", ".dlc", ".bin", ".tflite"];

const EN = {
  mode: "Model Hub (new)", open: "Work panel", models: "Models", tasks: "Downloads", settings: "Settings", close: "Close", loading: "Loading...",
  search: "Search model name or ID", allUses: "All use cases", refresh: "Refresh", empty: "No matching models.",
  colName: "Model", colId: "ID", colUse: "Use case", colRuntime: "Formats", view: "Packages", unavailable: "No download",
  total: "total", prev: "Previous", next: "Next", release: "Model library version", latest: "Latest", noVersions: "The version list could not be read. Choose Refresh to try again.", back: "Back to models",
  thisChip: "This computer", allChips: "All chips", noPackages: "No package for this chip. Choose All chips to see the others.",
  anyChip: "Any", colFormat: "Format", colPrecision: "Precision", colChip: "Chip", download: "Download", downloaded: "Downloaded",
  compile: "Cloud compile", profile: "Cloud profile", openFolder: "Saved in",
  searchTasks: "Search model, format or state", noTasks: "No downloads yet.", cancel: "Cancel", remove: "Delete", clear: "Clear finished",
  confirmClear: "Delete all finished download records? Downloaded files are kept.",
  downloadDir: "Download folder", browse: "Browse...", dirHint: "Saved as <folder>/<model>/hub/<release>/<package>. Empty uses the models folder in the model workspace.",
  dirInvalid: "Enter a full path, such as C:/WoS_AI/models",
  save: "Save", savedOk: "Saved",
  s_preparing: "Preparing", s_running: "Downloading", s_unpacking: "Unpacking", s_done: "Done", s_failed: "Failed", s_canceled: "Canceled",
};

const ZH_CN = {
  mode: "Model Hub(新)", open: "工作面板", models: "模型", tasks: "下载任务", settings: "设置", close: "关闭", loading: "加载中...",
  search: "搜索模型名称或 ID", allUses: "全部用途", refresh: "刷新", empty: "没有匹配的模型。",
  colName: "模型", colId: "ID", colUse: "用途", colRuntime: "格式", view: "查看下载包", unavailable: "不可下载",
  total: "条", prev: "上一页", next: "下一页", release: "模型库版本", latest: "最新", noVersions: "版本列表读取失败,请点“刷新”重试。", back: "返回模型列表",
  thisChip: "本机芯片", allChips: "全部芯片", noPackages: "没有适合该芯片的包。选择“全部芯片”查看其他包。",
  anyChip: "通用", colFormat: "格式", colPrecision: "精度", colChip: "芯片", download: "下载", downloaded: "已下载",
  compile: "云端编译", profile: "云端测速", openFolder: "保存位置",
  searchTasks: "搜索模型、格式或状态", noTasks: "还没有下载任务。", cancel: "取消", remove: "删除", clear: "清空已结束",
  confirmClear: "删除所有已结束的下载记录?已下载的文件会保留。",
  downloadDir: "下载目录", browse: "浏览...", dirHint: "保存为 <目录>/<模型>/hub/<版本>/<包名>。留空则使用工作区目录下的 models 文件夹。",
  dirInvalid: "请输入完整路径,例如 C:/WoS_AI/models",
  save: "保存", savedOk: "已保存",
  s_preparing: "准备中", s_running: "下载中", s_unpacking: "解压中", s_done: "完成", s_failed: "失败", s_canceled: "已取消",
};

const ZH_TW = {
  mode: "Model Hub(新)", open: "工作面板", models: "模型", tasks: "下載任務", settings: "設定", close: "關閉", loading: "載入中...",
  search: "搜尋模型名稱或 ID", allUses: "全部用途", refresh: "重新整理", empty: "沒有符合的模型。",
  colName: "模型", colId: "ID", colUse: "用途", colRuntime: "格式", view: "查看下載套件", unavailable: "無法下載",
  total: "筆", prev: "上一頁", next: "下一頁", release: "模型庫版本", latest: "最新", noVersions: "版本清單讀取失敗,請按「重新整理」重試。", back: "返回模型清單",
  thisChip: "本機晶片", allChips: "全部晶片", noPackages: "沒有適合該晶片的套件。選擇「全部晶片」查看其他套件。",
  anyChip: "通用", colFormat: "格式", colPrecision: "精度", colChip: "晶片", download: "下載", downloaded: "已下載",
  compile: "雲端編譯", profile: "雲端測速", openFolder: "儲存位置",
  searchTasks: "搜尋模型、格式或狀態", noTasks: "尚無下載任務。", cancel: "取消", remove: "刪除", clear: "清空已結束",
  confirmClear: "刪除所有已結束的下載紀錄?已下載的檔案會保留。",
  downloadDir: "下載目錄", browse: "瀏覽...", dirHint: "儲存為 <目錄>/<模型>/hub/<版本>/<套件名>。留空則使用工作區目錄下的 models 資料夾。",
  dirInvalid: "請輸入完整路徑,例如 C:/WoS_AI/models",
  save: "儲存", savedOk: "已儲存",
  s_preparing: "準備中", s_running: "下載中", s_unpacking: "解壓中", s_done: "完成", s_failed: "失敗", s_canceled: "已取消",
};

const CSS = [
  // centred unless the app anchors it above a toolbar button (its rules win with !important);
  // without this, a panel opened by another extension lands outside the visible page
  ".pmh{position:fixed;top:50%;left:50%;transform:translate(-50%,-50%);z-index:900;width:760px;max-width:92vw;height:640px;max-height:70vh;box-sizing:border-box;display:flex;flex-direction:column;gap:8px}",
  ".pmh-row,.pmh-tabs{display:flex;gap:8px;align-items:center;flex-wrap:wrap}",
  ".pmh-head{display:flex;gap:8px;align-items:center;justify-content:space-between}",
  ".pmh-bar{border-bottom:1px solid var(--border)}",
  ".pmh .pmh-tabs{gap:2px}",
  ".pmh .pmh-tab{background:none;border:0;border-bottom:2px solid transparent;border-radius:6px 6px 0 0;padding:6px 12px;cursor:pointer;color:var(--text-secondary)}",
  ".pmh .pmh-tab--active{color:var(--accent);background:var(--accent-light);border-bottom-color:var(--accent);font-weight:600}",
  ".pmh-open--active{color:var(--accent);background:var(--accent-light)}",
  ".pmh-body{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:8px}",
  ".pmh-body>*{flex-shrink:0}",
  ".pmh .pmh-pager{margin-top:auto}",
  ".pmh .pmh-busy{margin-left:auto}",
  ".pmh .rit-btn{border:1px solid var(--border-light);border-radius:6px;padding:3px 10px;cursor:pointer}",
  ".pmh .rit-btn:hover:not(:disabled){border-color:var(--accent);background:var(--accent-muted)}",
  ".pmh .rit-btn:disabled{opacity:.45;cursor:default}",
  ".pmh-foot{display:flex;justify-content:flex-end;align-items:center;gap:8px;border-top:1px solid var(--border);padding-top:8px}",
  ".pmh table{width:100%;border-collapse:collapse;font-size:12px}",
  ".pmh th,.pmh td{text-align:left;padding:4px 6px;border-bottom:1px solid rgba(128,128,128,.25)}",
  ".pmh-row .config-input{width:auto}",
  ".pmh-row .pmh-grow{flex:1;min-width:200px}",
  ".pmh-err{color:#d9534f;font-size:12px;margin:0}",
  ".pmh-foot>.pmh-err{margin-right:auto}",
  ".pmh-hint{opacity:.7;font-size:12px;margin:0}",
  ".pmh-ok{color:#4caf50;font-size:12px;margin:0}",
  ".pmh-card{border:1px solid rgba(128,128,128,.3);border-radius:6px;padding:8px;font-size:12px;display:flex;flex-direction:column;gap:4px}",
  ".pmh-card code{word-break:break-all}",
  ".pmh progress{width:100%}",
  ".pmh-x{background:none;border:0;cursor:pointer;color:inherit}",
].join("");

const words = (text) => String(text || "").split("_").join(" ");
const megabytes = (bytes) => Math.round(bytes * 9.5367431640625e-7);
const endsWithAny = (file, suffixes) => suffixes.some((s) => file.toLowerCase().endsWith(s));
const fileName = (file) => file.slice(file.lastIndexOf("/") + 1);

// local time of this computer, such as 2026-12-27 09:05
const startedAt = (seconds) => {
  if (!seconds) return "";
  const d = new Date(seconds * 1000);
  const two = (n) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" + two(d.getMinutes());
};

function makeState(api) {
  const { ref, reactive } = api.vue;
  return {
    shown: ref(false),
    tab: ref("models"),
    host: ref({ download_dir: "", release: "", chipset: "" }),
    aiHub: ref(false),
    list: ref(null),
    filter: reactive({ q: "", use: "", page: 1 }),
    detail: ref(null), // the packages of one model, shown instead of the list
    chip: ref(""), // "" = this computer, "all" = every chip
    tasks: ref([]),
    taskPage: ref({ page: 1, pages: 1, total: 0, active: false }),
    taskFilter: reactive({ q: "", page: 1 }),
    dir: ref(""),
    releases: ref([]),
    releasesFailed: ref(false),
    savedOk: ref(false),
    error: ref(""),
    busy: ref(false),
  };
}

function makeActions(api, state) {
  const call = (path, body, method) => {
    const init = body ? { method: method || "POST", body: JSON.stringify(body) } : method ? { method: method } : {};
    return api.http.json(BASE + path, init);
  };

  async function guard(work) {
    state.error.value = "";
    state.busy.value = true;
    try {
      await work();
    } catch (err) {
      state.error.value = (err && err.message) || String(err);
    } finally {
      state.busy.value = false;
    }
  }

  async function loadHost() {
    const host = await call("/host");
    state.host.value = host;
    state.dir.value = host.download_dir;
  }

  // the cloud buttons only appear when the AI Hub extension is there to take the file
  async function findAiHub() {
    try {
      await api.http.json("/api/ext/ai-hub/host", {});
      state.aiHub.value = true;
    } catch (err) {
      state.aiHub.value = false;
    }
  }

  async function loadModels(refresh) {
    const f = state.filter;
    const query = new URLSearchParams({ q: f.q, use_case: f.use, page: f.page, page_size: 10, refresh: !!refresh });
    await guard(async () => { state.list.value = await call("/models?" + query.toString()); });
  }

  // the list is only for choosing: without it the current choice still works
  async function loadReleases() {
    try {
      state.releases.value = (await call("/releases")).items || [];
    } catch (err) {
      state.releases.value = [];
    }
    state.releasesFailed.value = !state.releases.value.length;
  }

  // stored like the other settings, so chat downloads use the same version
  async function chooseRelease(release) {
    await guard(async () => {
      await api.http.json(CONFIG, { method: "PUT", body: JSON.stringify({ values: { release: release || null } }) });
      await loadHost();
      state.detail.value = null;
      state.list.value = null;
      state.filter.page = 1;
    });
    if (!state.error.value) await loadModels(false);
  }

  async function loadPackages(id) {
    const chipset = state.chip.value === "all" ? "" : state.host.value.chipset;
    await guard(async () => {
      state.detail.value = await call("/models/" + encodeURIComponent(id) + "/packages?chipset=" + encodeURIComponent(chipset));
    });
  }

  async function loadTasks() {
    try {
      const result = await call("/tasks?" + new URLSearchParams(state.taskFilter).toString());
      state.tasks.value = result.items;
      state.taskPage.value = result;
      state.taskFilter.page = result.page;
    } catch (err) {
      state.error.value = (err && err.message) || String(err);
    }
  }

  async function show(tab) {
    state.tab.value = tab;
    state.error.value = "";
    state.savedOk.value = false;
    await guard(loadHost);
    await findAiHub();
    if (tab === "tasks") return loadTasks();
    if (tab === "models") {
      loadReleases();
      return state.detail.value ? loadPackages(state.detail.value.model_id) : loadModels(false);
    }
    return undefined;
  }

  async function download(file) {
    await guard(async () => {
      await call("/downloads", { model_id: state.detail.value.model_id, file: file });
      state.taskFilter.q = "";
      state.taskFilter.page = 1;
      state.tab.value = "tasks";
      await loadTasks();
    });
  }

  async function changeTask(id, what) {
    if (what === "clear" && !window.confirm(api.i18n.t(PREFIX + "confirmClear"))) return;
    await guard(async () => {
      if (what === "cancel") await call("/tasks/" + id + "/cancel", null, "POST");
      else await call("/tasks" + (what === "clear" ? "" : "/" + id), null, "DELETE");
      await loadTasks();
    });
  }

  // only fills the field; Save stores it
  async function browseDir() {
    await guard(async () => {
      const picked = await call("/pick-folder", { initial: state.dir.value.trim() });
      if (picked.path) {
        state.dir.value = picked.path;
        state.savedOk.value = false;
      }
    });
  }

  async function saveSettings() {
    const values = {};
    const dir = state.dir.value.trim();
    if (dir !== state.host.value.download_dir) {
      // a relative folder would depend on where the server was started
      const full = !dir || dir.startsWith("/") || dir.startsWith(String.fromCharCode(92, 92)) || dir.charAt(1) === ":";
      if (!full) {
        state.error.value = api.i18n.t(PREFIX + "dirInvalid");
        return;
      }
      values.download_dir = dir || null;
    }
    await guard(async () => {
      await api.http.json(CONFIG, { method: "PUT", body: JSON.stringify({ values: values }) });
      await loadHost();
      state.list.value = null;
      state.detail.value = null;
      state.savedOk.value = true;
    });
  }

  return { show, chooseRelease, loadReleases, loadModels, loadPackages, loadTasks, download, changeTask, browseDir, saveSettings };
}

function makePanel(api, state, actions) {
  const { h, watch, onUnmounted, defineComponent } = api.vue;
  const t = (key) => api.i18n.t(PREFIX + key);
  let timer = null;
  let searchTimer = null;

  const button = (label, onClick, extra) =>
    h("button", Object.assign({ type: "button", class: "rit-btn", onClick: onClick }, extra || {}), label);
  const input = (value, onInput, extra) =>
    h("input", Object.assign({ class: "config-input", value: value, onInput: (e) => onInput(e.target.value) }, extra || {}));
  const select = (value, options, onChange, testid) =>
    h("select", { class: "config-input", value: value, "data-testid": testid, onChange: (e) => onChange(e.target.value) },
      options.map((o) => h("option", { value: o[0], selected: o[0] === value }, o[1])));
  const pager = (page, turn) =>
    h("div", { class: "pmh-row pmh-pager" }, [
      button(t("prev"), () => turn(page.page - 1), { disabled: page.page <= 1 }),
      h("span", { class: "pmh-hint" }, page.page + " | " + page.pages + " (" + page.total + " " + t("total") + ")"),
      button(t("next"), () => turn(page.page + 1), { disabled: page.page >= page.pages, "data-testid": "pmh-next" }),
    ]);

  function later(work, delay) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(work, delay || 0);
  }

  function search(patch, delay) {
    Object.assign(state.filter, patch);
    if (!("page" in patch)) state.filter.page = 1;
    later(() => actions.loadModels(false), delay);
  }

  function searchTasks(patch, delay) {
    Object.assign(state.taskFilter, patch);
    if (!("page" in patch)) state.taskFilter.page = 1;
    later(() => actions.loadTasks(), delay);
  }

  // open the AI Hub panel with this file filled in
  function handOver(tab, file, close) {
    close();
    api.overlays.open("ai-hub:panel", { request: { tab: tab, file: file } });
  }

  function fileRows(files, close) {
    return files.map((file) => h("div", { class: "pmh-row", key: file }, [
      h("code", { title: file }, fileName(file)),
      state.aiHub.value && endsWithAny(file, COMPILABLE)
        ? button(t("compile"), () => handOver("compile", file, close), { "data-testid": "pmh-compile" })
        : null,
      state.aiHub.value && endsWithAny(file, PROFILABLE)
        ? button(t("profile"), () => handOver("profile", file, close), { "data-testid": "pmh-profile" })
        : null,
    ]));
  }

  function versionRow(list) {
    const chosen = state.host.value.release;
    const known = state.releases.value;
    const latest = t("latest") + (!chosen && list ? " (" + list.release + ")" : "");
    const others = chosen && !known.includes(chosen) ? [chosen].concat(known) : known;
    return h("div", { class: "pmh-row" }, [
      h("span", { class: "pmh-hint" }, t("release")),
      select(chosen, [["", latest]].concat(others.map((v) => [v, v])), (v) => actions.chooseRelease(v), "pmh-release"),
      state.releasesFailed.value ? h("span", { class: "pmh-err" }, t("noVersions")) : null,
    ]);
  }

  function listView() {
    const f = state.filter;
    const list = state.list.value;
    const uses = [["", t("allUses")]].concat(((list && list.use_cases) || []).map((v) => [v, words(v)]));
    return [
      h("div", { class: "pmh-row" }, [
        input(f.q, (v) => search({ q: v }, 250), { class: "config-input pmh-grow", placeholder: t("search"), "data-testid": "pmh-search" }),
        select(f.use, uses, (v) => search({ use: v }), "pmh-use"),
        button(t("refresh"), () => { actions.loadReleases(); actions.loadModels(true); }),
      ]),
      versionRow(list),
      list && list.items.length
        ? h("table", [
          h("thead", h("tr", [t("colName"), t("colId"), t("colUse"), t("colRuntime"), ""].map((c) => h("th", c)))),
          h("tbody", list.items.map((row) => h("tr", { key: row.id }, [
            h("td", row.name),
            h("td", h("code", row.id)),
            h("td", words(row.use_case)),
            h("td", row.runtimes.join(", ")),
            h("td", row.available
              ? button(t("view"), () => { state.chip.value = ""; actions.loadPackages(row.id); }, { "data-testid": "pmh-view" })
              : h("span", { class: "pmh-hint" }, t("unavailable"))),
          ]))),
        ])
        : list ? h("p", { class: "pmh-hint" }, t("empty")) : null,
      list ? pager(list, (to) => search({ page: to })) : null,
    ];
  }

  function detailView(close) {
    const detail = state.detail.value;
    const chips = [["", t("thisChip")], ["all", t("allChips")]];
    return [
      h("div", { class: "pmh-row" }, [
        button(t("back"), () => { state.detail.value = null; actions.loadModels(false); }, { "data-testid": "pmh-back" }),
        h("strong", detail.model_id),
        h("span", { class: "pmh-hint" }, t("release") + ": " + detail.release),
        // without a known chip there is nothing to narrow the list to
        state.host.value.chipset
          ? select(state.chip.value, chips, (v) => { state.chip.value = v; actions.loadPackages(detail.model_id); }, "pmh-chip")
          : null,
      ]),
      detail.items.length
        ? h("table", [
          h("thead", h("tr", [t("colFormat"), t("colPrecision"), t("colChip"), "QAIRT", ""].map((c) => h("th", c)))),
          h("tbody", detail.items.map((item) => h("tr", { key: item.file }, [
            h("td", item.runtime),
            h("td", item.precision),
            h("td", item.chipset ? item.chipset_name : t("anyChip")),
            h("td", item.qairt.split(".", 2).join(".")),
            h("td", item.folder
              ? [h("div", { class: "pmh-ok", title: item.folder }, t("downloaded"))].concat(fileRows(item.files, close))
              : button(t("download"), () => actions.download(item.file), { disabled: state.busy.value, "data-testid": "pmh-download" })),
          ]))),
        ])
        : h("p", { class: "pmh-hint" }, t("noPackages")),
    ];
  }

  function taskCard(task, close) {
    const running = !["done", "failed", "canceled"].includes(task.state);
    const size = task.size ? megabytes(task.received) + " | " + megabytes(task.size) + " MB" : "";
    return h("div", { class: "pmh-card", key: task.id, "data-testid": "pmh-task" }, [
      h("div", { class: "pmh-head" }, [
        h("div", { class: "pmh-row" }, [
          h("strong", task.model_id),
          h("span", task.runtime + " " + task.precision),
          h("span", t("s_" + task.state)),
          h("span", { class: "pmh-hint" }, size),
          h("span", { class: "pmh-hint", "data-testid": "pmh-task-time" }, startedAt(task.created_at)),
        ]),
        running
          ? button(t("cancel"), () => actions.changeTask(task.id, "cancel"), { "data-testid": "pmh-cancel" })
          : button(t("remove"), () => actions.changeTask(task.id, "remove"), { "data-testid": "pmh-remove" }),
      ]),
      running && task.size ? h("progress", { max: task.size, value: task.received }) : null,
      task.error ? h("p", { class: "pmh-err" }, task.error) : null,
      task.state === "done" ? h("div", [t("openFolder") + ": ", h("code", task.folder)]) : null,
      task.state === "done" ? fileRows(task.files || [], close) : null,
    ]);
  }

  function tasksView(close) {
    const f = state.taskFilter;
    return [
      h("div", { class: "pmh-row" }, [
        input(f.q, (v) => searchTasks({ q: v }, 250), { class: "config-input pmh-grow", placeholder: t("searchTasks"), "data-testid": "pmh-task-search" }),
        button(t("clear"), () => actions.changeTask("", "clear"), { "data-testid": "pmh-clear" }),
      ]),
    ].concat(
      state.tasks.value.length ? state.tasks.value.map((task) => taskCard(task, close)) : [h("p", { class: "pmh-hint" }, t("noTasks"))],
      [pager(state.taskPage.value, (to) => searchTasks({ page: to }))],
    );
  }

  function settingsView() {
    return [
      h("strong", t("downloadDir")),
      h("div", { class: "pmh-row" }, [
        input(state.dir.value, (v) => { state.dir.value = v; state.savedOk.value = false; }, { class: "config-input pmh-grow", "data-testid": "pmh-dir" }),
        button(t("browse"), () => actions.browseDir(), { disabled: state.busy.value, "data-testid": "pmh-browse-dir" }),
      ]),
      h("p", { class: "pmh-hint" }, t("dirHint")),
    ];
  }

  const errorLine = () =>
    state.error.value ? h("p", { class: "pmh-err", "data-testid": "pmh-error" }, state.error.value) : null;

  function footer() {
    const changed = state.dir.value.trim() !== state.host.value.download_dir;
    return h("div", { class: "pmh-foot" }, [
      errorLine(),
      state.savedOk.value ? h("span", { class: "pmh-ok" }, t("savedOk")) : null,
      button(t("save"), () => actions.saveSettings(), { disabled: state.busy.value || !changed, "data-testid": "pmh-save" }),
    ]);
  }

  return defineComponent({
    props: { open: Boolean, shell: String },
    emits: ["close"],
    setup(props, ctx) {
      const stop = () => { clearInterval(timer); timer = null; };
      // poll only while the downloads tab is visible and something is unfinished
      watch(
        () => props.open && state.tab.value === "tasks",
        (visible) => {
          stop();
          if (visible) {
            timer = setInterval(() => {
              if (state.taskPage.value.active) actions.loadTasks();
            }, 1500);
          }
        },
        { immediate: true },
      );
      watch(() => props.open, (open) => { state.shown.value = !!open; }, { immediate: true });
      onUnmounted(() => { stop(); clearTimeout(searchTimer); });

      return () => {
        if (!props.open) return null;
        const tab = state.tab.value;
        const close = () => ctx.emit("close");
        return h("div", { class: "rename-dialog pmh", role: "dialog", "data-testid": "pmh-panel" }, [
          h("style", CSS),
          h("div", { class: "pmh-head pmh-bar" }, [
            h("div", { class: "pmh-tabs", role: "tablist" }, TABS.map((id) =>
              button(t(id), () => actions.show(id), {
                class: "pmh-tab" + (tab === id ? " pmh-tab--active" : ""), role: "tab",
                "aria-selected": String(tab === id), "data-testid": "pmh-tab-" + id,
              }))),
            h("span", { class: "pmh-hint pmh-busy" }, state.busy.value ? t("loading") : ""),
            h("button", { type: "button", class: "pmh-x", title: t("close"), "aria-label": t("close"), onClick: close }, "✕"),
          ]),
          tab === "settings" ? null : errorLine(),
          h("div", { class: "pmh-body", key: tab + (state.detail.value ? "-detail" : "") },
            tab === "tasks" ? tasksView(close) : tab === "settings" ? settingsView() : state.detail.value ? detailView(close) : listView()),
          tab === "settings" ? footer() : null,
        ]);
      };
    },
  });
}

function makeToolbar(api, state, actions) {
  const { h, defineComponent } = api.vue;
  const t = (key) => api.i18n.t(PREFIX + key);
  return defineComponent({
    props: { tab: null, shell: String, exitable: Boolean, exit: null, fillPrompt: null },
    setup(props) {
      return () => h("div", { class: "rit-left", "data-testid": "mode-frame-public-models" }, [
        props.exitable
          ? h("button", { type: "button", class: "rit-mode-badge", "data-testid": "mode-frame-exit", onClick: () => props.exit() },
            [h("span", t("mode")), h("span", { class: "rit-close" }, "✕")])
          : null,
        h("span", { class: "rit-sep" }),
        h("button", {
          type: "button", class: "rit-btn" + (state.shown.value ? " pmh-open--active" : ""), "data-testid": "pmh-open",
          onClick: () => { api.overlays.open(PANEL, {}); actions.show(state.tab.value); },
        }, t("open")),
      ]);
    },
  });
}

export function activate(api) {
  const wrap = (table) => ({ ext: { public_models: table } });
  api.i18n.merge({ en: wrap(EN), "zh-CN": wrap(ZH_CN), "zh-TW": wrap(ZH_TW) });
  const state = makeState(api);
  const actions = makeActions(api, state);
  api.overlays.register({ id: PANEL, component: makePanel(api, state, actions) });
  api.modes.register({
    id: "public-models",
    toolbarKey: "public_models",
    labelKey: PREFIX + "mode",
    toolbar: { classic: makeToolbar(api, state, actions) },
  });
}
