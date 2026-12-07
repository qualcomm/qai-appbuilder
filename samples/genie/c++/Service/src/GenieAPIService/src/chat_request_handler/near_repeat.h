//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef NEAR_REPEAT_H
#define NEAR_REPEAT_H

#include "task_memo_builder.h"
#include <utils.h>
#include <nlohmann/json.hpp>
#include <algorithm>
#include <map>
#include <set>
#include <string>
#include <vector>

namespace near_repeat
{
using Messages = nlohmann::ordered_json;
using Plain = nlohmann::json;

struct Call
{
    std::string text;
    std::string name;
    std::string args;
    std::string id;
    size_t index = 0;
};

inline std::string StringField(const Messages &object, const char *key)
{
    if (!object.is_object())
        return std::string();
    const auto it = object.find(key);
    return (it != object.end() && it->is_string()) ? it->get<std::string>() : std::string();
}

inline Plain StripNumbers(const Plain &node, const std::string &path, std::map<std::string, double> &numbers)
{
    if (node.is_object())
    {
        Plain out = Plain::object();
        for (auto it = node.begin(); it != node.end(); ++it)
        {
            const std::string child = path + "/" + it.key();
            if (it.value().is_number())
                numbers[child] = it.value().get<double>();
            else
                out[it.key()] = StripNumbers(it.value(), child, numbers);
        }
        return out;
    }
    if (node.is_array())
    {
        Plain out = Plain::array();
        size_t index = 0;
        for (const auto &element : node)
        {
            const std::string child = path + "[" + std::to_string(index++) + "]";
            if (element.is_number())
                numbers[child] = element.get<double>();
            else
                out.push_back(StripNumbers(element, child, numbers));
        }
        return out;
    }
    return node;
}

inline bool FindToolResult(const Messages &messages, const Call &call, std::string &content)
{
    for (size_t j = call.index + 1; j < messages.size(); ++j)
    {
        const Messages &m = messages[j];
        if (!m.is_object())
            continue;
        const std::string role = StringField(m, "role");
        if (role == "assistant" || role == "user")
            return false;
        if (role != "tool")
            continue;
        const std::string result_id = StringField(m, "tool_call_id");
        if (!call.id.empty() && !result_id.empty() && result_id != call.id)
            continue;
        content = get_json_value<std::string>(m, "content", "");
        return true;
    }
    return false;
}

inline bool IsProgressingSequence(const Messages &messages, const std::vector<Call> &calls)
{
    if (calls.size() < 2)
        return false;
    std::string skeleton;
    std::vector<std::map<std::string, double>> numbers(calls.size());
    std::set<std::string> paths;
    for (size_t i = 0; i < calls.size(); ++i)
    {
        if (calls[i].name != calls[0].name)
            return false;
        const Plain parsed = Plain::parse(calls[i].args, nullptr, false);
        if (parsed.is_discarded())
            return false;
        const std::string shape = StripNumbers(parsed, "", numbers[i]).dump();
        if (i == 0)
            skeleton = shape;
        else if (shape != skeleton)
            return false;
        for (const auto &entry : numbers[i])
            paths.insert(entry.first);
    }
    bool advancing = false;
    for (const std::string &path : paths)
    {
        std::vector<double> series;
        for (const auto &call_numbers : numbers)
        {
            const auto it = call_numbers.find(path);
            if (it != call_numbers.end())
                series.push_back(it->second);
        }
        if (series.size() < 2 || series.size() * 2 <= calls.size())
            continue;
        bool all_up = true;
        bool all_down = true;
        for (size_t i = 1; i < series.size(); ++i)
        {
            if (!(series[i] > series[i - 1]))
                all_up = false;
            if (!(series[i] < series[i - 1]))
                all_down = false;
        }
        advancing = advancing || all_up || all_down;
    }
    if (!advancing)
        return false;
    std::set<std::string> seen;
    for (const Call &call : calls)
    {
        std::string content;
        if (!FindToolResult(messages, call, content))
            return false;
        if (content.find_first_not_of(" \t\r\n") == std::string::npos)
            return false;
        if (TaskMemoBuilder::LooksLikeToolFailure(content))
            return false;
        if (!seen.insert(content).second)
            return false;
    }
    return true;
}

inline std::string Template(const Messages &messages, int window, bool *progressing = nullptr)
{
    if (progressing)
        *progressing = false;
    if (window < 2)
        return "";
    std::vector<Call> calls;
    for (size_t i = messages.size(); i-- > 0 && (int) calls.size() < window;)
    {
        const Messages &m = messages[i];
        if (!m.is_object())
            continue;
        const std::string role = StringField(m, "role");
        if (role == "user")
            break;
        if (role != "assistant" || !m.contains("tool_calls") || !m["tool_calls"].is_array() || m["tool_calls"].empty())
            continue;
        const Messages &first = m["tool_calls"][0];
        const auto fn_it = first.find("function");
        const Messages fn = (fn_it != first.end() && fn_it->is_object()) ? *fn_it : Messages::object();
        const auto args_it = fn.find("arguments");
        const std::string args =
            args_it == fn.end() ? Messages().dump() : (args_it->is_string() ? args_it->get<std::string>() : args_it->dump());
        Call call;
        call.name = StringField(fn, "name");
        call.args = args;
        call.text = call.name + "\x1f" + args;
        call.id = StringField(first, "id");
        call.index = i;
        calls.push_back(std::move(call));
    }
    if ((int) calls.size() < window)
        return "";
    size_t lcp = calls[0].text.size();
    bool all_same = true;
    for (size_t k = 1; k < calls.size(); ++k)
    {
        size_t n = 0;
        while (n < lcp && n < calls[k].text.size() && calls[k].text[n] == calls[0].text[n])
            ++n;
        lcp = n;
        all_same = all_same && calls[k].text == calls[0].text;
    }
    size_t shortest = calls[0].text.size();
    for (const auto &c : calls)
        shortest = std::min(shortest, c.text.size());
    if (all_same || lcp < 24 || lcp * 10 < shortest * 6)
        return "";
    if (IsProgressingSequence(messages, calls))
    {
        if (progressing)
            *progressing = true;
        return "";
    }
    return calls[0].text.substr(0, std::min<size_t>(lcp, 160));
}
}

#endif
