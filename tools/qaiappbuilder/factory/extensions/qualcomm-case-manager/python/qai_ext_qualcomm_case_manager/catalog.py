# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

# ruff: noqa: RUF001, E501 - Chinese text uses full-width punctuation; each key is one whole English sentence

"""Translations of the messages shown in the dialogs (key = the English sentence).

Placeholders such as ``{number}`` must be the same in every language. Field names that are
API identifiers (``ProblemArea1``, ``CustomerProjectId``, ``FileKey`` ...), file paths and
whatever the Case service itself returned are never translated.
"""

from __future__ import annotations

_INTERNAL = (
    "The service returned an internal error. Nothing was changed. This service also answers "
    "this way when the account or password is not accepted: check the user name spelling and "
    "the password, and ask your Qualcomm TAM to confirm the account is a service account with "
    "the QCCASE_API_USER role. If it persists, give the time and these details to your TAM."
)

CATALOG: dict[str, dict[str, str]] = {
    # -- HTTP / service ---------------------------------------------------------------------
    "HTTP {code}. {guidance}": {
        "zh-CN": "HTTP {code}。{guidance}",
        "zh-TW": "HTTP {code}。{guidance}",
    },
    "Check the fields and conditional requirements.": {
        "zh-CN": "请检查各字段以及按分类要求的条件字段。",
        "zh-TW": "請檢查各欄位以及依分類要求的條件欄位。",
    },
    "The service account credentials were rejected.": {
        "zh-CN": "服务账号的用户名或密码被拒绝。",
        "zh-TW": "服務帳號的使用者名稱或密碼被拒絕。",
    },
    "The account lacks the API role or access to the project.": {
        "zh-CN": "该账号没有 API 角色，或没有访问该项目的权限。",
        "zh-TW": "該帳號沒有 API 角色，或沒有存取該專案的權限。",
    },
    "Quota exceeded: stop and follow the server's recovery guidance.": {
        "zh-CN": "超出调用配额：请停止调用，并按服务端的恢复说明处理。",
        "zh-TW": "超出呼叫配額：請停止呼叫，並依服務端的恢復說明處理。",
    },
    "Check the server state before writing again.": {
        "zh-CN": "再次写入前，请先到服务端核对当前状态。",
        "zh-TW": "再次寫入前，請先到服務端核對目前狀態。",
    },
    _INTERNAL: {
        "zh-CN": (
            "服务返回了内部错误，没有任何改动。这个服务在账号或密码不被接受时也会这样返回："
            "请核对用户名的写法和密码，并请 Qualcomm TAM 确认该账号是带 QCCASE_API_USER "
            "角色的 service account。如果仍然出现，请把发生的时间和下面的详情发给 TAM。"
        ),
        "zh-TW": (
            "服務回傳了內部錯誤，沒有任何變更。這個服務在帳號或密碼不被接受時也會這樣回傳："
            "請核對使用者名稱的寫法和密碼，並請 Qualcomm TAM 確認該帳號是帶 QCCASE_API_USER "
            "角色的 service account。如果仍然出現，請把發生的時間和下面的詳情交給 TAM。"
        ),
    },
    "The network or TLS request failed; nothing was retried.": {
        "zh-CN": "网络或 TLS 请求失败，没有自动重试。",
        "zh-TW": "網路或 TLS 請求失敗，沒有自動重試。",
    },
    "Unexpected HTTP status.": {
        "zh-CN": "收到了意外的 HTTP 状态。",
        "zh-TW": "收到了意外的 HTTP 狀態。",
    },
    "The API returned an unreadable response.": {
        "zh-CN": "API 返回了无法解析的内容。",
        "zh-TW": "API 回傳了無法解析的內容。",
    },
    "The API response lacks a boolean IsSuccess.": {
        "zh-CN": "API 的响应里没有布尔值 IsSuccess。",
        "zh-TW": "API 的回應裡沒有布林值 IsSuccess。",
    },
    "The API rejected the operation.": {
        "zh-CN": "API 拒绝了这次操作。",
        "zh-TW": "API 拒絕了這次操作。",
    },
    "The API did not return the expected list.": {
        "zh-CN": "API 没有返回预期的列表。",
        "zh-TW": "API 沒有回傳預期的清單。",
    },
    "The API did not return the expected case list.": {
        "zh-CN": "API 没有返回预期的 case 列表。",
        "zh-TW": "API 沒有回傳預期的 case 清單。",
    },
    "The case detail did not confirm the requested number.": {
        "zh-CN": "返回的 case 详情与请求的编号不一致。",
        "zh-TW": "回傳的 case 詳情與請求的編號不一致。",
    },
    # -- account ------------------------------------------------------------------------------
    "The Case API account is not configured. Open Settings and save the service account user name and password.": {
        "zh-CN": "还没有配置 Case API 账号。请打开“设置”，保存服务账号的用户名和密码。",
        "zh-TW": "尚未設定 Case API 帳號。請開啟「設定」，儲存服務帳號的使用者名稱和密碼。",
    },
    "The user name cannot contain a colon or a line break.": {
        "zh-CN": "用户名不能包含冒号或换行。",
        "zh-TW": "使用者名稱不能包含冒號或換行。",
    },
    "The credentials could not be stored.": {
        "zh-CN": "无法保存账号信息。",
        "zh-TW": "無法儲存帳號資訊。",
    },
    "Connected; {projects} project(s) visible.": {
        "zh-CN": "连接正常，可见 {projects} 个项目。",
        "zh-TW": "連線正常，可見 {projects} 個專案。",
    },
    "Remaining calls: {calls}.": {
        "zh-CN": "剩余调用次数：{calls}。",
        "zh-TW": "剩餘呼叫次數：{calls}。",
    },
    "- {name}: already uploaded earlier, finishing the attachment": {
        "zh-CN": "- {name}：之前已经上传，这次只完成挂接",
        "zh-TW": "- {name}：之前已經上傳，這次只完成掛接",
    },
    # -- the /case command --------------------------------------------------------------------
    "Unknown option: {arg}": {
        "zh-CN": "不认识的参数：{arg}",
        "zh-TW": "不認識的參數：{arg}",
    },
    (
        "/case            Open Review & submit (your case drafts)\n"
        "/case guide      Open Get started\n"
        "/case settings   Open Settings (the Case API account)\n"
        "/case help       Show this text\n"
        "After the panel opens this tab is in Case Manager mode: just describe the problem and the "
        "assistant prepares a draft for you to check."
    ): {
        "zh-CN": (
            "/case            打开“审阅并提交”（你的 case 草稿）\n"
            "/case guide      打开“快速上手”\n"
            "/case settings   打开设置（Case API 账号）\n"
            "/case help       显示这份说明\n"
            "打开面板后，这个标签页即进入 Case Manager 模式：直接描述问题，助手会整理成草稿给你检查。"
        ),
        "zh-TW": (
            "/case            開啟「審閱並提交」（你的 case 草稿）\n"
            "/case guide      開啟「快速上手」\n"
            "/case settings   開啟設定（Case API 帳號）\n"
            "/case help       顯示這份說明\n"
            "開啟面板後，這個標籤頁即進入 Case Manager 模式：直接描述問題，助手會整理成草稿給你檢查。"
        ),
    },
    # -- routing checks -----------------------------------------------------------------------
    "ContactEmail is not an active contact for this account.": {
        "zh-CN": "ContactEmail 不是该账号下有效的联系人。",
        "zh-TW": "ContactEmail 不是該帳號下有效的聯絡人。",
    },
    "CustomerProjectId is not an active project of this account.": {
        "zh-CN": "CustomerProjectId 不是该账号下有效的项目。",
        "zh-TW": "CustomerProjectId 不是該帳號下有效的專案。",
    },
    "The ProblemArea1/2/3 combination is not valid.": {
        "zh-CN": "ProblemArea1/2/3 这个组合不是有效的分类。",
        "zh-TW": "ProblemArea1/2/3 這個組合不是有效的分類。",
    },
    # -- field validation ---------------------------------------------------------------------
    "{field} must be a nonempty string.": {
        "zh-CN": "{field} 必须是非空文本。",
        "zh-TW": "{field} 必須是非空文字。",
    },
    "CaseNumber must be a digit string; preserve leading zeros.": {
        "zh-CN": "CaseNumber 必须是数字字符串，并保留前导零。",
        "zh-TW": "CaseNumber 必須是數字字串，並保留前導零。",
    },
    "ContactEmail must contain one email address.": {
        "zh-CN": "ContactEmail 必须是一个邮箱地址。",
        "zh-TW": "ContactEmail 必須是一個電子郵件地址。",
    },
    "The case fields must be an object.": {
        "zh-CN": "case 字段必须是一个对象。",
        "zh-TW": "case 欄位必須是一個物件。",
    },
    "Unsupported case field: {name}.": {
        "zh-CN": "不支持的 case 字段：{name}。",
        "zh-TW": "不支援的 case 欄位：{name}。",
    },
    "Duplicate case field: {name}.": {
        "zh-CN": "case 字段重复：{name}。",
        "zh-TW": "case 欄位重複：{name}。",
    },
    "Missing required fields: {fields}": {
        "zh-CN": "缺少必填字段：{fields}",
        "zh-TW": "缺少必填欄位：{fields}",
    },
    "Missing conditional fields: {fields}": {
        "zh-CN": "缺少按分类要求的条件字段：{fields}",
        "zh-TW": "缺少依分類要求的條件欄位：{fields}",
    },
    # -- attachments --------------------------------------------------------------------------
    "Choose the files to attach": {
        "zh-CN": "选择要作为附件的文件",
        "zh-TW": "選擇要作為附件的檔案",
    },
    "A file dialog is already open.": {
        "zh-CN": "已经有一个选择文件的窗口打开了。",
        "zh-TW": "已經有一個選擇檔案的視窗開啟了。",
    },
    "The file dialog could not be opened. Paste the file paths instead.": {
        "zh-CN": "无法打开选择文件的窗口。请改为粘贴文件的完整路径。",
        "zh-TW": "無法開啟選擇檔案的視窗。請改為貼上檔案的完整路徑。",
    },
    "The draft name must be at most {limit} characters.": {
        "zh-CN": "草稿名称最多 {limit} 个字符。",
        "zh-TW": "草稿名稱最多 {limit} 個字元。",
    },
    "Attachment '{name}' is empty.": {
        "zh-CN": "附件“{name}”是空文件。",
        "zh-TW": "附件「{name}」是空檔案。",
    },
    "Attachment '{name}' changed after the check ({old} -> {new} bytes); check the draft again.": {
        "zh-CN": "附件“{name}”在检查之后发生了变化（{old} -> {new} 字节），请重新检查草稿。",
        "zh-TW": "附件「{name}」在檢查之後發生了變化（{old} -> {new} 位元組），請重新檢查草稿。",
    },
    "The network or TLS request failed; nothing was retried. If your network needs a proxy to reach {host}, enter it in the app under App Config > Network Proxy > Proxy URL.": {
        "zh-CN": "网络或 TLS 请求失败，没有重试。如果你的网络需要代理才能访问 {host}，请在应用的“应用配置 → 网络代理 → 代理地址”中填写。",
        "zh-TW": "網路或 TLS 請求失敗，沒有重試。如果你的網路需要代理才能存取 {host}，請在應用的「應用設定 → 網路代理 → 代理位址」中填寫。",
    },
    "The network or TLS request failed; nothing was retried. This computer finds its proxy with a script (PAC), which is not read here: enter the proxy needed for {host} in the app under App Config > Network Proxy > Proxy URL.": {
        "zh-CN": "网络或 TLS 请求失败，没有重试。本机用脚本（PAC）自动查找代理，这里不会读取它：请在应用的“应用配置 → 网络代理 → 代理地址”中填写访问 {host} 所需的代理。",
        "zh-TW": "網路或 TLS 請求失敗，沒有重試。本機用指令碼（PAC）自動尋找代理，這裡不會讀取它：請在應用的「應用設定 → 網路代理 → 代理位址」中填寫存取 {host} 所需的代理。",
    },
    "CaseType is not a documented value.": {
        "zh-CN": "CaseType 不是文档中列出的取值。",
        "zh-TW": "CaseType 不是文件中列出的取值。",
    },
    "priority is not a documented candidate.": {
        "zh-CN": "priority 不是文档中列出的候选值。",
        "zh-TW": "priority 不是文件中列出的候選值。",
    },
    "AMSSDMSSBuildID exceeds 75 characters; do not truncate it.": {
        "zh-CN": "AMSSDMSSBuildID 超过 75 个字符，不能截断。",
        "zh-TW": "AMSSDMSSBuildID 超過 75 個字元，不能截斷。",
    },
    "Confirm the customer project type (wireless-device or other).": {
        "zh-CN": "请确认客户项目类型（wireless-device 或 other）。",
        "zh-TW": "請確認客戶專案類型（wireless-device 或 other）。",
    },
    "Comment is {size} bytes; the limit is 4,000 bytes (UTF-8), about 1,300 Chinese characters. Shorten it or use an attachment instead.": {
        "zh-CN": "评论有 {size} 字节，上限是 4000 字节（UTF-8，约 1300 个汉字）。请缩短，或改用附件上传。",
        "zh-TW": "評論有 {size} 位元組，上限是 4000 位元組（UTF-8，約 1300 個中文字）。請縮短，或改用附件上傳。",
    },
    "CustomerProjectId {value} is not a project of this account. Use the id returned by case_query projects.": {
        "zh-CN": "CustomerProjectId {value} 不是此账号下的项目。请使用 case_query projects 返回的 id。",
        "zh-TW": "CustomerProjectId {value} 不是此帳號下的專案。請使用 case_query projects 回傳的 id。",
    },
    "ProblemArea{level} {value} is not valid here. Use a combination returned by case_query problem_areas.": {
        "zh-CN": "ProblemArea{level} {value} 在此无效。请使用 case_query problem_areas 返回的组合。",
        "zh-TW": "ProblemArea{level} {value} 在此無效。請使用 case_query problem_areas 回傳的組合。",
    },
    # -- drafts -------------------------------------------------------------------------------
    "Invalid draft id.": {"zh-CN": "草稿 ID 无效。", "zh-TW": "草稿 ID 無效。"},
    "Draft not found.": {"zh-CN": "找不到这份草稿。", "zh-TW": "找不到這份草稿。"},
    "The draft file could not be read.": {
        "zh-CN": "无法读取草稿文件。",
        "zh-TW": "無法讀取草稿檔案。",
    },
    "mode must be 'new' or 'existing'.": {
        "zh-CN": "mode 必须是 'new' 或 'existing'。",
        "zh-TW": "mode 必須是 'new' 或 'existing'。",
    },
    "project_type must be 'wireless-device' or 'other'.": {
        "zh-CN": "project_type 必须是 'wireless-device' 或 'other'。",
        "zh-TW": "project_type 必須是 'wireless-device' 或 'other'。",
    },
    "An existing-case draft needs a comment or attachments.": {
        "zh-CN": "补充已有 case 的草稿需要评论或附件。",
        "zh-TW": "補充既有 case 的草稿需要評論或附件。",
    },
    "attachments must be a list of at most {limit} paths.": {
        "zh-CN": "attachments 必须是最多 {limit} 个路径的列表。",
        "zh-TW": "attachments 必須是最多 {limit} 個路徑的清單。",
    },
    "Attachment '{path}' must be an absolute file path.": {
        "zh-CN": "附件“{path}”必须是文件的绝对路径。",
        "zh-TW": "附件「{path}」必須是檔案的絕對路徑。",
    },
    "Attachment '{path}' is not an existing file.": {
        "zh-CN": "附件“{path}”不是一个存在的文件。",
        "zh-TW": "附件「{path}」不是一個存在的檔案。",
    },
    # -- queries ------------------------------------------------------------------------------
    "{name} must use YYYY-MM-DD.": {
        "zh-CN": "{name} 必须使用 YYYY-MM-DD 格式。",
        "zh-TW": "{name} 必須使用 YYYY-MM-DD 格式。",
    },
    "emails must be a list of 1-10 addresses.": {
        "zh-CN": "emails 必须是 1 到 10 个邮箱地址的列表。",
        "zh-TW": "emails 必須是 1 到 10 個電子郵件地址的清單。",
    },
    "end_date requires start_date.": {
        "zh-CN": "填写 end_date 时必须同时填写 start_date。",
        "zh-TW": "填寫 end_date 時必須同時填寫 start_date。",
    },
    "start_date must not be later than end_date.": {
        "zh-CN": "start_date 不能晚于 end_date。",
        "zh-TW": "start_date 不能晚於 end_date。",
    },
    # -- the check (prepare) ------------------------------------------------------------------
    "This draft was already submitted as case {number}. It cannot be sent again; use New from this template to open another case.": {
        "zh-CN": "这份草稿已经提交为 case {number}，不能再次发送。要建另一个 case，请点“以此为模板新建”。",
        "zh-TW": "這份草稿已經提交為 case {number}，不能再次傳送。要建立另一個 case，請按「以此為範本新增」。",
    },
    "Checked: project, problem area combination, contact.": {
        "zh-CN": "已核对：项目、问题分类组合、联系人。",
        "zh-TW": "已核對：專案、問題分類組合、聯絡人。",
    },
    "Checked: the case exists and the contact is active.": {
        "zh-CN": "已核对：该 case 存在，联系人有效。",
        "zh-TW": "已核對：該 case 存在，聯絡人有效。",
    },
    "Create case": {"zh-CN": "创建 case", "zh-TW": "建立 case"},
    "Update case {number}": {"zh-CN": "更新 case {number}", "zh-TW": "更新 case {number}"},
    "New case: {subject}": {"zh-CN": "新建 case：{subject}", "zh-TW": "新建 case：{subject}"},
    "Description:": {"zh-CN": "描述：", "zh-TW": "描述："},
    "Add to existing case {number}": {
        "zh-CN": "补充已有 case {number}",
        "zh-TW": "補充既有 case {number}",
    },
    "Comment ({email}):": {"zh-CN": "评论（{email}）：", "zh-TW": "評論（{email}）："},
    "Attachments:": {"zh-CN": "附件：", "zh-TW": "附件："},
    "- {path} ({size} bytes)": {
        "zh-CN": "- {path}（{size} 字节）",
        "zh-TW": "- {path}（{size} 位元組）",
    },
    "- {path} ({size} bytes) - {purpose}": {
        "zh-CN": "- {path}（{size} 字节）- {purpose}",
        "zh-TW": "- {path}（{size} 位元組）- {purpose}",
    },
    # -- the write (execute) ------------------------------------------------------------------
    "Creating the case": {"zh-CN": "创建 case", "zh-TW": "建立 case"},
    "Adding the comment": {"zh-CN": "添加评论", "zh-TW": "新增評論"},
    "{what} failed: {reason}. {tail} Receipt: {receipt}. {detail}": {
        "zh-CN": "{what}失败：{reason} {tail} 回执：{receipt}。{detail}",
        "zh-TW": "{what}失敗：{reason} {tail} 回執：{receipt}。{detail}",
    },
    "The outcome is UNKNOWN: the case may already exist. Look it up (ask the assistant to search by the customer tracking number) before trying again.": {
        "zh-CN": "结果未知：这个 case 可能已经建出。再次尝试前，请先查一下（让助手按客户跟踪号查找）。",
        "zh-TW": "結果未知：這個 case 可能已經建立。再次嘗試前，請先查一下（請助手按客戶追蹤號查找）。",
    },
    "Nothing was created or changed.": {
        "zh-CN": "没有创建或修改任何内容。",
        "zh-TW": "沒有建立或修改任何內容。",
    },
    "The create response held no valid case number.": {
        "zh-CN": "创建的响应里没有有效的 case 编号。",
        "zh-TW": "建立的回應裡沒有有效的 case 編號。",
    },
    "Case created: {number}": {"zh-CN": "已创建 case：{number}", "zh-TW": "已建立 case：{number}"},
    "Read back from the server: confirmed.": {
        "zh-CN": "已从服务端回读：确认存在。",
        "zh-TW": "已從服務端回讀：確認存在。",
    },
    "Read back from the server: NOT verified yet (the case number was returned).": {
        "zh-CN": "从服务端回读：尚未验证（服务端已返回 case 编号）。",
        "zh-TW": "從服務端回讀：尚未驗證（服務端已回傳 case 編號）。",
    },
    "Comment added to case {number}.": {
        "zh-CN": "已向 case {number} 添加评论。",
        "zh-TW": "已向 case {number} 新增評論。",
    },
    "- {name}: attached": {"zh-CN": "- {name}：已上传并挂接", "zh-TW": "- {name}：已上傳並掛接"},
    "- {name}: skipped ({reason})": {
        "zh-CN": "- {name}：已跳过（{reason}）",
        "zh-TW": "- {name}：已略過（{reason}）",
    },
    "- {name}: FAILED ({reason}). Receipt {receipt}; the case is kept.": {
        "zh-CN": "- {name}：失败（{reason}）。回执 {receipt}；case 已保留。",
        "zh-TW": "- {name}：失敗（{reason}）。回執 {receipt}；case 已保留。",
    },
    "The upload start did not return a FileKey.": {
        "zh-CN": "开始上传时没有返回 FileKey。",
        "zh-TW": "開始上傳時沒有回傳 FileKey。",
    },
    "Invalid upload URL.": {"zh-CN": "上传地址无效。", "zh-TW": "上傳網址無效。"},
    "The upload URL must be a signed HTTPS Amazon S3 URL from the API.": {
        "zh-CN": "上传地址必须是 API 返回的带签名的 HTTPS Amazon S3 地址。",
        "zh-TW": "上傳網址必須是 API 回傳的帶簽章的 HTTPS Amazon S3 網址。",
    },
    "Attachment completion was not confirmed; inspect the case.": {
        "zh-CN": "附件的挂接没有得到确认，请检查这个 case。",
        "zh-TW": "附件的掛接沒有得到確認，請檢查這個 case。",
    },
    "Local file error.": {"zh-CN": "本地文件出错。", "zh-TW": "本機檔案出錯。"},
    "A receipt for this operation already exists. Check the case on the server before writing again.": {
        "zh-CN": "这次操作的回执已经存在。再次写入前，请先到服务端核对这个 case。",
        "zh-TW": "這次操作的回執已經存在。再次寫入前，請先到服務端核對這個 case。",
    },
    "Could not save the receipt. Keep the known result shown here.": {
        "zh-CN": "无法保存回执。请保留这里显示的已知结果。",
        "zh-TW": "無法儲存回執。請保留這裡顯示的已知結果。",
    },
    # -- the gate -----------------------------------------------------------------------------
    "Check the draft first.": {"zh-CN": "请先检查草稿。", "zh-TW": "請先檢查草稿。"},
    "This confirmation was not found.": {
        "zh-CN": "找不到这次确认。",
        "zh-TW": "找不到這次確認。",
    },
    "This confirmation was not found. Check the draft again.": {
        "zh-CN": "找不到这次确认，请重新检查草稿。",
        "zh-TW": "找不到這次確認，請重新檢查草稿。",
    },
    "The confirmation expired. Check the draft again.": {
        "zh-CN": "确认已过期，请重新检查草稿。",
        "zh-TW": "確認已過期，請重新檢查草稿。",
    },
    "This operation is already running. Wait for it to finish.": {
        "zh-CN": "这个操作正在执行，请等它完成。",
        "zh-TW": "這個操作正在執行，請等它完成。",
    },
    "This operation was already submitted; it was not run again.": {
        "zh-CN": "这个操作已经提交过，没有再次执行。",
        "zh-TW": "這個操作已經提交過，沒有再次執行。",
    },
    "This operation was cancelled.": {
        "zh-CN": "这个操作已被取消。",
        "zh-TW": "這個操作已被取消。",
    },
    "This operation failed earlier and is not retried automatically. Check the case on the server first.": {
        "zh-CN": "这个操作之前失败过，不会自动重试。请先到服务端核对这个 case。",
        "zh-TW": "這個操作之前失敗過，不會自動重試。請先到服務端核對這個 case。",
    },
    "The operation failed ({kind}). Its outcome is unknown: check the case on the server before trying again.": {
        "zh-CN": "操作失败（{kind}）。结果未知：再次尝试前，请先到服务端核对这个 case。",
        "zh-TW": "操作失敗（{kind}）。結果未知：再次嘗試前，請先到服務端核對這個 case。",
    },
    "This operation cannot be cancelled (state: {state}).": {
        "zh-CN": "这个操作无法取消（状态：{state}）。",
        "zh-TW": "這個操作無法取消（狀態：{state}）。",
    },
    "The operation was cancelled.": {"zh-CN": "操作已取消。", "zh-TW": "操作已取消。"},
}
