# appbuilder 扩展与 ModelBuilder（MB）扩展兼容方案

> 状态：草案，待评审
> 清单每个字段与前后端每个接口的含义见同目录 [`x_appbuilder-extension-api-reference.md`](x_appbuilder-extension-api-reference.md)。
> 范围：qai-appbuilder（下称 appbuilder）用户扩展框架、`factory/extensions/` 下 4 个现有扩展；MB 仓库 `C:\work\code\QAIModelBuilder`
> 依据：两边源码只读分析（见文末"依据文件"）。对照版本：MB `main` @ `d12d2c16b`（2026-12-22），appbuilder `release/3.3.0` @ `79e815d9`。未经原型验证的结论已标"待核实"。
> 修订：2026-12-22 按 MB 源码逐条核对，修正 `data_root`、secret 存储、设置值读取、设置表单、阶段限制、MCP 删除行为等结论（见 §4、§7、§8、§11）。
> 修订：2026-12-23 用 system-info 1.1.1 → 1.1.3 在 MB 上实测导入，补充"无 mode 的用户包在 MB 上看不到、模型调不到工具"的结论（见 §6.4，并同步 §9、§10、§12）。
> 评审：需要 MB 开发人员确认的内容汇总在 §0，正文对应位置以 **【MB-n】** 标注。

---

## 0. 需 MB 评审的事项

本方案由 appbuilder 侧完成绝大部分工作。**MB 必须改代码的只有 MB-1**，其余各项都按 MB 现有实现进行，MB 不改代码也能跑通。但其中一部分依赖的是 MB 内部实现，而不是 MB 承诺过的 SDK 接口，MB 以后改动可能让扩展悄悄失效。

### 0.1 按 MB 需要做的事分类

| MB 需要做的 | 含义 | 编号 |
|---|---|---|
| **改代码（必需）** | MB 不改，方案无法成立 | MB-1 |
| **承诺不变（依赖内部实现）** | 现在能用，但靠的是 MB 内部文件、核心路由或未文档化的行为。请 MB 确认"可以这样用，改之前会通知"，或告诉我们应改用哪个正式接口 | MB-2、MB-4、MB-5、MB-9、MB-12、MB-14、MB-17 |
| **确认理解** | 使用的是 MB 正式 SDK 或现有行为，只需确认我们读对了源码、用法符合设计意图 | MB-3、MB-6、MB-7、MB-8、MB-10、MB-11、MB-13、MB-15、MB-16 |

**可选增强**（与上面的分类独立）：MB 不做也能工作，正文都有替代方案；MB 若愿意做，可以去掉对内部实现的依赖或改善体验。涉及 MB-4、MB-5、MB-8、MB-9、MB-10、MB-11、MB-12、MB-14。

**可能需要 MB 补接口的一项**：MB-12。如果 MB 环境里没有 pip，又没有正式途径拿到 `install_root`（从而调不到 MB 自带的 uv），skill-manager 在 MB 上就装不了包。这种情况下需要 MB 提供一个小接口或推导方法。

**最需要 MB 关注的三项**：
- **MB-5**：后端直接读 MB 内部文件 `data/config/extensions/<name>.json`。
- **MB-9**：扩展前端直接调 MB 核心的 `/api/chat/mcp/*`，不用审批即可注册任意命令，涉及 MB 的产品和安全立场。
- **MB-12**：扩展在运行时自己执行 pip / uv。

### 0.2 明细

"MB 需要做的"一列：**改代码** / **承诺不变** / **确认理解**。"依赖的内部实现"一列写明具体依赖了 MB 的哪个内部文件、路由或行为；为"—"表示只用正式 SDK。"可选增强"一列为"—"表示没有增强请求。

| 编号 | MB 需要做的 | 事项 | 依赖的内部实现 | 可选增强 | 我们的做法 / 假设 | 请 MB 答复 | 正文 |
|---|---|---|---|---|---|---|---|
| MB-1 | **改代码** | 清单顶层放行 `x_appbuilder` | — | — | `manifest.schema.json` 顶层 `properties` 加 `"x_appbuilder": {"type": "object"}`，`additionalProperties: false` 不变；`sdk/manifest.md` §1.1 表格补一行（`test_manifest_doc_keys.py` 要求）。MB 不解析其内容 | 是否同意；是否还有其他校验点（Studio validator、release 检查、catalog DTO 等）会拒绝或丢弃该键；MB 想用 `x_appbuilder` 还是更通用的命名 | §3.3 |
| MB-2 | **承诺不变** | 保留名字 `x_appbuilder` / `host_name` | MB ctx / 前端 `api` 上当前没有 `host_name` 成员（`DiExtensionContext` 为 `slots=True`） | — | 扩展用 `getattr(ctx, "host_name", None)` 和 `api.host_name` 判断宿主，MB 上取不到即视为 MB | MB 将来不在 ctx / 前端 `api` 上引入同名成员；或建议更合适的宿主识别方式 | §1、§4.3 |
| MB-3 | 确认理解 | 工具元数据取值 | — | — | 示例用 `group: read/edit`、`result_category: query/receipt`、`mutating`、`read_only_ok`；handler 返回普通 dict | `result_category: receipt` 等取值是否对返回结构有额外要求；用户包工具在 local / 子 agent / 讨论模式下的默认可见性是否符合预期（`host_local`、`mutating` 未声明时默认 True） | §3.1、§3.2 |
| MB-4 | **承诺不变** | 扩展数据目录 | `ctx.data_root` 是应用 `data/` 根；`data/ext_data/` 目前未被 MB 使用 | 提供官方的每扩展数据目录 | MB `ctx.data_root` 是应用 `data/` 根，扩展自定 `data_root / "ext_data" / <name>`（避开开发版的 `data/extensions`） | 该路径是否会与 MB 现有或计划中的目录冲突、是否会被备份 / 迁移 / 清理逻辑处理；MB 是否有或愿意提供官方的每扩展数据目录 | §4.2 |
| MB-5 | **承诺不变** | 后端读取 `settings_schema` 非 secret 值 | MB 内部存储文件 `data/config/extensions/<name>.json`（`JsonConfigValues`）及其 JSON 结构 | ctx 上提供读取接口 | MB 没有 ctx 接口，扩展直接读 `data/config/extensions/<name>.json`；secret 用 `ctx.secret_store().get(key)` | 直接读该文件是否可接受；是否愿意在 ctx 上提供读取接口（如 `ctx.extension_config()`），以便去掉这个依赖 | §4.2 |
| MB-6 | 确认理解 | 延迟导入 `qai.ext` | — | — | `qai.ext` 只在 appbuilder 分支内延迟导入；MB 的 import 白名单只在 CI 中检查内置包，加载时不检查 | MB 是否计划对用户包启用加载时或导入时的 import 检查；若启用，分支内对非白名单模块的导入是否会被拒 | §4.5 |
| MB-7 | 确认理解 | 用户包路由前缀 `/api/ext/<name>` | — | — | 用户包 `register_router(prefix="/api/ext/<name>")`；核对 `_checked_prefix` 只要求在 `/api/` 下且不与保留路径重叠 | `/api/ext/` 是否有保留给内置或 `package_tools` 的意图；是否建议用户包用别的前缀 | §5.2 |
| MB-8 | 确认理解 | 扩展级提示词 | — | 为无 mode 用户包提供提示词注入点 | MB 上 prompts 降级为扩展自带 skill，硬规则不再强制注入 | 是否愿意为不声明 mode 的用户包提供提示词注入点；或确认 skill 方式是推荐做法 | §6.3 |
| MB-9 | **承诺不变** | 扩展前端直接调核心 MCP 接口 | MB 核心路由 `/api/chat/mcp/*` 及其 DTO（非扩展 SDK） | 提供扩展用的 MCP 注册 SDK 接口 | skill-manager 前端用 `api.http.json` 调 `/api/chat/mcp/*` 注册、启停、删除服务器，必要时打开全局总开关；用名字前缀 `<扩展名>-` 识别自己的服务器 | 用户扩展调这些核心接口是否符合 MB 的安全和产品立场（无审批即可注册任意命令）；接口和 DTO 是否稳定；是否希望改走某个 ctx / SDK 接口 | §7.1、§7.3 |
| MB-10 | 确认理解 | `DELETE` MCP 服务器不结束会话子进程 | — | `DELETE` 时释放会话子进程 | 按源码，`DELETE` 只关闭全局连接，会话级运行时要到重新规划时才退出；Windows 下会锁住包目录 | 理解是否正确；是否愿意让 `DELETE`（或加参数）同时释放各会话中该服务器的子进程 | §7.2、§7.5 |
| MB-11 | 确认理解 | 用户扩展卸载钩子 | — | 卸载前钩子或按来源清理 | MB 卸载扩展时不通知扩展，它注册的 MCP 服务器会遗留 | 是否有或愿意提供"卸载前"钩子，或由宿主按来源清理 | §7.3 |
| MB-12 | **承诺不变**（可能需补接口） | 用户扩展运行时自行 pip / uv 安装 | 运行时 subprocess 不受限制；`sys.executable`；`bundled_path.installed_uv_exe` 与 `<install_root>/data/bin/uv/uv.exe` 位置 | 提供获取 `install_root` 或 uv 路径的正式途径 | skill-manager 绕过 `requires.python`，在运行时用 subprocess 把 wheel 装到自己的数据目录（`--target`），再作为 MCP 服务器启动；没有 pip 时用 MB 自带的 uv（`qai.platform.process.bundled_path.installed_uv_exe`，在 SDK 白名单内） | 政策上是否允许；MB 打包环境中 pip 是否可用；`installed_uv_exe` 对用户扩展是否可用、`install_root` 怎么拿；`sys.executable` 是否就是应用解释器 | §7.6 |
| MB-13 | 确认理解 | `mcp_pip_install_detector` | — | — | 假设它不会对扩展 `--target` 到自己数据目录的 `*-mcp` 脚本自动登记条目 | 是否会触发；若触发，与扩展自己注册的条目如何共存 | §7.6 |
| MB-14 | **承诺不变** | 带前端包的设置页 | MB 核心路由 `GET/PUT /api/extensions/{name}/config` | ESM 包也自动渲染 `settings_schema` 表单 | ESM 包没有宿主设置表单，扩展用 `api.settingsSections.register` 自绘，经 `api.http.json` 读写 `GET/PUT /api/extensions/{name}/config` | 这两个接口是否对用户扩展开放并保持稳定；是否愿意对 ESM 包也自动渲染 `settings_schema` 表单 | §8.2 |
| MB-15 | 确认理解 | 面板映射 | — | — | appbuilder 的 `api.panel` 映射为 `overlays.register/open`，入口按钮用 `composerActions.register`，关闭靠 overlay 组件 emit `close` | 这是否是 MB 推荐的用户扩展面板做法；或应改用 `panels` / `navigation` | §8.2 |
| MB-16 | 确认理解 | 含代码用户包的加载确认 | — | — | Studio 导入、重载时弹安全确认，授权只存内存；普通启动未找到确认步骤 | 普通启动时是否需要确认；用户把包直接拷进用户扩展目录、或经 `import-zip` 导入，哪个是推荐的分发方式 | §9 |
| MB-17 | **承诺不变** | SDK 稳定性与变更通知 | ctx / api 的阶段限制、handler 约定、前端准入规则等实现细节 | — | appbuilder 按 MB `d12d2c16b` 实现 ctx / api 子集；阶段限制、handler 约定、前端准入规则照抄 MB | 哪些接口已经稳定、哪些可能变；变更是否能通知或在 changelog 中标出；是否可以把一个双宿主示例扩展加入 MB 的兼容性测试 | §11、§12 |

> MB 侧只有 MB-1 是必需的代码改动。"可选增强"一列非"—"的各项，MB 不做时按正文中的替代方案执行。

---

## 1. 目标与原则

**目标**：同一份扩展包（一个目录、一份 `extension.json`、一套代码）既能在 appbuilder 上运行，也能作为用户扩展在 MB 上运行。

**原则**

1. **MB 的扩展接口是唯一标准。** appbuilder 改造自身扩展框架，按 MB 的清单格式、后端钩子和前端 `api` 实现一个子集。
2. **MB 只做一处必需的代码改动：清单 schema 放行顶层 `x_appbuilder` 字段**（外加同步 MB 清单文档一行，见 §3.3）**【MB-1】**。其余仅为可选增强请求（见 §0）。
3. **appbuilder 只适配现有扩展用到的能力。** MB 上有而现有扩展用不到的功能，appbuilder 一律不实现。
4. **appbuilder 独有的能力放进清单的 `x_appbuilder` 对象。** MB 忽略它，对应功能只在 appbuilder 上生效。
5. **宿主标记统一为 `host_name`。** appbuilder 上的值是 `"x_appbuilder"`，MB 上没有这个字段。扩展靠它判断走哪条分支。**【MB-2】**
6. **缺少必需字段时，安装阶段直接报错并说明原因**，不留到运行时才失败。

**不在本方案范围内**

- 反方向（MB 内置扩展搬到 appbuilder 运行）。
- MB 上的用户提示文案（后续单独讨论）。
- appbuilder v1 清单（`manifest_version: 1`）的历史兼容：**不做**。改造后 appbuilder 只认本方案的格式，现有 4 个扩展一次性迁移。

---

## 2. 总体架构

```
┌──────────────────────── 一份扩展包 ────────────────────────┐
│ extension.json   MB v2 字段 + x_appbuilder { ... }          │
│ python/qai_ext_<snake>/   build_services / wire_into_chat   │
│                           FastAPI APIRouter                 │
│                           核心业务模块（不依赖 ctx）           │
│ frontend/index.js         activate(api)，原生 ES 模块        │
│ skills/<id>/SKILL.md      两边共用                           │
└─────────────────────────────────────────────────────────────┘
            │                                   │
            ▼                                   ▼
   appbuilder 宿主（改造）                 MB 宿主（只放宽清单）
   - 认 MB v2 清单 + x_appbuilder          - 忽略 x_appbuilder
   - 实现 MB ctx / api 子集                - 原生加载
   - host_name = "x_appbuilder"            - 无 host_name
   - 保留 MCP、prompts、actions 等独有能力
```

---

## 3. 清单（extension.json）

### 3.1 统一格式

顶层使用 MB v2 字段，appbuilder 独有内容全部放进 `x_appbuilder`。

```jsonc
{
  "name": "qualcomm-case-manager",            // kebab-case，等于目录名
  "version": "0.1.0",                          // 严格 x.y.z
  "api_version": 2,
  "description": { "en": "...", "zh-CN": "...", "zh-TW": "..." },  // en 必填
  "display_name": { "en": "...", "zh-CN": "...", "zh-TW": "..." },

  "python_package": "qai_ext_qualcomm_case_manager",   // = "qai_ext_" + snake(name)
  "frontend": "frontend/index.js",

  "requires": { "python": ["packaging>=23"] },

  "skills_dir": "skills",
  "skills": [
    { "dir": "skills/case-create", "editions": ["internal", "external"], "default_mode": "both" }
  ],

  "contributes": {
    "tools": [
      { "name": "case_query",      "group": "read", "result_category": "query",   "mutating": false, "read_only_ok": true },
      { "name": "case_save_draft", "group": "edit", "result_category": "receipt", "mutating": true }
    ],
    "settings_schema": {
      "fields": [
        { "key": "case_username", "type": "secret", "label": { "en": "Case API username" } },
        { "key": "timeout", "type": "number", "label": { "en": "Request timeout (s)" },
          "default": 60, "min": 5, "max": 600 }
      ]
    }
  },

  "x_appbuilder": {
    "prompts": [ { "when": "active", "file": "prompts/active.md" } ],
    "ui": {
      "icon": "🎫",
      "actions":  [ { "id": "test_connection", "in_settings": true, "requires_saved": true } ],
      "commands": [ { "name": "case", "action": "open_case", "subcommands": [ { "name": "guide" } ] } ]
    },
    "tools": { "case_save_draft": { "opens_panel": "submit", "opens_panel_key": "draft_id" } },
    "mcp_servers": [],
    "dynamic_mcp_servers": false,
    "settings": { "case_username": { "reveal": true } }
  }
}
```

### 3.2 字段归属表

**两边共用（MB v2 字段，appbuilder 必须支持）**

| 字段 | 规则（以 MB 为准） | appbuilder 现状 → 改造 |
|---|---|---|
| `name` | `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`，≤64，等于目录名 | 规则一致 |
| `version` | 严格 `x.y.z` | 原来只要求非空，改为严格校验 |
| `api_version` | 必填，值为 2 | 取代 `manifest_version` |
| `description` | 三语对象，`en` 必填 | 原来可为字符串，改为对象 |
| `display_name` | 三语对象，可选 | 取代 `ui.label` |
| `python_package` | 必须等于 `"qai_ext_" + name.replace("-", "_")`；`python/<pkg>/__init__.py` 必须存在；`python/` 下不能有其他可导入的名字 | 取代 `entry`；现有包名 `sysinfo`/`skill_ext`/`qpm_ext`/`case_ext` 要改名 |
| `frontend` | 用户包只能是 `frontend/index.js` | 取代 `ui.module`；目录由 `web/` 改为 `frontend/` |
| `requires.python` | PEP 508 列表 | **新增**：appbuilder 要能安装（`psutil`、`packaging`） |
| `skills_dir`、`skills[]` | `skills[]` 是数组，`dir`、`editions` 必填，可带 `default_mode` | 原来是对象 `{dir, default_modes}`，改为数组 |
| `contributes.tools[]` | `name`、`group`、`result_category` 必填；不允许额外键；名字不能含 `__`；`mutating`、`host_local` 未声明时对扩展工具默认为 True **【MB-3】** | 取代顶层 `tools[]` |
| `contributes.settings_schema.fields[]` | 类型 `string/secret/boolean/number/select`；`label` 三语；`options` 为 `{value, label}` | 取代顶层 `settings[]`；类型名 `text→string`、`bool→boolean` |

**仅 MB 使用（appbuilder 解析时忽略）**

`engine`、`editions`、`platforms`、`requires.extensions`、`requires.python_optional`、`agents_dir`、`edition_paths`、`bootstrap`、`permissions`、`guard_tokens`、`secrets`、`lifecycle`、`diagnostics`、`auth`、`exports`、`storage`、`release`、`contributes.modes`、`contributes.static`、`contributes.settings`、`contributes.package_tools`、`contributes.cli`、`contributes.tables_owned`、`contributes.features`。

> 例外：`lifecycle.shutdown_timeout_s` 可选择在 appbuilder 上实现，用作 `on_shutdown` 超时，成本很低。

**仅 appbuilder 使用（放在 `x_appbuilder`，MB 忽略）**

| `x_appbuilder` 下的键 | 来源（v1） | 说明 |
|---|---|---|
| `prompts[]` | `prompts[]` | `when: always/active`；MB 无等价机制（见 §6） |
| `ui.icon` | `ui.icon` | 扩展菜单图标 |
| `ui.actions[]` | `ui.actions[]` | 只用于设置页按钮和斜杠命令；输入框按钮用 `api.modes` 的工具栏（两边同一份），清单里写普通按钮会加载失败 |
| `ui.commands[]` | `ui.commands[]` | 斜杠命令；MB 上不可用，只是少一个入口 |
| `tools.<name>.opens_panel` / `opens_panel_key` | `tools[].opens_panel*` | 工具成功后打开面板；按工具名映射，避免放宽 MB 的 `tool` 对象 |
| `mcp_servers[]`、`dynamic_mcp_servers` | 同名 | 见 §7 |
| `settings.<key>.reveal` | `settings[].reveal` | secret 字段回显；MB `settings_field` 没有此字段 |

**v1 中被删除的字段**

| 字段 | 去向 |
|---|---|
| `manifest_version` | 由 `api_version` 取代 |
| `entry` | 由 `python_package` 取代 |
| `routes[]` | 删除。路由改由代码中的 FastAPI router 声明（见 §5），路径和请求体限制由代码管理 |

### 3.3 校验规则

**MB 侧（唯一必需改动）【MB-1】**

- **只放行 `x_appbuilder` 一个键**（已定）：在 `manifest.schema.json` 顶层 `properties` 中加入 `"x_appbuilder": {"type": "object"}`。顶层 `additionalProperties: false` 保持不变，其他未知键仍然报错；不使用 `^x_` 前缀匹配。
- MB 不校验 `x_appbuilder` 内部结构，内部结构由 appbuilder 校验。
- 子对象（`tool`、`settings_field` 等）保持严格，appbuilder 独有信息不写进去。
- 这份 schema 同时被 Python 校验器（`manifest_validator.py`，`check_release.py` 也加载它）、Vite 插件的 TS 校验器（`manifestValidator.ts`）和 `manifest_records` 读取，改这一处即可，没有另外的 pydantic `extra=forbid` 模型。
- 现有"未知顶层键被拒"的测试用例（`manifest-cases/invalid/unknown-top-level-key.json` 用的是 `entry_point`、`qaiExtensionsPlugin.spec.ts` 用的是 `surprise`）不受影响。
- **还要改 MB 文档**：`test_manifest_doc_keys.py` 要求 `docs/.../sdk/manifest.md` §1.1 表格中有每个顶层键的对应行，需为 `x_appbuilder` 加一行（说明"保留给 appbuilder，MB 忽略"）。

**appbuilder 侧**

- 只认本方案的格式（MB v2 字段 + `x_appbuilder`），**不再解析 v1 清单**。`manifest_version`、`entry`、顶层 `tools`/`settings`/`routes`/`ui`/`prompts`/`mcp_servers` 出现时，按未知字段报错，提示迁移。
- MB 的其他字段忽略，不报错。
- `x_appbuilder` 内部按严格模式校验（未知键报错），避免拼写错误导致功能静默失效。
- 必需字段缺失或格式错误（`name`、`version`、`api_version`、`description.en`、`python_package` 与目录、工具的 `result_category`、`skills[].dir/editions` 等）时，**安装阶段报错**，提示具体字段。
- 工具名在 `contributes.tools` 中声明、代码却没注册，或者注册了没声明，都报错（沿用现有规则）。

---

## 4. 后端接口（appbuilder 实现 MB `ctx` 子集）

### 4.1 加载流程

| 阶段 | MB | appbuilder 实现 |
|---|---|---|
| 导入 | 把 `python/` 插到 `sys.path` 后 `import_module(python_package)` | 同样做法 |
| 构建 | `build_services(ctx)` → `services`；**必须是同步函数**，返回 awaitable 判为 `contract.conflict` | 依次调用；**按 MB 规则强制阶段限制** |
| 接线 | `wire_into_chat(ctx, services)`，必须同步，且**必须返回所注册工具名的元组**（没有则返回 `()`，MB 上返回 `None` 会使扩展不可用）；`register_chat_tool` 只能在这里调（`@_phases(WIRE)`） | 同上 |
| 启动 | `on_startup(ctx, *, is_primary)` | 调用，`is_primary=True` |
| 关闭 | `on_shutdown(ctx)`，逆依赖序，有超时 | 卸载和重载时调用，取代 `on_unload` |
| 会话关闭 | `on_conversation_close(ctx, conversation_id, *, reason)` | 可选，接到会话删除流程上 |

钩子都可以缺省。`build_services` 的返回值要原样传给后续钩子。`on_startup` / `on_shutdown` / `on_conversation_close` 可同步也可异步。

**阶段限制（MB 强制，appbuilder 照做）**：`register_chat_tool` 只在 WIRE；`register_router` 只在 BUILD/WIRE；`report_availability` 在 WIRE/STARTUP；MB 的 `ctx.settings` 只在 STARTUP 之后。appbuilder 采用相同规则并抛出同样的阶段错误，这样扩展在 appbuilder 上通过，在 MB 上也不会因阶段问题失败。

### 4.2 `ctx` 成员（appbuilder 必须提供）

| 成员 | MB 语义 | appbuilder 现有对应 |
|---|---|---|
| `name` | 清单 `name` | `ctx.name` |
| `extension_root` | 扩展目录（MB 上是冻结的 revision 副本，只读） | `ctx.root`（改名） |
| `data_root` | **整个应用的 `data/` 根目录**，不是扩展专属目录 | 提供同语义的 `data_root`。扩展统一使用 `data_root / "ext_data" / ctx.name` 作为自己的数据目录（由扩展创建）。不用 `data/extensions/`：MB 开发版把用户扩展包本身放在 `<data_root>/extensions`，会冲突。原 `ctx.data_dir` 删除 **【MB-4】** |
| `logger` | 带 `extension=<name>` 的 logger | `ctx.logger` |
| `config` | `config.toml`，只读 | `ctx.config` |
| `load_config(model, section=)` | pydantic 校验后的配置 | 新增 |
| `secret_store(namespace=None)` | **方法**，返回 `ext.<name>` 命名空间的 `ScopedSecrets`：`get/set/delete/list_keys/exists` | 由 `ctx.secrets` 改为方法 `ctx.secret_store()`；`namespace` 参数只接受 `None` |
| `proxy_url()` | 当前代理 | 同名 |
| `ssl_verify` | TLS 校验开关（property） | 同名 |
| `register_chat_tool(name, handler, *, schema=None)` | 名字必须在 `contributes.tools` 里声明。handler **必须 async**，调用方式 `await handler(request)`；`request.arguments`（dict）、`.conversation_id`、`.tab_id`、`.tool_name`。返回普通值为成功；返回 `{"ok": False, "error_code", "error_message"}` 为失败；抛异常为 `handler_failed`。`schema` 为 OpenAI 格式 `{"type":"function","function":{name,description,parameters}}`，**不传则工具不对模型可见** | 由 `register_tool` 改写；参数形式与现有 `ToolCall` 基本一致，appbuilder 构造同形对象传入；`description/parameters` 改为从 `schema` 读取 |
| `register_router(factory, *, prefix, …)` | `factory(services, ctx)` 返回 `APIRouter`；`prefix` 在 `/api/` 下 | 新增，见 §5 |
| `report_availability(available, detail)` | 自报运行环境不可用 | 可选 |
| 设置值读取 | `settings_schema` 的值：secret 字段在 secret 存储 `ext.<name>` 下，键名即字段 `key`，可用 `ctx.secret_store().get(key)` 读；非 secret 字段存在 `data/config/extensions/<name>.json`，**MB 没有提供 ctx 读取接口** | 见下方"设置值读取约定" **【MB-5】** |
| `settings` | **MB 语义不同**：异步用户偏好存储（`ScopedPrefs`，`await get(key, default)`），只在 STARTUP 之后可用，与 `settings_schema` 无关 | 不实现。现有扩展的 `ctx.settings.get(...)` 全部改写 |
| `on_shutdown` 钩子 | 卸载、重载、退出时调用 | 取代 `ctx.on_unload` |

**设置值读取约定**

每个扩展提供一个 `read_settings(ctx) -> dict` 小函数，统一读取 `settings_schema` 值：

- secret 字段：两边都用 `ctx.secret_store().get(key)`（appbuilder 的 secret 服务名同样是 `ext.<name>`，键名与字段 `key` 一致）。
- 非 secret 字段：appbuilder 上用 `ctx.host_settings()`（appbuilder 独有，见 §4.3）；MB 上读 `ctx.data_root / "config" / "extensions" / f"{ctx.name}.json"`，缺失的键用清单 `default` 补齐。
- 读 MB 的 JSON 文件依赖 MB 内部存储路径，属于约定而非 SDK 接口，需在兼容性测试中覆盖。**【MB-5】** 若 MB 在 ctx 上提供读取接口，`read_settings` 改用该接口。

### 4.3 appbuilder 独有的 `ctx` 成员

扩展使用前先判断 `getattr(ctx, "host_name", None) == "x_appbuilder"`。

| 成员 | 说明 |
|---|---|
| `host_name` | 只读，值 `"x_appbuilder"`。MB 上不存在 **【MB-2】** |
| `set_mcp_servers(specs)` | **新增**，取代只能在 `activate` 中调用的 `register_mcp_server`。提交本扩展当前应有的全部 MCP 服务器（期望状态），任何阶段都可调用。见 §7.5 |
| `await apply_mcp()` | **新增**。等 MCP 注册表同步完成：被去掉的服务器已断开、子进程已退出。见 §7.5 |
| `register_action(id, handler)` | 保留，对应 `x_appbuilder.ui.actions`（设置页按钮 / 斜杠命令） |
| `host_settings()` | 返回 `settings_schema` 非 secret 字段的当前值（含默认值），供 §4.2 的 `read_settings` 使用 |

### 4.4 不实现的 MB 成员

`database`、`forge_prefs`、`conversation_meta`、`get_service` / 跨扩展服务、`register_mode`、`register_prompt_fragment`、workspace provider、QAIRT、CLI、MCP 市场条目注册、事件、auth claims、bootstrap 等。被调用时抛出明确的"appbuilder 不支持 <成员名>"错误。

### 4.5 `qai.ext` 的处理

4 个扩展的入口都 `from qai.ext import ActionCall, ActionResult, ExtensionContext, RouteRequest, RouteResponse, ToolCall`。MB 中除了 `ExtensionContext`（Protocol，成员不同），其余 5 个类型都**不存在**；`qai.ext` 也不在 MB 的 SDK import 白名单内（白名单只放行 `qai.platform.extensions.sdk`、`qai.chat.sdk` 等部分 `qai.*` 模块）。在 MB 上顶层 `from qai.ext import ...` 会直接 `ImportError`。

处理方式：
- `RouteRequest` / `RouteResponse` 由 FastAPI 的 `Request` / `Response` 取代，随路由改造消失。
- `ToolCall`：工具 handler 改成 MB 的形式（`async def handler(request)`，读 `request.arguments`）。appbuilder 传入的对象提供相同属性，扩展不再 import `ToolCall`。
- `ActionCall` / `ActionResult` 只在 appbuilder 分支使用。入口里改为在 `host_name == "x_appbuilder"` 分支内延迟导入，MB 上不执行这行。
- 类型注解统一改用 `typing.Any` 或 `TYPE_CHECKING` 块，避免模块顶层 import。
- MB 的 import 白名单只由 CI 脚本 `scripts/ci/check_extension_imports.py` 检查（且只扫 `capabilities/`、`extensions/`），加载时没有 import hook，因此分支内的延迟导入在 MB 运行时不会被拦截。但该脚本用 `ast.walk` 扫全文件，若将来对用户包启用，延迟导入同样会被报告。**【MB-6】**

---

## 5. HTTP 路由

### 5.1 两边现状

| | appbuilder | MB |
|---|---|---|
| 扩展写法 | `ctx.register_route(method, path, handler)`，handler 收 `RouteRequest` 返回 `RouteResponse`；清单声明 `routes[]` | `ctx.register_router(factory, prefix=...)`，factory 返回 `APIRouter` |
| 宿主挂载 | 一个 catch-all `/api/ext/{extension}/{path:path}`，查表分发；自己做路径匹配、405/404、body 上限 | 把 `APIRouter` 的路由对象插入 `app.router.routes`，位置在 SPA catch-all 之前 |
| 卸载 | 从表里删即可 | 内置扩展：不卸载，靠 dependency 返回 503 `extension.unavailable`。用户扩展：每个路由打 `_ext_owner`，卸载时 `app.router.routes[:] = [r for r in routes if r._ext_owner != owner]`，并清空 `openapi_schema` |
| 在途请求 | `reload_runtime` 路由在锁内先卸载、执行、再重载 | 用 `leased_handle` 包装 `route.handle`：排空中或 revision 已变返回 503 `extension_revision_draining`，否则持有 `call_lease` 直到响应结束；重载前最多等 5 秒 |
| 限制 | — | 只接受 `APIRoute` / `APIWebSocketRoute`；Starlette 原生 `Route`/`Mount` 被拒（503 门控覆盖不到） |

appbuilder 本身就是 FastAPI 应用，不需要换框架。

### 5.2 appbuilder 改造方案（参照 MB `UserHttpAdapter`）

1. `ctx.register_router(factory, prefix="/api/ext/<name>")`：加载时只记录。
2. 挂载：调用 `factory(services, ctx)` 拿到 `APIRouter`，检查只有 `APIRoute`/`APIWebSocketRoute`；在临时 `FastAPI` 实例里 `include_router` 做冲突检测；把生成的路由对象插到主应用的扩展 catch-all 和 SPA 之前，打 `_ext_owner=<name>`。
3. 所有扩展路由加一个可用性 dependency：扩展不可用时返回 503。
4. 卸载：按 `_ext_owner` 过滤删除，清空 `app.openapi_schema`。
5. 在途请求：照 `leased_handle` 的方式包装，卸载或重载前先标记排空并等待。
6. 登录与 CSRF：现有 catch-all 上的保护要对新挂载的路由同样生效（走全局中间件或统一 dependency）。
7. 前缀限制：appbuilder 要求 `prefix` 是 `/api/ext/<name>` 或其子路径，与核心路由冲突时拒绝挂载并标记扩展失败。MB 只要求在 `/api/` 下、不与核心保留路径和其他扩展重叠，`/api/ext/<name>` 在 MB 上同样合法（已核对 `_extension_ctx_http._checked_prefix`）。扩展统一使用 `/api/ext/<name>`。**【MB-7】**
8. 原 catch-all 中处理前端静态文件的 `/api/ext/<name>/_ui/...` 继续保留，或改为按 `frontend` 目录提供静态文件。分发扩展 handler 的部分删除。
9. 原有 `reload_runtime` 路由类型**取消**。它要解决的问题（改包文件前先停 MCP 子进程、改完后重新注册 MCP）改由运行时 MCP 同步接口解决，见 §7.5。扩展的路由 handler 不再触发卸载或重载自身：在新的挂载方式下，卸载要等在途请求排空，而 handler 自己就是在途请求，会互相等待。

请求体大小限制由扩展在 router 里自己处理，例如检查 `Content-Length`，或使用 `UploadFile` 流式读取。

---

## 6. 提示词（prompts）

### 6.1 appbuilder 现有机制

- 清单 `prompts[]`：`{when: always|active, text|file}`，单段最多 8000 字符。
- `always`：扩展加载后，每一轮都追加到系统提示词末尾，按扩展名排序，用 `<extension_instructions extension="...">` 包裹。
- `active`：用户在输入框下方的扩展菜单里选中该扩展的那一轮，作为上下文消息注入，不进系统提示词。
- 实现：`host._read_prompts` → `prompt_addenda_for` → `streaming._apply_prompt_addenda`。

### 6.2 MB 情况

MB 没有扩展级的独立提示词。可用途径：
- `register_mode(mode_id, prompt=PromptContributor)`：只作用于扩展声明的某个 mode。
- `register_prompt_fragment(slot, text)`：只能写入固定槽位（`explore.*`、`skill_rule.addenda`、`skill_rule_no_tool.addenda`）。
- skill：模型按需读取，不自动注入。

### 6.3 方案

- `prompts` 放入 `x_appbuilder`，在 appbuilder 上行为不变。
- 每个扩展同时把核心说明写成扩展**自己目录内**的 skill：`skills/<id>/SKILL.md`。在 `description` 里写清触发条件。两边都会扫描扩展的 `skills_dir`。
- 不放进 MB 内置的 skills 目录。
- 限制：skill 由模型决定是否读取，"提交前必须用户确认"这类硬规则在 MB 上没有强制注入的保障。接受这一降级。**【MB-8】**

### 6.4 在 MB 上出现在聊天界面、并让模型调到工具（实测）

**背景**：§9 写过"用户包可以不声明 mode"，这在 MB 上只表示"能加载"。2026-12-23 用 system-info 1.1.1（只声明了 `contributes.tools` 和 `skills`，没有 mode）在 MB 上导入实测：后端日志是 `reload_complete ... loaded`，`GET /api/extensions` 里该包 `available: true`、`enabled: true`、`tool_details[].registered: true`，但聊天输入框下方的"扩展"菜单里没有它，模型也调不到 `system_info`。

**要让一个扩展出现在"扩展"菜单并让模型调用其工具，清单需要同时满足三点：**

| # | 要求 | 原因与表现 |
|---|---|---|
| 1 | 声明 `contributes.modes[]`，且 `toolbar.enabled_by_default: true` | "扩展"菜单和"设置 → 扩展 → 工具栏"列表的条目都来自 mode 声明（`mode_details`）。没有 mode 就没有 toolbar key，两处都不出现。`enabled_by_default` 默认 false，需要显式写 true，否则要用户到工具栏列表里手动打开 |
| 2 | mode 上写 `"skill": "<skill 目录名>"`（可选） | 进入该 mode 时 MB 加载这个 skill 的 `SKILL.md` 作为 feature skill（日志：`loaded feature SKILL for tool_mode='...'`）。不写也能进入 mode，只是不自动带 skill |
| 3 | 每个要给模型用的工具写 `"advertise_modes": ["<mode id>"]` | 没写时，工具属于"基础工具集"。实测：对话开着"省 token 模式"时（日志 `chat.saving_mode.applied`，被加禁用的工具），这一轮的工具列表（`tools_count=16`）里没有 `system_info`，模型回答"我这里没有 system_info 工具"，转而用 `run_code` 绕过；用户在"本会话能力配置 → 扩展"里手动勾上扩展后才能调用。写了 `advertise_modes` 后，进入对应 mode 的那一轮工具会自动提供给模型，用户不用再手动勾选（1.1.3 验证通过） |

> 第 3 点的原因是依据 `saving_mode` 与 `advertise_modes` 的代码路径推断的：日志只记录了被禁工具的数量（15 个），没有记录名字，所以"`system_info` 一定属于被禁的那一组"没有被日志直接证实。可靠的是前后对比：加 `advertise_modes` 之前调不到，加之后能调到。

**示例（system-info 1.1.3）**

```jsonc
"contributes": {
  "modes": [{
    "id": "system-info",                 // kebab-case，tool_mode 的取值
    "toolbar_key": "system_info",         // snake_case
    "display_name": { "en": "System Info", "zh-CN": "本机信息", "zh-TW": "本機資訊" },
    "skill": "system-info",               // = skills[].dir 的目录名
    "intro_card": false,
    "toolbar": { "enabled_by_default": true, "order": 80 }
  }],
  "tools": [{
    "name": "system_info", "group": "read", "result_category": "query",
    "mutating": false, "read_only_ok": true,
    "advertise_modes": ["system-info"]    // = 上面 mode 的 id
  }]
}
```

**对 appbuilder 侧的影响**
- §3.2 已规定 appbuilder 忽略 `contributes.modes`，所以加 mode 不影响 appbuilder。
- `contributes.tools[].advertise_modes` 是 MB 的字段。appbuilder 解析工具声明时必须容忍它（忽略即可）。若 appbuilder 对 `contributes.tools[]` 按"不允许额外键"严格校验（§3.2 说这是 MB 的规则），要给它放行。
- 双宿主扩展因此要同时带上 mode 和 `advertise_modes`：appbuilder 上用 `x_appbuilder.ui` 的按钮、动作和 prompts，MB 上用 mode 入口。
- `advertise_modes` 的另一个效果是：mode 外不再把该工具放进基础工具集，所以不进入"省 token"的那组禁用工具。

**实测中踩到的其他点**
- 导入后后端是热加载的，但**前端要用较新的构建**。实测时 `frontend/dist` 是 12 月 9 日构建的，而 `src` 此后有大量改动（含用户扩展的运行时同步逻辑）；重新 `pnpm build:fast` 并强刷之后，"本机信息"才出现在"扩展"菜单。导入后菜单仍不出现时，先核对前端构建时间，再看扩展卡片状态。
- 打 zip 时包内必须有顶层目录 `<name>/`（如 `system-info/extension.json`），排除 `__pycache__` 和 `.pyc`。
- （历史记录；现在输入框按钮只能用工具栏实现，`ui.actions` 不再生成按钮）**appbuilder 的子按钮（`x_appbuilder.ui.actions`）在 MB 上不显示**：MB 忽略 `x_appbuilder`，模式工具栏只显示"本机信息 / system-info / 技能 / 退出模式"。最小改法是给 mode 加声明式 `intro_card`（schema 允许 `badge`/`title`/`summary`/`chips[]`，均为三语对象）：`chips` 对应 appbuilder 的两个动作，点击把提示词填进输入框（不自动发送），入口在输入框上方的 ⓘ 引导弹层里，不在工具栏上。若要工具栏上直接有按钮，需要带 `frontend/index.js` 的 ESM 包自定义 mode 工具栏（BoardPilot 的做法），代码量和维护成本都更高。system-info 1.1.4 试了前一种（声明式 `intro_card`），实测在 MB 上看不到入口，而且样式与内置 SSH 不一致；1.1.5 改用后一种：新增 `frontend/index.js`，用 `api.modes.register` 自定义工具栏，结构照抄内置 SSH 的 `ModeFrameSsh.vue`（`rit-left` 容器 + `rit-mode-badge` 退出徽标 + `rit-sep` + 两个 `rit-btn`），按钮点击调 `fillPrompt` 把提示词填进输入框。清单需要顶层 `"frontend": "frontend/index.js"`，导入时 MB 会要求用户确认代码（**待在 MB 上导入验证**）。
  - **MB 前端扫描的坑**：MB 导入时用词法校验前端代码，`eval`、`Function`、`importScripts`、`Worker`、`SharedWorker` 这几个词哪怕只出现在 props 类型里（如 `type: Function`）也会被拒，表现为 422 `validation_failed: Archive is not a valid extension`。props 里用 `type: null`。
  - **同一个包两边都能跑，不需要在扩展里判断宿主**：appbuilder 3.2.0 的前端扩展 API（`useExtensionFrontend.ts`）现在提供最小化的 `api.modes.register/has`。它按 MB 的规则校验（id kebab-case、toolbarKey snake_case、labelKey 以 `ext.<snake>.` 开头、不重复），再把 `toolbar` 画在输入框工具栏上（其余字段忽略）；按钮因此只写一份，菜单图标仍取 `x_appbuilder.ui.icon`。扩展代码写在 MB 上的写法即可，不要用 MB 独有的 `api.useI18n()`，改用两边都有的 `api.i18n.t`。system-info 1.1.7 在 appbuilder 前端测试环境里实测可正常激活。
  - **点按钮直接发送提示词**：两边的前端 API 都有 `api.composer.submit(text)`（以用户身份发送），和只填入输入框的 `fillPrompt` 并列。system-info 1.1.8 的两个按钮改用 `submit`，点击即发送。
- 想让工具默认出现在"本会话能力配置 → 扩展"的勾选列表里、而不依赖 mode，目前没有找到清单上的办法，**待核实**。

---

## 7. MCP 服务器

### 7.1 结论

| 宿主 | 注册方式 | 生命周期 |
|---|---|---|
| appbuilder | 保留现有框架：`x_appbuilder.mcp_servers` / `x_appbuilder.dynamic_mcp_servers`；动态注册改为运行时可调用的 `ctx.set_mcp_servers` + `ctx.apply_mcp`（§7.5） | 宿主管理。卸载扩展时丢弃该扩展的服务器，同步后注册表中 `extension:<name>` 来源的服务器被移除 |
| MB | 扩展前端调用 MB 已有的 `/api/chat/mcp/*` HTTP 接口 | 扩展自己管理：注册、启用、删除、对账 |

MB 不需要新增接口，但扩展前端会直接调用 MB 的核心 MCP 接口，而不是扩展 SDK。**【MB-9】**

### 7.2 MB 的 HTTP 接口（已核实）

| 操作 | 接口 |
|---|---|
| 列表 | `GET /api/chat/mcp/servers` |
| 注册 | `POST /api/chat/mcp/servers`，body 为 `{name, transport, command, args, env, cwd, url, headers, timeout_s}` |
| 单个启停 | `PATCH /api/chat/mcp/servers/{name}`，body 为 `{enabled}` |
| 总开关 | `PATCH /api/chat/mcp/enabled` |
| 删除 | `DELETE /api/chat/mcp/servers/{name}`，204 或 404 |
| 探测 | `POST /api/chat/mcp/servers/{name}/test` |

校验规则：
- `name` 匹配 `^[A-Za-z0-9][A-Za-z0-9_.\-]*$`，最长 128，不能有空格。
- stdio 的 `command` 必填，≤4096，不含控制字符；`args` 最多 128 个；`env` 最多 256 项；`timeout_s` 在 0 到 600 之间。
- 没有命令白名单，也没有用户确认。

行为：
- 配置持久化到 `mcp_servers.json`，重启后保留。
- stdio 服务器注册后立即尝试连接；全局总开关、单个 `enabled`、已连接三者都满足，才对模型可见。全局开关 `chat_mcp_enabled` 默认关闭。
- DTO 没有 `secret_env_keys`：通过 HTTP 无法声明哪些 env 是密钥。env 键名包含 `TOKEN/KEY/PASSWORD/SECRET` 等的值，在 GET 返回中会被遮蔽。
- 接受任意 `command` 和 `env`（包括 `PYTHONPATH`），用户 env 覆盖继承值。
- 全局开关默认 `chat_mcp_enabled=False`，但 `mcp_servers.json` 中保存的 `global_enabled` 优先。
- **删除行为**：`DELETE` 会在返回前关闭全局注册表中的连接（`remove_server` → `_close_pooled` → `client.aclose()`），但**不处理会话级运行时**。正在进行的会话中该服务器的子进程，要等该会话重新规划策略（`apply_live_policy`）时才退出；只有关闭全局总开关时会释放所有会话。**【MB-10】**
- MB 后端 ctx 有 `register_curated_mcp_entry` / `register_mcp_registry_source`（BUILD 阶段），但只是市场条目，仍需用户手动安装，不能替代直接注册。

### 7.3 skill-manager 在 MB 上的流程

1. **导入包**：前端调扩展路由 `packages/stage` → `packages/install`。安装路由的返回值加一个 `mcp_server` 字段，内容为 `{name, command, args, env}`，由现有的 `Packages.server_specs()` 生成。
2. **注册**：前端调 `POST /api/chat/mcp/servers`。导入对话框提供"同时启用 MCP 服务器"勾选项，决定 `enabled` 的值。这与 MB 对 pip 安装出的 MCP 默认 `enabled=False` 的立场一致：由用户明确决定是否启动本地进程。
3. **打开总开关**：需要时调 `PATCH /api/chat/mcp/enabled`。
4. **删除包**：前端先 `DELETE /api/chat/mcp/servers/{name}`，再调扩展的删除路由。
5. **对账**：前端打开面板时，`GET /servers` 按前缀 `<扩展名>-` 筛出本扩展的服务器，与本地已装包对比，缺的补注册，多的删除。**【MB-9】**（名字前缀只是约定，用户手工添加的同前缀服务器会被误删）
6. **卸载整个扩展**：没有钩子，服务器会遗留，指向已删除的目录，连接时报错。用户提示方式后续再定。**【MB-11】**

### 7.4 分支判断

- 后端：只有 `host_name == "x_appbuilder"` 时才调 `ctx.set_mcp_servers` / `ctx.apply_mcp`。
- 前端：`api.host_name === "x_appbuilder"` 时沿用 `mcpStatus`、`setMcpEnabled`；否则用 `api.http.json` 调 `/api/chat/mcp/*`。

### 7.5 安装或删除包时的 MCP 进程处理（取代"重载本扩展"）

**旧机制（appbuilder v1）**：安装、删除包的路由在清单中标 `reload_runtime: true`。宿主执行顺序为：卸载整个扩展 → MCP 同步（本扩展全部服务器断开、子进程退出）→ 执行 handler（pip 安装或删除目录）→ 重新加载扩展（`activate` 重新调用 `register_mcp_server`）→ MCP 同步。

**它解决的两个问题**
1. 改文件前必须先停 MCP 子进程。服务器进程的 `PYTHONPATH` 指向包的 `site/` 目录，Windows 下进程会锁住其中文件，删除或覆盖时报 `PermissionError`。
2. `register_mcp_server` 只能在 `activate` 执行期间调用，新服务器只能靠重载扩展生效。

**新方案为什么不能沿用**：清单不再有 `routes[]`；路由改为 MB 的挂载方式后，卸载扩展会删除其路由并等待在途请求排空，handler 让自身扩展卸载会与自己互相等待；后端钩子也不再有 `activate`。

**新机制（appbuilder）**：利用 MCP 注册表现有的期望状态同步（`set_contributed_servers`：配置未变的保持连接，去掉或变化的断开并结束进程，新增的后台连接），向扩展提供运行时接口：

```python
ctx.set_mcp_servers(specs)   # 本扩展当前应有的全部服务器；名字由宿主加前缀 <扩展名>-
await ctx.apply_mcp()        # 等同步完成
```

skill-manager 安装路由示意：

```python
@router.post("/packages/install")
async def install(body: InstallBody):
    async with lock:
        pkg_id = store.staged_id(body.token)
        if store.is_installed(pkg_id):                       # 升级：只停这一个
            ctx.set_mcp_servers(store.server_specs(exclude={pkg_id}))
            await ctx.apply_mcp()
        meta = await run_in_threadpool(store.install, body.token, ...)
        ctx.set_mcp_servers(store.server_specs())
        await ctx.apply_mcp()
    return meta
```

删除包：先提交不含该包的集合并等待，再删除目录。初始注册在 `wire_into_chat` 或 `on_startup` 中调用一次 `set_mcp_servers`。

效果：只停受影响的服务器，其他包的 MCP 会话不受影响；扩展不卸载，路由不被删除，不存在排空等待；宿主不再需要 `reload_runtime` 路由类型。

**MB 上的对应顺序（前端控制）**

| 操作 | 步骤 |
|---|---|
| 新装包 | 调扩展 `packages/install` → 用返回的 `mcp_server` 调 `POST /api/chat/mcp/servers` |
| 升级包 | `DELETE /api/chat/mcp/servers/{name}` → `packages/install` → `POST` 重新注册 |
| 删除包 | `DELETE /api/chat/mcp/servers/{name}` → 调扩展的删除路由 |

扩展后端删除目录时保留现有的重试逻辑；重试后仍被占用则返回 409（现有错误码 `skill_ext.busy`），提示稍后重试。

**MB 上会话子进程占用目录【MB-10】**：由于 `DELETE` 不结束会话级子进程（§7.2），升级、删除时目录仍可能被锁住。若 MB 让 `DELETE` 同时释放会话子进程，下列措施可以去掉。可选缓解措施（P0 验证后选定）：
1. 升级时安装到新的版本目录（如 `<pkg>/<version>/`），注册新路径，旧目录延迟到下次启动或对账时清理；删除时同样只做标记，延后清理。
2. 409 时在前端提示"请结束使用该工具的会话后重试"。
3. 临时关闭再打开全局总开关以释放全部会话（影响其他 MCP，不推荐默认使用）。

### 7.6 待核实

**已核实**

- MB **不拦截**用户扩展运行时执行 subprocess / pip：没有沙箱或 import hook，`FileGuard`、`protected_paths`、`process_runner` 都需要扩展主动调用。"依赖只能通过 `requires.python` 安装"只是作者指南。
- 扩展数据目录：MB `ctx.data_root` 是应用 `data/` 根目录，扩展使用 `data_root / "ext_data" / <name>`（§4.2）。
- 会话级运行时在 `DELETE` 后仍持有子进程，见 §7.2、§7.5。

**仍待核实**

- **MB 环境里有没有 pip。【MB-12】** skill-manager 用 `sys.executable -m pip install --target ...`。MB 环境由 uv 管理，`pyproject.toml` 未声明 `pip`，该命令很可能失败。需在 MB 安装包上实测；没有 pip 时改用 MB 自带的 uv：`qai.platform.process.bundled_path.installed_uv_exe(install_root)`（位于 `<install_root>/data/bin/uv/uv.exe`，该模块在 SDK 白名单内；设了 `QAI_NO_UV` 时返回 `None`）。扩展如何拿到 `install_root` 需 MB 给出。**这一项不通过，skill-manager 在 MB 上无法安装包，必须最先验证。**
- MB 上 `command` 用 `sys.executable` 是否就是 MB 的应用解释器（打包版和开发版各测一次）。**【MB-12】**
- `mcp_pip_install_detector` 是否会对扩展安装到自己数据目录的 `*-mcp` 脚本自动登记禁用条目，与前端注册的条目重名或冲突。**【MB-13】**

---

## 8. 前端接口（appbuilder 实现 MB `api` 子集）

### 8.1 现状

两边的用户扩展前端结构接近：都是原生 ES 模块导出同步的 `activate(api)`，都由宿主传入 `api.vue`，都不允许 `import "vue"`。

MB 的额外约束（已核实，appbuilder 加载时照此检查）：
- 入口必须是 `frontend/index.js`，MB 通过 `/api/extensions/<name>/clients/<client_id>/frontend/<revision>/index.js` 动态 import。
- 只允许包内相对路径 import；裸模块名（包括 `vue`）、`eval`、`Function`、`Worker` 在准入时被拒（`frontend_graph.py`）。
- `activate` 必须同步，返回 Promise 会加载失败；没有返回 dispose 的约定。
- MB 传给用户扩展的是完整 `api` 对象（`{...api, vue, ui}`），不是子集。appbuilder 只实现子集，扩展应只用 §8.2 列出的成员。

### 8.2 映射与 appbuilder 需要提供的成员

| 扩展现在的用法（appbuilder） | MB 对应 | appbuilder 改造 |
|---|---|---|
| `api.vue` | `api.vue`（`HostVueRuntime`） | 一致 |
| `api.locale`（字符串） | `api.i18n.locale`（Ref） | 新增 `api.i18n.locale` |
| `api.toast.success/error` | `api.components.useToast()` | 新增 `api.components.useToast` |
| `api.fetch(path, {method, body})`，自动加前缀 `/api/ext/<name>/` | `api.http.json(path, init)`，路径须为完整 `/api/...`，`body` 为 JSON 字符串 | 新增 `api.http.json`；扩展改用完整路径 |
| `api.upload(path, blob)` | `api.http.upload(path, FormData, onProgress?)` / `postForm` | 新增；扩展改用 `FormData` |
| `api.sendPrompt(text)` | `api.composer.submit(text)` | 新增 `api.composer.submit`（直接发送）与 `api.composer.fillPrompt`（只填入输入框） |
| `api.panel({id, title, component})` | `api.overlays.register({id, component})` + `api.overlays.open(id, props)`；入口按钮用 `api.composerActions.register` | 新增；**映射细节需原型验证** **【MB-15】** |
| `api.closePanel()` | overlay 组件 emit `close` | 随 overlay 一起实现 |
| `api.components.SettingsForm` | **带前端（ESM）的用户包，MB 不自动渲染 `settings_schema` 表单**；只有无前端的声明式包才有宿主表单。需用 `api.settingsSections.register` 自己注册设置页 | 新增 `api.settingsSections.register`；扩展自带一个通用设置表单组件（按 `settings_schema` 渲染），两边共用 **【MB-14】** |
| `api.settings.get()` | 无同名成员；读写走 `GET/PUT /api/extensions/{name}/config`，返回 `{values, secrets_set}` | appbuilder 提供同路径同格式的接口；扩展统一用 `api.http.json` 调它 **【MB-14】** |
| `api.onDispose(fn)` | 无同名成员；宿主按扩展撤回全部注册，`api.vue.onUnmounted` 被宿主追踪 | 扩展不再用 `onDispose`；清理逻辑放进组件 `onUnmounted`。appbuilder 撤回注册时同样按扩展整体清理 |
| `api.mcpStatus()` / `setMcpEnabled()` | 无；用 `api.http.json` 调 `/api/chat/mcp/*` | 保留为 appbuilder 独有，按 `host_name` 分支 |
| — | `api.ui.confirm(opts): Promise<boolean>` | 可选实现 |
| `api.fetch` 的路径限制 | `api.http.*` 只要求以单个 `/` 开头的应用内路径，自动带 CSRF 和登录处理，**不限制扩展只能访问自己的路由**（可调 `/api/chat/mcp/*`） | appbuilder 同样实现 |
| — | `api.host_name` | 新增，值 `"x_appbuilder"` |

### 8.3 不实现的 MB 前端成员

`modes`、`diagnostics`、`toolPresentation`、`brand`、`sendHooks`、`tabState`、`history`、`messageRenderers`、`chatAreaSlots`、`toolCards`、`resolveModelRoute`、`ws`、`mcpMarketplaceHints`、`skillMarketplaceHints`、`panels`（侧边栏）、`workspaceProviders`、`auth`、`edition`、`extensions`、`defineStore`、`storage`、`services`、`slots`、`prefs`、`userExtensions` 等。扩展访问时为 `undefined`。扩展应在 `activate` 开头检查所需能力，缺失时明确失败。

### 8.4 appbuilder 独有、MB 上会缺失的前端能力

| 能力 | MB 上的表现 |
|---|---|
| 斜杠命令（`x_appbuilder.ui.commands`） | 不可用，只是少一个入口，面板仍可通过按钮打开 |
| 设置页动作按钮（`in_settings` 的 action） | 不可用；可在面板内放同功能按钮 |
| 工具成功后自动开面板（`opens_panel`） | 不可用；用户需手动打开 |

---

## 9. 包内容限制（MB 用户包）

扩展要满足下列限制才能在 MB 上加载。已核对执行位置：200 文件、4 MiB、后缀白名单、无符号链接由 Extension Studio / catalog 的导入、写入、校验路径在代码中强制，普通启动扫描时只限制 1 万文件、128 MiB 并拒绝符号链接；无源 `.pyc`、`.pyd/.so` 被拒为 `unreviewable_code`。按最严格的规则准备发布包。

| 限制 | 4 个现有扩展的情况 |
|---|---|
| 最多 200 个文件，单个文本文件不超过 4 MiB，不能有符号链接 | 6～37 个文件，无超限，无链接 |
| 后缀只能是 `.json .md .py .js .mjs .css .html .svg .txt .yaml .yml .png .webp`；不能有 `.vue`、`.ts` | 只有 `.py .js .json .md`，符合 |
| `python/` 下不能有 `.pyd`、`.so`、无源 `.pyc` | 源码目录有 `__pycache__/*.pyc`，**发布时必须排除** |
| 前端不能 `import "vue"`，不能用模板编译器、`eval`、外部或无版本 import | 现有 `web/index.js` 都用 `api.vue`，符合 |
| Python 只能 import 标准库、自己的包、SDK 白名单、第三方库 | 业务模块只用标准库和 `psutil`、`packaging`；**入口的 `from qai.ext import ...` 不符合**（MB 上模块不存在，顶层 import 会直接导入失败），见 §4.5 |
| 第三方依赖通过 `requires.python` 声明 | 需补：system-info 的 `psutil`，skill-manager 的 `packaging` |
| 含代码的包加载前需用户确认，代码改动后再次确认 | MB 的固有行为，无需处理 |
| 用户包可以不声明 mode | 能加载，但**不会出现在聊天输入框的"扩展"菜单，模型默认也调不到它的工具**（实测，见 §6.4）。要在 MB 上使用，必须声明 mode，并给工具写 `advertise_modes` |

另外：
- MB 的 import 白名单只在 CI 中检查，不对用户目录扩展在加载时强制（见 §4.5）。加载时只做语法解析、钩子签名检查，并拒绝 `python/` 下包以外的可导入名字。
- 含代码的包由 Studio 弹出安全确认（按扩展名+内容摘要），授权只保存在内存中。普通启动是否也要求确认，**待核实**。**【MB-16】**

---

## 10. 4 个现有扩展的改造清单

核心业务模块（`client.py`、`ops.py`、`drafts.py`、`ledger.py`、`packages.py`、`collect.py` 等）不依赖 `ctx`，也不 import `qai.*`，**原则上不改**，但随包改名调整内部 import。

**所有扩展的共同改动**：
- 包目录改名：`sysinfo` → `qai_ext_system_info`，`skill_ext` → `qai_ext_qualcomm_skill_manager`，`qpm_ext` → `qai_ext_qualcomm_package_manager`，`case_ext` → `qai_ext_qualcomm_case_manager`，放到 `python/` 下。
- 工具 handler 全部改为 `async def handler(request)`，注册时传 OpenAI 格式 `schema`。
- `build_services` / `wire_into_chat` 写成同步函数。
- 数据目录改为 `ctx.data_root / "ext_data" / ctx.name`；`ctx.secrets` 改为 `ctx.secret_store()`；`ctx.settings.get(...)` 改为 `read_settings(ctx)`（§4.2）。
- 有设置项的扩展用 `api.settingsSections.register` 注册设置页（§8.2）。

| 扩展 | 清单 | 后端入口 | 前端 | 其他 |
|---|---|---|---|---|
| system-info | 改为 v2 + `x_appbuilder`；补 `requires.python: ["psutil"]`；**补 `contributes.modes`（含 `skill`、`toolbar.enabled_by_default: true`）和工具的 `advertise_modes`（§6.4，MB 上实测 1.1.3 通过）** | `activate` 拆成 `wire_into_chat`；`register_tool` 改为 `register_chat_tool`；`register_action` 放进 appbuilder 分支 | 无前端 | prompts 转 skill |
| qualcomm-case-manager | 同上；`settings` 改为 `settings_schema`；`opens_panel`、`commands`、`actions` 放进 `x_appbuilder` | 2 个工具；12 个路由改为 `APIRouter`；附件上传改用 `UploadFile` | `api.fetch/panel/toast/sendPrompt/closePanel/SettingsForm` 按 §8 改写；目录 `web/` → `frontend/` | prompts 转 skill |
| qualcomm-package-manager | 同上 | 5 个工具；5 个路由改为 `APIRouter`；sqlite 账本放在 `data_root / "ext_data" / <name>` | 同上 | prompts 转 skill |
| qualcomm-skill-manager | 同上；`dynamic_mcp_servers` 放进 `x_appbuilder`；补 `requires.python: ["packaging"]` | 6 个路由改为 `APIRouter`；appbuilder 分支用 `set_mcp_servers` + `apply_mcp`（§7.5）；安装路由返回 `mcp_server` 规格；`Packages` 增加 `staged_id`、`is_installed`、`server_specs(exclude=)`；pip 不可用时回退 `uv pip install --target`（§7.6）；MB 上考虑按版本目录安装（§7.5） | 按 §8 改写；按 `host_name` 分支实现 §7.3 / §7.5 流程 | prompts 转 skill |

所有扩展：发布时排除 `__pycache__`；`from qai.ext import ...` 按 §4.5 处理。

---

## 11. 实施计划

| 阶段 | 内容 | 产出 / 验收 |
|---|---|---|
| P0 验证（含 MB 评审 §0） | 先取得 MB 对 §0 各项的答复。已有结论（源码核对）：运行时 subprocess 不被拦截；handler 形式；`settings_schema` 表单与取值；`secret_store()`；import 白名单仅 CI；`DELETE` 不结束会话子进程。**仍需实测**：① MB 打包环境中 pip 是否可用、`uv` 回退是否可行；② `sys.executable` 是否为 MB 应用解释器；③ `mcp_pip_install_detector` 对扩展数据目录的影响；④ 会话占用目录时的缓解方案（§7.5）选定；⑤ 普通启动时含代码用户包是否需要确认 | ①不通过时重新评估 skill-manager |
| P1 MB 改动【MB-1】 | schema 顶层 `properties` 加入 `x_appbuilder`；`sdk/manifest.md` §1.1 表格补一行 | MB 相关测试（含 `test_manifest_doc_keys.py`、Vite 插件测试）通过；带 `x_appbuilder` 的清单能被 MB 加载；其他未知顶层键仍被拒 |
| P2 appbuilder 清单 | 新解析器：v2 字段 + `x_appbuilder`；安装时报错规则 | 单元测试覆盖必填、格式错误、未知字段忽略 |
| P3 appbuilder 后端 | 钩子加载流程与阶段限制；`ctx` 子集（`data_root`、`secret_store()`、`host_settings()`）；`host_name`；`register_chat_tool`（async handler + schema）；`register_router` 挂载 / 卸载 / 排空；`GET/PUT /api/extensions/{name}/config`；`set_mcp_servers` / `apply_mcp`；保留 prompts、actions；删除 v1 解析与 `reload_runtime` 分发 | system-info 在 appbuilder 上通过 |
| P4 appbuilder 前端 | `api` 子集：`i18n`、`http`、`composer`、`overlays`、`composerActions`、`settingsSections`、`components.useToast`、`host_name`、`modes`（只使用工具栏）；前端准入检查（入口、相对 import、禁 `eval`） | 一个最小的面板扩展（含设置页）在两边都能显示 |
| P5 扩展迁移 | 顺序：system-info → skill-manager → package-manager → case-manager | 每个扩展在两边各跑一遍主流程 |
| P6 收尾 | 打包脚本排除 `__pycache__`；作者文档；MB 上的用户提示（另议） | — |

迁移顺序的理由：system-info 只有工具和动作，用于验证后端链路。skill-manager 同时覆盖路由、上传、面板和 MCP 双分支。case-manager 的路由和面板最多，放到最后。

---

## 12. 风险

| 风险 | 影响 | 应对 |
|---|---|---|
| MB 环境没有 pip | skill-manager 在 MB 上无法安装包 | P0 首先实测；回退到 `uv pip install --target` |
| MB `DELETE` MCP 不结束会话子进程 | Windows 下升级或删除包时目录被占用 | 按版本目录安装 + 延后清理；409 时提示结束会话（§7.5） |
| MB 非 secret 设置值没有 SDK 读取接口 | 扩展需直接读 MB 内部 JSON 文件，MB 改存储位置会失效 | 封装在 `read_settings`；兼容性测试覆盖；后续可向 MB 提议增加 ctx 接口 |
| MB 带前端的包没有宿主设置表单 | 有设置项的扩展需自带表单组件 | 做一个两边共用的通用 `settings_schema` 表单组件 |
| `api.panel` 到 overlay + composerAction 的映射不顺 | 3 个带面板的扩展前端改写量增大 | P4 先做原型 |
| MB SDK 未冻结，接口会变 | appbuilder 实现需要跟进 | 只实现子集；固定对照的 MB 版本；加兼容性测试 **【MB-17】** |
| 无 mode 的用户包在 MB 上不出现在"扩展"菜单，工具也可能不提供给模型 | 4 个扩展里没有 mode 的在 MB 上看似"装了但不能用" | 迁移清单时统一加 mode 和 `advertise_modes`（§6.4）；后续可请 MB 说明无 mode 包的预期入口 |
| MB 上 prompts 只能降级为 skill | 硬规则（如提交前确认）不再强制注入 | 关键约束同时在工具实现中强制，例如写操作必须走确认流程 |
| MB 上卸载扩展后 MCP 服务器遗留 | MCP 面板留下失效条目 | 启动时对账；提示文案后续再定 |
| HTTP 注册 MCP 不能声明 `secret_env_keys` | 以后有密钥 env 时会明文落盘 | 当前 skill-manager 不涉及；有需求时再评估 |
| 两套前端能力的分支判断散落在扩展代码里 | 维护成本 | 每个扩展封装一个 `host.js` 适配模块，统一按 `host_name` 分支 |

---

## 13. 决策记录与待决事项

**已决定**

| # | 事项 | 结论 |
|---|---|---|
| D1 | MB schema 放行方式 | 只放行 `x_appbuilder` 一个顶层键（§3.3） |
| D2 | appbuilder v1 清单兼容 | 不兼容，4 个扩展一次性迁移（§1、§3.3） |
| D3 | 安装或删除包后"重载本扩展" | 取消 `reload_runtime`，改为运行时 MCP 同步 `set_mcp_servers` + `apply_mcp`（§7.5） |
| D4 | appbuilder 上的 MCP | 保留框架注册，卸载扩展时由框架清理（§7.1） |
| D5 | MB 上的 MCP | skill-manager 前端用 MB 现有 HTTP 接口注册，保证功能可用（§7.3） |
| D6 | 扩展数据目录 | 两边统一 `ctx.data_root / "ext_data" / <name>`（§4.2） |
| D7 | 设置值读取 | secret 用 `ctx.secret_store()`；非 secret 由扩展内 `read_settings(ctx)` 按宿主分支读取（§4.2）；前端设置页由扩展用 `settingsSections` 自绘（§8.2） |

**待决**

1. MB 上的用户提示文案和位置（后续讨论）。
2. 宿主标记：本文按"清单命名空间为 `x_appbuilder`，宿主标记 `host_name` 的值为 `"x_appbuilder"`"处理，需确认。

---

## 依据文件

**appbuilder**
- `src/qai/platform/user_extensions/manifest.py`：v1 清单解析
- `src/qai/platform/user_extensions/host.py`：`ExtensionContext`、`ToolCall` 等类型；`_commit_mcp`、`_resolve_mcp`、`_read_prompts`、`unload`、`remove`
- `apps/api/_user_extensions_di.py`：`sync_extension_mcp`、`prompt_addenda_for`
- `interfaces/http/routes/extension_routes.py`：`/api/ext` catch-all 分发
- `frontend/src/composables/useExtensionFrontend.ts`：前端 `api` 实现
- `factory/extensions/*`：4 个现有扩展

**MB**
- `src/qai/platform/extensions/manifest.schema.json`：v2 清单；`manifest_validator.py`、`frontend/vite-plugins/qai-extensions/manifestValidator.ts`：校验器
- `tests/unit/qai/platform/extensions/test_manifest_doc_keys.py`、`tests/fixtures/extensions/manifest-cases/`：清单相关测试
- `apps/api/_extension_context.py`：`DiExtensionContext`（`data_root`、`secret_store`、`settings`、阶段装饰器）
- `apps/api/_extension_ctx_tools.py`、`src/qai/chat/adapters/tool_invocation.py`、`src/qai/chat/application/ports.py`：工具注册与 handler 调用
- `apps/api/_extension_ctx_http.py`、`apps/api/_core_reserved_urls.py`：路由前缀规则
- `src/qai/platform/extensions/runtime_config.py`、`interfaces/http/routes/extensions.py`：`settings_schema` 值存储与 `/api/extensions/{name}/config`
- `src/qai/platform/extensions/frontend_graph.py`、`frontend/src/extension-host/userExtensions/{runtime.ts,userApi.ts,lifecycleWork.ts}`、`frontend/src/extension-host/declarativeModeSynthesizer.ts`：前端加载、准入与设置表单
- `src/qai/chat/application/use_cases/manage_mcp_servers.py`：MCP 删除与会话运行时
- `scripts/ci/check_extension_imports.py`：import 白名单（仅 CI）
- `capabilities/extension-catalog/python/qai_ext_extension_catalog/{path_guard,validator,deps_installer}.py`、`apps/api/_extension_studio_store.py`：包内容限制与依赖安装
- `src/qai/platform/extensions/manifest_records.py`：`_enforce_mode_contract`（用户包不要求 mode）
- `src/qai/platform/extensions/__init__.py`：`ExtensionContext` Protocol
- `src/qai/platform/extensions/sdk/*`：后端 SDK 类型
- `src/qai/platform/prompt_fragments.py`：`PromptSlot`
- `apps/api/_extension_mount.py`、`apps/api/_extension_runtime_http.py`、`apps/api/_extension_runtime.py`：路由挂载、卸载、排空
- `apps/api/_extension_ctx_mcp.py`：MCP 市场条目注册
- `interfaces/http/routes/chat/_mcp.py`、`src/qai/chat/domain/mcp_server.py`、`src/qai/chat/adapters/mcp_client.py`、`src/qai/chat/adapters/mcp_pip_install_detector.py`：MCP HTTP 接口与校验
- `frontend/src/extension-sdk/{types.ts,userExtension.ts,ui.ts,components.ts}`：前端 SDK
- `extensions/extension-creator/skills/extension-creator/SKILL.md`：用户包限制
- `docs/04-features/platform/extensions.md`：扩展架构说明
