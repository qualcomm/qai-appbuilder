//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include <cstdio>
#include <string>

#include "task_memo_builder.h"
#include "task_memo_doc_scan.h"

static int g_fail = 0;
static int g_total = 0;

void QNNEmbedding::Clean() {}

#define CHECK(cond)                                                                   \
    do {                                                                              \
        ++g_total;                                                                    \
        if (!(cond)) {                                                                \
            ++g_fail;                                                                 \
            std::printf("FAIL line %d: %s\n", __LINE__, #cond);                       \
        }                                                                             \
    } while (0)

static bool Fails(const std::string &s) { return TaskMemoBuilder::LooksLikeToolFailure(s); }

static bool Idempotent(const std::string &s)
{
    return task_memo_scan::IsIdempotentExecCommand(task_memo_scan::NormalizeExecCommandForCache(s));
}

static bool Has(const std::string &text, const std::string &needle) { return text.find(needle) != std::string::npos; }

static json AssistantCall(const std::string &id, const std::string &name, const json &args)
{
    return json{{"role", "assistant"},
                {"content", ""},
                {"tool_calls", json::array({json{{"id", id},
                                                 {"type", "function"},
                                                 {"function", json{{"name", name}, {"arguments", args.dump()}}}}})}};
}

static json ToolResult(const std::string &id, const std::string &content)
{
    return json{{"role", "tool"}, {"tool_call_id", id}, {"content", content}};
}

static std::string MemoFor(const json &raw, size_t from, size_t to)
{
    PromptOptimizationConfig::TaskMemoConfig cfg;
    cfg.enabled = true;
    cfg.model_layer_enabled = false;
    TaskMemoStore::GetInstance().Configure(cfg.store);
    ModelInstanceConfig instance;
    TaskMemoBuilder builder(cfg, instance, &TaskMemoStore::GetInstance(), [](const std::string &) { return std::string(); });
    std::vector<GenieChatMessage> dropped;
    for (size_t i = from; i <= to; ++i) {
        GenieChatMessage m;
        m.role = raw[i].value("role", "");
        m.content = raw[i].value("content", "");
        dropped.push_back(m);
    }
    builder.Update(raw, dropped);
    const auto entry = builder.Lookup(raw);
    return entry ? TaskMemoBuilder::Render(*entry, 9000) : std::string("<no entry>");
}

int main()
{
    const std::string tool_error = "[tool_error] glob: directory not found: C:/Qualcomm/AIStack/QAIRT/2.48.40.260702/qtgen";
    CHECK(Fails(tool_error));
    CHECK(TaskMemoBuilder::FirstFailureLine(tool_error) == tool_error);
    CHECK(Fails("[guardrail_blocked] exec: command rejected by policy"));
    CHECK(Fails("[tool_disabled] web_fetch is disabled"));
    CHECK(Fails("\n  \t[tool_error] read: file not found"));
    CHECK(Fails("<tool_response>\n[tool_error] read: file not found\n</tool_response>"));
    CHECK(Fails("<tool_response>\n<tool_response>\n[tool_error] x\n</tool_response>\n</tool_response>"));
    CHECK(TaskMemoBuilder::FirstFailureLine("<tool_response>\n[tool_error] read: file not found\n</tool_response>") ==
          "[tool_error] read: file not found");
    CHECK(TaskMemoBuilder::FirstFailureLine("[tool_error]\nsecond line detail") == "[tool_error]");

    const std::string long_line = "[tool_error] " + std::string(300, 'x');
    const std::string clipped = TaskMemoBuilder::FirstFailureLine(long_line);
    CHECK(!clipped.empty() && clipped.size() <= 110 && clipped.rfind("[tool_error]", 0) == 0);

    CHECK(!Fails("(no files matched pattern: **/*.py. glob lists FILES only -- empty or directory-only subtrees yield no matches; use an exec listing such as `dir`/`ls` to see directories.)"));
    CHECK(!Fails("hello world\nall good"));
    CHECK(!Fails(""));
    CHECK(!Fails("   \n"));
    CHECK(!Fails("<tool_response>\n</tool_response>"));
    CHECK(!Fails("The docs say a [tool_error] prefix marks failures.\nnothing else"));
    CHECK(!Fails("line one\n[tool_error] appears only on the second line"));
    CHECK(!Fails("[tool_errors] plural is not the marker"));
    CHECK(!Fails("[tool_error without closing bracket"));

    CHECK(Fails("Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad"));
    CHECK(Fails("output\n[exit code: 1]"));
    CHECK(!Fails("output\n[exit code: 0]"));
    CHECK(TaskMemoBuilder::FirstFailureLine("Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad") ==
          "ValueError: bad");
    CHECK(TaskMemoBuilder::FirstFailureLine("hello") == "");

    CHECK(Idempotent("dir /b"));
    CHECK(Idempotent("dir samples/images 2>nul && echo --- && dir samples 2>nul"));
    CHECK(Idempotent("cd /d C:/Users/u/QMB && dir samples/images/tabletop.jpg && dir samples 2>nul"));
    CHECK(Idempotent("cd /d C:/Users/u/QMB/factory/model-builder && dir /s /b model-opt 2>nul | findstr /i \"detection/|model-guides/|SKILL\""));
    CHECK(Idempotent("cd /d C:/Users/u/QMB/scripts && dir /b && echo ---INFERENCE--- && dir /b inference 2>nul"));
    CHECK(Idempotent("cd /d C:/WoS_AI/sessions/01M9 && dir /s /b 2>nul"));
    CHECK(Idempotent("cd /d C:/Users/u/QMB/references && findstr /s /i /n \"yolov8\" inference.md"));
    CHECK(Idempotent("CD /D C:/Users/u/QMB && DIR /B"));
    CHECK(Idempotent("dir x 2>&1 | findstr y"));
    CHECK(Idempotent("python -c \"print(1)\""));
    CHECK(Idempotent("cd /d C:/Users/u/QMB && python -c \"import sys; print(sys.version)\""));
    CHECK(!Idempotent(""));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB &&"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB/scripts && python qai_convert_qairt.py --help 2>&1"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB && dir /b && python run.py"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB && dir /b | python filter.py"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB && dir /b; python run.py"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB && dir && del a.txt"));
    CHECK(!Idempotent("cd /d C:/Users/u/QMB && mkdir yolov8n 2>nul"));
    CHECK(!Idempotent("dir /b > out.txt"));
    CHECK(!Idempotent("git status"));
    CHECK(task_memo_scan::NormalizeExecCommandForCache("cd /d C:/A && dir b 2>nul") !=
          task_memo_scan::NormalizeExecCommandForCache("cd /d C:/B && dir b 2>nul"));

    CHECK(!Idempotent("cd /d C:/X & del /q a.txt && dir"));
    CHECK(!Idempotent("cd /d C:/X | python x.py && dir"));
    CHECK(!Idempotent("cd /d X; dir"));
    CHECK(!Idempotent("ls -la\npython x.py"));
    CHECK(!Idempotent("dir\r\ndel a.txt"));
    CHECK(!Idempotent("echo x>f"));
    CHECK(!Idempotent("type a>b"));
    CHECK(!Idempotent("dir >o.txt"));
    CHECK(!Idempotent("dir >> log.txt"));
    CHECK(!Idempotent("cat >f <<EOF"));
    CHECK(!Idempotent("findstr x *.md >r.txt"));
    CHECK(!Idempotent("dir 2>err.txt"));
    CHECK(!Idempotent("dir &> out.txt"));
    CHECK(!Idempotent("echo `touch f`"));
    CHECK(!Idempotent("echo $(python x.py)"));
    CHECK(!Idempotent("echo 'a\"b' && python z.py"));
    CHECK(!Idempotent("echo \"a\\\"b\" && python z"));
    CHECK(!Idempotent("echo \"abc && python x.py"));
    CHECK(!Idempotent("echo it's && python x.py"));
    CHECK(!Idempotent("grep 'a|b' dir"));
    CHECK(!Idempotent("python -c \"Path('f').write_text('x'); print(1)\""));
    CHECK(!Idempotent("python -c \"json.dump(o, open('f','w')); print(1)\""));
    CHECK(!Idempotent("python -c \"open('f','a').close(); print(1)\""));
    CHECK(!Idempotent("python -c \"import os; os.system('x'); print(1)\""));
    CHECK(!Idempotent("python x.py"));
    CHECK(!Idempotent("jira sprint list"));
    CHECK(!Idempotent("touch f && echo print(1)"));
    CHECK(!Idempotent("python -c \"print(1)\" && python x.py"));
    CHECK(!Idempotent("python -c \"sprint(1)\""));
    CHECK(!Idempotent("sh -c \"print(1)\""));

    CHECK(Idempotent("dir 2>nul"));
    CHECK(Idempotent("dir >nul"));
    CHECK(Idempotent("dir > nul"));
    CHECK(Idempotent("grep -rn 'pattern' dir"));
    CHECK(Idempotent("cd /d \"C:/Program Files/x\" && dir"));
    CHECK(Idempotent("python3 -c \"print(2)\""));
    CHECK(Idempotent("py -c \"print(2)\""));
    CHECK(Idempotent("echo hi 2>&1"));
    CHECK(Idempotent("type a.txt | findstr x"));
    CHECK(Idempotent("dir /b *.md && echo done"));
    CHECK(Idempotent("python -c \"print(1)\" && python -c \"print(2); print(3)\""));

    using task_memo_scan::json;
    const std::string guide = "model-opt/host-pipeline/model-guides/detection.md";
    const std::string other = "references/other.md";
    const std::string attempted = "C:/QMB/factory/chat_features/model-builder/model-opt/host-pipeline/model-guides/detection.md";
    const json no_failures = json::object();
    json pending = json::object();
    json failed = json::object();
    task_memo_scan::FoldRefs(pending, {{guide, "", "see the guide", false}, {other, "", "see other", false}}, json::object(),
                             failed, "SKILL.md", 3);
    const std::string before = task_memo_scan::RenderPendingRefs(pending, failed);
    CHECK(Has(before, "have not been opened yet") && Has(before, guide) && Has(before, other));
    CHECK(!Has(before, "last open attempt failed"));

    task_memo_scan::RecordFailedRead(failed, attempted, "file not found", 4);
    task_memo_scan::ClearReadRef(pending, attempted);
    const std::string after = task_memo_scan::RenderPendingRefs(pending, failed);
    const size_t unopened_at = after.find("have not been opened yet");
    const size_t other_at = after.find(other);
    const size_t failed_at = after.find("last open attempt failed");
    const size_t guide_at = after.find(guide);
    CHECK(unopened_at != std::string::npos && other_at != std::string::npos && failed_at != std::string::npos);
    CHECK(unopened_at < other_at && other_at < failed_at && failed_at < guide_at);
    CHECK(Has(after, attempted + " -> file not found"));
    CHECK(!Has(after.substr(0, failed_at), guide));

    task_memo_scan::FoldRefs(pending, {{guide, "", "see the guide again", false}}, json::object(), failed, "SKILL.md", 3);
    CHECK(pending.size() == 1 && !pending.contains(guide));
    CHECK(Has(task_memo_scan::RenderPendingRefs(pending, failed), attempted + " -> file not found"));

    task_memo_scan::FoldRefs(pending, {{"docs/a.md", "", "a", false}, {"docs/b.md", "", "b", false},
                                       {"docs/c.md", "", "c", false}, {"docs/d.md", "", "d", false}},
                             json::object(), failed, "SKILL.md", 3);
    CHECK(pending.size() == 3 && failed.size() == 1 && failed.contains(attempted));

    task_memo_scan::RecordFailedRead(failed, "C:/QMB/unrelated/missing.md", "file not found", 4);
    CHECK(failed.size() == 2 && pending.size() == 3);
    task_memo_scan::RecordFailedRead(failed, "C:/QMB/unrelated/missing.md", "permission denied", 4);
    CHECK(failed.size() == 2 && Has(failed.dump(), "permission denied") && !Has(failed.dump(), "file not found\"}"));
    for (int i = 0; i < 6; ++i)
        task_memo_scan::RecordFailedRead(failed, "C:/QMB/gone/" + std::to_string(i) + ".md", "file not found", 4);
    CHECK(failed.size() == 4 && !failed.contains(attempted) && failed.contains("C:/QMB/gone/5.md"));

    task_memo_scan::ClearFailedRead(failed, "gone/5.md");
    CHECK(failed.size() == 3 && !failed.contains("C:/QMB/gone/5.md"));
    CHECK(task_memo_scan::RenderPendingRefs(json::object(), json::object()).empty());
    CHECK(!Has(task_memo_scan::RenderPendingRefs(pending, no_failures), "last open attempt failed"));

    const std::string qmb = "C:/QMB/factory/chat_features/model-builder";
    const json raw_chain = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Run the full pipeline end to end"}},
        AssistantCall("r1", "read", json{{"path", qmb + "/SKILL.md"}}),
        ToolResult("r1", "# Skill\n\nRead references/core_workflow.md for the steps.\nAfter the model runs see model-opt/host-pipeline/model-guides/detection.md for tuning.\n"),
        AssistantCall("e1", "exec", json{{"command", "cd /d C:/QMB && dir samples/images 2>nul && echo --- && dir samples 2>nul"}}),
        ToolResult("e1", "tabletop.jpg\nyolov8n.json\n"),
        AssistantCall("r2", "read", json{{"path", qmb + "/model-opt/host-pipeline/model-guides/detection.md"}}),
        ToolResult("r2", "[tool_error] read: file not found: " + qmb + "/model-opt/host-pipeline/model-guides/detection.md"),
        json{{"role", "user"}, {"content", "continue"}}});
    const std::string chain_memo = MemoFor(raw_chain, 2, 7);
    std::printf("%s\n----\n", chain_memo.c_str());
    CHECK(Has(chain_memo, "Idempotent read-only commands already known"));
    CHECK(Has(chain_memo, "dir samples/images"));
    CHECK(Has(chain_memo, "last open attempt failed"));
    CHECK(Has(chain_memo, "references/core_workflow.md"));

    const std::string probe = "python -c \"import sys; sys.path.insert(0, r'C:/QMB/scripts'); from _host_arch import detect_host_os; print('HOST_OS =', detect_host_os())\"";
    const json raw_python = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Detect the host os"}},
        AssistantCall("p1", "exec", json{{"command", probe}}),
        ToolResult("p1", "HOST_OS = windows-arm64\n"),
        json{{"role", "user"}, {"content", "continue"}}});
    const std::string python_memo = MemoFor(raw_python, 2, 3);
    std::printf("%s\n----\n", python_memo.c_str());
    CHECK(Has(python_memo, "Idempotent read-only commands already known"));
    CHECK(Has(python_memo, "print('HOST_OS =', detect_host_os())"));

    const std::string search_a = "cd /d C:/QMB/references && findstr /s /i /n \"yolov8\" inference.md";
    const std::string search_b = "cd /d C:/QMB/references && findstr /s /i /n \"resnet\" inference.md";
    const json raw_search = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Find the model notes"}},
        AssistantCall("s1", "exec", json{{"command", search_a}}),
        ToolResult("s1", "12:yolov8 notes\n"),
        AssistantCall("s2", "exec", json{{"command", search_b}}),
        ToolResult("s2", "(no matches)\n"),
        json{{"role", "user"}, {"content", "continue"}}});
    const std::string search_memo = MemoFor(raw_search, 2, 5);
    std::printf("%s\n----\n", search_memo.c_str());
    CHECK(Has(search_memo, "findstr /s /i /n \"yolov8\" inference.md -> 12:yolov8 notes"));
    CHECK(Has(search_memo, "findstr /s /i /n \"resnet\" inference.md -> (no matches)"));

    const std::string listing = "cd /d C:/WoS_AI/sessions/01M9 && dir /s /b 2>nul";
    const json write_args = json{{"path", "C:/WoS_AI/sessions/01M9/export.py"}, {"content", "import os\nprint(os.getcwd())\n"}};
    const json raw_stale = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Export the model"}},
        AssistantCall("l1", "exec", json{{"command", listing}}),
        ToolResult("l1", "(empty)\n"),
        AssistantCall("w1", "write", write_args),
        ToolResult("w1", "wrote 2 lines"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(!Has(MemoFor(raw_stale, 2, 5), "Idempotent read-only commands already known"));

    const json raw_fresh = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Export the model"}},
        AssistantCall("w2", "write", write_args),
        ToolResult("w2", "wrote 2 lines"),
        AssistantCall("l2", "exec", json{{"command", listing}}),
        ToolResult("l2", "export.py\n"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(Has(MemoFor(raw_fresh, 2, 5), "Idempotent read-only commands already known"));

    for (const char *tool : {"bash", "shell", "run_command", "apply_patch"}) {
        const json raw_alias = json::array({
            json{{"role", "system"}, {"content", "sys"}},
            json{{"role", "user"}, {"content", "Export the model"}},
            AssistantCall("a1", "exec", json{{"command", listing}}),
            ToolResult("a1", "(empty)\n"),
            AssistantCall("a2", tool, json{{"command", "touch export.py"}}),
            ToolResult("a2", "ok"),
            json{{"role", "user"}, {"content", "continue"}}});
        CHECK(!Has(MemoFor(raw_alias, 2, 5), "Idempotent read-only commands already known"));
    }

    const json raw_failed_chain = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Open the notes"}},
        AssistantCall("f1", "read", json{{"path", "C:/QMB/guides/notes.md"}}),
        ToolResult("f1", "[tool_error] read: file not found: C:/QMB/guides/notes.md"),
        AssistantCall("f2", "read", json{{"path", "C:/QMB/refs/notes.md"}}),
        ToolResult("f2", "# Notes\nbody\n"),
        AssistantCall("f3", "read", json{{"path", "C:/QMB/guides/notes.md"}}),
        ToolResult("f3", "[tool_error] read: file not found: C:/QMB/guides/notes.md"),
        json{{"role", "user"}, {"content", "continue"}}});
    const std::string failed_memo = MemoFor(raw_failed_chain, 2, 7);
    std::printf("%s\n----\n", failed_memo.c_str());
    CHECK(Has(failed_memo, "last open attempt failed") && Has(failed_memo, "C:/QMB/guides/notes.md -> [tool_error] read: file not found"));
    CHECK(!Has(failed_memo, "- C:/QMB/refs/notes.md -> [tool_error]"));

    const json raw_recovered = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Open the notes"}},
        AssistantCall("g1", "read", json{{"path", "C:/QMB/guides/notes.md"}}),
        ToolResult("g1", "[tool_error] read: file not found: C:/QMB/guides/notes.md"),
        AssistantCall("g2", "read", json{{"path", "C:/QMB/guides/notes.md"}}),
        ToolResult("g2", "# Notes\nbody\n"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(!Has(MemoFor(raw_recovered, 2, 5), "last open attempt failed"));
    for (const char *tool : {"read_file", "ReadFile", "list_directory", "web_fetch", "grep_search", "get_file_info",
                             "read_terminal_output", "fs.search", "listDir"}) {
        const json raw_reader = json::array({
            json{{"role", "system"}, {"content", "sys"}},
            json{{"role", "user"}, {"content", "Export the model"}},
            AssistantCall("b1", "exec", json{{"command", listing}}),
            ToolResult("b1", "export.py\n"),
            AssistantCall("b2", tool, json{{"path", "C:/WoS_AI/sessions/01M9/export.py"}}),
            ToolResult("b2", "ok\n"),
            json{{"role", "user"}, {"content", "continue"}}});
        CHECK(Has(MemoFor(raw_reader, 2, 5), "Idempotent read-only commands already known"));
    }

    for (const char *tool : {"writeFile", "applyEdit", "git_commit", "calculator", "RunScript", "mcp__fs__move_file"}) {
        const json raw_changer = json::array({
            json{{"role", "system"}, {"content", "sys"}},
            json{{"role", "user"}, {"content", "Export the model"}},
            AssistantCall("c1", "exec", json{{"command", listing}}),
            ToolResult("c1", "(empty)\n"),
            AssistantCall("c2", tool, json{{"path", "C:/WoS_AI/sessions/01M9/export.py"}}),
            ToolResult("c2", "ok\n"),
            json{{"role", "user"}, {"content", "continue"}}});
        CHECK(!Has(MemoFor(raw_changer, 2, 5), "Idempotent read-only commands already known"));
    }

    const json raw_failed_change = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Export the model"}},
        AssistantCall("d1", "exec", json{{"command", listing}}),
        ToolResult("d1", "(empty)\n"),
        AssistantCall("d2", "bash", json{{"command", "python export.py"}}),
        ToolResult("d2", "[tool_error] bash: command timed out"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(!Has(MemoFor(raw_failed_change, 2, 5), "Idempotent read-only commands already known"));

    const json raw_failed_probe = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Export the model"}},
        AssistantCall("h1", "exec", json{{"command", listing}}),
        ToolResult("h1", "export.py\n"),
        AssistantCall("h2", "exec", json{{"command", "dir C:/missing"}}),
        ToolResult("h2", "File Not Found\n[exit code: 1]"),
        json{{"role", "user"}, {"content", "continue"}}});
    const std::string probe_memo = MemoFor(raw_failed_probe, 2, 5);
    CHECK(Has(probe_memo, "dir /s /b -> export.py") && !Has(probe_memo, "- dir C:/missing ->"));

    const json raw_text_error = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Open the guide"}},
        AssistantCall("t1", "read", json{{"path", "C:/QMB/guides/handling.md"}}),
        ToolResult("t1", "Error: handling guide\nPermission denied: see section 2\nbody\n"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(!Has(MemoFor(raw_text_error, 2, 3), "last open attempt failed"));

    const json raw_created_later = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Write the notes"}},
        AssistantCall("k1", "read", json{{"path", "C:/QMB/out/notes.md"}}),
        ToolResult("k1", "[tool_error] read: file not found: C:/QMB/out/notes.md"),
        AssistantCall("k2", "write", json{{"path", "C:/QMB/out/notes.md"}, {"content", "hello"}}),
        ToolResult("k2", "wrote 1 line"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(!Has(MemoFor(raw_created_later, 2, 5), "last open attempt failed"));

    const json raw_still_failed = json::array({
        json{{"role", "system"}, {"content", "sys"}},
        json{{"role", "user"}, {"content", "Write the notes"}},
        AssistantCall("m1", "read", json{{"path", "C:/QMB/out/notes.md"}}),
        ToolResult("m1", "[tool_error] read: file not found: C:/QMB/out/notes.md"),
        AssistantCall("m2", "write", json{{"path", "C:/QMB/out/notes.md"}, {"content", "hello"}}),
        ToolResult("m2", "[tool_error] write: permission denied"),
        json{{"role", "user"}, {"content", "continue"}}});
    CHECK(Has(MemoFor(raw_still_failed, 2, 5), "last open attempt failed"));

    std::printf("%s (%d/%d)\n", g_fail == 0 ? "ALL PASS" : "FAILED", g_total - g_fail, g_total);
    return g_fail == 0 ? 0 : 1;
}
