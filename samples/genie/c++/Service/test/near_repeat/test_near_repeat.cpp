//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include <cstdio>
#include <string>
#include <utility>
#include <vector>

#include "task_memo_builder.h"
#include "near_repeat.h"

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

struct Outcome {
    std::string tpl;
    bool progressing = true;
};

using Step = std::pair<json, std::string>;

static Outcome Run(const json &messages, int window = 5)
{
    Outcome o;
    o.tpl = near_repeat::Template(messages, window, &o.progressing);
    return o;
}

static bool Exempt(const Outcome &o) { return o.tpl.empty() && o.progressing; }
static bool Fires(const Outcome &o) { return !o.tpl.empty() && !o.progressing; }
static bool Quiet(const Outcome &o) { return o.tpl.empty() && !o.progressing; }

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

static json Conversation(const std::vector<Step> &steps, const std::string &name = "read")
{
    json messages = json::array();
    messages.push_back(json{{"role", "user"}, {"content", "go"}});
    int n = 0;
    for (const auto &s : steps) {
        const std::string id = "c" + std::to_string(++n);
        messages.push_back(AssistantCall(id, name, s.first));
        messages.push_back(ToolResult(id, s.second));
    }
    return messages;
}

static const char *kSkillPath = "C:\\Users\\u\\QMB\\factory\\model-builder\\SKILL.md";

static json PageArgs(int offset, int limit = 40)
{
    return json{{"path", kSkillPath}, {"offset", offset}, {"limit", limit}};
}

static std::string Body(int n) { return "page " + std::to_string(n) + " body text line"; }

static std::vector<Step> Pages(const std::vector<int> &offsets)
{
    std::vector<Step> steps;
    int i = 0;
    for (int offset : offsets)
        steps.push_back({PageArgs(offset, 199 - offset), Body(++i)});
    return steps;
}

int main()
{
    const std::vector<int> ascending = {23, 44, 69, 98, 128};

    {
        const Outcome o = Run(Conversation(Pages(ascending)));
        CHECK(Exempt(o));
    }
    {
        const Outcome o = Run(Conversation(Pages({23, 44, 69, 98, 128, 150, 177})));
        CHECK(Exempt(o));
    }
    {
        const Outcome o = Run(Conversation(Pages(ascending)), 3);
        CHECK(Exempt(o));
    }
    {
        const Outcome o = Run(Conversation(Pages({10, 20, 10, 20, 10})));
        CHECK(Fires(o));
        CHECK(o.tpl.rfind("read", 0) == 0);
        CHECK(o.tpl.size() <= 160);
    }
    {
        std::vector<Step> steps = Pages(ascending);
        for (auto &s : steps)
            s.second = "same page";
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps = Pages(ascending);
        steps[2].second = "[tool_error] read: offset beyond end of file";
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps = Pages(ascending);
        steps[4].second = "  \n";
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps = Pages(ascending);
        steps[0].second = "";
        CHECK(Fires(Run(Conversation(steps))));
    }
    CHECK(Fires(Run(Conversation(Pages({23, 44, 44, 69, 98})))));
    CHECK(Fires(Run(Conversation(Pages({10, 10, 10, 20, 20})))));
    {
        std::vector<Step> steps = Pages(ascending);
        steps[4].first = PageArgs(128, 20);
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int offset : ascending)
            steps.push_back({PageArgs(offset), Body(++i)});
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int t : {50, 40, 30, 20, 10})
            steps.push_back({json{{"command", "python run_pipeline.py --model yolov8n --device npu"}, {"timeout", t}},
                             "progress " + std::to_string(++i) + " done"});
        CHECK(Exempt(Run(Conversation(steps, "exec"))));
    }
    {
        std::vector<Step> steps = Pages(ascending);
        steps[1].first = PageArgs(44, 80);
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int offset : {10, 20, 10, 20, 10})
            steps.push_back({PageArgs(offset), Body(++i)});
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (const auto &window : std::vector<std::pair<int, int>>{{80, 120}, {121, 120}, {179, 120}, {227, 130}, {264, 92}})
            steps.push_back({PageArgs(window.first, window.second), Body(++i)});
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int s : {10, 30, 50, 70, 90})
            steps.push_back({json{{"path", kSkillPath}, {"range", json{{"start", s}, {"end", s + 20}}}}, Body(++i)});
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int s : {10, 30, 50, 70, 90})
            steps.push_back({json{{"path", kSkillPath}, {"lines", json::array({s, s + 20})}}, Body(++i)});
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        const char *other = "C:\\Users\\u\\QMB\\factory\\model-builder\\references\\core_workflow.md";
        std::vector<Step> steps;
        steps.push_back({PageArgs(69, 130), Body(1)});
        steps.push_back({PageArgs(98, 101), Body(2)});
        steps.push_back({PageArgs(128, 71), Body(3)});
        steps.push_back({json{{"path", other}}, Body(4)});
        steps.push_back({json{{"path", other}, {"offset", 48}, {"limit", 120}}, Body(5)});
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        for (int i = 0; i < 3; ++i)
            steps.push_back({json{{"path", kSkillPath}}, Body(i)});
        steps.push_back({json{{"path", kSkillPath}, {"offset", 10}}, Body(3)});
        steps.push_back({json{{"path", kSkillPath}, {"offset", 20}}, Body(4)});
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        const std::string long_name = "mcp__filesystem_server__read_text_file_with_line_ranges_v1";
        std::vector<Step> steps;
        int i = 0;
        for (int offset : ascending)
            steps.push_back({json{{"offset", offset}}, Body(++i)});
        json messages = Conversation(steps, long_name);
        CHECK(Exempt(Run(messages)));
        messages[9]["tool_calls"][0]["function"]["name"] = long_name + "2";
        CHECK(Fires(Run(messages)));
    }
    {
        std::vector<Step> steps = Pages(ascending);
        steps[4].first["path"] = "C:\\Users\\u\\QMB\\factory\\model-builder\\SKILL.mx";
        CHECK(Fires(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        for (int n : {10, 20, 30, 40, 50})
            steps.push_back({json{{"command", "cd /d C:\\Users\\u\\QMB\\factory && head -" + std::to_string(n) + " SKILL.md"}},
                             Body(n)});
        CHECK(Fires(Run(Conversation(steps, "exec"))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int t : {10, 20, 30, 40, 50})
            steps.push_back({json{{"command", "python run_pipeline.py --model yolov8n --device npu"}, {"timeout", t}},
                             "output " + std::to_string(++i) + "\n[exit code: 1]"});
        CHECK(Fires(Run(Conversation(steps, "exec"))));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (int t : {10, 20, 30, 40, 50})
            steps.push_back({json{{"command", "python run_pipeline.py --model yolov8n --device npu"}, {"timeout", t}},
                             "progress " + std::to_string(++i) + " done"});
        CHECK(Exempt(Run(Conversation(steps, "exec"))));
    }
    {
        json messages = json::array();
        messages.push_back(json{{"role", "user"}, {"content", "go"}});
        for (int i = 1; i <= 5; ++i) {
            const std::string id = "c" + std::to_string(i);
            messages.push_back(json{{"role", "assistant"},
                                    {"content", ""},
                                    {"tool_calls", json::array({json{{"id", id},
                                                                     {"type", "function"},
                                                                     {"function", json{{"name", "exec"},
                                                                                       {"arguments", "run the thing please now " + std::to_string(i)}}}}})}});
            messages.push_back(ToolResult(id, Body(i)));
        }
        CHECK(Fires(Run(messages)));
    }
    {
        json messages = json::array();
        messages.push_back(json{{"role", "user"}, {"content", "go"}});
        int i = 0;
        for (int offset : ascending) {
            ++i;
            const std::string id = "c" + std::to_string(i);
            messages.push_back(json{{"role", "assistant"},
                                    {"content", ""},
                                    {"tool_calls", json::array({json{{"id", id},
                                                                     {"type", "function"},
                                                                     {"function", json{{"name", "read"}, {"arguments", PageArgs(offset)}}}}})}});
            messages.push_back(ToolResult(id, Body(i)));
        }
        CHECK(Exempt(Run(messages)));
    }
    {
        std::vector<Step> steps;
        int i = 0;
        for (double page : {1.5, 2.5, 3.5, 4.5, 5.5})
            steps.push_back({json{{"path", kSkillPath}, {"page", page}}, Body(++i)});
        CHECK(Exempt(Run(Conversation(steps))));
    }
    {
        json messages = Conversation(Pages(ascending));
        for (size_t i = 0; i < messages.size(); ++i) {
            if (messages[i].value("role", "") == "tool") {
                const std::string text = messages[i]["content"].get<std::string>();
                messages[i]["content"] = json::array({json{{"type", "text"}, {"text", text}}});
            }
        }
        CHECK(Exempt(Run(messages)));
    }
    {
        json messages = Conversation(Pages(ascending));
        messages[6]["tool_call_id"] = "zz";
        CHECK(Fires(Run(messages)));
    }
    {
        json messages = Conversation(Pages({23, 44, 69, 98, 128, 150}));
        messages.insert(messages.begin() + 5, json{{"role", "user"}, {"content", "next"}});
        CHECK(Quiet(Run(messages)));
    }
    CHECK(Quiet(Run(Conversation(Pages({23, 44, 69, 98})))));
    {
        std::vector<Step> steps;
        for (int i = 0; i < 5; ++i)
            steps.push_back({PageArgs(23), "same page"});
        CHECK(Quiet(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        for (int i = 1; i <= 5; ++i)
            steps.push_back({json{{"p", i}}, "same page"});
        CHECK(Quiet(Run(Conversation(steps))));
    }
    {
        std::vector<Step> steps;
        for (int i = 0; i < 5; ++i) {
            std::string tail(80, 'a');
            tail[0] = static_cast<char>('a' + i);
            tail[1] = static_cast<char>('k' + i);
            steps.push_back({json{{"command", "cd /d C:\\Work\\project && " + tail}}, "same page"});
        }
        CHECK(Quiet(Run(Conversation(steps, "exec"))));
    }
    {
        std::vector<Step> steps;
        for (int i = 1; i <= 5; ++i)
            steps.push_back({json{{"command", "curl -o yolov8n.onnx https://example.com/models/yolov8n.onnx?v=" + std::to_string(i)}},
                             "[tool_error] exec: download failed " + std::to_string(i)});
        const Outcome o = Run(Conversation(steps, "exec"));
        CHECK(Fires(o));
        CHECK(o.tpl.rfind("exec", 0) == 0);
    }
    CHECK(Quiet(Run(Conversation(Pages(ascending)), 1)));
    CHECK(Quiet(Run(Conversation(Pages(ascending)), 0)));
    {
        std::vector<Step> steps;
        steps.push_back({json{{"path", kSkillPath}}, Body(0)});
        for (int i = 1; i <= 4; ++i)
            steps.push_back({PageArgs(23 * i), Body(i)});
        CHECK(Exempt(Run(Conversation(steps))));
    }

    std::printf("near_repeat: %d checks, %d failed\n", g_total, g_fail);
    return g_fail == 0 ? 0 : 1;
}
