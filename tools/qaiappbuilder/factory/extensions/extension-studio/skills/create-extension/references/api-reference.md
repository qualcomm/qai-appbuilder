# AppBuilder 扩展接口参考

> 适用：清单 `api_version: 2`。编写方法和完整示例见应用内的“扩展开发指南”，本文只列字段和接口。

---

## 1. 通用规则

| 类型 | 规则 |
|---|---|
| 多语言文本 | `{"en": "…", "zh-CN": "…", "zh-TW": "…"}`；`en` 必填；值为非空字符串；不接受其他语言键 |
| kebab id | `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`，最长 64 |
| snake id | `^[a-z][a-z0-9_]*$`，最长 64 |
| 相对路径 | 用 `/` 分隔；不能以 `/` 或 `.` 开头；不能含 `..` |
| 未知字段 | 报错 |

文本文件用 UTF-8（无 BOM）。

### 安装限制

安装时会拒绝下列包：

- 超过 200 个文件，或解压后超过 200 MB。
- 带 `config.toml`、`config.json`、`secrets.json`、`user-config.json` 文件，或顶层有 `config/`、`local/`、`secrets/`、`credentials/` 目录。
- 除 `.png` / `.webp` 外，有不是 UTF-8（无 BOM）的文件；带 `.ts`、`.tsx`、`.vue` 源码。
- `SKILL.md` 缺 `name`（须等于目录名）或 `description`。
- `__init__.py` 里一个钩子都没有，或钩子签名不对。

## 2. `extension.json` 顶层字段

| 字段 | 必填 | 含义 |
|---|---|---|
| `name` | 是 | kebab id，必须等于目录名 |
| `version` | 是 | `x.y.z` |
| `api_version` | 是 | 固定 `2` |
| `description` | 是 | 多语言文本 |
| `display_name` | 否 | 多语言文本，缺省显示 `name` |
| `python_package` | 有 Python 代码时 | 必须是 `qai_ext_<name 中的 - 换成 _>`，代码在 `python/<包名>/__init__.py`；`python/` 下不能有别的可导入顶层名 |
| `frontend` | 否 | 固定 `frontend/index.js` |
| `requires.python` | 否 | 依赖字符串数组，不可重复 |
| `skills_dir` | 否 | 技能目录，缺省 `skills` |
| `skills` | 否 | 见 §2.1 |
| `contributes` | 否 | 见 §3 |
| `lifecycle.shutdown_timeout_s` | 否 | `on_shutdown` 限时（秒），整数 1–30，缺省 5 |
| `x_appbuilder` | 否 | 见 §4 |

旧字段（`manifest_version`、`entry`、顶层 `tools` / `settings` / `routes` / `ui` / `prompts` / `mcp_servers` / `dynamic_mcp_servers`）会报错并给出新位置。

### 2.1 `skills[]`

| 字段 | 必填 | 含义 |
|---|---|---|
| `dir` | 是 | 技能目录，在 `skills_dir` 之内；末段即技能 id，里面放 `SKILL.md` |
| `editions` | 是 | `internal` / `external`，非空 |
| `default_mode` | 否 | `off` / `cloud` / `local` / `both`；用户偏好和 `SKILL.md` 里的设置优先 |

## 3. `contributes`

### 3.1 `tools[]`

声明后必须在 `wire_into_chat` 里用 `ctx.register_chat_tool` 注册，否则加载失败。有 `tools` 就必须有 `python_package`。

| 字段 | 必填 / 缺省 | 含义 |
|---|---|---|
| `name` | 必填 | 小写字母数字用单个 `_` 连接，不以 `_` 结尾，最长 64；不能与已有工具重名 |
| `group` | 必填 | 权限分组 `read` / `edit` / `command` / `null` |
| `result_category` | 必填 | `read` / `query` / `command` / `subagent` / `receipt` / `exempt` |
| `mutating` | 缺省 `true` | 是否修改状态，影响只读角色能否使用 |
| `read_only_ok` | `false` | 只读预设下是否允许 |

### 3.2 `settings_schema.fields[]`

| 字段 | 必填 | 含义 |
|---|---|---|
| `key` | 是 | snake id，不可重复 |
| `type` | 是 | `string` / `secret` / `boolean` / `number` / `select` |
| `label` | 是 | 多语言文本 |
| `placeholder` | 否 | 输入框占位文字 |
| `required` | 否 | 缺省 `false` |
| `default` | 否 | 须符合类型；`secret` 不允许 |
| `min` / `max` | 否 | `number` 的上下限 |
| `options` | `select` 必填 | `[{value, label}]`，`label` 为多语言文本，`value` 不重复 |

字符串值最长 4000 字符。非密钥值存在 `<数据目录>/extension/config/<name>.json`；`secret` 存密钥库的 `ext.<name>` 空间。

接口：`GET` / `PUT /api/extensions/{name}/config`。`GET` 返回 `{values, secrets_set}`（密钥只返回是否已设置），`PUT` 请求体为 `{"values": {…}}`。

## 4. `x_appbuilder`

| 键 | 含义 |
|---|---|
| `prompts[]` | 提示词。`when`：`always`（每轮附加到系统提示词）或 `active`（仅用户选中本扩展时，作为上下文消息）；`text` 与 `file` 二选一；最长 8000 字符 |
| `ui` | 动作和斜杠命令，见 §4.1。有 `ui`、前端代码或 `sandbox` 的扩展会列在“扩展”菜单里 |
| `tools.<工具名>.opens_panel` | 工具成功后打开的弹窗 id（对应 overlay `<name>:<id>`），在助手回答结束时打开 |
| `tools.<工具名>.opens_panel_key` | 工具结果里单独一行 `<key>: <值>`；值传给弹窗，同一个值只打开一次。须同时写 `opens_panel` |
| `sandbox` | 缺省 `false`。为 `true` 时只有用户从“扩展”菜单选中本扩展，它的工具、技能、提示词和 MCP 服务器才可用；用户可在设置页改。不是安全隔离 |
| `settings.<key>.reveal` | 仅 `secret` 字段：设置表单回显其值 |
| `mcp_servers[]` | 静态 MCP 服务器，见 §4.2 |
| `dynamic_mcp_servers` | `true` 时代码可用 `ctx.set_mcp_servers`；需要 `python_package` |

### 4.1 `ui`

| 字段 | 含义 |
|---|---|
| `actions[]` | 设置页按钮或斜杠命令的动作，最多 8 个；需要 `python_package`，用 `ctx.register_action` 绑定，未绑定的隐藏 |
| `actions[].id` | 必填，`^[a-z][a-z0-9_]{0,63}$` |
| `actions[].label` / `description` | 按钮文字（必填）/ 说明，多语言 |
| `actions[].in_settings` | 显示在设置页，最多 4 个 |
| `actions[].requires_saved` | 表单有未保存改动时禁用；须配合 `in_settings` |
| `commands[]` | 斜杠命令，最多 8 个 |
| `commands[].name` | `^[a-z][a-z0-9_-]{0,23}$`，不能占用内置命令名 |
| `commands[].description` / `action` | 说明（多语言）/ 执行的 action id（不能是 `in_settings` 动作），均必填 |
| `commands[].subcommands[]` | 补全用的子命令 `{name, description}`，最多 12 个 |

`actions` 条目既不在设置页、也没有命令指向时，扩展加载失败。

### 4.2 `mcp_servers[]`

| 字段 | 含义 |
|---|---|
| `name` | 必填，kebab；应用内全名 `<扩展名>-<name>` |
| `transport` | `stdio`（缺省）/ `http` / `sse` |
| `command` / `args` / `env` / `cwd` | 仅 `stdio`；`command` 必填 |
| `url` / `headers` | 仅 `http` / `sse`；`url` 必填 |
| `timeout_s` | 秒，缺省 30，须为正数 |

字符串值可用占位符：`${root}`、`${data_dir}`、`${python}`、`${setting:KEY}`、`${secret:KEY}`。

## 5. 后端接口

### 5.1 钩子（`__init__.py` 里按需定义）

| 钩子 | 时机 | 说明 |
|---|---|---|
| `build_services(ctx)` | BUILD | 同步，构造业务对象 |
| `wire_into_chat(ctx, services)` | WIRE | 同步。注册工具的唯一阶段；必须返回已注册工具名的元组 |
| `on_startup(ctx, is_primary=True)` | STARTUP | 可为 async |
| `on_shutdown(ctx)` | 卸载 / 退出 | 可为 async；仅在启动过时调用 |
| `on_conversation_close(ctx, conversation_id, reason=...)` | 会话删除等 | 可选 |

任一步抛异常，该扩展整体回滚并标记失败。

### 5.2 `ctx`

| 成员 | 阶段 | 含义 |
|---|---|---|
| `name`、`extension_root` | 任意 | 扩展名、扩展目录（只读使用） |
| `data_root` | 任意 | 应用数据根目录；自己的文件放 `data_dir` |
| `data_dir` | 任意 | 本扩展的数据目录 `<数据目录>/extension/data/<name>`（自行创建）。仅 AppBuilder；要兼容 MB 写 `getattr(ctx, "data_dir", None) or ctx.data_root / "ext_data" / ctx.name` |
| `logger` | 任意 | 日志器 `qai.ext.<name>` |
| `config`、`load_config(model, section=None)` | 任意 | `config.toml`，只读。仅内置扩展可带该文件，见“安装限制” |
| `secret_store()` | 任意 | `get` / `set` / `delete` / `list_keys` / `exists`。`get` 缺键抛错。键不能含 `/`、`\`、`..`。不支持 `namespace` 参数 |
| `proxy_url()` | 任意 | 代理地址（可能含账号密码，不要写日志） |
| `ssl_verify` | 任意 | TLS 校验开关 |
| `host_settings()` | 任意 | 非密钥设置的当前值（已存值、缺省值或 `None`） |
| `model_workspace()` | 任意 | 应用设置里的模型工作区目录（`Path`，取不到时为 `None`）；仅 AppBuilder，不是会话自己的工作目录 |
| `register_chat_tool(name, handler, schema=None)` | WIRE | 见 §5.3 |
| `register_router(factory, prefix=...)` | BUILD / WIRE | 前缀须为 `/api/ext/<name>` 或其子路径；不支持公开路径和免 CSRF |
| `register_action(action_id, handler)` | WIRE | 绑定 `ui.actions` |
| `set_mcp_servers(specs)` | 任意 | 给出当前全部动态 MCP 服务器。字段同 §4.2，另有 `secret_env`；`timeout_s` 范围 (0, 600] |
| `await apply_mcp()` | STARTUP / RUNTIME | 等待 MCP 注册表与上述设置一致 |
| `report_availability(available, detail=None)` | WIRE / STARTUP | `False` 时扩展路由返回 503 |

`ActionCall`：`action_id`、`conversation_id`、`tab_id`、`lang`、`arg`。
`ActionResult`（`from qai.ext import ActionResult`）：`message`、`prompt`（作为用户下一条消息发送）、`ok`、`open_panel`。返回 `str` 等同 `message`。

访问未实现的预留成员会抛 `UnsupportedMemberError`。

### 5.3 工具处理函数

```python
def wire_into_chat(ctx, services):
    async def my_tool(request):            # 必须是 async
        args = request.arguments
        return {"ok": True, "data": args}
    ctx.register_chat_tool("my_tool", my_tool, schema=SCHEMA)
    return ("my_tool",)
```

- `request`：`arguments`、`conversation_id`、`tab_id`、`tool_name`。
- 失败返回 `{"ok": False, "error_code": …, "error_message": …}`；抛异常记为 `handler_failed`。
- `schema`：`{"type": "function", "function": {"name", "description", "parameters"}}`；`name` 与工具名一致。不给 `schema`，模型看不到这个工具。

## 6. 前端接口

### 6.1 规则

- 入口 `export function activate(api)`，必须同步。
- 原生 ES 模块：不能 `import "vue"`，只能相对导入 `frontend/` 内的 `.js` / `.mjs`。
- 代码里不能出现 `eval`、`Function`、`AsyncFunction`、`importScripts`、`Worker`、`SharedWorker`。检查是词法级的：注释和字符串之外出现 `/`、`\` 或非 ASCII 字符会被拒，带 `${}` 的模板字符串也会被拒。
- `register*` 与 `i18n.merge` 只能在 `activate()` 期间调用。
- 注册 id 用 `<扩展名>:<本地 id>`（mode id 例外）；i18n 键以 `ext.<扩展名中 - 换 _>.` 开头。

### 6.2 `api`

| 成员 | 含义 |
|---|---|
| `name` | 扩展名 |
| `vue` | `h`、`ref`、`shallowRef`、`reactive`、`computed`、`watch`、`watchEffect`、`onMounted`、`onUnmounted`、`nextTick`、`defineComponent`、`Fragment`、`Teleport`、`Transition`、`withModifiers`、`withKeys` |
| `i18n.locale` / `t(key, named)` / `merge({en, "zh-CN", "zh-TW"})` | 当前语言（只读 Ref）/ 翻译 / 加入文案 |
| `http.json(path, init)` | `path` 是完整应用路径，`body` 是 JSON 字符串；自动带登录和 CSRF |
| `http.upload(path, FormData, onProgress)` | 上传；进度只在完成时回调一次 |
| `http.postForm(path, FormData, init)` | 表单上传 |
| `http.sse(path, handler, init)` | 读事件流（`GET` / `POST`），返回中止函数。`handler`：`onProgress(data)`、`onDone(data)`、`onError(err)`、`onEvent(event, data)`、`onClose()`。120 秒收不到数据会断开，后端应定时发 `: ping` |
| `composer.fillPrompt(text)` / `submit(text)` | 填入输入框 / 直接发送 |
| `overlays.register({id, component, when, onAppMounted, dismissible})` | 弹窗 |
| `overlays.open(id, props)` | 打开弹窗 |
| `composerActions.register({id, order, component, when})` | 输入框区域按钮 |
| `settingsSections.register({id, titleKey, order, icon, component})` | 设置页分区 |
| `components.useToast` | 提示消息 |
| `modes.register(spec)` / `has(id)` | 注册工具栏，见 §6.3 |

`when` 抛异常时该项被隐藏。

弹窗组件收到 `open`、`shell` 和打开参数，用 `close` 事件关闭。从工具栏按钮打开、且根元素带 `role="dialog"` 时，窗口移到按钮上方，并在点击外部、按 Esc、切换页面或会话时自动关闭（组件不卸载）。`dismissible: false` 的弹窗自己处理位置和关闭。

### 6.3 `api.modes.register(spec)`

| 字段 | 含义 |
|---|---|
| `id` | 必填，kebab |
| `toolbarKey` | 必填，snake |
| `labelKey` | 必填，`ext.<snake>.` 开头 |
| `toolbar.classic` | 工具栏组件；props：`tab`、`shell`、`exitable`、`exit()`、`fillPrompt(text)`。每个扩展取第一个 |

常用样式类：容器 `rit-left`、退出徽标 `rit-mode-badge`、分隔 `rit-sep`、按钮 `rit-btn`。
