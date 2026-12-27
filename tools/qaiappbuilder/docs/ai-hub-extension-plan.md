# AI Hub 扩展:设计文档与实现计划

状态:**阶段 0 已完成;阶段 1 已在分支 `feature/ai-hub-extension` 实现,界面和聊天验收待做(见第 5 节)。**
日期:2026-12-26 · 适用分支:`release/3.3.0` 及其后续

## 1. 目标与范围

把 **AI Hub Device** 与 **Model Hub** 合并为一个内置扩展 `ai-hub`,覆盖完整流程:

```
取得模型 ──> 编译(云端) ──> 测速(云端设备 / 本机 ARM64) ──> 交给 App Builder
 本地文件 / 公开模型库
```

### 做

1. 配置国内、全球 AI Hub 的 API Key。
2. 下载公开预编译模型(按格式、精度、目标芯片)。
3. 编译(现 Compile),支持下载编译结果。
4. 测速(现 Profile):云端设备;ARM64 本机。
5. 打包给 App Builder。
6. 让聊天里的 Agent 能完成同样的操作。

### 不做

- x64 本机测速(模拟器耗时不代表真机)。
- ADB 设备测速、量化、云端推理精度验证:以后再议。
- 本机格式转换(需要 QAIRT SDK;转换一律走云端)。

## 2. 现状与要解决的问题

| 编号 | 问题 | 位置 | 确认程度 |
|---|---|---|---|
| P1 | Agent 拿不到界面里配置的 Key(技能调用裸 `qai_hub.Client()`) | `factory/chat_features/aihub-device/SKILL.md` | 已复现 |
| P2 | 工具栏选的站点不传给 Agent | `useChatTransport.ts`(该模式无 `tool_params`) | 读代码 |
| P3 | 耗时按纳秒换算,SDK 值疑似微秒,结果差 1000 倍 | `interfaces/http/routes/aihub.py:453,585` | 待真实任务确认 |
| P4 | 编译后返回的是输入模型 ID(`job.model`),应为 `get_target_model()` | 同上 `:347` | 读代码 |
| P5 | Profile 只接受账号内模型 ID,不接受本地文件 | 同上 `:391` | 读代码 |
| P6 | 异步接口里执行同步 SDK / 子进程,阻塞事件循环 | 同上 | 读代码 |
| P7 | 模型列表为空时提示"请检查 Token" | 前端 `models.empty` 文案 | 已复现(账号内无模型) |
| P8 | 公开模型下载靠解析网页和模型自行判断 | `model-hub/SKILL.md` | 读代码 |
| P9 | 下载用 `curl -k`,关闭证书校验 | 同上 | 读代码 |

## 3. 已核实的外部事实(2026-12-26)

**公开模型有按版本发布的结构化清单**,不需要解析网页:

```
https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/releases/v0.70.0/manifest.json
  └─ models[](285 个): id, display_name, domain, supported_runtimes, supported_chipsets,
                        manifest_urls.release_assets
.../models/<id>/releases/v0.70.0/release-assets.json
  └─ assets[]: precision, runtime, chipset(仅芯片专用包), download_url, tool_versions
```

- `0.70.0` 是当天 PyPI 上 `qai-hub-models` 的最新版本。
- 该接口没有公开的格式承诺,解析要容错。
- **不是每个模型都有 ONNX 包。** 例如 `whisper_base` 只有预编译格式,`beit` 有 ONNX。
- 清单里**没有校验和**。
- 中国站 `aihub.qualcomm.cn`、`workbench.aihub.qualcomm.cn` 可访问;中国网络环境下 S3 地址的稳定性未测。
- 中国站账号当前可见 5 台设备。全球站发布说明称 8 Elite / 8 Elite Gen 5 QRD 已移除。**设备列表必须实时查询,不能写死。**
- 生成 QNN context binary 需"编译 + 链接"两步(官方发布说明)。

**本机运行库:** `qai_appbuilder` 2.51.40 自带 `QnnHtp.dll`、V73/V81 库。推断 ARM64 测速不需要单独安装 QAIRT SDK,**未在无 SDK 的干净机器上验证**。

## 4. 总体设计

### 4.1 目录结构

```
factory/extensions/ai-hub/
  extension.json
  frontend/
    index.js            入口:注册模式、工具栏、弹窗
    api.js  settings.js
    panel-library.js  panel-compile.js  panel-profile.js  panel-jobs.js
  skills/ai-hub/SKILL.md
  python/qai_ext_ai_hub/
    __init__.py         钩子
    sites.py            站点、Key、SDK Client
    catalog.py          公开模型清单
    downloads.py        下载与解压
    cloud.py            设备、编译、链接、测速
    tasks.py            任务记录与状态
    local_bench.py      本机测速(调度)
    bench_worker.py     本机测速子进程
    routes.py           /api/ext/ai-hub/*
    tools.py            Agent 工具
```

约束:`activate()` 同步;原生 ES 模块,用 `api.vue.h()`;代码(注释和字符串之外)不能出现 `/`、`\`、非 ASCII 字符和带 `${}` 的模板字符串,**因此不能直接写除法和正则**;路由只能挂在 `/api/ext/ai-hub`;单扩展只取第一个工具栏组件。完整规则见扩展开发接口参考 `api-reference.md`。

### 4.2 入口与界面

入口为 "Extension ▾" 菜单。工具栏只放按钮,内容放在 `api.overlays` 弹窗:

`[AI Hub ✕]  站点 ▾  |  模型库  编译  测速  任务`

| 弹窗 | 内容 |
|---|---|
| 模型库 | 搜索公开模型;选用途(本机运行 / 云端编译 / 其他设备);筛选格式、精度、芯片;下载;"发送到编译"、"导入 App Builder" |
| 编译 | 源:本地路径、账号模型、已下载模型;设备下拉;目标运行时;输入尺寸;提交 |
| 测速 | 目标:云端设备 / 本机(仅 ARM64 显示);模型;完整报告 |
| 任务 | 历史任务、状态、下载结果、跳转网页详情 |

用途决定默认筛选:本机运行 → 本机芯片的 `.bin`/`.dlc`;云端编译 → ONNX(没有则说明原因);其他设备 → 手选芯片。x64 上隐藏"本机运行"和本机测速。

### 4.3 设置项

| key | 类型 | 说明 |
|---|---|---|
| `api_token_china` | secret | 中国站 Key |
| `api_token_global` | secret | 全球站 Key |
| `default_site` | select | `china` / `global`;工具栏切换即保存,Agent 共用 |
| `download_dir` | string | 留空时为 `<模型工作区目录>/models`(经 `ctx.model_workspace()` 读取应用设置);填写后只用填写的目录 |
| `hub_models_version` | string | 空 = 查 PyPI 最新版,失败时用扩展内置版本号 |

Key 用 `ctx.secret_store()` 读写。环境变量 `AIHUB_API_TOKEN` / `AIHUB_CHINA_API_TOKEN` 仍优先(保持现有行为)。下载公开模型不需要 Key。

**迁移:** 首次启动时,若密钥库无值而 `<data>/config/aihub_config[_china].json` 有值,则写入密钥库。旧文件保留,删除内置版本的那个版本再清理。

### 4.4 HTTP 接口(前缀 `/api/ext/ai-hub`)

| 方法与路径 | 用途 | 需 Key |
|---|---|---|
| `GET /host` | 本机架构、芯片、能否本机测速 | 否 |
| `GET /catalog?q=` | 公开模型列表 | 否 |
| `GET /catalog/{id}/assets` | 某模型的可下载包 | 否 |
| `POST /downloads` | 开始下载,返回任务号 | 否 |
| `GET /devices?site=` | 云端设备 | 是 |
| `GET /models?site=&q=&type=&show_intermediate=&page=&page_size=&refresh=` | 账号内模型(搜索、过滤、分页),返回本页和总数 | 是 |
| `POST /compile` | 提交编译(可带链接) | 是 |
| `POST /profile` | 提交云端测速 | 是 |
| `POST /bench` | 本机测速 | 否 |
| `GET /tasks`、`GET /tasks/{id}` | 任务列表与详情 | 视类型 |
| `POST /tasks/{id}/download` | 下载编译结果 | 是 |
| `POST /tasks/{id}/cancel` | 取消下载或本机测速 | 否 |

错误沿用现有做法:不向前端透出 SDK 原始信息;区分"认证失败""上游不可用""参数错误"。

### 4.5 任务模型

```
task = {id, kind: download|compile|profile|bench, site?, state, created_at,
        cloud_job_id?, input, output?, error?}
state: preparing -> uploading -> running -> done | failed | canceled
```

- 存 `ctx.data_dir/tasks.json`,原子写入,保留最近 200 条。
- 所有 SDK 调用走 `asyncio.to_thread`,接口立即返回任务号。
- 云端任务**不起后台轮询**:查询任务时向云端刷新。重启后靠 `cloud_job_id` 恢复。
- 重启时仍处于 `preparing` / `uploading` 或本机运行中的任务标为 `failed(interrupted)`。
- 前端轮询;暂不用 SSE。

### 4.6 云端编译与测速

- 只用 SDK(`Client(config=ClientConfig(...))`),不再调 `qai-hub` CLI、不解析文本输出、不写临时 INI。
- 编译结果取 `job.get_target_model()`;下载用 `download_target_model()`。
- 测速输入:账号模型 ID,或本地 `.tflite` / `.dlc` / `.onnx` / `.bin`。PyTorch 文件直接提示"请先编译"。
- ONNX 外部权重:复用现有 `_onnx_has_confined_external_data` 的越界检查逻辑。
- 报告字段:推理耗时、峰值内存、首次/再次加载时间与内存、各层运行单元统计;原始 JSON 可下载。单位以 P3 的实测结论为准,并写单测固定。

#### 模型命名与列表显示

限制:`upload_model(name=)` 可指定上传模型名;编译结果由平台命名为 `job_<任务号>_optimized_<格式>`(实测,任务名不影响),SDK 未发现改名接口。

- **基础名:** 取文件名;若为 `model`、`model.onnx` 这类泛名,改取上级目录名;公开模型用 `<模型 id>_<精度>`。界面上可改,工具参数也可传。
- **上传:** 先 `upload_model(path, name=基础名)`,再用返回的模型提交任务,不让 SDK 自动取名。同一文件(sha256 相同、同一站点)复用已有模型,减少重复条目。
- **任务名:** `<基础名>-<设备>`,测速任务同理。例:`squeezenet1_1_float-Snapdragon_X_Elite_CRD`。名称不带格式,格式由类型列和文件扩展名体现。
- **字符规则:** `-` 只用作两段之间的分隔符;段内的空格、`-`、`|` 和文件名非法字符一律换成 `_`(如 `IQ-9075` 写作 `IQ_9075`)。基础名同样适用。编译参数里仍用平台的原始设备名。
- **显示:** 按下面的“列表取值”;网页等处提交的任务同样适用。平台原名和 Model ID 仍可查看、复制。
- **实测:** 按上述任务名提交后可原样读回,并能由产物反查。注意任务刚完成时 `get_target_model().name` 是占位名 `future-model-<任务号>`,显示名不要取它,也不要缓存它。
- **列表取值(以本条为准):** 模型名称和目标设备分两列,从结构化字段取,**不解析名称字符串**。编译产物:`job = model.get_producer()`,名称 = `job.model.name`,设备 = `job.device.name`(平台原名,保留空格);直接上传的模型:名称 = `model.name`,设备显示 `None`。输入本身也是编译产物时继续向上追溯。来源查询失败时设备显示“未知”,不当作 `None`。结果按 Model ID 缓存。`<基础名>-<设备>` 只用于任务名和下载文件名。
- **分页与搜索:** 平台的模型列表接口只支持 `offset` / `limit` / 项目过滤(返回总数),SDK 未提供按名称、设备、类型搜索;`get_models()` 缺省只取 50 条。因此后端按页取完整列表,建本地索引(按站点和账号区分),在本地搜索、过滤、分页。
  - **取数与关联:** 分页取完模型列表和任务列表(任务列表带来源模型和设备),在内存里按 `model.producer_id = 任务 id` 关联,不逐个模型查询。结果缓存在内存,打开弹窗、点“刷新”或有任务完成时重取,翻页和搜索只查缓存。
  - 批量任务列表必须带 `creator=本人`:不带时返回账号可见的全部任务(数量可达百万级,页面会一直加载)。单次翻页另设 2000 条上限。
  - 批量任务列表是 SDK 内部接口(`public_rest_api.get_job_list`,公开的 `get_job_summaries` 不带来源模型)。封装在一个适配函数里;调用失败或某个来源任务不在列表中时,退回公开的 `get_job` 逐个查询。
  - 实测(SDK 0.55.0,中国站,7 个模型、3 个任务):两次请求约 0.9 秒,5 个编译产物全部关联成功。数量大时的耗时和单页上限未验证。
  - 搜索框匹配 Model ID、模型名称、目标设备,不区分大小写,空格、`_`、`-` 视为相同;类型用下拉过滤。
  - 每页 20 条,显示总数;过滤(含隐藏中间文件)在分页之前做;搜索或过滤条件改变时回到第 1 页。
- **列表列:** 依次显示 Model ID、模型名称、类型(取 `model.model_type`,如 ONNX、QNN DLC)、目标设备,按时间倒序。编译产物行提供“下载”,保存到 `<download_dir>/<基础名>/compiled/`,文件名为 `<基础名>-<设备>` 加扩展名(设备段按字符规则处理)。中间文件(类型与任务目标格式不同的产物,目标格式取自任务参数)默认隐藏,勾选后显示并标“中间”。
- 旧条目不在平台上改名;按同样规则取值。

### 4.7 公开模型下载

- 只接受清单给出的、域名为上述 S3 桶的 `https` 地址。
- **开启证书校验**,代理和校验开关取 `ctx.proxy_url()`、`ctx.ssl_verify`。
- 先写 `.part`,完成后核对 `Content-Length`,记录本地 sha256(上游无校验和,只能事后比对)。
- 解压拒绝绝对路径、`..` 和超限体积。
- 目录:`<download_dir>/<model_id>/`,与现有 Model Hub 布局一致。
- 版本提示:包的 `tool_versions.qairt` 高于本机运行库时给出警告。

### 4.8 本机测速(仅 ARM64)

- 在子进程中运行,崩溃和超时不影响应用。
- 支持 `.bin`、`.dlc`(HTP)。`.tflite` 不支持。
- 按模型输入形状和类型生成随机输入;先加载,再设 BURST,跑预热加 N 次(缺省 50),释放。
- 输出:加载时间,耗时 min / p50 / p90 / max,所用运行库版本。**不给逐层信息**,需要时用云端测速。
- 多图或多文件模型:让用户选图;无法确定时明确报"暂不支持"。

### 4.9 交给 App Builder

1. 扩展用现有脚本 `factory/chat_features/model-hub/scripts/aihub_to_manifest.py` 整理目录。
2. 前端依次调用现有接口(封装见 `frontend/src/api/appBuilderImport.ts`,前缀 `/api/app-builder/import`):
   `scan-bins` → `auto-export` → `auto-export/status` → `dry-run` → `commit`。参数和分支处理以现有 `PromoteToAppBuilderCard` 为准。

限制:仅单模型包;多子模型(语音识别、合成)本期不支持,界面上禁用并说明。扩展依赖宿主内的脚本路径,只适用于内置扩展。

### 4.10 Agent 工具与技能

**能力以“工具 + 技能”提供,不依赖用户选中扩展。** 扩展界面只是另一个入口,两者共用同一套后端和任务记录。

工具按权限分组合并为 3 个,减少每轮对话携带的定义:

| 工具 | action | group | result_category | mutating |
|---|---|---|---|---|
| `aihub_query` | 搜索公开模型、设备列表、账号模型、任务状态 | read | query | false |
| `aihub_download` | 下载公开模型、下载编译结果 | edit | command | true |
| `aihub_run` | 编译、云端测速、本机测速 | command | command | true |

- 技能按需加载,写清流程(取得模型 → 编译 → 测速)、参数和常见错误;`skills[].default_mode` 设为 `both`。
- 长任务:工具提交后返回任务号;查询任务状态支持 `wait_seconds`(上限 60),避免 Agent 空转轮询。
- Key 在设置页的扩展配置里填写,不需要先选中扩展;缺 Key 时工具返回明确的配置指引。
- `sandbox: false`:不选扩展也可用。
- 工具不接收 Key;站点缺省取 `default_site`。
- **上传限制:** 编译和测速会把文件传到云端。工具只接受模型后缀,且路径须在 `download_dir` 或扩展数据目录内;其他位置请用户在界面里操作。扩展拿不到宿主的文件权限检查,所以在这里收紧。
- 技能改为指导调用上述工具;保留 Model Hub 里有价值的推理说明和各模型 `NOTES.md`。

### 4.11 与现有功能的衔接

- `system_prompt_builder.py`:删除内置模式后,`_auto_detect_tool_mode` 对云端设备类请求应返回 `None`,但**仍要阻止误判为 `model_build`**。
- `model-builder/SKILL.md` 里"转到 Model Hub"的指引改为指向扩展。
- App Builder 对未整理下载目录的识别(`detect_unnormalized_aihub`)保留。
- 旧会话或旧配置里的 `aihub-device`、`model-hub` 模式值要被安全忽略。

## 5. 实现计划

每个阶段单独成 PR,做完即可使用。阶段 1–3 期间内置按钮保留。

### 阶段 0:确认事实(不改产品代码)

| 任务 | 完成标准 |
|---|---|
| 0.1 用一个小模型跑一次编译和测速 | 确认 P3 的单位和 P4 的目标模型 ID;保存脱敏后的返回样例供单测用 |
| 0.2 国内网络下载公开清单和一个模型包 | 记录是否可达、速度、是否需要代理 |
| 0.3 在未装 QAIRT SDK 的 ARM64 机器上加载一个 `.dlc` | 确认 4.8 的前提;不成立则把 SDK 列为本机测速的依赖 |

**阶段 0 结果(2026-12-26,`squeezenet1_1` float,中国站,Snapdragon X Elite CRD)**

| 项 | 结果 |
|---|---|
| 单位(P3) | **确认是微秒。** 云端 `estimated_inference_time` = 793(0.79 ms);本机同一 DLC 中位数 0.68 ms。现有代码会算成约 0.0008 ms |
| 编译结果 ID(P4) | **确认有误。** `job.model` = `m6qex59yn`(输入),`get_target_model()` = `m9nzv8wxq`(结果) |
| 耗时 | 编译 99 秒,测速 427 秒(单次样本),长任务必须异步 |
| 账号模型 | 一次编译会出现上传模型、中间 ONNX、结果 DLC 多条;上传中断也会留下条目。列表需区分来源 |
| 下载 | 4.6 MB 用时 3.2 秒 |
| 不装 SDK 运行 | DLC 加载和测速成功;进程的 QNN 模块来自 `qai_appbuilder` 自带目录,没有 `C:\Qualcomm` 下的模块。测试机装有 SDK(PATH 已裁剪),DSP 侧库的来源未核查 |

**新问题 P10:带 TLS 检查的网络下证书校验失败,本地模型无法上传。** 表现:公开下载报 `CA cert does not include key usage extension`;SDK 向中国区 S3 上传报 `self-signed certificate in certificate chain`(botocore 不读系统证书库)。测试脚本的解法:导出 Windows 根证书给 `AWS_CA_BUNDLE`,并关闭 `VERIFY_X509_STRICT`(证书链和主机名仍校验)。扩展需内置等价处理,且只作用于自己的连接;放宽严格校验这一点需评审。

### 阶段 1:云端编译与测速(替代 AI Hub Device)

| 任务 | 内容 |
|---|---|
| 1.1 | 扩展骨架、设置项、Key 迁移 |
| 1.2 | `sites.py`、`cloud.py`、`tasks.py` |
| 1.3 | `routes.py` 与单测(SDK 打桩) |
| 1.4 | 工具栏,编译 / 测速 / 任务弹窗,三语文案 |
| 1.5 | Agent 工具和技能 |

验收:不选扩展时,聊天里能完成同样操作(云端模型和本地模型各试一次);P10 解决(带 TLS 检查的网络下能上传本地模型);P1–P7 逐项通过;重启后任务仍在;两个站点的 Key 互不串用;日志和响应中不出现 Key;聊天里一句话能完成编译加测速。

**阶段 1 现状(2026-12-26)**

- 已验证:扩展经真实加载器加载;中国站用 `inception_v3`(带外部权重的本地 ONNX)完成上传、编译(约 2 分钟)、测速(约 7 分钟,2.48 ms,228 层全在 NPU)、下载和列表关联;带 TLS 检查的网络下上传成功(P10);两个站点的模型和设备列表可读取。
- 界面为一个弹窗,页签:模型、设备、编译、测速、任务、设置。任务按站点显示,可搜索、翻页、删除,测速报告可下载。
- 未验证:聊天中由模型调用工具(内置 `aihub-device` 技能和自动切换仍在,可能抢占);全球站的编译和测速;x64。
- 未做:编译和测速表单的模型下拉(目前填路径或 Model ID,或从列表带入);编译后链接。
- 证书处理见 `net.py`,放宽 `VERIFY_X509_STRICT` 一项需评审。

### 阶段 2:公开模型下载

`catalog.py`、`downloads.py`、模型库弹窗、"发送到编译"、`aihub_query` 和 `aihub_download`。
验收:`resnet50` ONNX 能从下载走到云端测速;`whisper_base` 这类无 ONNX 的模型有明确提示;清单不可达时给出可读错误;证书校验开启(P8、P9)。

### 阶段 3:本机测速与 App Builder

`local_bench.py`、`bench_worker.py`、整理和导入流程。
验收:ARM64 上 `.dlc` / `.bin` 测速出结果;x64 上不显示入口且接口返回不支持;单模型导入后出现在 App Builder 并能运行。

### 阶段 4:下线内置版本

仅在阶段 1–3 验收通过、且功能对照表(逐节对照两个旧 `SKILL.md`)无缺项后进行。

删除或修改:

- 后端:`interfaces/http/routes/aihub.py`、`apps/api/_aihub_di.py`,以及 `apps/api/di.py`、`main.py`、`_chat_feature_skill_provider.py` 中的引用
- 技能:`factory/chat_features/aihub-device/`、`model-hub/`(脚本和 `NOTES.md` 先迁入扩展);同步 `skill_discovery.py`、`platform/skills/discovery.py`
- 前端:`ModeFrameAiHubDevice.vue`、`ModeFrameModelHub.vue`、`ModelHubEmptyState.vue`、`api/aiHubDevice.ts`、相关文案,以及 `ChatComposer.vue`、`ChatView.vue`、`ChatMessageList.vue`、`ModeIntroCard.vue`、`AppConfigPanel.vue`、`useForgeConfig.ts`、`useChatTransport.ts`、`frameHandlers.ts`、`usePromoteReadyDetection.ts`、`stores/` 中的分支
- 其他:`forge_config.py`、`factory/db_staging/kv_user_prefs.jsonl`、`tools/openapi/api-snapshot.json`、`frontend/src/types/api.ts`、`Setup.bat` 提示、README
- 测试:见第 6 节

## 6. 测试

| 层 | 位置 | 内容 |
|---|---|---|
| 单元 | `tests/unit/factory/ai_hub/`(参照 `ssh_toolkit/`) | 清单解析、下载安全、任务状态机、单位换算、Key 迁移与脱敏、工具路径限制 |
| 接口 | 同上 | 路由与错误映射,SDK 打桩 |
| 端到端 | `tests/e2e/test_ai_hub.py` | 扩展加载、启停、无 Key 时的行为 |
| 手工 | 清单 | 两个站点的真实任务;ARM64 本机测速;x64 界面 |

阶段 4 迁移或删除:`tests/unit/apps/api/test_aihub_di.py`、`tests/unit/interfaces/http/routes/test_aihub_*.py`、`tests/unit/qai/chat/test_system_prompt_builder_aihub_device.py`、`frontend/src/api/aiHubDevice.spec.ts`、`ModeFrameAiHubDevice.tooltips.spec.ts`。

运行注意(本机实测):e2e 固定用 8989 端口,需先停掉正在运行的实例,并设置 `QAI_E2E_PYTHON`(或用 `tests/e2e/run_e2e.py`);临时目录过深会因 pycache 路径超长导致导出类单测失败。

## 7. 风险

| 风险 | 应对 |
|---|---|
| 公开清单格式或地址变化 | 容错解析;版本可手动指定;固定一份样例做单测 |
| 前端无法用 `.vue`,约 1000 行界面要重写 | 按弹窗拆文件;阶段 1 只做必需控件 |
| 扩展选中状态刷新后丢失 | 接受;Agent 工具不依赖选中状态 |
| 入口比现在深一层 | 接受(已选择);框架支持一级按钮后再调整 |
| 上传涉密模型到云端 | 提交前界面提示;工具归 `command` 权限组并限制路径 |
| 下载内容无上游校验和 | 强制证书校验和域名白名单,记录 sha256 |

## 8. 决定与待决

已定:做成内置扩展;能力以工具加技能提供,不选扩展也可用;入口先放 Extension 菜单;x64 不做本机测速;转换走云端。

待决:

| 编号 | 问题 | 建议 |
|---|---|---|
| D3 | 阶段 3 之后是否还需要 ADB 测速 | 有 x64 用户提出再做 |
