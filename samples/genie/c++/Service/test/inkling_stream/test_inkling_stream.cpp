//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "inkling_stream.h"

#include <iostream>
#include <string>
#include <vector>

namespace
{
int g_total = 0;
int g_failures = 0;

void Check(bool ok, const std::string &name, const std::string &detail = "")
{
    ++g_total;
    if (!ok) ++g_failures;
    std::cout << (ok ? "PASS " : "FAIL ") << name << "\n";
    if (!ok && !detail.empty()) std::cout << "  " << detail << "\n";
}

std::string RunChunked(const std::string &input, size_t step, bool flush)
{
    InklingStreamNormalizer normalizer;
    std::string out;
    if (step == 0)
    {
        out += normalizer.Feed(input);
    }
    else
    {
        for (size_t i = 0; i < input.size(); i += step)
        {
            out += normalizer.Feed(input.substr(i, step));
        }
    }
    if (flush) out += normalizer.Flush();
    return out;
}

void CheckAllSplits(const std::string &name, const std::string &input, const std::string &expected, bool flush = true)
{
    for (size_t step : {size_t(0), size_t(1), size_t(2), size_t(3), size_t(7), size_t(16)})
    {
        const std::string actual = RunChunked(input, step, flush);
        Check(actual == expected, name + " step=" + std::to_string(step),
              "expected:\n" + expected + "\nactual:\n" + actual);
    }
}
}

int main()
{
    const std::string real =
        "<|content_thinking|>The user wants to download the original inception_v3 model.\n\n"
        "Let me first read the model-builder skill since this matches its description.<|end_message|>"
        "<|message_model|><|content_invoke_tool_json|>"
        "{\"name\":\"read\",\"args\":{\"path\":\"C:\\\\Users\\\\HCKTest\\\\SKILL.md\"}}"
        "<|end_message|><|content_model_end_sampling|>";
    const std::string real_expected =
        "<think>\nThe user wants to download the original inception_v3 model.\n\n"
        "Let me first read the model-builder skill since this matches its description.</think>\n\n"
        "<tool_call>\n"
        "{\"name\":\"read\",\"arguments\":{\"path\":\"C:\\\\Users\\\\HCKTest\\\\SKILL.md\"}}"
        "\n</tool_call>";
    CheckAllSplits("real run: thinking then tool call", real, real_expected);

    CheckAllSplits("text answer after thinking",
                   "<|content_thinking|>hmm<|end_message|><|message_model|><|content_text|>Done.<|end_message|>"
                   "<|content_model_end_sampling|>",
                   "<think>\nhmm</think>\n\nDone.");

    CheckAllSplits("text only", "<|content_text|>Hello<|end_message|><|content_model_end_sampling|>", "Hello");

    CheckAllSplits("tool name only in header",
                   "<|message_model|>read<|content_invoke_tool_json|>{\"args\":{\"a\":1}}<|end_message|>",
                   "<tool_call>\n{\"name\":\"read\",\"arguments\":{\"a\":1}}\n</tool_call>");

    CheckAllSplits("arguments key kept and no args gives empty object",
                   "<|content_invoke_tool_json|>{\"name\":\"a\",\"arguments\":{\"x\":2}}<|end_message|>"
                   "<|content_invoke_tool_json|>{\"name\":\"b\"}<|end_message|>",
                   "<tool_call>\n{\"name\":\"a\",\"arguments\":{\"x\":2}}\n</tool_call>"
                   "<tool_call>\n{\"name\":\"b\",\"arguments\":{}}\n</tool_call>");

    CheckAllSplits("two tool calls in separate messages",
                   "<|message_model|><|content_invoke_tool_json|>{\"name\":\"a\",\"args\":{}}<|end_message|>"
                   "<|message_model|><|content_invoke_tool_json|>{\"name\":\"b\",\"args\":{\"k\":\"v\"}}<|end_message|>",
                   "<tool_call>\n{\"name\":\"a\",\"arguments\":{}}\n</tool_call>"
                   "<tool_call>\n{\"name\":\"b\",\"arguments\":{\"k\":\"v\"}}\n</tool_call>");

    CheckAllSplits("qwen style tool call passes through",
                   "plain <tool_call>\n{\"name\":\"x\",\"arguments\":{}}\n</tool_call>",
                   "plain <tool_call>\n{\"name\":\"x\",\"arguments\":{}}\n</tool_call>");

    CheckAllSplits("non marker angle text is literal",
                   "a <|foo|> b < c <b>d</b> <| e", "a <|foo|> b < c <b>d</b> <| e");

    CheckAllSplits("non ascii arguments are kept",
                   "<|content_invoke_tool_json|>{\"name\":\"w\",\"args\":{\"t\":\"\xE4\xBD\xA0\xE5\xA5\xBD\"}}<|end_message|>",
                   "<tool_call>\n{\"name\":\"w\",\"arguments\":{\"t\":\"\xE4\xBD\xA0\xE5\xA5\xBD\"}}\n</tool_call>");

    CheckAllSplits("unparsable json is wrapped raw",
                   "<|content_invoke_tool_json|>{\"name\":\"x\",\"args\":{<|end_message|>",
                   "<tool_call>\n{\"name\":\"x\",\"args\":{\n</tool_call>");

    CheckAllSplits("truncated tool call is flushed open",
                   "<|content_invoke_tool_json|>{\"name\":\"x\",\"args\":{\"a\":",
                   "<tool_call>\n{\"name\":\"x\",\"args\":{\"a\":");

    CheckAllSplits("unterminated thinking stays open",
                   "<|content_thinking|>still thinking", "<think>\nstill thinking");

    CheckAllSplits("trailing partial marker flushed literally", "abc<|end_mess", "abc<|end_mess");

    CheckAllSplits("header text without content marker is kept",
                   "<|message_model|>hello<|end_message|>", "hello");

    {
        InklingStreamNormalizer normalizer;
        std::string out = normalizer.Feed("<|content_thinking|>abc");
        normalizer.Reset();
        out = normalizer.Feed("<|content_text|>x<|end_message|>");
        Check(out == "x", "reset drops state", out);
    }

    {
        InklingStreamNormalizer normalizer;
        std::string out = normalizer.Feed("<|content_invoke_tool_json|>{\"name\":\"x\",\"args\":{\"a\":\"\xFF\"}}<|end_message|>");
        Check(out.find("<tool_call>") == 0 && out.find("</tool_call>") != std::string::npos,
              "invalid utf8 does not throw", out);
    }

    std::cout << "\n" << (g_total - g_failures) << "/" << g_total << " passed\n";
    return g_failures == 0 ? 0 : 1;
}
