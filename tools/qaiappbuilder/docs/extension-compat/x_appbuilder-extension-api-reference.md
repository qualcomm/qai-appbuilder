# 双宿主扩展编写指南与接口参考（appbuilder 3.2.0 / ModelBuilder）

> **用法**：把本文档整个交给 AI，并写明要做什么扩展。AI 按 §0 生成扩展，§1 起是查字段和接口用的参考。

> 配套设计文档：`x_appbuilder-mb-extension-compat.md`（讲"为什么"）；本文只讲"每个字段、每个接口是什么意思"。
> 依据：appbuilder `manifest.py`、`host.py`、`config_values.py`、`package_check.py`、`useExtensionFrontend.ts`、`extensionRegistry.ts`；MB `manifest.schema.json`、`extension-sdk/`、后端 `ExtensionContext`、`sdk/manifest.md`、`sdk/tool-descriptors.md`。按 2026-12-23 本地工作区源码整理，源码变化后需重新核对。
> 标记：**两边** = 两个宿主都生效；**仅 MB** = appbuilder 不生效；**仅 AB** = 仅 appbuilder 生效。
> "appbuilder 接受但忽略"指解析通过、没有任何效果。

---

## 0. AI 编写指南（生成扩展时必须遵守）

目标：**一份代码**，同时能装进 appbuilder（3.2.0 起）和 ModelBuilder（MB）。扩展里不需要分两套实现。

### 0.1 工作步骤

1. 从用户要求里确定：扩展名（kebab-case）、要给模型的工具、界面上要几个快捷按钮及各自的提示词。要求不清楚就先问。
2. 复制 §0.3 的模板，整体替换名字（§0.2），再改工具逻辑、按钮和文案。
3. 按 §0.4 的硬规则检查。
4. 运行自检并打包（§0.5）。不通过就改到通过。
5. 把 zip 路径、安装方法和“哪些没有实测”告诉用户。

### 0.2 命名对应关系

扩展名记为 `demo-kit`，它的下划线形式是 `demo_kit`。下列位置必须一致：

| 位置 | 值 |
|---|---|
| 目录名、`name`、mode `id`、技能目录名、SKILL.md 的 `name`、mode `skill`、JS 默认导出的 `id` | `demo-kit` |
| `toolbar_key`、前端 `toolbarKey` | `demo_kit` |
| `python_package` 和 `python/` 下的目录 | `qai_ext_demo_kit` |
| 前端 i18n 键前缀 | `ext.demo_kit.` |
| 工具名 | 以 `demo_kit_` 开头，避免和别的扩展重名 |

双宿主扩展的按钮和提示词只写在前端 `frontend/index.js`（`BUTTONS` + `TEXT`），两边共用，见 §0.2.1。

### 0.2.1 按钮只有一种写法

输入框工具栏的按钮**只能**用 JS 写：`frontend/index.js` 里用 `api.modes.register` 注册 `toolbar` 组件，清单里声明 `contributes.modes`。两边显示一致。要弹出表单的按钮，也在 JS 里自己画（`api.overlays`）。

`x_appbuilder.ui.actions` 只剩两个用途（仅 appbuilder，MB 不读）：

| 用途 | 写法 |
|---|---|
| 设置页按钮（如“测试连接”） | `in_settings: true` |
| 斜杠命令执行的动作 | 被 `ui.commands[].action` 指向 |

两者都不是的 `actions` 条目会导致扩展加载失败。处理函数用 `ctx.register_action` 绑定。

### 0.3 完整模板

目录：

```
demo-kit/
  extension.json
  python/qai_ext_demo_kit/__init__.py
  frontend/index.js
  skills/demo-kit/SKILL.md
```

<!-- file: extension.json -->
```json
{
  "name": "demo-kit",
  "version": "1.0.0",
  "api_version": 2,
  "description": { "en": "Count words in a text.", "zh-CN": "统计文本词数。", "zh-TW": "統計文字詞數。" },
  "display_name": { "en": "Demo Kit", "zh-CN": "示例工具", "zh-TW": "範例工具" },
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
        "display_name": { "en": "Demo Kit", "zh-CN": "示例工具", "zh-TW": "範例工具" },
        "skill": "demo-kit",
        "toolbar": { "enabled_by_default": true, "order": 80 }
      }
    ]
  },
  "x_appbuilder": { "ui": { "icon": "🧮" } }
}
```

<!-- file: python/qai_ext_demo_kit/__init__.py -->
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

<!-- file: frontend/index.js -->
```js
// Plain ES module. Only api members that exist on BOTH hosts are used.
// Both hosts draw this toolbar: the buttons are written once, here.
const TEXT = {
  en: {
    "ext.demo_kit.mode": "Demo Kit",
    "ext.demo_kit.sample": "Count sample",
    "ext.demo_kit.explain": "What can it do",
    "ext.demo_kit.promptSample": "Use the demo_kit_count tool to count the words in: hello extension world",
    "ext.demo_kit.promptExplain": "Briefly tell me what the demo_kit_count tool can do.",
  },
  "zh-CN": {
    "ext.demo_kit.mode": "示例工具",
    "ext.demo_kit.sample": "统计示例",
    "ext.demo_kit.explain": "功能说明",
    "ext.demo_kit.promptSample": "请用 demo_kit_count 工具统计这句话的词数：hello extension world",
    "ext.demo_kit.promptExplain": "简要说明 demo_kit_count 工具能做什么。",
  },
  "zh-TW": {
    "ext.demo_kit.mode": "範例工具",
    "ext.demo_kit.sample": "統計範例",
    "ext.demo_kit.explain": "功能說明",
    "ext.demo_kit.promptSample": "請用 demo_kit_count 工具統計這句話的詞數：hello extension world",
    "ext.demo_kit.promptExplain": "簡要說明 demo_kit_count 工具能做什麼。",
  },
};

const BUTTONS = [
  ["ext.demo_kit.sample", "ext.demo_kit.promptSample"],
  ["ext.demo_kit.explain", "ext.demo_kit.promptExplain"],
];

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
      return () => {
        const classic = props.shell === "classic";
        return h("div", { class: classic ? "rit-left" : "sub-wrap" }, [
          props.exitable
            ? h("button", { type: "button", class: classic ? "rit-mode-badge" : "sub-btn", onClick: () => props.exit() }, [
                h("span", t("ext.demo_kit.mode")),
                h("span", { class: "rit-close" }, "✕"),
              ])
            : null,
          h("span", { class: "rit-sep" }),
          ...BUTTONS.map(([label, prompt]) =>
            h("button", { type: "button", class: classic ? "rit-btn" : "sub-btn", onClick: () => api.composer.submit(t(prompt)) }, t(label))),
        ]);
      };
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

<!-- file: skills/demo-kit/SKILL.md -->
```markdown
---
name: demo-kit
description: Use when the user asks to count the words or characters of a text. Read them with the demo_kit_count tool.
---

# Demo Kit

Call `demo_kit_count` with the text, then report the numbers it returns. Do not count by hand.
```

### 0.3.1 需要用户可配置项时

只写清单字段不够：**MB 不会给带 `frontend` 的包自动生成设置表单，也没有读设置值的 `ctx` 接口。** 按下面三步做。

1. 清单 `contributes` 里声明字段：

```json
"settings_schema": { "fields": [
  { "key": "max_items", "type": "number", "label": { "en": "Items to list", "zh-CN": "列出条数", "zh-TW": "列出筆數" }, "default": 10, "min": 1, "max": 100 }
] }
```

2. 后端读值（每次调用时读，改了立即生效）：

```python
def _setting(ctx: Any, key: str, default: Any) -> Any:
    if getattr(ctx, "host_name", None) == "x_appbuilder":
        value = ctx.host_settings().get(key)
    else:  # MB: the host's own values file (not an SDK interface, see note below)
        path = ctx.data_root / "config" / "extensions" / f"{ctx.name}.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8")).get(key)
        except (OSError, ValueError):
            value = None
    return default if value is None else value
```

文件内容是扁平对象 `{"max_items": 20}`，只含非密钥项。密钥用 `ctx.secret_store()`。这是读 MB 内部文件，MB 以后改存储会失效（设计文档 MB-5）。`number` 没有整数类型，需要整数时自己 `int()`。

3. 前端给 MB 画表单。appbuilder 自己会生成，所以只在 MB 上注册，写在 `activate` 里。`TEXT` 里要加 `ext.demo_kit.settings`、`ext.demo_kit.maxItems`、`ext.demo_kit.save`：

```js
  if (api.host_name !== "x_appbuilder") {
    const h = api.vue.h;
    const url = "/api/extensions/demo-kit/config";
    const Settings = api.vue.defineComponent({
      setup() {
        const value = api.vue.ref(10);
        api.http.json(url).then((r) => { if (r.values.max_items != null) value.value = r.values.max_items; });
        const save = () => api.http.json(url, { method: "PUT", body: JSON.stringify({ values: { max_items: Number(value.value) } }) });
        return () => h("div", [
          h("label", api.i18n.t("ext.demo_kit.maxItems")),
          h("input", { type: "number", value: value.value, onInput: (e) => { value.value = e.target.value; } }),
          h("button", { type: "button", onClick: save }, api.i18n.t("ext.demo_kit.save")),
        ]);
      },
    });
    api.settingsSections.register({ id: "demo-kit:settings", titleKey: "ext.demo_kit.settings", order: 500, component: { classic: Settings, terminal: Settings } });
  }
```

### 0.4 硬规则

清单与文件
- 只用模板里出现的字段和 §1–§4 列出的字段；多写一个未知字段就安装失败。
- 工具必须同时出现在 `contributes.tools`、`register_chat_tool` 和 `wire_into_chat` 的返回元组里，且要给 `schema`。
- 每个工具写 `advertise_modes`；不写的话在 MB 上模型可能看不到它。代价是在 MB 上只有进入该模式才能用这个工具，要告诉用户。
- 所有文本文件用 UTF-8 **无 BOM**。不要放 `config.toml`、`config.json`、`secrets.json`，也不要建顶层 `config/`、`local/`、`secrets/` 目录。
- 需要用户配置时按 §0.3.1 做，只写 `settings_schema` 在 MB 上没有表单也读不到值。

Python
- 钩子定义在 `__init__.py` 里，签名固定：`build_services(ctx)`、`wire_into_chat(ctx, services)`、`on_startup(ctx, *, is_primary=True)`、`on_shutdown(ctx)`。前两个必须是同步函数。
- **优先只用标准库。** 必须用第三方库时写进 `requires.python`；缺包时扩展加载失败，用户在设置页点“安装依赖”。
- 只用 §5.2 的两边共有 `ctx` 成员；appbuilder 独有成员放在 `host_name` 判断里面。
- 工具返回值：用模板的写法，返回 `json.dumps(...)` 字符串。
- 工具可能跑很久或结果很大时，自己限时（如 60 秒）并限制条数，结果里注明被截断。
- 宿主 Python 版本按 3.12 写（appbuilder 要求 `>=3.12`）。
- 阻塞操作用 `await asyncio.to_thread(...)`。写文件写到 `ctx.data_root / "ext_data" / ctx.name`。
- 会修改文件或系统的工具，要写 `"mutating": true`、`"group": "edit"` 或 `"command"`。

前端
- 只用 §6.2 两边都有的成员。不要用 `api.useI18n`、`api.ui`、`api.panels` 等（§6.4）。
- `api.vue` 只用两边都有的：`h`、`ref`、`shallowRef`、`reactive`、`computed`、`watch`、`watchEffect`、`onMounted`、`onUnmounted`、`nextTick`、`defineComponent`、`Fragment`、`Teleport`。
- 代码里（字符串和注释之外）不能有 `/`（除法、正则）、反斜杠、非 ASCII 字符；不能用带 `${}` 的模板字符串；任何地方不要把 `eval`、`Function`、`Worker` 当标识符写（props 用 `type: null`）。
- 按钮要直接发送用 `api.composer.submit`，只想填入输入框用 `fillPrompt`。

做不到双宿主的需求（侧边面板、读写聊天记录、自定义工具结果卡片 等）：**如实告诉用户**，不要用单边接口硬做。

### 0.5 自检、打包、安装

在 appbuilder 的 `tools/qaiappbuilder` 目录，用装了 appbuilder 的 Python（有 `.venv` 用 `.venv\Scripts\python.exe`，否则系统 Python 3.12 即可）：

```
python docs/extension-compat/check_extension.py <路径>/demo-kit --zip <输出目录>
```

输出 `OK` 后会生成 `demo-kit-1.0.0.zip`。脚本覆盖清单解析、两边的静态导入规则和一次模拟的 `activate()`，**不等于**已经在两个应用里实测。改动后要升 `version` 再打包。

安装：appbuilder 在“设置 → 扩展”里上传 zip；MB 在扩展中心导入 zip，并确认“含代码”提示。

appbuilder 安装时会按 MB 的导入规则检查包，不合格直接拒绝；缺 `requires.python` 依赖时，设置页的扩展卡片上有“安装依赖”按钮。

装好后请用户验证：两边都从输入框的扩展菜单进入，工具栏有两个按钮；点按钮后模型确实调用了工具。

---

## 1. 通用规则

| 类型 | 规则 |
|---|---|
| i18n 文本 | 对象 `{"en": "...", "zh-CN": "...", "zh-TW": "..."}`；`en` 必填，其余可选；值为非空字符串；不接受其他语言键 |
| kebab id | `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`，最长 64 |
| snake id | `^[a-z][a-z0-9_]*$`，最长 64 |
| 相对路径 | 用 `/` 分隔；不能以 `/` 或 `.` 开头；不能含 `..` |
| 未知字段 | 两边都**报错**（`x_appbuilder` 内部由 appbuilder 校验，MB 不看） |

## 2. `extension.json` 顶层字段

| 字段 | 必填 | 生效 | 含义 |
|---|---|---|---|
| `name` | 是 | 两边 | 扩展唯一标识，kebab id，**必须等于目录名**（zip 里顶层目录名） |
| `version` | 是 | 两边 | 扩展版本，严格 `x.y.z` |
| `api_version` | 是 | 两边 | 清单 API 版本。appbuilder 只接受 `2`；MB 用户包要求 `2` |
| `description` | 是 | 两边 | 扩展说明，i18n 文本 |
| `display_name` | 否 | 两边 | 显示名，i18n 文本；缺省显示 `name` |
| `python_package` | 有 Python 代码时 | 两边 | 必须是 `qai_ext_<name 中的 - 换成 _>`，代码放在 `python/<包名>/__init__.py`；`python/` 下不能有别的可导入顶层名 |
| `frontend` | 否 | 两边 | 前端入口。用户扩展只能写 `frontend/index.js` |
| `requires` | 否 | 见 §2.1 | 依赖 |
| `skills_dir` | 否 | 两边 | 技能目录，缺省 `skills` |
| `skills` | 否 | 两边 | 技能声明，见 §2.2 |
| `contributes` | 否 | 见 §3 | 扩展向宿主贡献的内容 |
| `lifecycle.shutdown_timeout_s` | 否 | 两边 | `on_shutdown` 限时（秒），整数 1–30，缺省 5 |
| `x_appbuilder` | 否 | 仅 AB | appbuilder 独有能力，见 §4。MB 只要求它是对象 |
| `engine` | 否 | 仅 MB | 要求的宿主应用版本范围，如 `>=3.0.0,<4.0.0` |
| `editions` | 否 | 仅 MB | `internal` / `external`，缺省两者 |
| `platforms` | 否 | 仅 MB | `windows-x64` / `linux-x64` / `windows-arm64` / `linux-arm64` / `macos`；缺省全部平台 |
| `permissions` | 否 | 仅 MB | 权限声明对象；值为 `true` 的键在扩展中心显示为徽章；iframe 模式调工具需要 `tools:invoke` |
| `agents_dir` | 否 | 仅 MB | 扩展自带子 Agent 定义的目录 |
| `edition_paths` | 否 | 仅 MB | 按版本裁剪子路径：`{相对路径: [editions]}` |
| `bootstrap` | 否 | 仅 MB | 安装 / 升级脚本步骤：`id`、`phase`（`setup` / `upgrade-prestart` / `post-upgrade` / `runtime`）、`script`、`args`、`label_key`（仅 runtime，必填）、`needed`（仅 runtime） |
| `guard_tokens` | 否 | 仅 MB | 代码边界检查的名字清单（开发期用），每项至少 3 字符 |
| `secrets.legacy_namespaces` | 否 | 仅 MB | 访问历史密钥的键级授权 `[{service, keys, read_only?}]` |
| `diagnostics.legacy_event_names` | 否 | 仅 MB | 允许按原名注册的旧诊断事件 |
| `auth.legacy_claim_keys` | 否 | 仅 MB | 旧会话 cookie 键到 claim 键的映射 |
| `exports.types` | 否 | 仅 MB | 供其他扩展引用类型的 `.ts` 文件 |
| `storage.legacy_local_keys` | 否 | 仅 MB | 允许按原名读写的旧 localStorage 键 |
| `release.sensitive_keywords` / `release.exclude` | 否 | 仅 MB | 内置扩展发布打包用；用户扩展里写了不起作用 |

appbuilder 对上表"仅 MB"的顶层键：接受但忽略。**因此在 appbuilder 上，`platforms`、`editions`、`engine` 不会限制加载。**

appbuilder v1 的旧字段（`manifest_version`、`entry`、顶层 `tools` / `settings` / `routes` / `ui` / `prompts` / `mcp_servers` / `dynamic_mcp_servers`）在 3.2.0 会报错并给出迁移提示。

### 2.1 `requires`

| 字段 | 生效 | 含义 |
|---|---|---|
| `python` | 两边 | Python 依赖（requirement 字符串数组，不可重复） |
| `python_optional` | 仅 MB | 可选依赖 |
| `extensions` | 仅 MB | `{扩展名: "required" \| "optional"}` |

### 2.2 `skills[]`

| 字段 | 必填 | 含义 |
|---|---|---|
| `dir` | 是 | 技能目录，须在 `skills_dir` 之内；末段即技能 id，里面放 `SKILL.md` |
| `editions` | 是 | `internal` / `external`，非空 |
| `default_mode` | 否 | 默认运行模式 `off` / `cloud` / `local` / `both`；用户偏好和 SKILL.md 里的设置优先 |

## 3. `contributes`

appbuilder 只使用 `tools` 和 `settings_schema`；其余键接受但忽略（`advertise_modes` 在 appbuilder 上不生效，工具始终可用）。

| 键 | 生效 | 含义 |
|---|---|---|
| `tools` | 两边 | 聊天工具声明，§3.1 |
| `settings_schema` | 两边 | 设置表单，§3.2 |
| `modes` | 仅 MB | 模式（工具栏 / 扩展菜单入口），§3.3 |
| `static` | 仅 MB | 静态文件挂载 `{url, dir, base: "data_root", public}`；`dir` 只能在 `runtime/`、`outputs/`、`uploads/audio/` |
| `settings` | 仅 MB | `config_sections`（应用配置文件里的扩展段名）、`prefs_legacy_namespaces`、`forge_legacy_paths` |
| `package_tools` | 仅 MB 内置 | `{route_prefix}`：包导入导出接口前缀，须为 `/api/ext/<自己的 name>`；用户扩展不可声明 |
| `cli` | 仅 MB | `groups`（`qai <group>` 命令组 → 模块）、`retired_config_keys` |
| `tables_owned` | 仅 MB | 扩展可访问的数据库表 |
| `features` | 仅 MB | 扩展可用时对客户端公布的特性名 |
| `migrations` | — | 保留，写任何值都无效 |

### 3.1 `contributes.tools[]`

声明后必须在 `wire_into_chat` 里用 `ctx.register_chat_tool` 注册，否则扩展加载失败。有 `tools` 就必须有 `python_package`。

宿主行为差异：appbuilder 对 `name`、`group`、`result_category`、`mutating`、`read_only_ok` 以外的键只校验取值并保存，**不执行**这些行为。

| 字段 | 必填 / 缺省 | 含义 |
|---|---|---|
| `name` | 必填 | 工具名，小写字母数字用单个 `_` 连接，不含 `__`（`__` 表示 MCP 工具），最长 64；不能与已有工具重名。appbuilder 另外不允许以 `_` 结尾 |
| `group` | 必填 | 权限分组 `read` / `edit` / `command` / `null` |
| `result_category` | 必填 | 结果类别 `read` / `query` / `command` / `subagent` / `receipt` / `exempt` |
| `mutating` | 缺省视为 `true` | 是否修改状态；影响只读角色能否使用 |
| `read_only_ok` | `false` | 只读预设下是否允许 |
| `advertise_modes` | 无 | 只在这些 mode id 下把工具提供给模型；缺省为始终在基础集合。**MB 上省上下文档位可能关闭未声明本项的扩展工具**（system-info 实测现象，原因为推断） |
| `advertise_local` | `true` | 是否提供给本地模型（配合 `advertise_modes`） |
| `local_excluded` | `false` | 本地模型不提供 |
| `host_local` | 缺省视为 `true` | 是否只能在本机工作区执行；远程工作区下会拒绝 |
| `requires_local_caller` | `false` | 只允许本机浏览器聊天框直接发起的调用 |
| `discussion_default` | 派生 | 多 Agent 讨论中默认是否勾选 `on` / `off`；声明了 `advertise_modes` 的不能写 `on` |
| `subagent_takeover` | 缺省同 `mutating` | 是否计入子 Agent 接管的"修改类"集合 |
| `subagent_strip` / `subagent_allow_types` | `false` / 无 | 子 Agent 中是否移除 / 允许哪些子 Agent 类型 |
| `tier` | `SERVICE_GATED` | `BUILTIN` / `SKILL_GATED` / `SERVICE_GATED` / `CORE`；`SKILL_GATED` 表示扩展技能启用时才提供 |
| `output_kind` | `text` | 返回形态 `text` / `dict` / `envelope` / `streaming` |
| `display_group` | 无 | 前端展示分组（snake id） |
| `order` / `order_after` | 无 | 工具列表排序位置 / 排在某工具之后；二者不可同时写 |
| `narrow_advice` | 无 | 结果被截断时给模型的缩小范围建议 |
| `error_prefix` | 无 | 失败结果的开头标记，带此前缀按错误处理 |
| `cli_render_kind` | 无 | 命令行里结果的渲染类型 |

### 3.2 `contributes.settings_schema.fields[]`

| 字段 | 必填 | 含义 |
|---|---|---|
| `key` | 是 | 设置项键名，snake id，不可重复 |
| `type` | 是 | `string` / `secret` / `boolean` / `number` / `select` |
| `label` | 是 | 表单标签，i18n 文本 |
| `placeholder` | 否 | 输入框占位文字 |
| `required` | 否 | 是否必填，缺省 `false` |
| `default` | 否 | 缺省值，须符合类型；`secret` 不允许写 |
| `min` / `max` | 否 | `number` 的上下限 |
| `options` | `select` 必填 | `[{value, label}]`，`label` 为 i18n 文本，`value` 不重复 |

字符串类值最长 4000 字符（appbuilder）。非密钥值存在 `data/config/extensions/<name>.json`；`secret` 存密钥库的 `ext.<name>` 空间。读写接口两边相同：`GET` / `PUT /api/extensions/{name}/config`，`GET` 返回 `{values, secrets_set}`（密钥只返回是否已设置）。

### 3.3 `contributes.modes[]`（仅 MB）

| 字段 | 必填 / 缺省 | 含义 |
|---|---|---|
| `id` | 必填 | 模式 id（kebab），即发消息时的 `tool_mode`；须与前端 `api.modes.register` 的 `id` 一致 |
| `toolbar_key` | 必填 | 用户偏好里保存的键（snake），须与前端 `toolbarKey` 一致 |
| `display_name` | 必填 | 模式名，i18n |
| `description` | 否 | 说明，i18n |
| `icon_svg` | 否 | 内联 SVG，最长 16384 字符 |
| `aliases` | 否 | 历史 `tool_mode` 别名 |
| `skill` | 否 | 进入该模式时绑定的技能 id |
| `skill_role` | `catalog` | 绑定技能的角色 `catalog` / `feature` |
| `intro_card` | `false` | 布尔或 `{badge, title, summary, chips[]}`（均 i18n）。声明式（无前端代码）扩展用它生成引导卡；带 ESM 前端时卡片由 `api.modes.register({introCard})` 决定 |
| `session_toggle` | `false` | 仅随接口回显，前端目前不使用 |
| `persona_slot` | `false` | 该模式是否使用角色（persona）槽位 |
| `auto_load_tools` | `false` | "扩展开发"开关打开时，不进模式也提供该模式的工具。**用户扩展不允许** |
| `usage_function` | 无 | 使用统计的功能名 |
| `iframe` | 无 | 用网页做主区域界面：`entry`（`web/….html`）、`placement`（只有 `main-pane`）、`sandbox`。宿主永不授予 `allow-same-origin` |
| `toolbar.enabled_by_default` | `false` | 是否默认出现在扩展菜单 |
| `toolbar.order` | `999` | 排序，小的在前 |
| `toolbar.hint` | 无 | 提示文字的前端 i18n 键 |
| `toolbar.inline_work_modes` | 空 | 在这些工作模式下，该模式在输入框左下角常驻按钮 |
| `toolbar.legacy_order.from` | 空 | 旧排序值迁移用 |

没有声明 mode 的用户扩展在 MB 上没有菜单入口（见设计文档 §6.4）。

## 4. `x_appbuilder`（仅 AB）

只接受下列键，未知键报错。

| 键 | 含义 |
|---|---|
| `prompts[]` | 提示词注入。`when`：`always`（每轮附加到系统提示词）或 `active`（仅用户选中该扩展时，作为上下文消息）；`text` 与 `file` 二选一；`text` 最长 8000 字符 |
| `ui` | 输入框"扩展菜单"入口，见下 |
| `tools.<工具名>.opens_panel` | 工具成功后打开的前端面板 id（对应 overlay `<name>:<id>`） |
| `tools.<工具名>.opens_panel_key` | 结果里的某个键；该键的每个不同值只打开一次面板。须同时写 `opens_panel` |
| `sandbox` | `true` / `false`（默认）。仅在用户从扩展菜单选中本扩展时，它的工具、技能、提示词和 MCP 服务才可用；用户可在设置页改。只限制可见范围，不是安全隔离。MB 上工具的同类限制用 `advertise_modes` |
| `settings.<key>.reveal` | 仅 `secret` 字段：appbuilder 设置表单回显其值 |
| `mcp_servers[]` | 静态 MCP 服务器，§4.2 |
| `dynamic_mcp_servers` | `true` 时代码可用 `ctx.set_mcp_servers` 动态设置；需要 `python_package` |

### 4.1 `x_appbuilder.ui`

| 字段 | 含义 |
|---|---|
| `icon` | 菜单图标，emoji，最长 8 字符 |
| `actions[]` | 设置页按钮或斜杠命令的动作（不是输入框按钮，见 §0.2.1），最多 8 个；需要 `python_package` 并用 `ctx.register_action` 绑定处理函数，未绑定的隐藏 |
| `actions[].id` | 必填，`^[a-z][a-z0-9_]{0,63}$` |
| `actions[].label` / `description` | 按钮文字（必填）/ 说明，i18n |
| `actions[].in_settings` | 显示在设置页；最多 4 个 |
| `actions[].requires_saved` | 表单有未保存改动时禁用；须配合 `in_settings` |
| `commands[]` | 斜杠命令，最多 8 个 |
| `commands[].name` | `/name`，`^[a-z][a-z0-9_-]{0,23}$`，不能占用内置命令名 |
| `commands[].description` / `action` | 说明（i18n）/ 执行的 action id（不能是 `in_settings` 动作）；均必填 |
| `commands[].subcommands[]` | 补全提示用的子命令 `{name, description}`，最多 12 个 |

### 4.2 `x_appbuilder.mcp_servers[]`

| 字段 | 含义 |
|---|---|
| `name` | 必填，kebab；应用内全名为 `<扩展名>-<name>` |
| `transport` | `stdio`（缺省）/ `http` / `sse` |
| `command` / `args` / `env` / `cwd` | 仅 `stdio`；`command` 必填 |
| `url` / `headers` | 仅 `http` / `sse`；`url` 必填 |
| `timeout_s` | 超时秒数，缺省 30，须为正数 |

字符串值可用占位符：`${root}`（扩展目录）、`${data_dir}`（扩展数据目录）、`${python}`（解释器）、`${setting:KEY}`（非密钥设置）、`${secret:KEY}`（密钥设置）。

## 5. 后端接口

### 5.1 钩子（包的 `__init__.py` 里按需定义）

| 钩子 | 时机 | 说明 |
|---|---|---|
| `build_services(ctx) -> services` | BUILD | 同步。构造业务对象 |
| `wire_into_chat(ctx, services) -> tuple[str, ...]` | WIRE | 同步。注册工具的唯一阶段；**必须返回已注册工具名的元组**（没有工具返回 `()`） |
| `router_factory(services, ctx) -> APIRouter` | 应用装配 | 由 `register_router` 传入，同步 |
| `on_startup(ctx, is_primary=True)` | STARTUP | 可为 async |
| `on_shutdown(ctx)` | 卸载 / 退出 | 可为 async，受 `shutdown_timeout_s` 限制；仅在启动过时调用 |
| `on_conversation_close(ctx, conversation_id, reason=...)` | 会话删除等 | 可选。此签名按 appbuilder 实现 |

任一步抛异常，该扩展整体回滚并标记失败，不影响应用。

### 5.2 `ctx` 两边共有

| 成员 | 阶段 | 含义 |
|---|---|---|
| `ctx.name` | 任意 | 扩展名 |
| `ctx.extension_root` | 任意 | 扩展目录（只读使用） |
| `ctx.data_root` | 任意 | 应用的 `data/` 根（两边相同，不是每扩展目录）；自己的文件放 `data_root / "ext_data" / ctx.name` |
| `ctx.logger` | 任意 | 带扩展名的日志器 |
| `ctx.config` | 任意 | `<扩展>/config.toml` 解析结果，只读；无文件为 `{}` |
| `ctx.load_config(model, section=None)` | 任意 | 用 pydantic 模型校验配置 |
| `ctx.secret_store()` | 任意 | 本扩展密钥库：`get` / `set` / `delete` / `list_keys` / `exists`。`get` 缺键会抛错，先 `exists`。键不能含 `/`、`\`、`..`。appbuilder 不支持传 `namespace` |
| `ctx.proxy_url()` | 任意 | 当前代理地址（可能含账号密码，**不要打日志**） |
| `ctx.ssl_verify` | 任意 | 当前 TLS 校验开关，每次请求读取 |
| `ctx.register_chat_tool(name, handler, schema=None, ...)` | WIRE | 见 §5.4。appbuilder 不支持 `descriptor` 参数 |
| `ctx.register_router(factory, prefix=...)` | BUILD / WIRE | appbuilder 要求前缀为 `/api/ext/<name>` 或其子路径，不支持 `public_prefixes`、`csrf_exempt_prefixes` |
| `ctx.report_availability(available, detail=None)` | WIRE / STARTUP | 报告运行环境是否可用；`False` 时扩展路由返回 503 |

### 5.3 仅一边有的 `ctx` 成员

**仅 appbuilder**（先判断 `getattr(ctx, "host_name", None) == "x_appbuilder"`）：

| 成员 | 阶段 | 含义 |
|---|---|---|
| `ctx.host_name` | 任意 | `"x_appbuilder"` |
| `ctx.host_settings()` | 任意 | 非密钥设置的当前值（已存值，否则缺省值，否则 `None`） |
| `ctx.register_action(action_id, handler)` | WIRE | 绑定 `ui.actions`；`handler(call)` 同步或异步 |
| `ctx.set_mcp_servers(specs)` | 任意 | 给出当前**全部**动态 MCP 服务器。字段同 §4.2，另有 `secret_env`（env 中含凭据的键名）；`timeout_s` 范围 (0, 600] |
| `await ctx.apply_mcp()` | STARTUP / RUNTIME | 等待 MCP 注册表与上述设置一致 |

`ActionCall`：`action_id`、`conversation_id`、`tab_id`、`lang`、`arg`（斜杠命令名后面的文字）。
`ActionResult`：`message`、`prompt`（作为用户下一条消息发送）、`ok`（`False` 时按错误显示）、`open_panel`。返回 `str` 等同 `message`。

**仅 MB**（appbuilder 访问会抛 `UnsupportedMemberError`）。写两边通用的扩展不要使用；需要时查 MB 后端 SDK 文档。下面按用途分组：

| 用途 | 成员 |
|---|---|
| 环境与路径 | `edition`、`ids`、`clock`、`data_paths`、`install_root`、`models_root`、`workspace_root`、`qairt_env_file`、`subprocess_env`、`edition_config` |
| 注册扩展点 | `register_mode`、`register_prompt_fragment`、`register_search_provider`、`register_search_tool`、`register_workspace_provider`、`register_query_mapper`、`register_query_transport`、`register_curated_mcp_entry`、`register_mcp_registry_source`、`register_skill_market_source`、`register_login_claims`、`register_cli_command`、`register_cli_result_renderer`、`register_cli_retired_config_key`、`register_qairt_participant`、`register_read_only_root`、`on_rollback`、`provide_chat_port` |
| 模型与用户数据 | `resolve_chat_model`、`settings`、`forge_prefs`、`conversation_meta`、`database`、`usage`、`events`、`auth`、`user_confirmation` |
| 跨扩展 | `provide_service`、`get_service`、`is_extension_available` |
| 进程与任务 | `process_runner`、`background_process`、`task_registry`、`spawn_background`、`startup_complete`、`wait_for_startup`、`trace_skipped` |
| 其他 | `http_client_verify`、`static_dir`、`image_upload_store`、`document_upload_store`、`file_guard`、`protected_paths`、`package_mutation_lock`、`progress_broadcaster`、`qairt_switch_in_progress`、`qairt_env`、`qairt_sdks` |

### 5.4 工具 handler 与 schema

```python
def wire_into_chat(ctx, services):
    async def my_tool(request):            # 必须是 async
        args = request.arguments           # dict
        return {"ok": True, "data": ...}   # 普通返回值即成功
    ctx.register_chat_tool("my_tool", my_tool, schema=SCHEMA)
    return ("my_tool",)
```

- `request`：`arguments`、`conversation_id`、`tab_id`、`tool_name`。
- 失败：返回 `{"ok": False, "error_code": ..., "error_message": ...}`；抛异常记为 `handler_failed`。
- `schema`：`{"type": "function", "function": {"name", "description", "parameters"}}`；`name` 与工具名一致，`description` 非空，`parameters.type` 为 `object`。**不给 schema，模型看不到这个工具。**

## 6. 前端接口

### 6.1 通用规则

- 入口 `export function activate(api)`，**必须同步**。
- 原生 ES 模块：不能 `import "vue"`（用 `api.vue`），只能相对导入 `frontend/` 内的 `.js` / `.mjs`；不能用 `.ts` / `.vue`。
- 代码里不能出现 `eval`、`Function`、`AsyncFunction`、`importScripts`、`Worker`、`SharedWorker`（props 写 `type: null`）。扫描是词法级的：注释和字符串之外出现 `/`（正则字面量、除法）、`\` 或非 ASCII 字符会被拒，带 `${}` 插值的模板字符串也会被拒。
- `register*` 与 `i18n.merge` 只能在 `activate()` 期间调用。
- 注册 id 用 `<扩展名>:<本地 id>`（mode id 例外）；i18n 键用 `ext.<扩展名中 - 换 _>.` 开头。
- 前端代码与应用同权限运行，不是沙箱；MB 导入含代码的包时要求用户确认。

### 6.2 两边都有

| 成员 | 含义 | 差异 |
|---|---|---|
| `api.name` | 扩展名 | — |
| `api.vue` | 宿主的 Vue：`h`、`ref`、`shallowRef`、`reactive`、`computed`、`watch`、`watchEffect`、`onMounted`、`onUnmounted`、`nextTick`、`defineComponent`、`Fragment`、`Teleport` | 仅 AB 有 `Transition`、`withModifiers`、`withKeys`；仅 MB 有 `readonly`、`onBeforeUnmount` |
| `api.i18n.locale` | 当前界面语言（只读 Ref） | — |
| `api.i18n.t(key, named)` | 翻译 | — |
| `api.i18n.merge({en, "zh-CN", "zh-TW"})` | 加入本扩展文案 | — |
| `api.http.json(path, init)` | 发请求并返回 JSON；`path` 是完整应用路径，`body` 是 JSON 字符串；自动带登录和 CSRF | — |
| `api.http.upload(path, FormData, onProgress)` | 上传 | AB 只在完成时回调一次进度 |
| `api.http.postForm(path, FormData, init)` | 无进度的表单上传 | — |
| `api.composer.fillPrompt(text)` | 把文字**填入**输入框，不发送 | — |
| `api.composer.submit(text)` | 以用户身份**直接发送** | MB 支持 `files`、`target` 选项；AB 传 `files` 会报错 |
| `api.overlays.register({id, component, when, onAppMounted})` | 注册浮层；组件收到 `open`、`shell` 和打开参数，用 `close` 事件关闭 | MB 另有 `shells` |
| `api.overlays.open(id, props)` | 打开浮层 | appbuilder：从输入框工具栏按钮打开时，浮层的根元素若带 `role="dialog"`，窗口会移到该按钮上方（覆盖扩展自己的定位），并关闭本扩展已打开的其他此类窗口。这类窗口点击外部、按 Esc、切换页面或会话标签时自动关闭（不走 `close` 事件，组件不卸载）；要保留的输入内容放在 `setup` 里，不要在关闭时清空 |
| `api.composerActions.register({id, order, component, when})` | 输入框区域的按钮 | — |
| `api.settingsSections.register({id, titleKey, order, icon, component})` | 设置页分区 | MB 另有 `terminalIcon` 等 |
| `api.components.useToast` | 提示消息 | MB `components` 下另有大量成员 |
| `api.modes.register(spec)` / `has(id)` | 注册模式（工具栏） | **AB 只使用 `toolbar`**（每个扩展取第一个），其余字段忽略；AB 的 `has` 仅表示本次注册过 |

`component` 可以是一个组件，或 `{classic, terminal}`；AB 只用 `classic`。
`when` 抛异常时 AB 隐藏该项。

**仅 AB**：`api.host_name`（`"x_appbuilder"`）。

### 6.3 `api.modes.register(spec)` 字段

| 字段 | 含义 |
|---|---|
| `id` | 必填，kebab，等于清单 `modes[].id` |
| `toolbarKey` | 必填，snake，等于清单 `toolbar_key` |
| `labelKey` | 必填，`ext.<snake>.` 开头 |
| `icon` | `{classic, terminal?}`，SVG 字符串（MB 要求） |
| `toolbar` | `{classic?, terminal?}` 组件；props：`tab`、`shell`、`exitable`、`exit()`、`fillPrompt(text)` |
| `order` | 排序 |
| `emptyState` | 空会话界面 `{component, replaces: "welcome" \| "body"}` |
| `introCard` | 引导卡 `{titleKey, subtitleKey?, steps, chips, settingsLabelKey?, settingsPlacement?}`；chip：`{id, labelKey, kind: "fill" \| "action", fillKey?, run?, when?}` |
| `gates` | 进入模式前的检查函数 |
| `buildToolParams(tab, ctx)` | 随消息发送的附加参数 |
| `state` / `promoteCta` / `usesQairtSdk` / `sessionToggleOrder` / `noSend` | 内置类扩展用的特殊开关 |

自绘工具栏常用样式类（MB）：容器 `rit-left`、退出徽标 `rit-mode-badge`、分隔 `rit-sep`、按钮 `rit-btn`；terminal 外壳用 `sub-wrap` / `sub-btn`。

### 6.4 仅 MB 的前端成员

appbuilder 上为 `undefined`，直接调用会让 `activate()` 失败、整个前端模块不加载。两边通用的扩展要先判断存在。

| 成员 | 用途 |
|---|---|
| `api.useI18n()`、`api.ui`、`api.terminal`、`api.styles`、`api.math` | 组件内翻译、界面组件（按钮 / 弹窗 / 确认框 / 格式化）、终端、注入样式、除法辅助（`math.div`） |
| `api.panels` | 侧边停靠面板：`register` / `open` / `close` / `toggle` / `isOpen` / `isVisible` |
| `api.navigation`、`api.slots`、`api.chatAreaSlots`、`api.services` | 导航目标、插槽、聊天区插槽、跨扩展服务 |
| `api.chat` | 当前标签与消息：`activeTab`、`tab`、`openTabs`、`messages`、`exitMode`、`submitPrompt`、`ensureConversation`、本地消息增删改 |
| `api.toolCards`、`api.toolPresentation`、`api.messageRenderers` | 工具结果卡片、工具显示名与图标、消息渲染 |
| `api.sendHooks`、`api.tabState`、`api.history`、`api.resolveModelRoute` | 发送拦截、标签状态、历史过滤、模型路由 |
| `api.http.sse` / `eventSource` / `wsStream` / `dataStream` / `blob` / `download` / `url` / `csrfHeaders` | 流式与下载 |
| `api.composer.captureTarget` / `fill` / `whenDrained` | 绑定目标标签、带回执的填入 |
| `api.storage(ns)`、`api.prefs`、`api.defineStore` | 本地存储、偏好、状态仓库 |
| `api.auth`、`api.edition`、`api.extensions` | 登录状态、版本信息、扩展可用性 |
| `api.diagnostics`、`api.brand`、`api.workspaceProviders`、`api.localRuntime`、`api.forgeConfig`、`api.ws`、`api.mcpMarketplaceHints`、`api.skillMarketplaceHints` | 诊断、品牌、远程工作区、本地推理服务等内置扩展能力 |

这些成员的完整签名见 MB `frontend/src/extension-sdk/types.ts`，本文不展开。

## 7. 最小双宿主示例

以 system-info 为例：`contributes.modes` + `frontend/index.js` 画工具栏，两边共用；`x_appbuilder.ui` 只留图标；后端只注册工具。
