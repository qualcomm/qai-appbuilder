//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "intent_recovery.h"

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

void Positive(const std::string &name, const std::string &reply)
{
    Check(IntentRecovery::LooksLikeUnfulfilledIntent(reply), "positive: " + name, reply);
}

void Negative(const std::string &name, const std::string &reply)
{
    Check(!IntentRecovery::LooksLikeUnfulfilledIntent(reply), "negative: " + name, reply);
}

std::string Repeat(const std::string &unit, size_t times)
{
    std::string text;
    for (size_t i = 0; i < times; ++i) text += unit;
    return text;
}

void TestRealSamples()
{
    Positive("log4 request 85 verbatim",
             "The bundled test image exists at the project root: "
             "`C:\\Users\\HCKTest\\Desktop\\ok\\QAIModelBuilder-main\\QAIModelBuilder-main\\samples\\images\\`. "
             "Let me inspect it and the model's I/O.");
    Positive("log4 request 85 last sentence only", "Let me inspect it and the model's I/O.");
    Positive("log4 reasoning note sentence", "Let me search for that exact path.");
    Positive("surrounding whitespace", "\n  Let me inspect it.  \n");
}

void TestPositiveForms()
{
    Positive("I'll", "I'll check the directory listing now.");
    Positive("I will", "I will run the conversion script.");
    Positive("I'm going to", "I'm going to run the conversion.");
    Positive("I am going to", "I am going to download the model first.");
    Positive("Let's", "Let's run the converter with the default options.");
    Positive("Now I need to", "Now I need to run the converter.");
    Positive("Next, I will", "Next, I will write the script.");
    Positive("Now, let me", "Now, let me look at the output.");
    Positive("Okay, now I'll (two connectors)", "Okay, now I'll run it.");
    Positive("Next I will (no comma)", "Next I will run it.");
    Positive("Then", "Then I'll run it.");
    Positive("First,", "First, I'll run it.");
    Positive("OK,", "OK, I'll run it.");
    Positive("Okay", "Okay I'll run it.");
    Positive("Alright,", "Alright, I'll run it.");
    Positive("So", "So I'll run it.");
    Positive("Great,", "Great, I'll run it.");
    Positive("Good,", "Good, I'll run it.");
    Positive("Perfect,", "Perfect, I'll run it.");
    Positive("Now I should", "Now I should run it.");
    Positive("Now I have to", "Now I have to run it.");
    Positive("Now I must", "Now I must run it.");
    Positive("colon ending", "Next, I will write the script:");
    Positive("three dots ending", "Now, let me look at the output...");
    Positive("unicode ellipsis ending", "Let me check\xE2\x80\xA6");
    Positive("curly apostrophe", "I\xE2\x80\x99ll run it now.");
    Positive("left single quote as apostrophe", "Let\xE2\x80\x98s run it now.");
    Positive("upper case", "LET ME CHECK THAT.");
    Positive("double space and tab", "Let  me\tinspect it.");
    Positive("earlier sentence then announce", "Great. The file exists. Now I'll run it.");
    Positive("two lines", "The file exists.\n\nLet me read it.");
    Positive("newline only boundary", "The file exists\n\nLet me read it.");
    Positive("three lines", "a.\nb.\nLet me inspect it.");
    Positive("quote prefix", "> Let me inspect it.");
    Positive("unterminated emphasis prefix", "**Let me inspect it.");
    Positive("heading prefix", "# Let me inspect it.");
    Positive("underscore prefix", "_Let me inspect it.");
}

void TestLengthBoundary()
{
    const std::string tail = ". Let me inspect it.";
    const std::string at_limit = std::string(IntentRecovery::kMaxReplyChars - tail.size(), 'a') + tail;
    const std::string over_limit = std::string(IntentRecovery::kMaxReplyChars - tail.size() + 1, 'a') + tail;
    Check(at_limit.size() == 400, "fixture is exactly 400 characters", std::to_string(at_limit.size()));
    Positive("exactly 400 characters", at_limit);
    Negative("401 characters", over_limit);

    const std::string cjk = Repeat("\xE4\xB8\xAD", 150);
    Check(cjk.size() == 450, "cjk fixture is 450 bytes", std::to_string(cjk.size()));
    Positive("450 bytes but 170 code points", cjk + ". Let me inspect it.");

    std::string long_summary = "The conversion finished and the report was written. ";
    while (long_summary.size() < 450) long_summary += "The Top-1 class was daisy with a score of 0.71. ";
    Negative("long summary ending in an announce", long_summary + "Let me inspect it.");
}

void TestNegatives()
{
    Negative("empty", "");
    Negative("whitespace only", " \n\t ");
    Negative("lone period", ".");
    Negative("lone colon", ":");
    Negative("question mark", "Let me inspect it. What file should I use?");
    Negative("question mark in the middle", "Which file? Let me inspect it.");
    Negative("question mark inside the announcing sentence", "Let me check it, or should I use another file? I'll decide.");
    Negative("fullwidth question mark", "Let me check\xEF\xBC\x9F");
    Negative("fullwidth question mark inside the announcing sentence", "Let me check it\xEF\xBC\x9F I'll decide.");
    Negative("code block", "Let me run this.\n```\nls\n```\nLet me inspect it.");
    Negative("code fence line before announce", "Let me run this.\n```\nLet me inspect it.");
    Negative("inline code fence before announce", "```ls```\nLet me inspect it.");
    Negative("let me know ending", "Thanks! Let me know if you need anything else.");
    Negative("let me know only", "Let me know if the result looks right.");
    Negative("let me know after announce", "Let me inspect it.\n\nLet me know if it works.");
    Negative("feel free", "Let me do that, and feel free to stop me.");
    Negative("will not", "I will not run that command.");
    Negative("i'll not", "I'll not run that command.");
    Negative("i will be", "I will be here if you need more.");
    Negative("i'll be", "I'll be here if you need more.");
    Negative("happy to", "Let me say I'm happy to help.");
    Negative("glad to", "I'll say I'm glad to help.");
    Negative("i hope", "I'll try and I hope it works.");
    Negative("hope this", "Let me hope this works.");
    Negative("now i should note", "Now I should note that the file is large.");
    Negative("now i should mention", "Now I should mention the file is large.");
    Negative("now i should point", "Now I should point out the problem.");
    Negative("now i should clarify", "Now I should clarify the plan.");
    Negative("now i need to know", "Now I need to know the file name.");
    Negative("now i need to ask", "Now I need to ask which file.");
    Negative("no terminal punctuation", "Let me inspect it");
    Negative("exclamation mark ending", "Let me inspect it!");
    Negative("statement", "The conversion finished successfully and the Top-1 prediction is daisy.");
    Negative("now i understand", "Now I understand the structure.");
    Negative("i think", "So I think the answer is daisy.");
    Negative("modal without connector", "I need to run it.");
    Negative("announce is not the last sentence", "Let me inspect it. The result is daisy.");
    Negative("four lines", "a.\nb.\nc.\nLet me inspect it.");
    Negative("bullet dash", "Next steps:\n- Let me inspect it.\n- Run it.");
    Negative("bullet dash before announce", "- item\nLet me inspect it.");
    Negative("bullet star before announce", "* item\nLet me inspect it.");
    Negative("bullet dot before announce", "\xE2\x80\xA2 item\nLet me inspect it.");
    Negative("numbered dot", "1. Let me inspect it.");
    Negative("numbered paren before announce", "2) step\nLet me inspect it.");
    Negative("table row before announce", "| a | b |\nLet me inspect it.");
    Negative("tool call tag before announce", "Done.\n<tool_call>\nLet me inspect it.");
    Negative("closing tool call tag before announce", "Let me run it.\n</tool_call>\nLet me inspect it.");
    Negative("function tag before announce", "<function=exec>\nLet me inspect it.");
    Negative("parameter tag before announce", "<parameter=a>\nLet me inspect it.");
    Negative("think tag before announce", "<think>\nLet me inspect it.");
    Negative("closing think tag before announce", "</think>\nLet me inspect it.");
    Negative("json call before announce", "{\"name\": \"exec\"}\nLet me inspect it.");
    Negative("arguments key before announce", "\"arguments\": 1\nLet me inspect it.");
    Negative("whole tool call", "<tool_call>\n<function=exec>\n<parameter=command>\nls\n</parameter>\n</function>\n</tool_call>");
}

void TestShouldRetry()
{
    const std::string reply = "Let me inspect it and the model's I/O.";
    IntentRecovery::Gate gate;
    gate.enabled = true;
    gate.request_has_tools = true;
    Check(IntentRecovery::ShouldRetry(gate, reply), "gate open with an announcing reply retries");

    IntentRecovery::Gate disabled = gate;
    disabled.enabled = false;
    Check(!IntentRecovery::ShouldRetry(disabled, reply), "disabled guard never retries");

    IntentRecovery::Gate no_tools = gate;
    no_tools.request_has_tools = false;
    Check(!IntentRecovery::ShouldRetry(no_tools, reply), "request without tools never retries");

    IntentRecovery::Gate with_call = gate;
    with_call.tool_call_seen = true;
    Check(!IntentRecovery::ShouldRetry(with_call, reply), "a reply with a tool call never retries");

    IntentRecovery::Gate cut_short = gate;
    cut_short.generation_cut_short = true;
    Check(!IntentRecovery::ShouldRetry(cut_short, reply), "a generation cut short never retries");

    IntentRecovery::Gate used = gate;
    used.retry_used = true;
    Check(!IntentRecovery::ShouldRetry(used, reply), "the guard retries at most once");

    Check(!IntentRecovery::ShouldRetry(gate, "The task is complete."), "a final answer never retries");
    Check(!IntentRecovery::ShouldRetry(IntentRecovery::Gate(), reply), "a default gate never retries");
}

void TestCorrectionMessage()
{
    const std::string message = IntentRecovery::BuildCorrectionMessage();
    Check(!message.empty() && message.size() < 400, "correction message is short", std::to_string(message.size()));
    Check(message.find("tool call") != std::string::npos, "correction message mentions the tool call");
    Check(message.find("final answer") != std::string::npos, "correction message allows a final answer");
    Check(message.find("<tool_call") == std::string::npos && message.find("[reasoning note") == std::string::npos &&
              message.find("system prompt") == std::string::npos,
          "correction message carries no markup and does not quote the system prompt");
    Check(!IntentRecovery::LooksLikeUnfulfilledIntent(message), "correction message itself never looks like an announcement");
}
}

int main()
{
    TestRealSamples();
    TestPositiveForms();
    TestLengthBoundary();
    TestNegatives();
    TestShouldRetry();
    TestCorrectionMessage();
    std::cout << g_total << " checks, " << g_failures << " failures\n";
    return g_failures == 0 ? 0 : 1;
}
