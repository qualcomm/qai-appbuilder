# AppBuilder 扩展开发指南

本文教你写一个 AppBuilder 扩展。扩展格式与 ModelBuilder（下文简称 MB）相同，同一个 zip 两边都能装。

> **适用版本**：AppBuilder 3.2.0 起，清单 `api_version: 2`。旧格式（`manifest_version: 1`、`activate(ctx)`）已经不能加载，迁移方法见 §11。

可以把本文整个交给 AI 助手，并说明要做什么扩展。

---

## 1. 扩展是什么

扩展是一个文件夹（或它打成的 `.zip`），根目录有 `extension.json`。它可以带来：

| 内容 | 作用 |
|---|---|
| 工具 | 模型在对话里调用的函数，用 Python 写 |
| 技能 | `SKILL.md`，告诉模型某类任务怎么做 |
| 工具栏和弹窗 | 输入框工具栏上的按钮，以及自己画的窗口 |
| HTTP 接口 | 给自己的弹窗用，地址在 `/api/ext/<扩展名>/…` |
| 设置项 | 账号、密钥、超时等 |
| AppBuilder 专有功能 | 提示词、斜杠命令、MCP 服务器等，见 §8 |

这些都是可选的。只有技能和工具栏的扩展也可以。

### 信任模型（请先读）

**扩展和应用拥有同样的权限**：Python 代码运行在应用进程里，前端代码运行在应用页面里。它不是沙箱。

- 只安装信任来源的扩展。安装前会弹出确认框，确认之前不运行任何扩展代码。
- 密码和密钥只用密钥库（§5.3），不要写进代码、清单或日志。

---

## 2. 第一个扩展：`demo-kit`

一个统计词数的工具、一个技能、工具栏上两个按钮。

```
demo-kit/
├── extension.json
├── python/qai_ext_demo_kit/__init__.py
├── frontend/index.js
└── skills/demo-kit/SKILL.md
```

<!-- file: demo-kit/extension.json -->
```json
{
  "name": "demo-kit",
  "version": "1.0.0",
  "api_version": 2,
  "description": { "en": "Count words in a text.", "zh-CN": "统计文本词数。" },
  "display_name": { "en": "Demo Kit", "zh-CN": "示例工具" },
  "python_package": "qai_ext_demo_kit",
  "frontend": "frontend/index.js",
  "skills_dir": "skills",
  "skills": [{ "dir": "skills/demo-kit", "editions": ["internal", "external"] }],
  "contributes": {
    "tools": [
      {
        "name": "demo_kit_count",
        "group": "read",
        "result_category": "query",
        "mutating": false,
        "read_only_ok": true,
        "advertise_modes": ["demo-kit"]
      }
    ],
    "modes": [
      {
        "id": "demo-kit",
        "toolbar_key": "demo_kit",
        "display_name": { "en": "Demo Kit", "zh-CN": "示例工具" },
        "skill": "demo-kit",
        "toolbar": { "enabled_by_default": true, "order": 80 }
      }
    ]
  },
  "x_appbuilder": { "ui": { "icon": "🧮" } }
}
```

<!-- file: demo-kit/python/qai_ext_demo_kit/__init__.py -->
```python
"""Demo Kit: one read-only tool. The buttons are in frontend/."""

from __future__ import annotations

import json
from typing import Any

_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "demo_kit_count",
        "description": "Count the words and characters of a text. Returns JSON.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Text to count"}},
            "required": ["text"],
        },
    },
}


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    async def demo_kit_count(request: Any) -> str:
        text = str(request.arguments.get("text", ""))
        return json.dumps({"words": len(text.split()), "characters": len(text)})

    ctx.register_chat_tool("demo_kit_count", demo_kit_count, schema=_SCHEMA)
    return ("demo_kit_count",)
```

<!-- file: demo-kit/frontend/index.js -->
```js
// Plain ES module. Only api members that exist on both hosts are used.
const TEXT = {
  en: {
    "ext.demo_kit.mode": "Demo Kit",
    "ext.demo_kit.sample": "Count sample",
    "ext.demo_kit.promptSample": "Use the demo_kit_count tool to count the words in: hello extension world",
  },
  "zh-CN": {
    "ext.demo_kit.mode": "示例工具",
    "ext.demo_kit.sample": "统计示例",
    "ext.demo_kit.promptSample": "请用 demo_kit_count 工具统计这句话的词数：hello extension world",
  },
};

const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>';

function makeToolbar(api) {
  const h = api.vue.h;
  const t = (key) => api.i18n.t(key);
  return api.vue.defineComponent({
    name: "DemoKitToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      return () =>
        h("div", { class: "rit-left" }, [
          props.exitable
            ? h("button", { type: "button", class: "rit-mode-badge", onClick: () => props.exit() }, [
                h("span", t("ext.demo_kit.mode")),
                h("span", { class: "rit-close" }, "✕"),
              ])
            : null,
          h("span", { class: "rit-sep" }),
          h("button", { type: "button", class: "rit-btn", onClick: () => api.composer.submit(t("ext.demo_kit.promptSample")) },
            t("ext.demo_kit.sample")),
        ]);
    },
  });
}

export function activate(api) {
  api.i18n.merge(TEXT);
  const Toolbar = makeToolbar(api);
  api.modes.register({
    id: "demo-kit",
    toolbarKey: "demo_kit",
    labelKey: "ext.demo_kit.mode",
    icon: { classic: ICON, terminal: ICON },
    toolbar: { classic: Toolbar, terminal: Toolbar },
  });
}

export default { id: "demo-kit", activate };
```

<!-- file: demo-kit/skills/demo-kit/SKILL.md -->
```markdown
---
name: demo-kit
description: Use when the user asks to count the words or characters of a text. Read them with the demo_kit_count tool.
---

# Demo Kit

Call `demo_kit_count` with the text, then report the numbers it returns. Do not count by hand.
```

### 装上它

在“设置 → 扩展”里任选一种：

1. **添加文件夹…**：选 `demo-kit` 文件夹。
2. **添加 .zip…**：`extension.json` 放在 zip 根目录，或放在唯一的一层顶层文件夹里。
3. 把文件夹复制到页面顶部显示的扩展目录，再点 **全部重新加载**。

前两种会先弹确认框。装好后，从输入框的“扩展”菜单进入它。

改了代码后点扩展卡片上的 **重新加载**；前端改动还要刷新页面。

---

## 3. 目录和命名

```
my-ext/
├── extension.json                 # 必须
├── python/qai_ext_my_ext/         # 有 Python 代码时；python/ 下不能有别的模块
│   └── __init__.py
├── frontend/index.js              # 可选，前端入口固定是这个路径
├── skills/my-ext/SKILL.md         # 可选
└── config.toml                    # 可选，只读默认值，读法 ctx.config
```

扩展名记为 `demo-kit`，下面这些位置必须一致：

| 位置 | 值 |
|---|---|
| 目录名、清单 `name`、mode `id`、JS 默认导出的 `id` | `demo-kit` |
| `toolbar_key`、前端 `toolbarKey` | `demo_kit` |
| `python_package` 和 `python/` 下的目录 | `qai_ext_demo_kit` |
| i18n 键前缀 | `ext.demo_kit.` |
| 工具名 | 建议以 `demo_kit_` 开头，避免重名 |

---

## 4. 清单 `extension.json`

**未知字段会报错。** 文件用 UTF-8（无 BOM）。多语言文本写成 `{"en": "…", "zh-CN": "…", "zh-TW": "…"}`，`en` 必填。

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | kebab-case，等于目录名 |
| `version` | 是 | `x.y.z` |
| `api_version` | 是 | 固定 `2` |
| `description` | 是 | 多语言文本 |
| `display_name` | 否 | 多语言文本 |
| `python_package` | 有 Python 时 | `qai_ext_<名字，- 换成 _>` |
| `frontend` | 否 | 固定 `frontend/index.js` |
| `requires.python` | 否 | 第三方依赖列表。缺包时扩展加载失败，卡片上点 **安装依赖** |
| `skills_dir`、`skills[]` | 否 | 技能目录和声明，见 §7 |
| `contributes.tools[]` | 否 | 工具声明 |
| `contributes.modes[]` | 否 | MB 靠它显示菜单入口 |
| `contributes.settings_schema` | 否 | 设置项，见 §9 |
| `x_appbuilder` | 否 | AppBuilder 专有功能，MB 忽略，见 §8 |

### `contributes.tools[]`

| 字段 | 说明 |
|---|---|
| `name` | 必填，小写加下划线 |
| `group` | 必填，权限分组：`read` / `edit` / `command` / `null` |
| `result_category` | 必填：`read` / `query` / `command` / `subagent` / `receipt` / `exempt` |
| `mutating` | 不写视为 `true`。会改东西的工具如实填 |
| `read_only_ok` | 只读预设下是否可用，默认 `false` |
| `advertise_modes` | MB 上只在这些模式里提供给模型。建议填本扩展的 mode id |

---

## 5. Python 后端

### 5.1 钩子

写在 `__init__.py` 里，按需定义：

| 钩子 | 说明 |
|---|---|
| `build_services(ctx)` | 同步，构造业务对象 |
| `wire_into_chat(ctx, services)` | 同步。注册工具只能在这里；**必须返回已注册工具名的元组** |
| `on_startup(ctx, is_primary=True)` | 可为 async |
| `on_shutdown(ctx)` | 可为 async |

任何一步抛异常，这个扩展整体回滚并标记为“加载失败”，不影响应用。

### 5.2 工具

```python
ctx.register_chat_tool("demo_kit_count", handler, schema=SCHEMA)
```

- `handler(request)` **必须是 `async def`**。`request` 有 `arguments`、`conversation_id`、`tab_id`、`tool_name`。
- 返回值即结果。失败时返回 `{"ok": False, "error_code": "…", "error_message": "…"}`。
- **不给 `schema`，模型看不到这个工具。**
- 读写文件、访问网络等阻塞操作用 `await asyncio.to_thread(...)`。
- 耗时和结果大小要自己限制，结果被截断时写明。

### 5.3 `ctx` 常用成员（两边都有）

| 成员 | 说明 |
|---|---|
| `ctx.name`、`ctx.extension_root` | 扩展名、扩展目录（只读使用） |
| `ctx.data_root` | 应用数据根目录。自己的文件写到 `ctx.data_root / "ext_data" / ctx.name` |
| `ctx.logger` | 日志。用 f-string 拼好再传，MB 不处理 `%s` 参数 |
| `ctx.config` | `config.toml` 的内容，只读 |
| `ctx.secret_store()` | 密钥库：`get` / `set` / `delete` / `list_keys` / `exists`。`get` 缺键会抛错，先 `exists` |
| `ctx.proxy_url()`、`ctx.ssl_verify` | 代理和 TLS 设置。代理地址可能带密码，不要写日志 |
| `ctx.register_router(factory, prefix=...)` | 注册 HTTP 接口 |

仅 AppBuilder 的成员要先判断 `getattr(ctx, "host_name", None) == "x_appbuilder"`：`host_settings()`、`register_action()`、`set_mcp_servers()`、`apply_mcp()`。

### 5.4 HTTP 接口

```python
from fastapi import APIRouter

def wire_into_chat(ctx, services):
    router = APIRouter()

    @router.get("/status")
    def status():          # 普通 def 在线程里运行
        return {"ok": True}

    ctx.register_router(lambda _services, _ctx: router, prefix=f"/api/ext/{ctx.name}")
    return ()
```

- 前缀必须是 `/api/ext/<扩展名>` 或它的子路径。登录和 CSRF 保护由应用处理。
- 返回错误状态码时，响应体要带 `type`、`code`、`message` 三个字符串，否则页面只显示 “non-conforming error body”。也可以返回 200 加 `{"ok": false, "message": "…"}`。

---

## 6. 前端

### 6.1 限制

入口是 `export function activate(api)`，**必须同步**。为了两边都能装，安装时会检查：

- 不能 `import "vue"`（用 `api.vue`），只能相对导入 `frontend/` 里的 `.js` / `.mjs`。
- 字符串和注释之外不能出现 `/`（除法、正则）、反斜杠、非 ASCII 字符。
- 不能用带 `${}` 的模板字符串，用 `+` 拼接。
- 不能把 `eval`、`Function`、`Worker` 当标识符（props 写 `type: null`）。

### 6.2 `api`（两边都有）

| 成员 | 说明 |
|---|---|
| `api.name`、`api.vue` | 扩展名；`h`、`ref`、`reactive`、`computed`、`watch`、`onMounted`、`onUnmounted`、`nextTick`、`defineComponent`、`Teleport` 等 |
| `api.i18n.merge / t / locale` | 多语言。`merge` 只能在 `activate` 里调用 |
| `api.http.json(path, init)` | `path` 写完整路径；`body` 是 JSON 字符串 |
| `api.http.upload / postForm` | 上传 `FormData` |
| `api.composer.submit(text)` | 直接发送 |
| `api.composer.fillPrompt(text)` | 只填入输入框 |
| `api.modes.register(spec)` | 注册工具栏 |
| `api.overlays.register / open` | 弹窗 |
| `api.composerActions`、`api.settingsSections` | 输入框区域按钮、设置页分区 |
| `api.components.useToast` | 提示消息 |

AppBuilder 独有 `api.host_name`（`"x_appbuilder"`）。MB 还有很多 AppBuilder 没有的成员（如 `api.panels`、`api.chat`、`api.ui`），直接调用会让整个前端模块在 AppBuilder 上加载失败。

AppBuilder 只使用 `modes.register` 里的 `toolbar`。输入框工具栏的按钮只用这种方式写。

### 6.3 弹窗

```js
api.overlays.register({ id: "my-ext:panel", component: Panel });
api.overlays.open("my-ext:panel", { some: "value" });
```

组件收到 `open` 和打开时的参数，`open` 为假时不画任何东西；要关闭时 `emit("close")`。

AppBuilder 上，**从工具栏按钮打开**且组件根元素带 `role="dialog"` 时：

- 窗口自动移到该按钮上方；
- 点击外部、按 Esc、切换页面或会话时自动关闭。这种关闭不卸载组件，要保留的输入放在 `setup` 里。

需要窗口一直开着（如长表单）时，注册时加 `dismissible: false`。这时位置和关闭方式都由扩展自己处理，可参考内置的 `qualcomm-case-manager`。

---

## 7. 技能

```
skills/demo-kit/SKILL.md
```

开头是 `name`（等于目录名）和 `description`。清单里声明：

```json
"skills": [{ "dir": "skills/demo-kit", "editions": ["internal", "external"] }]
```

写法要点：

- `description` 写清什么时候用、什么时候**不**用。模型只凭它决定是否加载。
- 正文写步骤、调用哪个工具、缺信息怎么办、不能做什么。
- MB 没有扩展的常驻提示词，两边都要遵守的规则写进技能和工具说明。
- 技能 id 和别的技能重名会被拒绝。

---

## 8. AppBuilder 专有功能：`x_appbuilder`

MB 忽略这一节。只接受下列键。

| 键 | 说明 |
|---|---|
| `ui.icon` | “扩展”菜单里的图标（emoji） |
| `prompts[]` | 追加提示词。`when`：`always` 或 `active`（用户选中本扩展时）；`text` 和 `file` 二选一 |
| `tools.<工具名>.opens_panel` | 工具成功后打开弹窗 `<扩展名>:<id>`，在助手回答结束时打开 |
| `tools.<工具名>.opens_panel_key` | 工具结果里单独一行 `<key>: <值>`，该值作为参数传给弹窗，同一个值只打开一次 |
| `sandbox` | `true` 时只有从“扩展”菜单进入后才能用它的内容；默认 `false`，用户可在设置页改。不是安全隔离 |
| `ui.actions[]` | 设置页按钮（`in_settings: true`）或斜杠命令的动作，用 `ctx.register_action` 绑定 |
| `ui.commands[]` | 斜杠命令：`name`、`description`、`action` |
| `mcp_servers[]`、`dynamic_mcp_servers` | 随扩展启停的 MCP 服务器 |
| `settings.<key>.reveal` | 设置表单回显这个 `secret` 字段 |

MB 上没有 `opens_panel`：工具结果里应告诉用户点哪个按钮，弹窗打开时自己向后端取最新内容。

设置页按钮和斜杠命令的例子：

```json
"x_appbuilder": {
  "ui": {
    "actions": [
      { "id": "test_connection", "label": { "en": "Test connection" }, "in_settings": true },
      { "id": "open_help", "label": { "en": "Help" } }
    ],
    "commands": [{ "name": "my-help", "action": "open_help", "description": { "en": "Show help" } }]
  }
}
```

```python
def wire_into_chat(ctx, services):
    if getattr(ctx, "host_name", None) == "x_appbuilder":
        from qai.ext import ActionResult

        ctx.register_action("test_connection", lambda call: ActionResult(message="OK", ok=True))
        ctx.register_action("open_help", lambda call: "Help text")
    return ()
```

---

## 9. 设置项

```json
"contributes": {
  "settings_schema": { "fields": [
    { "key": "max_items", "type": "number", "label": { "en": "Items to list" }, "default": 10 },
    { "key": "api_key", "type": "secret", "label": { "en": "API key" } }
  ] }
}
```

`type`：`string` / `secret` / `boolean` / `number` / `select`。

- AppBuilder 自动生成表单（设置 → 扩展 → 配置）。`secret` 加密保存，只写不读。
- 后端读非密钥值用 `ctx.host_settings()`，读密钥用 `ctx.secret_store()`。
- **MB 不给带前端的扩展生成表单，也没有读设置值的接口。** 两边都要支持时，自己在前端画设置弹窗，读写 `GET` / `PUT /api/extensions/<扩展名>/config`（`PUT` 的请求体是 `{"values": {…}}`，`GET` 返回 `values` 和 `secrets_set`）。MB 后端读值只能读它的内部文件 `data_root / "config" / "extensions" / "<扩展名>.json"`，MB 以后改存储时会失效。完整写法参考内置的 `qualcomm-case-manager`。

---

## 10. 完整示例：`note-pad`（工具 + 接口 + 弹窗）

让助手记便签，工具栏上点“查看便签”看列表。AppBuilder 上助手存完便签后弹窗会自动打开。

<!-- file: note-pad/extension.json -->
```json
{
  "name": "note-pad",
  "version": "1.0.0",
  "api_version": 2,
  "description": { "en": "Keep short notes.", "zh-CN": "记录简短便签。" },
  "display_name": { "en": "Note Pad", "zh-CN": "便签" },
  "python_package": "qai_ext_note_pad",
  "frontend": "frontend/index.js",
  "contributes": {
    "tools": [
      {
        "name": "note_pad_add",
        "group": "edit",
        "result_category": "receipt",
        "mutating": true,
        "advertise_modes": ["note-pad"]
      }
    ],
    "modes": [
      {
        "id": "note-pad",
        "toolbar_key": "note_pad",
        "display_name": { "en": "Note Pad", "zh-CN": "便签" },
        "toolbar": { "enabled_by_default": true, "order": 90 }
      }
    ]
  },
  "x_appbuilder": {
    "ui": { "icon": "📝" },
    "tools": { "note_pad_add": { "opens_panel": "list", "opens_panel_key": "note_id" } }
  }
}
```

<!-- file: note-pad/python/qai_ext_note_pad/__init__.py -->
```python
"""Note Pad: a tool that saves a note and a route the window reads."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter

_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "note_pad_add",
        "description": "Save a short note the user asked to keep.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "The note"}},
            "required": ["text"],
        },
    },
}


def _read(path: Path) -> list[dict[str, str]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def wire_into_chat(ctx: Any, services: Any) -> tuple[str, ...]:
    path = ctx.data_root / "ext_data" / ctx.name / "notes.json"

    def add(text: str) -> str:
        note_id = uuid.uuid4().hex[:8]
        path.parent.mkdir(parents=True, exist_ok=True)
        notes = [*_read(path), {"id": note_id, "text": text}]
        path.write_text(json.dumps(notes, ensure_ascii=False), encoding="utf-8")
        ctx.logger.info(f"note saved: {note_id}")
        return f"Note saved.\nnote_id: {note_id}"

    async def note_pad_add(request: Any) -> Any:
        text = str(request.arguments.get("text", "")).strip()[:500]
        if not text:
            return {"ok": False, "error_code": "empty", "error_message": "The note is empty."}
        return await asyncio.to_thread(add, text)

    router = APIRouter()

    @router.get("/notes")
    def notes() -> dict[str, Any]:
        return {"notes": _read(path)[-50:]}

    ctx.register_chat_tool("note_pad_add", note_pad_add, schema=_SCHEMA)
    ctx.register_router(lambda _services, _ctx: router, prefix=f"/api/ext/{ctx.name}")
    return ("note_pad_add",)
```

<!-- file: note-pad/frontend/index.js -->
```js
const TEXT = {
  en: {
    "ext.note_pad.mode": "Note Pad",
    "ext.note_pad.open": "My notes",
    "ext.note_pad.empty": "No notes yet. Ask the assistant to keep one.",
    "ext.note_pad.close": "Close",
  },
  "zh-CN": {
    "ext.note_pad.mode": "便签",
    "ext.note_pad.open": "查看便签",
    "ext.note_pad.empty": "还没有便签，让助手帮你记一条。",
    "ext.note_pad.close": "关闭",
  },
};

const ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M5 3h14v18H5z"/></svg>';

const BOX = {
  position: "fixed", left: "50%", top: "50%", transform: "translate(-50%, -50%)", zIndex: 1000,
  width: "min(420px, 92vw)", maxHeight: "70vh", overflowY: "auto", padding: "16px",
  background: "var(--bg-secondary)", color: "var(--text-primary)",
  border: "1px solid var(--border)", borderRadius: "12px",
};

export function activate(api) {
  const { h, ref, watch, defineComponent } = api.vue;
  const t = (key) => api.i18n.t(key);
  api.i18n.merge(TEXT);

  const Notes = defineComponent({
    name: "NotePadList",
    props: { open: { type: Boolean, default: false }, note_id: { type: String, default: "" } },
    emits: ["close"],
    setup(props, { emit }) {
      const notes = ref([]);
      const load = async () => {
        if (!props.open) return;
        const r = await api.http.json("/api/ext/note-pad/notes");
        notes.value = r.notes;
      };
      watch(() => [props.open, props.note_id], load, { immediate: true });
      return () =>
        props.open
          ? h("div", { role: "dialog", style: BOX }, [
              notes.value.length === 0 ? h("p", t("ext.note_pad.empty")) : null,
              h("ul", notes.value.map((n) => h("li", { key: n.id }, n.text))),
              h("button", { type: "button", class: "rit-btn", onClick: () => emit("close") }, t("ext.note_pad.close")),
            ])
          : null;
    },
  });
  api.overlays.register({ id: "note-pad:list", component: Notes });

  const Toolbar = defineComponent({
    name: "NotePadToolbar",
    props: {
      tab: { type: Object, required: true },
      shell: { type: String, required: true },
      exitable: { type: Boolean, default: false },
      exit: { type: null, required: true },
      fillPrompt: { type: null, required: true },
    },
    setup(props) {
      return () =>
        h("div", { class: "rit-left" }, [
          props.exitable
            ? h("button", { type: "button", class: "rit-mode-badge", onClick: () => props.exit() }, t("ext.note_pad.mode") + " ✕")
            : null,
          h("button", { type: "button", class: "rit-btn", onClick: () => api.overlays.open("note-pad:list") }, t("ext.note_pad.open")),
        ]);
    },
  });
  api.modes.register({
    id: "note-pad",
    toolbarKey: "note_pad",
    labelKey: "ext.note_pad.mode",
    icon: { classic: ICON, terminal: ICON },
    toolbar: { classic: Toolbar, terminal: Toolbar },
  });
}

export default { id: "note-pad", activate };
```

---

## 11. 从旧格式迁移

| 旧写法 | 新写法 |
|---|---|
| `manifest_version: 1` | `api_version: 2` |
| `entry: "main.py"` | `python_package` 加 `python/<包名>/__init__.py` |
| `activate(ctx)` | `wire_into_chat(ctx, services)`，返回工具名元组 |
| `ctx.register_tool(...)`，普通函数可用 | `ctx.register_chat_tool(...)`，必须 `async def` |
| 顶层 `tools` / `settings` | `contributes.tools` / `contributes.settings_schema` |
| 顶层 `routes` + `ctx.register_route` | `ctx.register_router` 加 FastAPI `APIRouter` |
| 顶层 `ui` / `prompts` / `mcp_servers` | `x_appbuilder.ui` / `.prompts` / `.mcp_servers` |
| `ctx.data_dir` | `ctx.data_root / "ext_data" / ctx.name` |
| `ctx.secrets` | `ctx.secret_store()` |
| `ctx.settings` | `ctx.host_settings()`（仅 AppBuilder） |
| `web/`、`api.panel` | `frontend/index.js`、`api.overlays` |

**数据位置变了**：旧数据在 `<数据目录>\extensions-data\<扩展名>\`。升级时需要扩展自己复制到新目录，内置的 `qualcomm-case-manager` 里有 `_data_dir` 可以照抄。

---

## 12. 检查、打包、出错处理

有 AppBuilder 源码时，在 `tools/qaiappbuilder` 目录运行：

```
python docs/extension-compat/check_extension.py <路径>/demo-kit --zip <输出目录>
```

输出 `OK` 后生成 zip。它不能代替在两个应用里实际安装测试。打包前升 `version`。

分发限制：最多 5000 个文件，解压后最大 200 MB。卸载时勾选“同时删除它的数据和已保存的密钥”，会删掉 `ext_data/<扩展名>`、设置和密钥。

| 现象 | 原因和办法 |
|---|---|
| 卡片显示“加载失败” | 按卡片上的原因修改，点“重新加载” |
| `move to x_appbuilder.…` | 还在用旧字段，见 §11 |
| `not declared in the manifest's contributes.tools` | 代码注册的工具没在清单里声明 |
| `handler must be an async function` | 工具处理函数要写成 `async def` |
| `regex literal / division / … non-ASCII identifier` | 前端代码违反 §6.1 |
| 缺少 Python 包 | 写进 `requires.python`，再点“安装依赖” |
| 模型看不到工具 | 注册时没给 `schema`；开了沙盒时要先从“扩展”菜单进入 |
| 改了代码没生效 | 点“重新加载”，前端改动再刷新页面 |

日志在 `<数据目录>\logs\backend.log`，日志名 `qai.ext.<扩展名>`。

内置扩展可以当参考，位于源码的 `factory/extensions/`：

| 扩展 | 看什么 |
|---|---|
| `system-info` | 最小：一个工具加工具栏 |
| `qualcomm-package-manager` | 工具、技能、接口、弹窗、设置 |
| `qualcomm-case-manager` | 上述内容，加写操作二次确认、斜杠命令、数据迁移 |
| `qualcomm-skill-manager` | 动态 MCP 服务器 |
