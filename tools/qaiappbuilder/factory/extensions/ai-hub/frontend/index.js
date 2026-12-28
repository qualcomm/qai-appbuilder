// ---------------------------------------------------------------------
// Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
// SPDX-License-Identifier: BSD-3-Clause
// ---------------------------------------------------------------------

// Model Center: one window for Model Hub (public packages), AI Hub (cloud compile and
// profile) and the settings both use.

const BASE = "/api/ext/ai-hub";
const PANEL = "ai-hub:panel";
const CONFIG = "/api/extensions/ai-hub/config";
const PREFIX = "ext.ai_hub.";
const RUNTIMES = ["", "qnn_dlc", "qnn_context_binary", "tflite", "onnx", "precompiled_qnn_onnx"];
// source formats that AI Hub can compile
const COMPILABLE = ["ONNX", "AIMET ONNX", "TorchScript", "Torch exported program"];
const HUB_TABS = ["hubModels", "hubTasks"];
const CLOUD_TABS = ["models", "devices", "compile", "profile", "tasks"];
const sectionOf = (tab) => (tab === "settings" ? "settings" : HUB_TABS.includes(tab) ? "hub" : "cloud");
// local files each job accepts; the server checks the same lists
const SUFFIXES = {
  compile: [".onnx", ".pt", ".pt2", ".onnx.zip"],
  profile: [".onnx", ".onnx.zip", ".tflite", ".dlc", ".bin"],
};
// source models the model-builder skill converts on this computer
const CONVERTIBLE = [".onnx", ".pt", ".pt2"];
// prebuilt NPU models the model-hub skill packs for App Builder as they are
const PACKABLE = [".dlc", ".bin"];
const PRECISIONS = ["fp32", "fp16", "w8a16", "w8a8", "w8a8b8", "w4a16", "w4a8"];
// a context binary only runs on the HTP version it was built for
const HTP_DEVICES = [
  ["v81", "Snapdragon X2 Elite / 8 Elite Gen 5"],
  ["v79", "Snapdragon 8 Elite"],
  ["v75", "Snapdragon 8 Gen 3"],
  ["v73", "Snapdragon X Elite / X Plus / 8 Gen 2"],
  ["v69", "Snapdragon 8 Gen 1"],
  ["v68", "QCM6490 / 8cx Gen 3"],
];
const HOST_HTP = {
  "qualcomm-snapdragon-x-elite": "v73",
  "qualcomm-snapdragon-x-plus-8-core": "v73",
  "qualcomm-snapdragon-x2-elite": "v81",
};
// integer quantization needs calibration data
const needsDataset = (precision) => precision.startsWith("w");

const EN = {
  hubModels: "Public models", hubTasks: "Downloads", hubSearch: "Search model name or ID", allUses: "All use cases", hubEmpty: "No matching models.",
  colUse: "Use case", colRuntime: "Formats", packages: "Packages", unavailable: "No download", release: "Model library version", latest: "Latest",
  noVersions: "The version list could not be read. Choose Refresh to try again.", hubBack: "Back to models",
  thisChip: "This computer", allChips: "All chips", noPackages: "No package for this chip. Choose All chips to see the others.",
  anyChip: "Any", colFormat: "Format", colPrecision: "Precision", downloaded: "Downloaded", cloudCompile: "Cloud compile", cloudProfile: "Cloud profile",
  localConvert: "Convert on this computer", importApp: "Import into App Builder", importHint: "The chat packs this downloaded model for App Builder, then you import the folder it reports. Models made of several files (speech models, for example) may need extra steps.", askImport: "Use the model-hub skill to pack this downloaded AI Hub model for App Builder: do not download it again; normalize it (Step 6.5), export and validate app_pack, and end with the model folder so that I can import it", precision: "Quantization precision", dataset: "Calibration data", pickFolder: "Folder...", pickDataset: "File...", publish: "Publish to App Builder", target: "Target device", thisComputer: "This computer", dlcOnly: "Not set: DLC only", askLocal: "Target device: this computer, HTP", askHtp: "Target HTP version, for --htp_version of the context binary", askDlc: "No target device: produce the DLC only, no context binary (.bin).", fillChat: "Put in chat", convertHint: "The request is put in the chat box for Model Builder; nothing runs until you send it.", datasetHint: "Real and varied samples. Left empty, you are asked for them in the chat.", askConvert: "Use the model-builder skill to convert the model", askPrecision: "Precision", askDataset: "Use this calibration data", askPublish: "After the conversion, import the model into App Builder.", askNoPublish: "Only convert; do not import it into App Builder.",
  searchDownloads: "Search model, format or state", noDownloads: "No downloads yet.", cancel: "Cancel", s_unpacking: "Unpacking",
  confirmClearDownloads: "Delete all finished download records? Downloaded files are kept.",
  mode: "Model Center", site: "Site", china: "China", global: "Global",
  models: "Models", compile: "Compile", profile: "Profile", tasks: "Tasks", close: "Close",
  noToken: "No API key for this site. Add it in Settings.",
  settings: "Settings", devices: "Devices", colSystem: "System", colChip: "Chipset", searchDevices: "Search name, system, HTP or chipset", noDevices: "No matching devices.", keyChina: "China site (aihub.qualcomm.cn)", keyGlobal: "Global site (aihub.qualcomm.com)",
  keySaved: "Saved. Enter a new key to replace it.", checking: "Checking the saved key...",
  delKey: "Delete key", confirmDelKey: "Delete the saved API key of this site?", keyUnset: "Not set", save: "Save", apiKeys: "API keys", downloadDir: "Download folder", savedOk: "Saved",
  dirHint: "Used by both Model Hub and AI Hub. Chat can only upload model files from this folder. Empty uses the models folder in the model workspace.",
  dirInvalid: "Enter a full path, such as C:/WoS_AI",
  keyOk: "Key verified", keyHint: "Copy the key from your AI Hub account page.", getKey: "Open account page",
  search: "Search model ID, name or device", allTypes: "All types", intermediate: "Show intermediate files",
  refresh: "Refresh", loading: "Loading...", empty: "No models found.",
  colId: "Model ID", colName: "Model name", colType: "Type", colDevice: "Target device",
  unknown: "Unknown", middle: "intermediate", copy: "Click to copy", copied: "Copied", copyFailed: "Cannot copy here, select the ID by hand", download: "Download", use: "Profile",
  total: "total", prev: "Previous", next: "Next",
  source: "Model source", fromFile: "Local file", fromCloud: "AI Hub model", filePath: "Model file (full path)", browse: "Browse...", accepts: "Accepted", cloudId: "Model ID", device: "Device", chooseDevice: "Choose a device",
  name: "Model name (optional)", runtime: "Target runtime", auto: "Platform default",
  specs: "Input shapes (e.g. image:1,3,224,224)", submit: "Submit",
  upload: "A local file is uploaded to AI Hub.",
  noTasks: "No tasks yet.", searchTasks: "Search name, device, model ID or state", noMatch: "No matching tasks.", allKinds: "All tasks", startedOn: "started", noticeDone: "done", noticeFailed: "failed",
  remove: "Delete", clear: "Clear finished", report: "Download report", view: "View result", back: "Back to tasks", loadAgain: "Subsequent load", metrics: "Inference metrics", minTime: "Minimum inference time", peakMem: "Peak memory", units: "Compute units (layers)", details: "Detailed metrics", stage: "Stage", time: "Time", memoryCol: "Memory", compileStage: "Compilation", firstStage: "First app load", warmStage: "Subsequent app load", inferStage: "Inference", minimum: "min", median: "median", runs: "runs",
  confirmRemove: "Delete this task record? Its profile report is deleted too.",
  confirmClear: "Delete all finished task records of this site and their profile reports? Downloaded models are kept.", tasksHint: "Compile, profile and download jobs, submitted here or from chat.", openWeb: "Open in AI Hub", inference: "Inference", memory: "Peak memory",
  load: "First / warm load", layers: "Layers", saved: "Saved to",
  s_preparing: "Preparing", s_uploading: "Uploading", s_running: "Running", s_done: "Done",
  s_failed: "Failed", s_canceled: "Canceled",
};

const ZH_CN = {
  hubModels: "公开模型", hubTasks: "下载记录", hubSearch: "搜索模型名称或 ID", allUses: "全部用途", hubEmpty: "没有匹配的模型。",
  colUse: "用途", colRuntime: "格式", packages: "查看下载包", unavailable: "不可下载", release: "模型库版本", latest: "最新",
  noVersions: "版本列表读取失败,请点“刷新”重试。", hubBack: "返回模型列表",
  thisChip: "本机芯片", allChips: "全部芯片", noPackages: "没有适合该芯片的包。选择“全部芯片”查看其他包。",
  anyChip: "通用", colFormat: "格式", colPrecision: "精度", downloaded: "已下载", cloudCompile: "云端编译", cloudProfile: "云端测速",
  localConvert: "本地转换", importApp: "导入 App Builder", importHint: "由对话把这个已下载的模型打包给 App Builder,完成后导入它给出的目录。由多个文件组成的模型(例如语音模型)可能需要额外步骤。", askImport: "用 model-hub 技能把这个已下载的 AI Hub 模型打包给 App Builder:不要重新下载,做格式归一化(Step 6.5),导出并校验 app_pack,最后给出模型目录,方便我导入", precision: "量化精度", dataset: "校准数据集", pickFolder: "选文件夹...", pickDataset: "选文件...", publish: "发布到 App Builder", target: "目标设备", thisComputer: "本机", dlcOnly: "不指定:只生成 DLC", askLocal: "目标设备是本机,HTP 版本", askHtp: "目标 HTP 版本(生成 context binary 时用作 --htp_version)", askDlc: "不指定目标设备:只生成 DLC,不生成 context binary(.bin)。", fillChat: "填入对话框", convertHint: "请求会填到对话框里交给 Model Builder,您发送后才开始执行。", datasetHint: "请使用真实、多样的样本。留空时会在对话中向您询问。", askConvert: "请使用 model-builder 技能转换模型", askPrecision: "精度", askDataset: "使用这些数据做校准", askPublish: "转换完成后导入 App Builder。", askNoPublish: "只做转换,不要导入 App Builder。",
  searchDownloads: "搜索模型、格式或状态", noDownloads: "还没有下载记录。", cancel: "取消", s_unpacking: "解压中",
  confirmClearDownloads: "删除所有已结束的下载记录?已下载的文件会保留。",
  mode: "模型中心", site: "站点", china: "中国站", global: "全球站",
  models: "模型", compile: "编译", profile: "测速", tasks: "任务", close: "关闭",
  noToken: "该站点还没有 API Key,请在“设置”里填写。",
  settings: "设置", devices: "设备", colSystem: "系统", colChip: "芯片", searchDevices: "搜索名称、系统、HTP 或芯片", noDevices: "没有匹配的设备。", keyChina: "中国站(aihub.qualcomm.cn)", keyGlobal: "全球站(aihub.qualcomm.com)",
  keySaved: "已保存。输入新的 Key 可替换。", checking: "正在验证已保存的 Key...",
  delKey: "删除 Key", confirmDelKey: "删除该站点已保存的 API Key?", keyUnset: "未设置", save: "保存", apiKeys: "API Key", downloadDir: "下载目录", savedOk: "已保存",
  dirHint: "Model Hub 和 AI Hub 下载的模型都保存在这里;聊天里也只能上传该目录下的模型文件。留空则使用工作区目录下的 models 文件夹。",
  dirInvalid: "请输入完整路径,例如 C:/WoS_AI",
  keyOk: "Key 验证通过", keyHint: "Key 在 AI Hub 账号页面复制。", getKey: "打开账号页面",
  search: "搜索 Model ID、模型名称或设备", allTypes: "全部类型", intermediate: "显示中间文件",
  refresh: "刷新", loading: "加载中...", empty: "没有找到模型。",
  colId: "Model ID", colName: "模型名称", colType: "类型", colDevice: "目标设备",
  unknown: "未知", middle: "中间", copy: "点击复制", copied: "已复制", copyFailed: "无法自动复制,请手动选中", download: "下载", use: "测速",
  total: "条", prev: "上一页", next: "下一页",
  source: "模型来源", fromFile: "本地文件", fromCloud: "AI Hub 云端模型", filePath: "模型文件(完整路径)", browse: "浏览...", accepts: "支持", cloudId: "Model ID", device: "设备", chooseDevice: "请选择设备",
  name: "模型名称(可选)", runtime: "目标运行时", auto: "平台默认",
  specs: "输入尺寸(如 image:1,3,224,224)", submit: "提交",
  upload: "本地文件会上传到 AI Hub。",
  noTasks: "还没有任务。", searchTasks: "搜索名称、设备、Model ID 或状态", noMatch: "没有匹配的任务。", allKinds: "全部任务", startedOn: "启动于", noticeDone: "完成", noticeFailed: "失败",
  remove: "删除", clear: "清空已结束", report: "下载报告", view: "查看结果", back: "返回任务列表", loadAgain: "再次加载", metrics: "推理指标", minTime: "最短推理耗时", peakMem: "峰值内存", units: "计算单元(层数)", details: "详细指标", stage: "阶段", time: "耗时", memoryCol: "内存", compileStage: "编译", firstStage: "首次加载", warmStage: "再次加载", inferStage: "推理", minimum: "最小", median: "中位数", runs: "次",
  confirmRemove: "删除这条任务记录?它的测速报告会一起删除。",
  confirmClear: "删除当前站点所有已结束的任务记录和测速报告?已下载的模型会保留。", tasksHint: "这里是编译、测速和下载任务的记录(界面和聊天里提交的都在内)。", openWeb: "在 AI Hub 中查看", inference: "推理耗时", memory: "峰值内存",
  load: "首次 / 再次加载", layers: "运行单元层数", saved: "已保存到",
  s_preparing: "准备中", s_uploading: "上传中", s_running: "运行中", s_done: "完成",
  s_failed: "失败", s_canceled: "已取消",
};

const ZH_TW = {
  hubModels: "公開模型", hubTasks: "下載紀錄", hubSearch: "搜尋模型名稱或 ID", allUses: "全部用途", hubEmpty: "沒有符合的模型。",
  colUse: "用途", colRuntime: "格式", packages: "查看下載套件", unavailable: "無法下載", release: "模型庫版本", latest: "最新",
  noVersions: "版本清單讀取失敗,請按「重新整理」重試。", hubBack: "返回模型清單",
  thisChip: "本機晶片", allChips: "全部晶片", noPackages: "沒有適合該晶片的套件。選擇「全部晶片」查看其他套件。",
  anyChip: "通用", colFormat: "格式", colPrecision: "精度", downloaded: "已下載", cloudCompile: "雲端編譯", cloudProfile: "雲端測速",
  localConvert: "本地轉換", importApp: "匯入 App Builder", importHint: "由對話把這個已下載的模型打包給 App Builder,完成後匯入它給出的資料夾。由多個檔案組成的模型(例如語音模型)可能需要額外步驟。", askImport: "用 model-hub 技能把這個已下載的 AI Hub 模型打包給 App Builder:不要重新下載,做格式正規化(Step 6.5),匯出並驗證 app_pack,最後給出模型資料夾,方便我匯入", precision: "量化精度", dataset: "校準資料集", pickFolder: "選資料夾...", pickDataset: "選檔案...", publish: "發佈到 App Builder", target: "目標裝置", thisComputer: "本機", dlcOnly: "不指定:只產生 DLC", askLocal: "目標裝置是本機,HTP 版本", askHtp: "目標 HTP 版本(產生 context binary 時用作 --htp_version)", askDlc: "不指定目標裝置:只產生 DLC,不產生 context binary(.bin)。", fillChat: "填入對話框", convertHint: "請求會填到對話框裡交給 Model Builder,您送出後才開始執行。", datasetHint: "請使用真實、多樣的樣本。留空時會在對話中向您詢問。", askConvert: "請使用 model-builder 技能轉換模型", askPrecision: "精度", askDataset: "使用這些資料做校準", askPublish: "轉換完成後匯入 App Builder。", askNoPublish: "只做轉換,不要匯入 App Builder。",
  searchDownloads: "搜尋模型、格式或狀態", noDownloads: "尚無下載紀錄。", cancel: "取消", s_unpacking: "解壓中",
  confirmClearDownloads: "刪除所有已結束的下載紀錄?已下載的檔案會保留。",
  mode: "模型中心", site: "站點", china: "中國站", global: "全球站",
  models: "模型", compile: "編譯", profile: "測速", tasks: "任務", close: "關閉",
  noToken: "該站點尚無 API Key,請在「設定」裡填寫。",
  settings: "設定", devices: "裝置", colSystem: "系統", colChip: "晶片", searchDevices: "搜尋名稱、系統、HTP 或晶片", noDevices: "沒有符合的裝置。", keyChina: "中國站(aihub.qualcomm.cn)", keyGlobal: "全球站(aihub.qualcomm.com)",
  keySaved: "已儲存。輸入新的 Key 可取代。", checking: "正在驗證已儲存的 Key...",
  delKey: "刪除 Key", confirmDelKey: "刪除該站點已儲存的 API Key?", keyUnset: "未設定", save: "儲存", apiKeys: "API Key", downloadDir: "下載目錄", savedOk: "已儲存",
  dirHint: "Model Hub 和 AI Hub 下載的模型都儲存在這裡;聊天中也只能上傳該目錄下的模型檔案。留空則使用工作區目錄下的 models 資料夾。",
  dirInvalid: "請輸入完整路徑,例如 C:/WoS_AI",
  keyOk: "Key 驗證通過", keyHint: "Key 在 AI Hub 帳號頁面複製。", getKey: "開啟帳號頁面",
  search: "搜尋 Model ID、模型名稱或裝置", allTypes: "全部類型", intermediate: "顯示中間檔案",
  refresh: "重新整理", loading: "載入中...", empty: "找不到模型。",
  colId: "Model ID", colName: "模型名稱", colType: "類型", colDevice: "目標裝置",
  unknown: "未知", middle: "中間", copy: "點擊複製", copied: "已複製", copyFailed: "無法自動複製,請手動選取", download: "下載", use: "測速",
  total: "筆", prev: "上一頁", next: "下一頁",
  source: "模型來源", fromFile: "本機檔案", fromCloud: "AI Hub 雲端模型", filePath: "模型檔案(完整路徑)", browse: "瀏覽...", accepts: "支援", cloudId: "Model ID", device: "裝置", chooseDevice: "請選擇裝置",
  name: "模型名稱(選填)", runtime: "目標執行環境", auto: "平台預設",
  specs: "輸入尺寸(如 image:1,3,224,224)", submit: "提交",
  upload: "本機檔案會上傳到 AI Hub。",
  noTasks: "尚無任務。", searchTasks: "搜尋名稱、裝置、Model ID 或狀態", noMatch: "沒有符合的任務。", allKinds: "全部任務", startedOn: "啟動於", noticeDone: "完成", noticeFailed: "失敗",
  remove: "刪除", clear: "清空已結束", report: "下載報告", view: "查看結果", back: "返回任務清單", loadAgain: "再次載入", metrics: "推論指標", minTime: "最短推論耗時", peakMem: "峰值記憶體", units: "運算單元(層數)", details: "詳細指標", stage: "階段", time: "耗時", memoryCol: "記憶體", compileStage: "編譯", firstStage: "首次載入", warmStage: "再次載入", inferStage: "推論", minimum: "最小", median: "中位數", runs: "次",
  confirmRemove: "刪除這筆任務紀錄?它的測速報告會一併刪除。",
  confirmClear: "刪除目前站點所有已結束的任務紀錄和測速報告?已下載的模型會保留。", tasksHint: "這裡是編譯、測速和下載任務的紀錄(介面和聊天中提交的都包含在內)。", openWeb: "在 AI Hub 中查看", inference: "推理耗時", memory: "峰值記憶體",
  load: "首次 / 再次載入", layers: "執行單元層數", saved: "已儲存到",
  s_preparing: "準備中", s_uploading: "上傳中", s_running: "執行中", s_done: "完成",
  s_failed: "失敗", s_canceled: "已取消",
};

const CSS = [
  // centred unless the app anchors it above a toolbar button (its rules win with !important)
  ".aih{position:fixed;top:50%;left:50%;transform:translate(-50%,-50%);z-index:900;width:760px;max-width:92vw;height:640px;max-height:70vh;box-sizing:border-box;display:flex;flex-direction:column;gap:8px}",
  ".aih-head,.aih-row,.aih-tabs{display:flex;gap:8px;align-items:center;flex-wrap:wrap}",
  ".aih-head{justify-content:space-between}",
  ".aih-task{display:flex;gap:8px;align-items:flex-start}",
  // text lines are as high as the icon rows and equally spaced, so the two sides line up
  ".aih-task-main{flex:1;min-width:0;display:flex;flex-direction:column;gap:8px;line-height:24px}",
  ".aih-task-main>.aih-row{min-height:24px}",
  ".aih-actions{display:flex;flex-direction:column;gap:8px;align-items:flex-end}",
  ".aih-actions-row{display:flex;gap:6px}",
  ".aih-cell{justify-content:flex-end}",
  ".aih-result{display:flex;flex-wrap:wrap;column-gap:24px}",
  ".aih-metrics{display:flex;flex-wrap:wrap;gap:8px}",
  ".aih-metric{flex:1;min-width:150px;display:flex;flex-direction:column;align-items:center;gap:4px;border:1px solid var(--border);border-radius:6px;padding:10px}",
  ".aih-metric strong{font-size:20px}",
  ".aih-chart{display:block;color:var(--accent)}",
  // .rit-btn in the selector: its padding would otherwise win and squeeze the icon
  ".aih .rit-btn.aih-icon{display:inline-flex;align-items:center;justify-content:center;width:28px;height:24px;box-sizing:border-box;padding:0;color:inherit}",
  ".aih-icon svg{flex-shrink:0}",
  // beside the search box: a square as high as a text button
  ".aih .rit-btn.aih-icon.aih-tool{width:27px;height:27px;flex-shrink:0}",
  ".aih-bar{border-bottom:1px solid var(--border);flex-wrap:nowrap}",
  ".aih .aih-tabs{gap:2px}",
  ".aih .aih-tab{background:none;border:0;border-bottom:2px solid transparent;border-radius:6px 6px 0 0;padding:6px 12px;cursor:pointer;color:var(--text-secondary)}",
  ".aih .aih-tab:hover{background:var(--accent-muted)}",
  ".aih .aih-tab--active{color:var(--accent);background:var(--accent-light);border-bottom-color:var(--accent);font-weight:600}",
  ".aih-open--active{color:var(--accent);background:var(--accent-light)}",
  ".aih-body{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:8px}",
  ".aih-body>*{flex-shrink:0}",
  ".aih .aih-pager{margin-top:auto}",
  ".aih-sticky{position:sticky;top:0;z-index:1;display:flex;flex-direction:column;gap:8px;background:var(--bg-secondary);padding-bottom:4px}",
  ".aih .aih-busy{margin-left:auto}",
  ".aih .rit-btn{border:1px solid var(--border-light);border-radius:6px;padding:3px 10px;cursor:pointer}",
  ".aih .rit-btn:hover:not(:disabled){border-color:var(--accent);background:var(--accent-muted)}",
  ".aih .rit-btn:disabled{opacity:.45;cursor:default}",
  ".aih .aih-foot .rit-btn{min-width:88px;justify-content:center;padding:6px 18px;border-color:var(--accent);color:var(--accent)}",
  ".aih .aih-foot .rit-btn:disabled{border-color:var(--border-light);color:var(--text-secondary)}",
  ".aih-foot{display:flex;justify-content:flex-end;align-items:center;gap:8px;border-top:1px solid var(--border);padding-top:8px}",
  ".aih table{width:100%;border-collapse:collapse;font-size:12px}",
  ".aih th,.aih td{text-align:left;padding:4px 6px;border-bottom:1px solid rgba(128,128,128,.25)}",
  ".aih-row .config-input{width:auto}",
  ".aih-row .aih-grow{flex:1;min-width:200px}",
  ".aih-err{color:#d9534f;font-size:12px;margin:0}",
  ".aih-hint{opacity:.7;font-size:12px;margin:0}",
  ".aih-ok{color:#4caf50;font-size:12px;margin:0}",
  ".aih-card{border:1px solid rgba(128,128,128,.3);border-radius:6px;padding:8px;font-size:12px}",
  ".aih-field{display:flex;flex-direction:column;gap:4px;font-size:12px}",
  ".aih-id{cursor:pointer;text-decoration:underline dotted}",
  // compile and profile: label beside its control, so the form fits without scrolling
  ".aih-form .aih-field{flex-direction:row;align-items:center;gap:8px}",
  ".aih-form .aih-field>span{width:150px;flex-shrink:0}",
  ".aih-form .aih-field>.config-input,.aih-form .aih-field>.aih-row{flex:1;min-width:0}",
  ".aih-form .config-input{padding-top:5px;padding-bottom:5px}",
  ".aih-form .aih-field>[data-testid=aih-source]{flex:0 0 220px}",
  ".aih-form>p{margin-left:158px}",
  ".aih-foot>.aih-err{margin-right:auto}",
  ".aih-x{background:none;border:0;cursor:pointer;color:inherit}",
  ".aih progress{width:100%}",
  ".aih-download{display:flex;flex-direction:column;gap:8px}",
  ".aih-end{margin-left:auto}",
  ".aih-card code{word-break:break-all}",
  ".aih-title{padding:6px 0}",
].join("");

const words = (value) => String(value || "").split("_").join(" ");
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

// 24x24 outlines, drawn with the text colour
const ICONS = {
  open: "M14 4h6v6M20 4l-9 9M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5",
  download: "M12 4v11M7 10l5 5 5-5M5 20h14",
  publish: "M12 16V5M7 10l5-5 5 5M5 20h14",
  convert: "M4 8h14l-4-4M20 16H6l4 4",
  profile: "M4 18a8 8 0 1 1 16 0M12 18l4-5",
  report: "M6 3h8l4 4v14H6zM14 3v4h4M12 11v6M9 14l3 3 3-3",
  view: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  compile: "M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16",
  refresh: "M20 11a8 8 0 0 0-14-4L4 9M4 4v5h5M4 13a8 8 0 0 0 14 4l2-2M20 20v-5h-5",
  clear: "M20 4l-8 8M9 9l6 6M9 9c-1 2-3 3-6 3l9 9c0-3 1-5 3-6M7 15l3-2M10 18l2-3",
  cancel: "M6 6l12 12M18 6L6 18",
  remove: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5",
};

// the report counts microseconds and bytes
const millis = (us) => (Number.isFinite(us) ? (us * 0.001).toFixed(1) + " ms" : "-");
const BYTES_TO_MB = 9.5367431640625e-7;
const memoryRange = (range) => {
  if (!range || range.length !== 2) return "-";
  const low = Math.round(range[0] * BYTES_TO_MB);
  const high = Math.round(range[1] * BYTES_TO_MB);
  return low === high ? high + " MB" : low + " - " + high + " MB";
};
const median = (values) => {
  const sorted = values.slice().sort((a, b) => a - b);
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) * 0.5;
};

function makeState(api) {
  const { ref, reactive } = api.vue;
  return {
    shown: ref(false),
    tab: ref("hubModels"),
    last: { hub: "hubModels", cloud: "models" }, // the tab each button returns to
    siteDraft: ref("global"), // chosen on the settings page, stored by Save
    chipset: ref(""),
    release: ref(""),
    hubList: ref(null),
    hubFilter: reactive({ q: "", use: "", page: 1 }),
    hubModel: ref(null), // the packages of one model, shown instead of the list
    convert: ref(null), // the local conversion form, shown instead of a Model Hub tab
    importing: ref(""), // the downloaded file being confirmed for App Builder, shown the same way
    chip: ref(""), // "" = this computer, "all" = every chip
    downloads: ref([]),
    downloadPage: ref({ page: 1, pages: 1, total: 0, active: false }),
    downloadFilter: reactive({ q: "", page: 1 }),
    releases: ref([]),
    releasesFailed: ref(false),
    site: ref("global"),
    hasToken: ref(true),
    saved: ref({}),
    copied: ref(null),
    keys: reactive({ china: "", global: "" }),
    checks: ref({}),
    dir: ref(""),
    savedDir: ref(""),
    savedOk: ref(false),
    devices: ref([]),
    tasks: ref([]),
    deviceFilter: reactive({ q: "", page: 1 }),
    taskPage: ref({ page: 1, pages: 1, total: 0, active: false }),
    taskFilter: reactive({ kind: "", q: "", page: 1 }),
    detail: ref(null), // the profile report shown instead of the task list
    error: ref(""),
    busy: ref(false),
    list: ref(null),
    filter: reactive({ q: "", type: "", intermediate: false, page: 1 }),
    form: reactive({ source: "file", file: "", id: "", device: "", name: "", runtime: "qnn_dlc", specs: "" }),
  };
}

// "Copy as path" in Explorer adds quotes, which a Windows path cannot contain
const modelOf = (form) => (form.source === "file" ? form.file.split('"').join("") : form.id).trim();
const accepted = (form, kind) => form.source !== "file" || SUFFIXES[kind].some((s) => modelOf(form).toLowerCase().endsWith(s));

function makeActions(api, state) {
  async function call(path, body, method) {
    const init = body ? { method: method || "POST", body: JSON.stringify(body) } : method ? { method: method } : {};
    return api.http.json(BASE + path, init);
  }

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
    state.site.value = host.default_site;
    state.hasToken.value = !!host.has_token[host.default_site];
    state.saved.value = host.has_token;
    state.savedDir.value = host.download_dir;
    state.dir.value = host.download_dir;
    state.siteDraft.value = host.default_site;
    state.chipset.value = host.chipset || "";
    state.release.value = host.release || "";
  }

  async function loadHubModels(refresh) {
    const f = state.hubFilter;
    const query = new URLSearchParams({ q: f.q, use_case: f.use, page: f.page, page_size: 10, refresh: !!refresh });
    await guard(async () => { state.hubList.value = await call("/hub/models?" + query.toString()); });
  }

  // the list is only for choosing: without it the current choice still works
  async function loadReleases() {
    try {
      state.releases.value = (await call("/hub/releases")).items || [];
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
      state.hubModel.value = null;
      state.hubList.value = null;
      state.hubFilter.page = 1;
    });
    if (!state.error.value) await loadHubModels(false);
  }

  async function loadPackages(id) {
    const chipset = state.chip.value === "all" ? "" : state.chipset.value;
    await guard(async () => {
      state.hubModel.value = await call("/hub/models/" + encodeURIComponent(id) + "/packages?chipset=" + encodeURIComponent(chipset));
    });
  }

  async function loadDownloads() {
    try {
      const result = await call("/hub/tasks?" + new URLSearchParams(state.downloadFilter).toString());
      state.downloads.value = result.items;
      state.downloadPage.value = result;
      state.downloadFilter.page = result.page;
    } catch (err) {
      state.error.value = (err && err.message) || String(err);
    }
  }

  async function downloadPackage(file) {
    await guard(async () => {
      await call("/hub/downloads", { model_id: state.hubModel.value.model_id, file: file });
      state.downloadFilter.q = "";
      state.downloadFilter.page = 1;
      state.tab.value = "hubTasks";
      state.last.hub = "hubTasks";
      await loadDownloads();
    });
  }

  async function changeDownload(id, what) {
    if (what === "clear" && !window.confirm(api.i18n.t(PREFIX + "confirmClearDownloads"))) return;
    await guard(async () => {
      if (what === "cancel") await call("/hub/tasks/" + id + "/cancel", null, "POST");
      else await call("/hub/tasks" + (what === "clear" ? "" : "/" + id), null, "DELETE");
      await loadDownloads();
    });
  }

  async function loadModels(refresh) {
    const f = state.filter;
    const query = new URLSearchParams({
      site: state.site.value, q: f.q, type: f.type,
      show_intermediate: f.intermediate, page: f.page, page_size: 10, refresh: !!refresh,
    });
    await guard(async () => { state.list.value = await call("/models?" + query.toString()); });
  }

  async function loadDevices() {
    await guard(async () => {
      const result = await call("/devices?site=" + state.site.value);
      state.devices.value = result.devices;
      if (!result.devices.some((d) => d.name === state.form.device)) state.form.device = "";
    });
  }

  async function loadTasks() {
    try {
      const query = new URLSearchParams({ site: state.site.value, ...state.taskFilter });
      const result = await call("/tasks?" + query.toString());
      state.tasks.value = result.items;
      state.taskPage.value = result;
      state.taskFilter.page = result.page;
    } catch (err) {
      state.error.value = (err && err.message) || String(err);
    }
  }

  // id of one task, or nothing to delete every finished one
  async function removeTasks(id) {
    if (!window.confirm(api.i18n.t(PREFIX + (id ? "confirmRemove" : "confirmClear")))) return;
    await guard(async () => {
      await api.http.json(BASE + "/tasks" + (id ? "/" + id : "?site=" + state.site.value), { method: "DELETE" });
      await loadTasks();
    });
  }

  async function saveReport(task) {
    await guard(async () => {
      const report = await call("/tasks/" + task.id + "/report");
      const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = (task.title || task.id) + "-profile.json";
      link.click();
      URL.revokeObjectURL(url);
    });
  }

  async function viewReport(task) {
    await guard(async () => {
      const report = await call("/tasks/" + task.id + "/report");
      state.detail.value = { task: task, report: report };
    });
  }

  async function show(tab) {
    state.detail.value = null;
    state.convert.value = null;
    state.importing.value = "";
    state.tab.value = tab;
    if (tab !== "settings") state.last[sectionOf(tab)] = tab;
    state.error.value = "";
    state.savedOk.value = false;
    await guard(loadHost);
    if (tab === "hubTasks") return loadDownloads();
    if (tab === "hubModels") {
      loadReleases();
      return state.hubModel.value ? loadPackages(state.hubModel.value.model_id) : loadHubModels(false);
    }
    if (tab === "tasks") return loadTasks();
    if (tab === "settings") {
      state.checks.value = {};
      return verifyKeys(state.saved.value[state.site.value] ? [state.site.value] : []);
    }
    if (!state.hasToken.value) return undefined;
    if (tab === "models") return loadModels(true);
    return loadDevices();
  }

  // only chooses which key is shown; Save stores the site
  async function pickSite(site) {
    state.siteDraft.value = site;
    state.savedOk.value = false;
    if (state.saved.value[site]) await verifyKeys([site]);
  }

  // another site has other models, devices and tasks
  function forgetSite() {
    state.list.value = null;
    state.devices.value = [];
    state.tasks.value = [];
    state.taskFilter.page = 1;
    state.deviceFilter.page = 1;
    state.filter.page = 1;
    state.filter.type = "";
    state.form.device = "";
    if (state.form.source === "id") state.form.id = "";
  }

  // one request per site: "" means the key works, otherwise why it does not
  async function verifyKeys(sites) {
    for (const site of sites) {
      let problem = "";
      try {
        await call("/check?site=" + site);
      } catch (err) {
        problem = (err && err.message) || String(err);
      }
      state.checks.value = Object.assign({}, state.checks.value, { [site]: problem });
    }
  }

  async function deleteKey(site) {
    if (!window.confirm(api.i18n.t(PREFIX + "confirmDelKey"))) return;
    await guard(async () => {
      await api.http.json(CONFIG, {
        method: "PUT", body: JSON.stringify({ values: { ["api_token_" + site]: null } }),
      });
      state.checks.value = Object.assign({}, state.checks.value, { [site]: undefined });
      state.list.value = null;
      state.devices.value = [];
      const draft = state.siteDraft.value; // an unsaved choice stays
      await loadHost();
      state.siteDraft.value = draft;
    });
  }

  // only what changed is written; a new key is then tried against its site
  async function saveSettings() {
    const site = state.siteDraft.value;
    const key = state.keys[site].trim();
    const values = {};
    if (key) values["api_token_" + site] = key;
    const moved = site !== state.site.value;
    if (moved) values.default_site = site;
    const dir = state.dir.value.trim();
    if (dir !== state.savedDir.value) {
      // a relative folder would depend on where the server was started
      const full = !dir || dir.startsWith("/") || dir.startsWith(String.fromCharCode(92, 92)) || dir.charAt(1) === ":";
      if (!full) {
        state.error.value = api.i18n.t(PREFIX + "dirInvalid");
        return;
      }
      values.download_dir = dir || null;
    }
    state.checks.value = {};
    state.savedOk.value = false;
    await guard(async () => {
      await api.http.json(CONFIG, { method: "PUT", body: JSON.stringify({ values: values }) });
      state.keys[site] = "";
      await loadHost();
      state.savedOk.value = true;
      if (moved) forgetSite();
      if (key || state.saved.value[site]) await verifyKeys([site]);
      state.list.value = null;
      state.devices.value = [];
      // which packages count as downloaded depends on the folder
      state.hubModel.value = null;
    });
  }

  async function showNewTask() {
    state.taskFilter.q = "";
    state.taskFilter.kind = "";
    state.taskFilter.page = 1;
    state.tab.value = "tasks";
    await loadTasks();
  }

  async function submit(kind) {
    const f = state.form;
    await guard(async () => {
      await call("/" + kind, {
        site: state.site.value, model: modelOf(f), device: f.device, name: f.name,
        target_runtime: kind === "compile" ? f.runtime : "",
        input_specs: kind === "compile" ? f.specs : "",
      });
      await showNewTask();
    });
  }

  // the dialog is opened by the backend: a browser file input does not give the full path
  async function browse(kind) {
    await guard(async () => {
      const picked = await call("/pick-file", { kind: kind });
      if (picked.path) state.form.file = picked.path;
    });
  }

  async function browseDataset(folder) {
    await guard(async () => {
      const picked = await call(folder ? "/pick-folder" : "/pick-file", folder ? { initial: "" } : { kind: "dataset" });
      if (picked.path && state.convert.value) state.convert.value.dataset = picked.path;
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

  async function download(modelId) {
    await guard(async () => {
      await call("/downloads", { site: state.site.value, model_id: modelId });
      await showNewTask();
    });
  }

  return {
    show, pickSite, saveSettings, deleteKey, submit, browse, browseDir, browseDataset, download, loadModels, loadTasks, removeTasks, saveReport, viewReport,
    loadHubModels, loadReleases, chooseRelease, loadPackages, loadDownloads, downloadPackage, changeDownload,
  };
}

function makePanel(api, state, actions) {
  const { h, watch, onUnmounted, defineComponent } = api.vue;
  const t = (key) => api.i18n.t(PREFIX + key);
  let timer = null;
  let searchTimer = null;
  let copiedTimer = null;

  const button = (label, onClick, extra) =>
    h("button", Object.assign({ type: "button", class: "rit-btn", onClick: onClick }, extra || {}), label);
  const field = (label, control) => h("label", { class: "aih-field" }, [h("span", label), control]);
  const input = (value, onInput, extra) =>
    h("input", Object.assign({ class: "config-input", value: value, onInput: (e) => onInput(e.target.value) }, extra || {}));
  const select = (value, options, onChange, testid) =>
    h("select", { class: "config-input", value: value, "data-testid": testid, onChange: (e) => onChange(e.target.value) },
      options.map((o) => h("option", { value: o[0], selected: o[0] === value }, o[1])));

  function search(patch, delay) {
    Object.assign(state.filter, patch);
    if (!("page" in patch)) state.filter.page = 1;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => actions.loadModels(false), delay || 0);
  }

  // the clipboard is only available on https and localhost
  async function copy(id) {
    let ok = false;
    try {
      await navigator.clipboard.writeText(id);
      ok = true;
    } catch (err) {
      ok = false;
    }
    state.copied.value = { id: id, ok: ok };
    clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => { state.copied.value = null; }, 2500);
  }

  function modelId(id) {
    const copied = state.copied.value;
    return [
      h("code", {
        class: "aih-id", title: t("copy"), role: "button", tabindex: 0, "data-testid": "aih-id",
        onClick: () => copy(id), onKeydown: (e) => { if (e.key === "Enter") copy(id); },
      }, id),
      copied && copied.id === id
        ? h("span", { class: copied.ok ? "aih-ok" : "aih-err", "data-testid": "aih-copied" }, " " + t(copied.ok ? "copied" : "copyFailed"))
        : null,
    ];
  }

  // open the compile or profile form for a cloud model, on the device it was built for
  function openForm(tab, model, device) {
    Object.assign(state.form, { source: "id", id: model, device: device || "", name: "" });
    actions.show(tab);
  }

  // from the device list: the model already entered stays
  function openDevice(tab, device) {
    state.form.device = device;
    actions.show(tab);
  }

  function modelRow(row) {
    const device = row.origin === "unknown" ? t("unknown") : row.device || "None";
    return h("tr", { key: row.model_id }, [
      h("td", modelId(row.model_id)),
      h("td", row.name),
      h("td", row.type + (row.intermediate ? " (" + t("middle") + ")" : "")),
      h("td", device),
      h("td", h("div", { class: "aih-actions-row aih-cell" }, [
        row.origin === "compiled" ? iconButton("download", t("download"), () => actions.download(row.model_id), "aih-download") : null,
        COMPILABLE.includes(row.type)
          ? iconButton("compile", t("compile"), () => openForm("compile", row.model_id, row.device), "aih-compile")
          : null,
        iconButton("profile", t("use"), () => openForm("profile", row.model_id, row.device), "aih-use"),
      ])),
    ]);
  }

  function modelsTab() {
    const f = state.filter;
    const list = state.list.value;
    const types = [["", t("allTypes")]].concat(((list && list.types) || []).map((v) => [v, v]));
    return [
      h("div", { class: "aih-row" }, [
        input(f.q, (v) => search({ q: v }, 250), { class: "config-input aih-grow", placeholder: t("search"), "data-testid": "aih-search" }),
        select(f.type, types, (v) => search({ type: v }), "aih-type"),
        h("label", { class: "aih-hint" }, [
          h("input", { type: "checkbox", checked: f.intermediate, onChange: (e) => search({ intermediate: e.target.checked }) }),
          " " + t("intermediate"),
        ]),
        iconButton("refresh", t("refresh"), () => actions.loadModels(true), "aih-refresh", "aih-tool"),
      ]),
      list && list.items.length
        ? h("table", [
          h("thead", h("tr", [t("colId"), t("colName"), t("colType"), t("colDevice"), ""].map((c) => h("th", c)))),
          h("tbody", list.items.map(modelRow)),
        ])
        : list ? h("p", { class: "aih-hint" }, t("empty")) : null,
      list
        ? h("div", { class: "aih-row aih-pager" }, [
          button(t("prev"), () => search({ page: list.page - 1 }), { disabled: list.page <= 1 }),
          h("span", { class: "aih-hint", "data-testid": "aih-pages" }, list.page + " | " + list.pages + " (" + list.total + " " + t("total") + ")"),
          button(t("next"), () => search({ page: list.page + 1 }), { disabled: list.page >= list.pages }),
        ])
        : null,
    ];
  }

  // the whole list is already loaded, so search and paging happen here
  function devicesTab() {
    const f = state.deviceFilter;
    // spaces, "_" and "-" do not count; the extension loader refuses regular expressions
    const plain = (text) => [" ", "_", "-"].reduce((s, c) => s.split(c).join(""), String(text || "").toLowerCase());
    const found = state.devices.value.filter((d) => plain([d.name, d.system, d.htp, d.chipset].join(" ")).includes(plain(f.q)));
    // the loader refuses division; the small offset keeps 30 * 0.1 from becoming 4 pages
    const pages = Math.max(Math.ceil(found.length * 0.1 - 1e-9), 1);
    const page = Math.min(f.page, pages);
    const turn = (to) => { f.page = to; };
    return [
      h("div", { class: "aih-row" }, [
        input(f.q, (v) => { f.q = v; f.page = 1; }, { class: "config-input aih-grow", placeholder: t("searchDevices"), "data-testid": "aih-device-search" }),
        iconButton("refresh", t("refresh"), () => actions.show("devices"), "aih-device-refresh", "aih-tool"),
      ]),
      found.length
        ? h("table", [
          h("thead", h("tr", [t("device"), t("colSystem"), "HTP", t("colChip"), ""].map((c) => h("th", c)))),
          h("tbody", found.slice((page - 1) * 10, page * 10).map((d) => h("tr", { key: d.name + d.os }, [
            h("td", d.name),
            h("td", d.system),
            h("td", d.htp),
            h("td", d.chipset),
            h("td", h("div", { class: "aih-actions-row aih-cell" }, [
              iconButton("compile", t("compile"), () => openDevice("compile", d.name), "aih-device-compile"),
              iconButton("profile", t("use"), () => openDevice("profile", d.name), "aih-device-profile"),
            ])),
          ]))),
        ])
        : state.busy.value ? null : h("p", { class: "aih-hint" }, t("noDevices")),
      h("div", { class: "aih-row aih-pager" }, [
        button(t("prev"), () => turn(page - 1), { disabled: page <= 1 }),
        h("span", { class: "aih-hint", "data-testid": "aih-device-pages" }, page + " | " + pages + " (" + found.length + " " + t("total") + ")"),
        button(t("next"), () => turn(page + 1), { disabled: page >= pages, "data-testid": "aih-device-next" }),
      ]),
    ];
  }

  function jobTab(kind) {
    const f = state.form;
    const devices = [["", t("chooseDevice")]].concat(state.devices.value.map((d) => [d.name, d.name]));
    return [
      field(t("source"), select(f.source, [["file", t("fromFile")], ["id", t("fromCloud")]], (v) => { f.source = v; }, "aih-source")),
      f.source === "file"
        ? field(t("filePath"), h("div", { class: "aih-row" }, [
          input(f.file, (v) => { f.file = v; }, { class: "config-input aih-grow", "data-testid": "aih-model" }),
          button(t("browse"), () => actions.browse(kind), { disabled: state.busy.value, "data-testid": "aih-browse" }),
        ]))
        : field(t("cloudId"), input(f.id, (v) => { f.id = v; }, { "data-testid": "aih-model" })),
      f.source === "file"
        ? h("p", { class: modelOf(f) && !accepted(f, kind) ? "aih-err" : "aih-hint", "data-testid": "aih-accepts" }, t("accepts") + ": " + SUFFIXES[kind].join(" "))
        : null,
      field(t("device"), select(f.device, devices, (v) => { f.device = v; }, "aih-device")),
      field(t("name"), input(f.name, (v) => { f.name = v; })),
      kind === "compile"
        ? field(t("runtime"), select(f.runtime, RUNTIMES.map((r) => [r, r || t("auto")]), (v) => { f.runtime = v; }, "aih-runtime"))
        : null,
      kind === "compile" ? field(t("specs"), input(f.specs, (v) => { f.specs = v; })) : null,
      f.source === "file" ? h("p", { class: "aih-hint" }, t("upload")) : null,
    ];
  }

  const svg = (name) => h("svg", {
    viewBox: "0 0 24 24", width: 16, height: 16, fill: "none", stroke: "currentColor",
    "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  }, [h("path", { d: ICONS[name] })]);
  // the label is the tooltip and the accessible name of an icon
  const iconButton = (name, label, onClick, testid, extra) =>
    h("button", { type: "button", class: "rit-btn aih-icon" + (extra ? " " + extra : ""), title: label, "aria-label": label, "data-testid": testid, onClick: onClick }, [svg(name)]);

  // first row: what every task has; second row: what can be done with this task's result
  function taskActions(task) {
    const out = task.output || {};
    const made = !out.file && out.model_id;
    const measured = task.output && !out.file && !out.model_id;
    return h("div", { class: "aih-actions" }, [
      h("div", { class: "aih-actions-row", "data-testid": "aih-actions-common" }, [
        task.url
          ? h("a", { class: "rit-btn aih-icon", href: task.url, target: "_blank", rel: "noreferrer", title: t("openWeb"), "aria-label": t("openWeb"), "data-testid": "aih-web" }, [svg("open")])
          : null,
        finished(task) ? iconButton("remove", t("remove"), () => actions.removeTasks(task.id), "aih-remove") : null,
      ]),
      made || measured
        ? h("div", { class: "aih-actions-row", "data-testid": "aih-actions-result" }, [
          made ? iconButton("download", t("download"), () => actions.download(out.model_id), "aih-task-download") : null,
          made ? iconButton("profile", t("use"), () => openForm("profile", out.model_id, task.input.device), "aih-task-profile") : null,
          measured ? iconButton("view", t("view"), () => actions.viewReport(task), "aih-view") : null,
          measured ? iconButton("report", t("report"), () => actions.saveReport(task), "aih-report") : null,
        ])
        : null,
    ]);
  }

  function taskOutput(task) {
    const out = task.output;
    if (!out) return null;
    if (out.file) return h("div", t("saved") + ": " + out.file);
    // side by side, on two lines when the card is too narrow
    if (out.model_id) {
      return h("div", { class: "aih-result", "data-testid": "aih-result" }, [
        h("span", "Model ID: " + out.model_id),
        h("span", "Model Type: " + out.type),
      ]);
    }
    return h("div", { class: "aih-result", "data-testid": "aih-result" }, [
      h("span", t("inference") + ": " + out.inference_ms + " ms"),
      h("span", t("loadAgain") + ": " + out.warm_load_ms + " ms"),
    ]);
  }

  function searchTasks(patch, delay) {
    Object.assign(state.taskFilter, patch);
    if (!("page" in patch)) state.taskFilter.page = 1;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => actions.loadTasks(), delay || 0);
  }

  const finished = (task) => ["done", "failed", "canceled"].includes(task.state);

  function taskCard(task) {
    return h("div", { class: "aih-card aih-task", key: task.id, "data-testid": "aih-task" }, [
      h("div", { class: "aih-task-main" }, [
        h("div", { class: "aih-row" }, [
          h("strong", task.title || task.input.name || task.input.model),
          h("span", t(task.kind === "download" ? "download" : task.kind)),
          h("span", t("s_" + task.state)),
          h("span", { class: "aih-hint", "data-testid": "aih-task-time" }, startedAt(task.created_at)),
        ]),
        task.error ? h("p", { class: "aih-err" }, task.error) : null,
        taskOutput(task),
      ]),
      taskActions(task),
    ]);
  }

  // the times of every run, the way AI Hub draws them
  function runsChart(times) {
    if (times.length < 2) return null;
    const high = Math.max.apply(null, times);
    const low = Math.min.apply(null, times);
    const points = times.map((v, i) => {
      const x = (i * 200 * Math.pow(times.length - 1, -1)).toFixed(1);
      const y = (46 - (v - low) * 42 * Math.pow(high - low || 1, -1)).toFixed(1);
      return x + "," + y;
    });
    return h("svg", { class: "aih-chart", viewBox: "0 0 200 50", width: 200, height: 50, "data-testid": "aih-chart" }, [
      h("title", times.length + " " + t("runs") + ": " + millis(low) + " ~ " + millis(high)),
      h("polyline", { points: points.join(" "), fill: "none", stroke: "currentColor", "stroke-width": 1.5 }),
    ]);
  }

  function reportView() {
    const task = state.detail.value.task;
    const summary = state.detail.value.report.execution_summary || {};
    const times = summary.all_inference_times || [];
    const units = {};
    for (const layer of state.detail.value.report.execution_detail || []) {
      units[layer.compute_unit] = (units[layer.compute_unit] || 0) + 1;
    }
    const metric = (label, value) => h("div", { class: "aih-metric" }, [h("span", { class: "aih-hint" }, label), h("strong", value)]);
    const stage = (label, time, memory) => h("tr", [h("td", label), h("td", time), h("td", memoryRange(summary[memory]))]);
    const inference = [h("div", t("minimum") + " " + millis(summary.estimated_inference_time))];
    if (times.length) inference.push(h("div", t("median") + " " + millis(median(times))), runsChart(times));
    return [
      h("div", { class: "aih-row" }, [
        button(t("back"), () => { state.detail.value = null; }, { "data-testid": "aih-back" }),
        h("strong", task.title || task.input.name || task.input.model),
        h("span", { class: "aih-hint" }, startedAt(task.created_at)),
      ]),
      h("strong", t("metrics")),
      h("div", { class: "aih-metrics", "data-testid": "aih-metrics" }, [
        metric(t("minTime"), millis(summary.estimated_inference_time)),
        metric(t("peakMem"), memoryRange(summary.inference_memory_peak_range)),
        metric(t("units"), Object.keys(units).map((u) => u + " " + units[u]).join(", ") || "-"),
      ]),
      h("strong", t("details")),
      h("table", { "data-testid": "aih-stages" }, [
        h("thead", h("tr", [t("stage"), t("time"), t("memoryCol")].map((c) => h("th", c)))),
        h("tbody", [
          stage(t("compileStage"), millis(summary.compile_time), "compile_memory_peak_range"),
          stage(t("firstStage"), millis(summary.first_load_time), "first_load_memory_peak_range"),
          stage(t("warmStage"), millis(summary.warm_load_time), "warm_load_memory_peak_range"),
          stage(t("inferStage"), inference, "inference_memory_peak_range"),
        ]),
      ]),
    ];
  }

  function hubSearch(patch, delay) {
    Object.assign(state.hubFilter, patch);
    if (!("page" in patch)) state.hubFilter.page = 1;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => actions.loadHubModels(false), delay || 0);
  }

  function searchDownloads(patch, delay) {
    Object.assign(state.downloadFilter, patch);
    if (!("page" in patch)) state.downloadFilter.page = 1;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => actions.loadDownloads(), delay || 0);
  }

  const hubPager = (page, turn) =>
    h("div", { class: "aih-row aih-pager" }, [
      button(t("prev"), () => turn(page.page - 1), { disabled: page.page <= 1 }),
      h("span", { class: "aih-hint" }, page.page + " | " + page.pages + " (" + page.total + " " + t("total") + ")"),
      button(t("next"), () => turn(page.page + 1), { disabled: page.page >= page.pages }),
    ]);

  // a downloaded file goes straight to the compile or profile form
  function handOver(tab, file) {
    Object.assign(state.form, { source: "file", file: file, device: "", name: "" });
    actions.show(tab);
  }

  // names the package's own metadata, so another package of the model is not picked instead
  function importRequest(file) {
    const path = file.split("\\").join("/");
    const folder = path.slice(0, path.lastIndexOf("/"));
    return [
      t("askImport"),
      "--workdir " + path.split("/hub/")[0],
      "--metadata " + folder + "/metadata.json",
      t("filePath") + ": " + path,
    ].join("\n");
  }

  function importView() {
    return [
      h("div", { class: "aih-row" }, [button(t("cancel"), () => { state.importing.value = ""; }, { "data-testid": "mh-import-back" })]),
      h("strong", t("importApp")),
      field(t("filePath"), h("code", state.importing.value)),
      h("p", { class: "aih-hint" }, t("importHint")),
    ];
  }

  function fileRows(files) {
    const packable = files.find((file) => endsWithAny(file, PACKABLE)); // one button per package
    return files.map((file) => h("div", { class: "aih-row", key: file }, [
      h("code", { title: file }, fileName(file)),
      h("div", { class: "aih-actions-row aih-end" }, [
        endsWithAny(file, CONVERTIBLE) ? iconButton("convert", t("localConvert"), () => openConvert(file), "mh-convert") : null,
        file === packable ? iconButton("publish", t("importApp"), () => { state.error.value = ""; state.importing.value = file; }, "mh-import") : null,
        endsWithAny(file, SUFFIXES.compile) ? iconButton("compile", t("cloudCompile"), () => handOver("compile", file), "mh-compile") : null,
        endsWithAny(file, SUFFIXES.profile) ? iconButton("profile", t("cloudProfile"), () => handOver("profile", file), "mh-profile") : null,
      ]),
    ]));
  }

  function openConvert(file) {
    state.error.value = "";
    const target = HOST_HTP[state.chipset.value] ? "local" : "none";
    state.convert.value = { file: file, target: target, precision: "fp16", dataset: "", publish: false };
  }

  function convertView() {
    const c = state.convert.value;
    const options = PRECISIONS.map((p) => [p, p.toUpperCase()]);
    const local = HOST_HTP[state.chipset.value];
    const targets = (local ? [["local", t("thisComputer") + " (HTP " + local + ")"]] : [])
      .concat([["none", t("dlcOnly")]], HTP_DEVICES.map((d) => [d[0], d[1] + " (HTP " + d[0] + ")"]));
    return [
      h("div", { class: "aih-row" }, [button(t("cancel"), () => { state.convert.value = null; }, { "data-testid": "mh-convert-back" })]),
      h("strong", t("localConvert")),
      field(t("filePath"), h("code", c.file)),
      field(t("target"), select(c.target, targets, (v) => { c.target = v; }, "mh-target")),
      field(t("precision"), select(c.precision, options, (v) => { c.precision = v; }, "mh-precision")),
      needsDataset(c.precision)
        ? field(t("dataset"), h("div", { class: "aih-row" }, [
          input(c.dataset, (v) => { c.dataset = v; }, { class: "config-input aih-grow", "data-testid": "mh-dataset" }),
          button(t("pickFolder"), () => actions.browseDataset(true), { disabled: state.busy.value, "data-testid": "mh-dataset-folder" }),
          button(t("pickDataset"), () => actions.browseDataset(false), { disabled: state.busy.value, "data-testid": "mh-dataset-file" }),
        ]))
        : null,
      needsDataset(c.precision) ? h("p", { class: "aih-hint" }, t("datasetHint")) : null,
      h("label", { class: "aih-row" }, [
        h("input", { type: "checkbox", checked: c.publish, "data-testid": "mh-publish", onChange: (e) => { c.publish = e.target.checked; } }),
        h("span", t("publish")),
      ]),
      h("p", { class: "aih-hint" }, t("convertHint")),
    ];
  }

  // the chat does the work: Model Builder is a skill, not an API of this extension
  function targetRequest(target) {
    if (target === "none") return t("askDlc");
    return target === "local" ? t("askLocal") + " " + HOST_HTP[state.chipset.value] : t("askHtp") + ": " + target;
  }

  function conversionRequest(c) {
    const dataset = needsDataset(c.precision) ? c.dataset.split('"').join("").trim() : "";
    return [
      t("askConvert") + ": " + c.file,
      targetRequest(c.target),
      t("askPrecision") + ": " + c.precision.toUpperCase(),
      dataset ? t("askDataset") + ": " + dataset : "",
      t(c.publish ? "askPublish" : "askNoPublish"),
    ].filter(Boolean).join("\n");
  }

  function versionRow(list) {
    const chosen = state.release.value;
    const known = state.releases.value;
    const latest = t("latest") + (!chosen && list ? " (" + list.release + ")" : "");
    const others = chosen && !known.includes(chosen) ? [chosen].concat(known) : known;
    return h("div", { class: "aih-row" }, [
      h("span", { class: "aih-hint" }, t("release")),
      select(chosen, [["", latest]].concat(others.map((v) => [v, v])), (v) => actions.chooseRelease(v), "mh-release"),
      state.releasesFailed.value ? h("span", { class: "aih-err" }, t("noVersions")) : null,
    ]);
  }

  function hubModelsTab() {
    if (state.hubModel.value) return packagesView();
    const f = state.hubFilter;
    const list = state.hubList.value;
    const uses = [["", t("allUses")]].concat(((list && list.use_cases) || []).map((v) => [v, words(v)]));
    const open = (id) => { state.chip.value = ""; actions.loadPackages(id); };
    return [
      h("div", { class: "aih-row" }, [
        input(f.q, (v) => hubSearch({ q: v }, 250), { class: "config-input aih-grow", placeholder: t("hubSearch"), "data-testid": "mh-search" }),
        select(f.use, uses, (v) => hubSearch({ use: v }), "mh-use"),
        iconButton("refresh", t("refresh"), () => { actions.loadReleases(); actions.loadHubModels(true); }, "mh-refresh", "aih-tool"),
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
              ? h("div", { class: "aih-actions-row aih-cell" }, [iconButton("download", t("packages"), () => open(row.id), "mh-view")])
              : h("span", { class: "aih-hint" }, t("unavailable"))),
          ]))),
        ])
        : list ? h("p", { class: "aih-hint" }, t("hubEmpty")) : null,
      list ? hubPager(list, (to) => hubSearch({ page: to })) : null,
    ];
  }

  function packagesView() {
    const model = state.hubModel.value;
    const chips = [["", t("thisChip")], ["all", t("allChips")]];
    return [
      h("div", { class: "aih-row" }, [
        button(t("hubBack"), () => { state.hubModel.value = null; actions.loadHubModels(false); }, { "data-testid": "mh-back" }),
        h("strong", model.model_id),
        h("span", { class: "aih-hint" }, t("release") + ": " + model.release),
        // without a known chip there is nothing to narrow the list to
        state.chipset.value
          ? select(state.chip.value, chips, (v) => { state.chip.value = v; actions.loadPackages(model.model_id); }, "mh-chip")
          : null,
      ]),
      model.items.length
        ? h("table", [
          h("thead", h("tr", [t("colFormat"), t("colPrecision"), t("colChip"), "QAIRT", ""].map((c) => h("th", c)))),
          h("tbody", model.items.map((item) => h("tr", { key: item.file }, [
            h("td", item.runtime),
            h("td", item.precision),
            h("td", item.chipset ? item.chipset_name : t("anyChip")),
            h("td", item.qairt.split(".", 2).join(".")),
            h("td", item.folder
              ? [h("div", { class: "aih-ok", title: item.folder }, t("downloaded"))].concat(fileRows(item.files))
              : h("div", { class: "aih-actions-row aih-cell" }, [iconButton("download", t("download"), () => actions.downloadPackage(item.file), "mh-download")])),
          ]))),
        ])
        : h("p", { class: "aih-hint" }, t("noPackages")),
    ];
  }

  function downloadCard(task) {
    const running = !finished(task);
    const size = task.size ? megabytes(task.received) + " | " + megabytes(task.size) + " MB" : "";
    return h("div", { class: "aih-card aih-download", key: task.id, "data-testid": "mh-task" }, [
      h("div", { class: "aih-task" }, [h("div", { class: "aih-task-main" }, [
        h("div", { class: "aih-row" }, [
          h("strong", task.model_id),
          h("span", task.runtime + " " + task.precision),
          h("span", t("s_" + task.state)),
          h("span", { class: "aih-hint" }, size),
          h("span", { class: "aih-hint", "data-testid": "mh-task-time" }, startedAt(task.created_at)),
        ]),
        running && task.size ? h("progress", { max: task.size, value: task.received }) : null,
        task.error ? h("p", { class: "aih-err" }, task.error) : null,
        task.state === "done" ? h("div", [t("saved") + ": ", h("code", task.folder)]) : null,
      ]),
      running
        ? iconButton("cancel", t("cancel"), () => actions.changeDownload(task.id, "cancel"), "mh-cancel")
        : iconButton("remove", t("remove"), () => actions.changeDownload(task.id, "remove"), "mh-remove")]),
    ].concat(task.state === "done" ? fileRows(task.files || []) : []));
  }

  function hubTasksTab() {
    const f = state.downloadFilter;
    return [
      h("div", { class: "aih-sticky" }, [h("div", { class: "aih-row" }, [
        input(f.q, (v) => searchDownloads({ q: v }, 250), { class: "config-input aih-grow", placeholder: t("searchDownloads"), "data-testid": "mh-task-search" }),
        iconButton("clear", t("clear"), () => actions.changeDownload("", "clear"), "mh-clear", "aih-tool"),
      ])]),
    ].concat(
      state.downloads.value.length ? state.downloads.value.map(downloadCard) : [h("p", { class: "aih-hint" }, t("noDownloads"))],
      [hubPager(state.downloadPage.value, (to) => searchDownloads({ page: to }))],
    );
  }

  function tasksTab() {
    if (state.detail.value) return reportView();
    const f = state.taskFilter;
    const list = state.taskPage.value;
    const cards = state.tasks.value.length
      ? state.tasks.value.map(taskCard)
      : [h("p", { class: "aih-hint" }, t(f.q.trim() || f.kind ? "noMatch" : "noTasks"))];
    return [
      // stays at the top while the cards scroll
      h("div", { class: "aih-sticky", "data-testid": "aih-task-head" }, [h("p", { class: "aih-hint", "data-testid": "aih-task-site" }, t("tasksHint") + " " + t("site") + ": " + t(state.site.value)),
      h("div", { class: "aih-row" }, [
        input(f.q, (v) => searchTasks({ q: v }, 250), { class: "config-input aih-grow", placeholder: t("searchTasks"), "data-testid": "aih-task-search" }),
        select(f.kind, [["", t("allKinds")], ["compile", t("compile")], ["profile", t("profile")], ["download", t("download")]],
          (v) => searchTasks({ kind: v }), "aih-task-kind"),
        iconButton("clear", t("clear"), () => actions.removeTasks(), "aih-clear", "aih-tool"),
      ])]),
    ].concat(cards, [
      h("div", { class: "aih-row aih-pager" }, [
        button(t("prev"), () => searchTasks({ page: list.page - 1 }), { disabled: list.page <= 1, "data-testid": "aih-task-prev" }),
        h("span", { class: "aih-hint", "data-testid": "aih-task-pages" }, list.page + " | " + list.pages + " (" + list.total + " " + t("total") + ")"),
        button(t("next"), () => searchTasks({ page: list.page + 1 }), { disabled: list.page >= list.pages, "data-testid": "aih-task-next" }),
      ]),
    ]);
  }

  function settingsTab() {
    const rows = [["china", t("keyChina"), "https://workbench.aihub.qualcomm.cn/account/"],
      ["global", t("keyGlobal"), "https://workbench.aihub.qualcomm.com/account/"]];
    const chosen = state.siteDraft.value;
    return [
      h("strong", t("site")),
      h("div", { class: "aih-row" }, [select(chosen, [["china", t("china")], ["global", t("global")]], (v) => actions.pickSite(v), "aih-site")]),
      h("strong", t("apiKeys")),
      h("p", { class: "aih-hint" }, t("keyHint")),
    ].concat(rows.filter((row) => row[0] === chosen).map((row) => {
      const site = row[0];
      const problem = state.checks.value[site];
      return h("div", { class: "aih-card aih-field", key: site }, [
        h("div", { class: "aih-head" }, [h("strong", row[1]), h("a", { href: row[2], target: "_blank", rel: "noreferrer" }, t("getKey"))]),
        input(state.keys[site], (v) => { state.keys[site] = v; }, {
          type: "password", autocomplete: "off", "data-testid": "aih-key-" + site,
          placeholder: t(state.saved.value[site] ? "keySaved" : "keyUnset"),
        }),
        h("div", { class: "aih-head" }, [
          problem === "" ? h("p", { class: "aih-ok", "data-testid": "aih-ok-" + site }, t("keyOk"))
            : problem ? h("p", { class: "aih-err", "data-testid": "aih-bad-" + site }, problem)
              : h("p", { class: "aih-hint", "data-testid": "aih-state-" + site }, t(state.saved.value[site] ? "checking" : "keyUnset")),
          state.saved.value[site]
            ? button(t("delKey"), () => actions.deleteKey(site), { "data-testid": "aih-del-" + site })
            : null,
        ]),
      ]);
    }), [
      h("strong", t("downloadDir")),
      h("div", { class: "aih-row" }, [
        input(state.dir.value, (v) => { state.dir.value = v; state.savedOk.value = false; }, { class: "config-input aih-grow", "data-testid": "aih-dir" }),
        button(t("browse"), () => actions.browseDir(), { disabled: state.busy.value, "data-testid": "aih-browse-dir" }),
      ]),
      h("p", { class: "aih-hint" }, t("dirHint")),
    ]);
  }

  const errorLine = () =>
    state.error.value ? h("p", { class: "aih-err", "data-testid": "aih-error" }, state.error.value) : null;

  // the action of a form tab, kept at the bottom of the window; its errors show here,
  // where appearing does not push the form down
  const hasFooter = (tab) => !!state.convert.value || !!state.importing.value || ["compile", "profile", "settings"].includes(tab);
  function footer(tab, close) {
    if (state.importing.value) {
      return h("div", { class: "aih-foot", "data-testid": "aih-foot" }, [
        errorLine(),
        button(t("fillChat"), () => {
          api.composer.fillPrompt(importRequest(state.importing.value));
          state.importing.value = "";
          close();
        }, { "data-testid": "mh-import-submit" }),
      ]);
    }
    if (state.convert.value) {
      return h("div", { class: "aih-foot", "data-testid": "aih-foot" }, [
        errorLine(),
        button(t("fillChat"), () => {
          api.composer.fillPrompt(conversionRequest(state.convert.value));
          state.convert.value = null;
          close();
        }, { "data-testid": "mh-convert-submit" }),
      ]);
    }
    if (tab === "compile" || tab === "profile") {
      const f = state.form;
      return h("div", { class: "aih-foot", "data-testid": "aih-foot" }, [
        errorLine(),
        button(t("submit"), () => actions.submit(tab), {
          disabled: state.busy.value || !modelOf(f) || !accepted(f, tab) || !f.device, "data-testid": "aih-submit",
        }),
      ]);
    }
    if (tab !== "settings") return null;
    const changed = state.keys[state.siteDraft.value].trim() || state.siteDraft.value !== state.site.value
      || state.dir.value.trim() !== state.savedDir.value;
    return h("div", { class: "aih-foot", "data-testid": "aih-foot" }, [
      errorLine(),
      state.savedOk.value ? h("span", { class: "aih-ok" }, t("savedOk")) : null,
      button(t("save"), () => actions.saveSettings(), {
        disabled: state.busy.value || !changed, "data-testid": "aih-save",
      }),
    ]);
  }

  const views = {
    hubModels: hubModelsTab, hubTasks: hubTasksTab, models: modelsTab, devices: devicesTab,
    compile: () => jobTab("compile"), profile: () => jobTab("profile"), tasks: tasksTab, settings: settingsTab,
  };

  return defineComponent({
    props: { open: Boolean, shell: String },
    emits: ["close"],
    setup(props, ctx) {
      const stop = () => { clearInterval(timer); timer = null; };
      // poll only while a task list is visible and something is unfinished
      watch(
        () => (props.open ? state.tab.value : ""),
        (tab) => {
          stop();
          if (tab === "tasks") timer = setInterval(() => { if (state.taskPage.value.active) actions.loadTasks(); }, 8000);
          if (tab === "hubTasks") timer = setInterval(() => { if (state.downloadPage.value.active) actions.loadDownloads(); }, 1500);
        },
        { immediate: true },
      );
      watch(() => props.open, (open) => { state.shown.value = !!open; }, { immediate: true });
      onUnmounted(() => { stop(); clearTimeout(searchTimer); clearTimeout(copiedTimer); });

      return () => {
        if (!props.open) return null;
        const tab = state.tab.value;
        const section = sectionOf(tab);
        const tabs = section === "hub" ? HUB_TABS : CLOUD_TABS;
        const converting = section === "hub" ? state.convert.value : null;
        const importing = section === "hub" ? state.importing.value : "";
        const detail = converting || importing || (tab === "tasks" && state.detail.value) || (tab === "hubModels" && state.hubModel.value);
        return h("div", { class: "rename-dialog aih", role: "dialog", "data-testid": "aih-panel" }, [
          h("style", CSS),
          h("div", { class: "aih-head aih-bar" }, [
            section === "settings"
              ? h("strong", { class: "aih-title" }, t("settings"))
              : h("div", { class: "aih-tabs", role: "tablist" }, tabs.map((id) =>
                button(t(id), () => actions.show(id), {
                  class: "aih-tab" + (tab === id ? " aih-tab--active" : ""), role: "tab",
                  "aria-selected": String(tab === id), "data-testid": "aih-tab-" + id,
                }))),
            h("span", { class: "aih-hint aih-busy", "data-testid": "aih-busy" }, state.busy.value ? t("loading") : ""),
            h("button", { type: "button", class: "aih-x", title: t("close"), "aria-label": t("close"), onClick: () => ctx.emit("close") }, "✕"),
          ]),
          state.hasToken.value || section !== "cloud" ? null : h("p", { class: "aih-err", "data-testid": "aih-no-token" }, t("noToken")),
          hasFooter(tab) ? null : errorLine(),
          // keyed by tab: no element or scroll position is carried over to another tab
          h("div", { class: "aih-body" + (converting || tab === "compile" || tab === "profile" ? " aih-form" : ""), key: tab + (detail ? "-detail" : "") },
            converting ? convertView() : importing ? importView() : views[tab]()),
          footer(tab, () => ctx.emit("close")),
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
      const entry = (section, label) => {
        const active = state.shown.value && sectionOf(state.tab.value) === section;
        return h("button", {
          type: "button", class: "rit-btn" + (active ? " aih-open--active" : ""), "data-testid": "aih-open-" + section,
          onClick: () => { api.overlays.open(PANEL, {}); actions.show(state.last[section] || "settings"); },
        }, label);
      };
      return () => h("div", { class: "rit-left", "data-testid": "mode-frame-ai-hub" }, [
        props.exitable
          ? h("button", { type: "button", class: "rit-mode-badge", "data-testid": "mode-frame-exit", onClick: () => props.exit() },
            [h("span", t("mode")), h("span", { class: "rit-close" }, "✕")])
          : null,
        h("span", { class: "rit-sep" }),
        entry("hub", "Model Hub"),
        entry("cloud", "AI Hub"),
        entry("settings", t("settings")),
      ]);
    },
  });
}

// Toasts for jobs that ended, whatever page is open. Jobs that ended while the app
// was closed are announced at the next start.
function watchTasks(api) {
  const t = (key) => api.i18n.t(PREFIX + key);

  function announce(task) {
    const failed = task.state === "failed";
    const parts = [
      (task.source === "modelhub" ? "Model Hub " : "AI Hub ") + t(task.kind === "download" ? "download" : task.kind) + t(failed ? "noticeFailed" : "noticeDone"),
      task.title || task.input.name || task.input.model,
    ];
    if (failed && task.error) parts.push(task.error);
    if (!failed && task.kind === "profile" && task.output) parts.push(t("inference") + " " + task.output.inference_ms + " ms");
    parts.push(t("startedOn") + " " + startedAt(task.created_at));
    const toast = api.components.useToast();
    // 0: stays until the user closes it
    toast[failed ? "error" : "success"](parts.join(" · "), 0);
  }

  async function poll() {
    let active = false;
    try {
      const reply = await api.http.json(BASE + "/tasks/notices", { method: "POST" });
      active = !!reply.active;
      (reply.items || []).forEach(announce);
    } catch (err) {
      // the server is restarting or the extension is off: ask again later
    }
    setTimeout(poll, active ? 15000 : 60000);
  }

  poll();
}

export function activate(api) {
  const wrap = (table) => ({ ext: { ai_hub: table } });
  api.i18n.merge({ en: wrap(EN), "zh-CN": wrap(ZH_CN), "zh-TW": wrap(ZH_TW) });
  const state = makeState(api);
  const actions = makeActions(api, state);
  api.overlays.register({ id: PANEL, component: makePanel(api, state, actions), onAppMounted: () => watchTasks(api) });
  api.modes.register({
    id: "ai-hub",
    toolbarKey: "ai_hub",
    labelKey: PREFIX + "mode",
    toolbar: { classic: makeToolbar(api, state, actions) },
  });
}
