// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
//
// SSH toolkit: a toolbar while the extension is selected; it opens the server list.
// Plain ES module; only api members that exist on both hosts.

const BASE = "/api/ext/ssh-toolkit";
const PANEL = "ssh-toolkit:panel";
const PORTS = [28688, 8989];
const DEFAULT_DIR = "~/qaiappbuilder";

const MESSAGES = {
  en: {
    mode: "SSH Toolkit",
    deploy: "Deploy",
    title: "SSH Toolkit: deploy QAI Appbuilder to a remote host",
    close: "Close",
    instances: "Instances",
    open: "Open",
    stop: "Stop",
    refresh: "Refresh",
    delete: "Delete",
    blocked: "The browser blocked the new tab.",
    openNow: "Open now",
    newServer: "New server",
    name: "Name",
    host: "Host",
    port: "SSH port",
    appPort: "Remote service port",
    release: "Release",
    releaseHint: "Downloaded by this computer and uploaded to the remote host. Used only for a fresh install.",
    releasesLoading: "Loading releases ...",
    latest: "Latest",
    dir: "Remote install directory",
    sso: "Require Okta login",
    ssoHint: "The remote port must be one registered with Okta.",
    user: "Username",
    auth: "Authentication",
    password: "Password",
    key: "Private key",
    passphrase: "Key passphrase",
    keyPath: "Private key path (on this computer)",
    tunnelHint: "Start opens the tunnel for you. To do it yourself, run:",
    test: "Test connection",
    testing: "Connecting ...",
    connected: "Connection successful",
    failed: "Connection failed",
    save: "Save",
    saved: "Saved",
    install: "Install",
    found: "Already installed here",
    unknownVersion: "unknown version",
    isRunning: "running; it will be stopped",
    keepVersion: "Keep it, rerun setup",
    reinstallKeep: "Reinstall, keep data",
    reinstallClean: "Delete everything and reinstall",
    confirmClean: "Delete the whole remote directory, including chats, settings and models?",
    cancel: "Cancel",
    installing: "Installing ...",
    start: "Start",
    starting: "Starting ...",
    interrupted: "The connection closed before the run finished.",
    needPassword: "Enter the password on the server card, then try again.",
    remember: "Remember password",
    stored: "Saved; leave empty to use it",
    emptyHint: "Leave empty to use this computer's SSH keys",
    portHint: "The port the service listens on remotely; this computer uses the same number to reach it.",
    portBusy: "This port is already taken on this computer. Install and start still work, but opening will fail.",
    state_connecting: "connecting",
    state_installing: "installing",
    state_installed: "installed",
    state_starting: "starting",
    state_running: "running",
    state_stopped: "stopped",
    state_failed: "failed",
    state_install_failed: "install failed",
    state_unknown: "unknown",
    busyRemove: "Wait for the running task to finish before removing this server.",
    runningRemove: "This server has a running instance.",
    stopService: "Stop the service",
    deleteNow: "Delete anyway",
    deleteNote: "Deleting only removes the records kept by this app; what runs on the remote host is not stopped.",
    confirmServer: "Delete this server and its instance records? Nothing on the remote host is changed.",
    confirmUnknown: "The state is unknown: the remote service may still be running and will not be stopped. Delete?",
    add: "Add server",
    remove: "Remove server",
  },
  "zh-CN": {
    mode: "SSH 工具箱",
    deploy: "服务器部署",
    title: "SSH 工具箱：将 QAI Appbuilder 部署到远端设备",
    close: "关闭",
    instances: "实例",
    open: "打开",
    stop: "停止",
    delete: "删除",
    refresh: "刷新",
    blocked: "浏览器拦截了新标签页。",
    openNow: "立即打开",
    newServer: "新服务器",
    name: "名称",
    host: "主机",
    port: "SSH 端口",
    appPort: "远端服务端口",
    release: "发行版本",
    releaseHint: "由本机下载后上传到远端，仅在首次安装时使用。",
    releasesLoading: "正在加载版本列表 ...",
    latest: "最新版本",
    dir: "远端安装目录",
    sso: "需要 Okta 登录",
    ssoHint: "远端端口须为 Okta 注册的端口。",
    user: "用户名",
    auth: "认证方式",
    password: "密码",
    key: "私钥",
    passphrase: "私钥口令",
    keyPath: "私钥路径（本机）",
    tunnelHint: "启动时会自动打开隧道。如需手动建立，请运行：",
    test: "测试连接",
    testing: "连接中 ...",
    connected: "连接成功",
    failed: "连接失败",
    save: "保存",
    saved: "已保存",
    install: "安装",
    found: "该目录已安装",
    unknownVersion: "未知版本",
    isRunning: "正在运行，重装时会先停止",
    keepVersion: "保留现版本，只重跑 setup",
    reinstallKeep: "重装并保留数据",
    reinstallClean: "全部删除后重装",
    confirmClean: "确定删除远端整个目录吗？对话记录、配置和模型都会丢失。",
    cancel: "取消",
    installing: "安装中 ...",
    start: "启动",
    starting: "启动中 ...",
    interrupted: "连接在任务完成前断开。",
    needPassword: "请在服务器卡片中填写密码后重试。",
    remember: "记住密码",
    stored: "已保存，留空即使用",
    emptyHint: "留空则使用本机 SSH 密钥登录",
    portHint: "远端服务监听的端口；本机用同一个端口号访问它。",
    portBusy: "本机的这个端口已被占用。安装和启动不受影响，但“打开”会失败。",
    state_connecting: "连接中",
    state_installing: "安装中",
    state_installed: "已安装",
    state_starting: "启动中",
    state_running: "运行中",
    state_stopped: "已停止",
    state_failed: "启动失败",
    state_install_failed: "安装失败",
    state_unknown: "未知",
    busyRemove: "有任务正在进行，请结束后再删除服务器。",
    runningRemove: "该服务器有实例正在运行。",
    stopService: "停止服务",
    deleteNow: "直接删除",
    deleteNote: "删除只清除本应用保存的记录，不会停止远端正在运行的服务。",
    confirmServer: "删除该服务器及其实例记录？远端设备上的内容不会改变。",
    confirmUnknown: "状态未知：远端服务可能仍在运行，删除不会停止它。确定删除吗？",
    add: "添加服务器",
    remove: "移除服务器",
  },
  "zh-TW": {
    mode: "SSH 工具箱",
    deploy: "伺服器部署",
    title: "SSH 工具箱：將 QAI Appbuilder 部署至遠端裝置",
    close: "關閉",
    instances: "執行個體",
    open: "開啟",
    stop: "停止",
    delete: "刪除",
    refresh: "重新整理",
    blocked: "瀏覽器封鎖了新分頁。",
    openNow: "立即開啟",
    newServer: "新伺服器",
    name: "名稱",
    host: "主機",
    port: "SSH 連接埠",
    appPort: "遠端服務連接埠",
    release: "發行版本",
    releaseHint: "由本機下載後上傳至遠端，僅在首次安裝時使用。",
    releasesLoading: "正在載入版本清單 ...",
    latest: "最新版本",
    dir: "遠端安裝目錄",
    sso: "需要 Okta 登入",
    ssoHint: "遠端連接埠須為 Okta 註冊的連接埠。",
    user: "使用者名稱",
    auth: "驗證方式",
    password: "密碼",
    key: "私密金鑰",
    passphrase: "金鑰通行碼",
    keyPath: "私密金鑰路徑（本機）",
    tunnelHint: "啟動時會自動開啟通道。如需手動建立，請執行：",
    test: "測試連線",
    testing: "連線中 ...",
    connected: "連線成功",
    failed: "連線失敗",
    save: "儲存",
    saved: "已儲存",
    install: "安裝",
    found: "該目錄已安裝",
    unknownVersion: "未知版本",
    isRunning: "執行中，重裝時會先停止",
    keepVersion: "保留現版本，只重跑 setup",
    reinstallKeep: "重裝並保留資料",
    reinstallClean: "全部刪除後重裝",
    confirmClean: "確定刪除遠端整個目錄嗎？對話紀錄、設定和模型都會遺失。",
    cancel: "取消",
    installing: "安裝中 ...",
    start: "啟動",
    starting: "啟動中 ...",
    interrupted: "連線在工作完成前中斷。",
    needPassword: "請在伺服器卡片中填寫密碼後重試。",
    remember: "記住密碼",
    stored: "已儲存，留空即使用",
    emptyHint: "留空則使用本機 SSH 金鑰登入",
    portHint: "遠端服務監聽的連接埠；本機用同一個連接埠號存取它。",
    portBusy: "本機的這個連接埠已被占用。安裝和啟動不受影響，但「開啟」會失敗。",
    state_connecting: "連線中",
    state_installing: "安裝中",
    state_installed: "已安裝",
    state_starting: "啟動中",
    state_running: "執行中",
    state_stopped: "已停止",
    state_failed: "啟動失敗",
    state_install_failed: "安裝失敗",
    state_unknown: "未知",
    busyRemove: "有工作正在進行，請結束後再刪除伺服器。",
    runningRemove: "該伺服器有執行個體正在執行。",
    stopService: "停止服務",
    deleteNow: "直接刪除",
    deleteNote: "刪除只清除本應用儲存的紀錄，不會停止遠端正在執行的服務。",
    confirmServer: "刪除該伺服器及其執行個體紀錄？遠端裝置上的內容不會改變。",
    confirmUnknown: "狀態未知：遠端服務可能仍在執行，刪除不會停止它。確定刪除嗎？",
    add: "新增伺服器",
    remove: "移除伺服器",
  },
};

const CSS = [
  ".sshk{position:fixed;z-index:900;width:min(500px,94vw);overflow-y:auto;padding:var(--space-4);display:flex;flex-direction:column;gap:var(--space-3)}",
  ".sshk-head,.sshk-row,.sshk-btns,.sshk-chips,.sshk-chip,.sshk-banner,.sshk-cardhead{display:flex;align-items:center;gap:var(--space-2)}",
  ".sshk-head{margin:0}.sshk-x{margin-left:auto;background:none;border:none;cursor:pointer;color:var(--text-muted)}",
  ".sshk-chips,.sshk-btns{flex-wrap:wrap}.sshk-chip{padding:3px var(--space-2);border:1px solid var(--border);border-radius:var(--radius-full);font-size:var(--text-xs)}",
  ".sshk-chip button{display:inline-flex;padding:2px;background:none;border:none;cursor:pointer;color:var(--accent)}",
  ".sshk-banner{padding:var(--space-2);border:1px solid var(--accent);border-radius:var(--radius-sm);font-size:var(--text-xs)}",
  ".sshk-found{flex-direction:column;align-items:flex-start}",
  ".sshk-insts{display:flex;flex-wrap:wrap;gap:var(--space-2);padding:var(--space-2) var(--space-3)}.sshk-card>.sshk-found{margin:var(--space-2) var(--space-3)}",
  ".sshk-card{border:1px solid var(--border);border-radius:var(--radius-sm);overflow:hidden;flex-shrink:0}",
  ".sshk-cardhead{padding:var(--space-2) var(--space-3);background:var(--bg-tertiary)}",
  ".sshk-title{flex:1;text-align:left;background:none;border:none;cursor:pointer;color:var(--text-primary)}",
  ".sshk-body{padding:var(--space-3);display:flex;flex-direction:column;gap:var(--space-3);background:var(--bg-secondary)}",
  ".sshk-row{align-items:flex-start}.sshk-field{display:flex;flex-direction:column;gap:var(--space-1);flex:1;min-width:0;font-size:var(--text-xs);color:var(--text-secondary)}",
  ".sshk-hint{margin:0;font-size:var(--text-xs);color:var(--text-secondary)}",
  ".sshk-code{display:block;overflow-x:auto;padding:var(--space-2);background:var(--bg-primary);font-family:var(--font-mono);font-size:var(--text-xs);user-select:all}",
  ".sshk-ok{color:var(--success)}.sshk-err{color:var(--error)}.sshk-ok,.sshk-err{margin:0;font-size:var(--text-xs)}",
  ".sshk-bar{height:3px;background:var(--border)}.sshk-fill{height:100%;background:var(--accent)}",
  ".sshk-log{max-height:220px;overflow-y:auto;margin:0;padding:var(--space-2);background:var(--bg-code);color:var(--code-text);font-family:var(--font-mono);font-size:var(--text-xs);white-space:pre-wrap;word-break:break-all}",
].join("");

function newServer() {
  return {
    id: String(Date.now()) + String(Math.random()).slice(2, 8),
    name: "",
    host: "",
    username: "",
    authMethod: "password",
    authRef: "",
    keyPath: "",
    sshPort: 22,
    remotePort: PORTS[0],
    enableSso: true,
    releaseTag: "",
    installDir: DEFAULT_DIR,
    remember: true,
    hasPassword: false,
    stored: false,
    expanded: true,
    saved: false,
  };
}

// card field -> field of the saved server
const FIELDS = {
  name: "name", host: "host", sshPort: "ssh_port", username: "username", authMethod: "auth_method",
  keyPath: "key_path", remotePort: "remote_port", enableSso: "enable_sso", releaseTag: "release_tag",
  installDir: "install_dir", remember: "remember_password",
};

function fromRecord(record) {
  const server = Object.assign(newServer(), { id: record.id, hasPassword: record.has_password, stored: true, saved: true });
  Object.keys(FIELDS).forEach((key) => {
    server[key] = record[FIELDS[key]];
  });
  return server;
}

const BUSY = ["connecting", "installing", "starting"];

function freshRun() {
  return { log: [], percent: 0, error: "", phase: "", show: false, seen: false, testing: false, ok: false, connectError: "", found: null };
}

// State shared by the toolbar button and the window: closing only hides the window,
// a run goes on and the button shows how far it is.
function makeState(api) {
  return api.vue.reactive({ shown: false, hide: 0, at: null, runs: {} });
}

// Just above the toolbar button; `translateX` keeps it on screen near the right edge.
function place(state) {
  const button = document.querySelector('[data-testid="ssh-toolkit-deploy"]');
  const rect = button && button.getBoundingClientRect();
  const left = rect ? Math.round(rect.left) : 16;
  const bottom = rect ? Math.round(window.innerHeight - rect.top + 8) : 16;
  state.at = {
    left: left + "px",
    bottom: bottom + "px",
    transform: "translateX(min(0px, calc(100vw - " + left + "px - 100% - 8px)))",
    maxHeight: "min(76vh, calc(100vh - " + (bottom + 8) + "px))",
  };
}

function makePanel(api, state) {
  const h = api.vue.h;
  const ref = api.vue.ref;
  const t = (key) => api.i18n.t("ext.ssh_toolkit." + key);
  const json = (path, method, body) =>
    api.http.json(BASE + path, { method: method, body: body ? JSON.stringify(body) : undefined });

  return api.vue.defineComponent({
    name: "SshToolkitPanel",
    props: { open: { type: Boolean, default: false }, shell: { type: String, default: "classic" } },
    emits: ["close"],
    setup(props, context) {
      const servers = ref([]);
      const ports = ref({});
      const removing = ref(""); // id of the server asking what to do with a running instance
      const runs = state.runs;
      const instances = ref([]);
      const releases = ref([]);
      const releaseError = ref("");
      const panelError = ref("");
      const blockedUrl = ref("");

      const runOf = (id) => {
        if (!runs[id]) runs[id] = freshRun();
        return runs[id];
      };

      async function refresh() {
        try {
          instances.value = (await json("/instances", "GET")).instances;
        } catch (error) {
          panelError.value = error.message;
        }
        void checkPorts();
      }

      // Only a warning: a taken port stops "open", not install or start.
      async function checkPorts() {
        const found = {};
        for (const port of PORTS) {
          try {
            found[port] = await json("/local-ports/" + port, "GET");
          } catch (error) {
            return;
          }
        }
        ports.value = found;
      }

      async function loadServers() {
        try {
          const stored = (await json("/servers", "GET")).servers.map(fromRecord);
          servers.value = stored.concat(servers.value);
        } catch (error) {
          panelError.value = error.message;
        }
        if (servers.value.length === 0) servers.value.push(newServer());
      }
      void loadServers();

      async function loadReleases() {
        releaseError.value = "";
        try {
          releases.value = (await json("/releases", "GET")).releases;
        } catch (error) {
          releaseError.value = error.message;
        }
      }

      api.vue.watch(
        () => props.open,
        (open) => {
          state.shown = open;
          if (!open) return;
          place(state);
          void refresh();
          if (releases.value.length === 0) void loadReleases();
        },
        { immediate: true },
      );

      // Hides the window; inputs, logs and running tasks stay. A result that was on
      // screen is no longer flagged on the toolbar button.
      function hide() {
        Object.values(runs).forEach((run) => {
          if (run.phase === "") run.seen = true;
        });
        context.emit("close");
      }
      api.vue.watch(() => state.hide, hide);

      // A click elsewhere does the same as the close button. The toolbar button is
      // left out: it toggles the window itself.
      function onOutside(event) {
        const target = event.target;
        if (!props.open || !(target instanceof Element)) return;
        if (target.closest('[data-testid="ssh-panel"], [data-testid="ssh-toolkit-deploy"]')) return;
        hide();
      }
      // capture, so a page that stops propagation cannot keep the window open
      api.vue.onMounted(() => document.addEventListener("pointerdown", onOutside, true));
      api.vue.onUnmounted(() => document.removeEventListener("pointerdown", onOutside, true));

      // Saves the card; the backend keeps the password only when asked to.
      async function save(server) {
        const body = { password: server.authRef };
        Object.keys(FIELDS).forEach((key) => {
          body[FIELDS[key]] = server[key];
        });
        Object.assign(body, {
          host: server.host.trim(),
          username: server.username.trim(),
          ssh_port: Number(server.sshPort) || 22,
          remote_port: Number(server.remotePort),
          install_dir: server.installDir.trim() || DEFAULT_DIR,
        });
        try {
          const record = await json("/servers/" + server.id, "PUT", body);
          Object.assign(server, { hasPassword: record.has_password, stored: true, saved: true });
          return true;
        } catch (error) {
          runOf(server.id).connectError = error.message;
          return false;
        }
      }

      function openUrl(url) {
        const tab = window.open(url, "_blank");
        if (tab) {
          tab.opener = null;
          blockedUrl.value = "";
        } else {
          blockedUrl.value = url;
        }
      }

      function credentials(server) {
        return {
          host: server.host.trim(),
          ssh_port: Number(server.sshPort) || 22,
          username: server.username.trim(),
          auth_method: server.authMethod,
          auth_ref: server.authRef,
          key_path: server.keyPath,
          server_id: server.id,
        };
      }

      async function testConnect(server) {
        const run = runOf(server.id);
        run.testing = true;
        run.ok = false;
        run.connectError = "";
        try {
          const result = await json("/connect", "POST", credentials(server));
          run.ok = result.success;
          if (!result.success) run.connectError = result.message;
        } catch (error) {
          run.connectError = error.message || t("failed");
        }
        run.testing = false;
      }

      // Install asks first when the directory already holds an installation.
      async function install(server) {
        const run = runOf(server.id);
        Object.assign(run, { found: null, connectError: "", phase: "check" });
        if (!(await save(server))) {
          run.phase = "";
          return;
        }
        try {
          const found = await json("/installation", "POST", Object.assign(credentials(server), {
            remote_install_dir: server.installDir.trim() || DEFAULT_DIR,
          }));
          run.phase = "";
          if (found.state === "installed") run.found = found;
          else stream(server, "install");
        } catch (error) {
          run.phase = "";
          run.connectError = error.message;
        }
      }

      // phase is "install" or "start"; reinstall is "", "keep_data" or "clean"
      async function stream(server, phase, reinstall) {
        const run = runOf(server.id);
        Object.assign(run, { log: [], percent: 0, error: "", connectError: "", phase: phase, show: true, seen: false, found: null });
        // the instance this creates belongs to the saved server
        if (!(await save(server))) {
          run.phase = "";
          return;
        }
        const known = releases.value.some((item) => item.tag === server.releaseTag);
        const body = Object.assign(credentials(server), {
          remote_port: Number(server.remotePort),
          enable_sso: server.enableSso,
          release_tag: known ? server.releaseTag : "",
          remote_install_dir: server.installDir.trim() || DEFAULT_DIR,
          reinstall: reinstall || "",
        });
        let finished = false;
        function end(message) {
          finished = true;
          run.error = message;
          run.phase = "";
          void refresh();
        }
        try {
          api.http.sse(
            BASE + "/" + phase,
            {
              onProgress(data) {
                if (run.log.length === 0) void refresh(); // list the new instance
                run.log.push(data.line);
                run.percent = data.percent;
              },
              onDone(data) {
                run.percent = 100;
                end("");
                if (phase === "start" && data && data.local_url) openUrl(data.local_url);
              },
              onError(error) {
                end(error.message);
              },
              onClose() {
                if (!finished) end(t("interrupted"));
              },
            },
            { method: "POST", body: JSON.stringify(body) },
          );
        } catch (error) {
          end(error.message); // e.g. a front-end build without api.http.sse
        }
      }

      // Sends what the server card holds; the backend adds a remembered password,
      // and without any password SSH tries this computer's keys.
      async function call(instance, path, method) {
        const server = serverOf(instance);
        const usable = server && server.username && (server.authMethod !== "private_key" || server.keyPath);
        try {
          return await json(path, method, usable ? credentials(server) : undefined);
        } catch (error) {
          if (server && !server.authRef && !server.hasPassword && server.authMethod === "password") {
            server.expanded = true;
            panelError.value = error.message + " " + t("needPassword");
          } else if (!panelError.value) {
            panelError.value = error.message;
          }
          return null;
        }
      }

      // Starts the service again if it stopped, then opens the tunnel.
      async function openInstance(instance) {
        panelError.value = "";
        const info = await call(instance, "/instances/" + instance.instance_id + "/tunnel/start", "POST");
        if (info) openUrl(info.local_url);
        void refresh();
      }

      // Asks the remote host whether it is really running.
      async function checkInstance(instance) {
        panelError.value = "";
        await call(instance, "/instances/" + instance.instance_id + "/refresh", "POST");
        void refresh();
      }

      async function stopInstance(instance) {
        panelError.value = "";
        await call(instance, "/instances/" + instance.instance_id, "DELETE");
        void refresh();
      }

      async function removeInstance(instance) {
        panelError.value = "";
        if (instance.state === "unknown" && !window.confirm(t("confirmUnknown"))) return;
        try {
          await json("/instances/" + instance.instance_id + "/record", "DELETE");
        } catch (error) {
          panelError.value = error.message;
        }
        void refresh();
      }

      const instancesOf = (server) => instances.value.filter((item) => item.server_id === server.id);

      function dropCard(server) {
        servers.value = servers.value.filter((item) => item.id !== server.id);
        delete runs[server.id];
        removing.value = "";
      }

      async function deleteServer(server) {
        panelError.value = "";
        if (server.stored) {
          try {
            await json("/servers/" + server.id, "DELETE");
          } catch (error) {
            panelError.value = error.message;
            return;
          }
        }
        dropCard(server);
        void refresh();
      }

      async function removeServer(server) {
        panelError.value = "";
        await refresh();
        const owned = instancesOf(server);
        if (runOf(server.id).phase !== "" || owned.some((item) => BUSY.indexOf(item.state) >= 0)) {
          panelError.value = t("busyRemove");
          return;
        }
        if (owned.some((item) => item.state === "running")) {
          removing.value = server.id;
          return;
        }
        const unknown = owned.some((item) => item.state === "unknown");
        if (owned.length && !window.confirm(t(unknown ? "confirmUnknown" : "confirmServer"))) return;
        await deleteServer(server);
      }

      // Stops what is running and shows the outcome; deleting is a second click.
      async function stopAll(server) {
        removing.value = "";
        panelError.value = "";
        for (const item of instancesOf(server).filter((one) => one.state === "running")) {
          await call(item, "/instances/" + item.instance_id, "DELETE");
          await call(item, "/instances/" + item.instance_id + "/refresh", "POST");
        }
        await refresh();
      }

      function field(label, control) {
        return h("label", { class: "sshk-field" }, [h("span", label), control]);
      }

      function input(server, key, attrs) {
        return h(
          "input",
          Object.assign(
            {
              class: "config-input",
              value: server[key],
              "data-testid": "ssh-" + key,
              onInput: (event) => {
                server[key] = event.target.value;
                server.saved = false;
              },
            },
            attrs || {},
          ),
        );
      }

      function select(server, key, options) {
        return h(
          "select",
          {
            class: "config-input",
            value: server[key],
            "data-testid": "ssh-" + key,
            onChange: (event) => {
              server[key] = event.target.value;
              server.saved = false;
            },
          },
          options.map((option) =>
            h("option", { value: option[0], selected: String(server[key]) === String(option[0]) }, option[1]),
          ),
        );
      }

      function button(label, kind, disabled, onClick, testid) {
        return h(
          "button",
          {
            type: "button",
            class: "rename-dialog-btn rename-dialog-btn--" + kind,
            disabled: disabled,
            "data-testid": testid,
            onClick: onClick,
          },
          label,
        );
      }

      // Taken by something other than this server's own tunnel.
      function portTaken(server) {
        const port = ports.value[Number(server.remotePort)];
        return Boolean(port && port.in_use && !instancesOf(server).some((item) => item.instance_id === port.by_instance));
      }

      function body(server) {
        const run = runOf(server.id);
        const incomplete = !server.host || !server.username;
        const busy = run.phase !== "";
        const keyAuth = server.authMethod === "private_key";
        const releaseOptions = [["", releases.value.length ? t("latest") : t("releasesLoading")]].concat(
          releases.value.map((item) => [item.tag, item.tag]),
        );
        const sshPort = Number(server.sshPort) === 22 ? "" : " -p " + server.sshPort;
        const keyArg = keyAuth && server.keyPath ? " -i " + server.keyPath : "";
        const command =
          "ssh -N" + sshPort + keyArg + " -L " + server.remotePort + ":localhost:" +
          server.remotePort + " " + server.username + "@" + server.host;
        return h("div", { class: "sshk-body" }, [
          field(t("name"), input(server, "name")),
          h("div", { class: "sshk-row" }, [
            field(t("host"), input(server, "host", { placeholder: "192.168.1.100" })),
            field(t("port"), input(server, "sshPort", { type: "number", min: 1, max: 65535 })),
          ]),
          h("div", { class: "sshk-row" }, [
            field(t("user"), input(server, "username", { placeholder: "ubuntu" })),
            field(t("auth"), select(server, "authMethod", [["password", t("password")], ["private_key", t("key")]])),
          ]),
          field(
            keyAuth ? t("passphrase") : t("password"),
            input(server, "authRef", {
              type: "password",
              autocomplete: "current-password",
              placeholder: server.hasPassword ? t("stored") : keyAuth ? "" : t("emptyHint"),
            }),
          ),
          h("label", { class: "sshk-hint" }, [
            h("input", {
              type: "checkbox",
              checked: server.remember,
              "data-testid": "ssh-remember",
              onChange: (event) => {
                server.remember = event.target.checked;
                server.saved = false;
                // forgetting takes effect at once
                if (!server.remember && server.stored) void save(server);
              },
            }),
            " " + t("remember"),
          ]),
          keyAuth ? field(t("keyPath"), input(server, "keyPath", { placeholder: "~/.ssh/id_ed25519" })) : null,
          h("div", { class: "sshk-row" }, [
            field(t("release"), select(server, "releaseTag", releaseOptions)),
            field(t("appPort"), select(server, "remotePort", PORTS.map((port) => [port, port]))),
          ]),
          h("p", { class: "sshk-hint" }, t("portHint")),
          portTaken(server) ? h("p", { class: "sshk-err", "data-testid": "ssh-port-busy" }, t("portBusy")) : null,
          releaseError.value
            ? h("p", { class: "sshk-err" }, releaseError.value)
            : h("p", { class: "sshk-hint" }, t("releaseHint")),
          field(t("dir"), input(server, "installDir", { placeholder: DEFAULT_DIR })),
          h("label", { class: "sshk-hint" }, [
            h("input", {
              type: "checkbox",
              checked: server.enableSso,
              onChange: (event) => {
                server.enableSso = event.target.checked;
                server.saved = false;
              },
            }),
            " " + t("sso"),
          ]),
          h("p", { class: "sshk-hint" }, t("ssoHint")),
          incomplete
            ? null
            : h("div", [h("p", { class: "sshk-hint" }, t("tunnelHint")), h("code", { class: "sshk-code" }, command)]),
          h("div", { class: "sshk-btns" }, [
            button(run.testing ? t("testing") : t("test"), "cancel", incomplete || run.testing, () => testConnect(server), "ssh-connect"),
            button(server.saved ? t("saved") : t("save"), "cancel", incomplete, () => save(server), "ssh-save"),
            button(run.phase === "install" ? t("installing") : t("install"), "confirm", incomplete || busy, () => install(server), "ssh-install"),
            button(run.phase === "start" ? t("starting") : t("start"), "confirm", incomplete || busy, () => stream(server, "start"), "ssh-start"),
          ]),
          run.found
            ? h("div", { class: "sshk-banner sshk-found", "data-testid": "ssh-found" }, [
                h("span", t("found") + " " + (run.found.version ? "v" + run.found.version : t("unknownVersion")) +
                  (run.found.running ? " (" + t("isRunning") + ")" : "")),
                h("div", { class: "sshk-btns" }, [
                  button(t("reinstallKeep"), "confirm", false, () => stream(server, "install", "keep_data"), "ssh-reinstall-keep"),
                  button(t("keepVersion"), "cancel", false, () => stream(server, "install"), "ssh-keep-version"),
                  button(t("reinstallClean"), "cancel", false, () => {
                    if (window.confirm(t("confirmClean"))) stream(server, "install", "clean");
                  }, "ssh-reinstall-clean"),
                  button(t("cancel"), "cancel", false, () => {
                    run.found = null;
                  }, "ssh-found-cancel"),
                ]),
              ])
            : null,
          run.ok ? h("p", { class: "sshk-ok" }, t("connected")) : null,
          run.connectError ? h("p", { class: "sshk-err" }, run.connectError) : null,
          run.show
            ? h("div", [
                h("div", { class: "sshk-bar" }, [h("div", { class: "sshk-fill", style: { width: run.percent + "%" } })]),
                h("pre", {
                  class: "sshk-log",
                  "data-testid": "ssh-log",
                  // keep the newest line in view
                  onVnodeUpdated: (vnode) => {
                    vnode.el.scrollTop = vnode.el.scrollHeight;
                  },
                }, run.log.join("\n")),
                run.error ? h("p", { class: "sshk-err" }, run.error) : null,
              ])
            : null,
        ]);
      }

      function card(server) {
        return h("div", { class: "sshk-card", key: server.id }, [
          h("div", { class: "sshk-cardhead" }, [
            h("button", {
              type: "button",
              class: "sshk-title",
              onClick: () => {
                server.expanded = !server.expanded;
              },
            }, server.name || server.host || t("newServer")),
            h("button", {
              type: "button",
              class: "sshk-x",
              "aria-label": t("remove"),
              "data-testid": "ssh-remove-server",
              onClick: () => removeServer(server),
            }, "✕"),
          ]),
          instancesOf(server).length
            ? h("div", { class: "sshk-insts", "aria-label": t("instances") }, instancesOf(server).map(chip))
            : null,
          removing.value === server.id
            ? h("div", { class: "sshk-banner sshk-found", "data-testid": "ssh-removing" }, [
                h("span", t("runningRemove") + " " + t("deleteNote")),
                h("div", { class: "sshk-btns" }, [
                  button(t("stopService"), "confirm", false, () => stopAll(server), "ssh-remove-stop"),
                  button(t("deleteNow"), "cancel", false, () => deleteServer(server), "ssh-remove-now"),
                  button(t("cancel"), "cancel", false, () => {
                    removing.value = "";
                  }, "ssh-remove-cancel"),
                ]),
              ])
            : null,
          server.expanded ? body(server) : null,
        ]);
      }

      const serverOf = (instance) => servers.value.find((server) => server.id === instance.server_id);

      // The name given on the server card; the host address when there is none.
      function nameOf(instance) {
        const server = serverOf(instance);
        return (server && server.name) || instance.host;
      }

      function iconButton(label, paths, testid, onClick) {
        return h("button", { type: "button", title: label, "aria-label": label, "data-testid": testid, onClick: onClick }, [
          h("svg", { viewBox: "0 0 24 24", width: 14, height: 14, fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", innerHTML: paths }),
        ]);
      }

      // What can be done depends on the state; a busy instance offers nothing.
      function chip(instance) {
        const state = instance.state;
        const id = "ssh-instance-";
        const running = state === "running";
        const busy = BUSY.indexOf(state) >= 0;
        const startable = ["installed", "stopped", "failed"].indexOf(state) >= 0;
        return h("div", { class: "sshk-chip", key: instance.instance_id }, [
          h("span", { title: instance.error_message || instance.host }, nameOf(instance) + ":" + instance.port + " (" + t("state_" + state) + ")"),
          running ? iconButton(t("open"), '<path d="M14 4h6v6M20 4l-9 9M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/>', id + "open", () => openInstance(instance)) : null,
          running ? iconButton(t("stop"), '<rect x="6" y="6" width="12" height="12" rx="1"/>', id + "stop", () => stopInstance(instance)) : null,
          startable ? iconButton(t("start"), '<path d="M7 5l12 7-12 7z"/>', id + "start", () => openInstance(instance)) : null,
          busy ? null : iconButton(t("refresh"), '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6"/>', id + "refresh", () => checkInstance(instance)),
          busy || running ? null : iconButton(t("delete"), '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5"/>', id + "delete", () => removeInstance(instance)),
        ]);
      }

      return () => {
        if (!props.open) return null;
        return h("div", {
          class: "rename-dialog sshk",
          role: "dialog",
          "data-testid": "ssh-panel",
          "aria-label": t("title"),
          style: state.at,
          onKeydown: (event) => {
            if (event.key === "Escape" && !event.isComposing) hide();
          },
        }, [
          h("style", CSS),
          h("div", { class: "rename-dialog-title sshk-head" }, [
            h("span", t("title")),
            h("button", { type: "button", class: "sshk-x", title: t("close"), "aria-label": t("close"), "data-testid": "ssh-close", onClick: hide }, "✕"),
          ]),
          blockedUrl.value
            ? h("div", { class: "sshk-banner" }, [
                h("span", t("blocked")),
                button(t("openNow"), "confirm", false, () => openUrl(blockedUrl.value), "ssh-open-blocked"),
              ])
            : null,
          panelError.value ? h("p", { class: "sshk-err" }, panelError.value) : null,
          servers.value.map(card),
          button("+ " + t("add"), "cancel", false, () => servers.value.push(newServer()), "ssh-add-server"),
        ]);
      };
    },
  });
}

const ICON = '<rect x="2" y="3" width="20" height="15" rx="2"/><path d="M6 8l4 4-4 4M12 16h6"/>';

// Drawn in the composer while the extension is selected from the Extension menu.
function makeToolbar(api, state) {
  const h = api.vue.h;
  const t = (key) => api.i18n.t("ext.ssh_toolkit." + key);
  const icon = () =>
    h("svg", { viewBox: "0 0 24 24", width: 14, height: 14, fill: "none", stroke: "currentColor", "stroke-width": 2, innerHTML: ICON });
  return api.vue.defineComponent({
    name: "SshToolkitToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      // Leaving the extension (or switching chat tab) hides the window; a run goes on.
      api.vue.onUnmounted(() => {
        if (state.shown) state.hide += 1;
      });
      // "40%" while running, then how it ended until the window has been looked at.
      function status() {
        const runs = Object.values(state.runs);
        const running = runs.find((run) => run.phase !== "");
        if (running) return " · " + running.percent + "%";
        const ended = runs.filter((run) => run.show && !run.seen);
        if (ended.length === 0) return "";
        return ended.some((run) => run.error) ? " · ✗" : " · ✓";
      }
      return () => {
        const classic = props.shell === "classic";
        const tucked = !state.shown && status() !== "";
        return h("div", { class: classic ? "rit-left" : "sub-wrap", "data-testid": "mode-frame-ssh-toolkit" }, [
          props.exitable
            ? h("button", {
                type: "button", class: classic ? "rit-mode-badge" : "sub-btn", "data-testid": "mode-frame-exit",
                title: t("mode"), onClick: () => props.exit(),
              }, [icon(), h("span", t("mode")), h("span", { class: "rit-close" }, "✕")])
            : null,
          h("span", { class: "rit-sep" }),
          h("button", {
            type: "button",
            class: (classic ? "rit-btn" : "sub-btn") + (state.shown ? " rit-btn--active" : ""),
            style: tucked ? { borderStyle: "dashed", borderColor: "var(--accent)" } : undefined,
            "aria-pressed": String(state.shown),
            "data-testid": "ssh-toolkit-deploy",
            title: t("title"),
            onClick: () => {
              if (state.shown) state.hide += 1;
              else api.overlays.open(PANEL, {});
            },
          }, [icon(), h("span", t("deploy") + status())]),
        ]);
      };
    },
  });
}

export function activate(api) {
  const messages = {};
  Object.keys(MESSAGES).forEach((locale) => {
    messages[locale] = { ext: { ssh_toolkit: MESSAGES[locale] } };
  });
  api.i18n.merge(messages);
  const state = makeState(api);
  // not dismissible by the host: the window handles outside clicks itself (see onOutside)
  api.overlays.register({ id: PANEL, component: makePanel(api, state), dismissible: false });
  const Toolbar = makeToolbar(api, state);
  api.modes.register({
    id: "ssh-toolkit",
    toolbarKey: "ssh_toolkit",
    labelKey: "ext.ssh_toolkit.mode",
    icon: { classic: ICON, terminal: ICON },
    toolbar: { classic: Toolbar, terminal: Toolbar },
  });
}

export default { id: "ssh-toolkit", activate };
