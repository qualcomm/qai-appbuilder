//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef INTENT_RECOVERY_H
#define INTENT_RECOVERY_H

#include <cstddef>
#include <string>

namespace IntentRecovery
{
constexpr size_t kMaxReplyChars = 400;
constexpr size_t kMaxReplyLines = 3;

struct Gate
{
    bool enabled = false;
    bool request_has_tools = false;
    bool tool_call_seen = false;
    bool generation_cut_short = false;
    bool retry_used = false;
};

namespace detail
{
inline bool IsSpace(char c)
{
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
}

inline std::string Trim(const std::string &text)
{
    size_t begin = 0;
    size_t end = text.size();
    while (begin < end && IsSpace(text[begin]))
        ++begin;
    while (end > begin && IsSpace(text[end - 1]))
        --end;
    return text.substr(begin, end - begin);
}

inline size_t CountCodePoints(const std::string &text)
{
    size_t count = 0;
    for (const char c: text)
    {
        if ((static_cast<unsigned char>(c) & 0xC0) != 0x80)
            ++count;
    }
    return count;
}

inline bool Contains(const std::string &text, const char *needle)
{
    return text.find(needle) != std::string::npos;
}

inline bool StartsWith(const std::string &text, const std::string &prefix)
{
    return text.size() >= prefix.size() && text.compare(0, prefix.size(), prefix) == 0;
}

inline bool HasForbiddenMarker(const std::string &text)
{
    static const char *const markers[] = {"```",
                                          "<tool_call",
                                          "</tool_call",
                                          "<function=",
                                          "<parameter=",
                                          "<think",
                                          "</think",
                                          "{\"name\"",
                                          "\"arguments\"",
                                          "?",
                                          "\xEF\xBC\x9F"};
    for (const char *marker: markers)
    {
        if (Contains(text, marker))
            return true;
    }
    return false;
}

inline bool IsListOrTableLine(const std::string &line)
{
    if (line.empty())
        return false;
    if (line[0] == '|')
        return true;
    if (StartsWith(line, "- ") || StartsWith(line, "* ") || StartsWith(line, "\xE2\x80\xA2"))
        return true;
    size_t digits = 0;
    while (digits < line.size() && line[digits] >= '0' && line[digits] <= '9')
        ++digits;
    return digits > 0 && digits + 1 < line.size() && (line[digits] == '.' || line[digits] == ')')
           && line[digits + 1] == ' ';
}

inline bool ShapeIsShortProse(const std::string &text)
{
    size_t lines = 0;
    size_t begin = 0;
    while (begin <= text.size())
    {
        size_t end = text.find('\n', begin);
        if (end == std::string::npos)
            end = text.size();
        const std::string line = Trim(text.substr(begin, end - begin));
        if (!line.empty())
        {
            if (IsListOrTableLine(line))
                return false;
            ++lines;
        }
        begin = end + 1;
    }
    return lines > 0 && lines <= kMaxReplyLines;
}

inline size_t TerminalLength(const std::string &text)
{
    if (text.empty())
        return 0;
    if (text.size() >= 3 && text.compare(text.size() - 3, 3, "\xE2\x80\xA6") == 0)
        return 3;
    size_t count = 0;
    while (count < text.size() && (text[text.size() - 1 - count] == '.' || text[text.size() - 1 - count] == ':'))
        ++count;
    return count;
}

inline std::string LastSentence(const std::string &body)
{
    size_t start = 0;
    for (size_t i = body.size(); i > 0; --i)
    {
        const char c = body[i - 1];
        if (c == '\n')
        {
            start = i;
            break;
        }
        if ((c == '.' || c == '!' || c == ':' || c == ';') && i < body.size() && IsSpace(body[i]))
        {
            start = i;
            break;
        }
    }
    return body.substr(start);
}

inline std::string NormalizeSentence(const std::string &text)
{
    std::string out;
    out.reserve(text.size());
    bool pending_space = false;
    for (size_t i = 0; i < text.size(); ++i)
    {
        unsigned char c = static_cast<unsigned char>(text[i]);
        if (IsSpace(static_cast<char>(c)))
        {
            pending_space = !out.empty();
            continue;
        }
        if (pending_space)
        {
            out.push_back(' ');
            pending_space = false;
        }
        if (c == 0xE2 && i + 2 < text.size() && static_cast<unsigned char>(text[i + 1]) == 0x80
            && (static_cast<unsigned char>(text[i + 2]) == 0x99 || static_cast<unsigned char>(text[i + 2]) == 0x98))
        {
            out.push_back('\'');
            i += 2;
            continue;
        }
        if (c >= 'A' && c <= 'Z')
            c = static_cast<unsigned char>(c + ('a' - 'A'));
        out.push_back(static_cast<char>(c));
    }
    while (!out.empty() && (out[0] == '*' || out[0] == '_' || out[0] == '>' || out[0] == '#' || out[0] == ' '))
        out.erase(0, 1);
    return out;
}

inline bool HasNegativePhrase(const std::string &sentence)
{
    static const char *const phrases[] = {"let me know",
                                          "feel free",
                                          "happy to",
                                          "glad to",
                                          "i will not",
                                          "i'll not",
                                          "i will be ",
                                          "i'll be ",
                                          "i need to know",
                                          "i need to ask",
                                          "i should note",
                                          "i should mention",
                                          "i should point",
                                          "i should clarify",
                                          "i hope",
                                          "hope this"};
    for (const char *phrase: phrases)
    {
        if (Contains(sentence, phrase))
            return true;
    }
    return false;
}

inline bool StripConnector(std::string &sentence)
{
    static const char *const connectors[] = {"now", "next", "then", "first", "okay", "ok", "alright", "so", "great",
                                             "good", "perfect"};
    const size_t space = sentence.find(' ');
    if (space == std::string::npos)
        return false;
    std::string word = sentence.substr(0, space);
    if (!word.empty() && word.back() == ',')
        word.pop_back();
    for (const char *connector: connectors)
    {
        if (word == connector)
        {
            sentence.erase(0, space + 1);
            return true;
        }
    }
    return false;
}

inline bool HasAnnouncePrefix(std::string sentence)
{
    static const char *const direct[] = {"let me ", "let's ", "i'll ", "i will ", "i'm going to ", "i am going to "};
    static const char *const modal[] = {"i need to ", "i should ", "i have to ", "i must "};
    bool connector_seen = false;
    for (int round = 0; round < 2; ++round)
    {
        if (!StripConnector(sentence))
            break;
        connector_seen = true;
    }
    for (const char *prefix: direct)
    {
        if (StartsWith(sentence, prefix))
            return true;
    }
    if (connector_seen)
    {
        for (const char *prefix: modal)
        {
            if (StartsWith(sentence, prefix))
                return true;
        }
    }
    return false;
}
}

inline bool LooksLikeUnfulfilledIntent(const std::string &reply_without_think)
{
    const std::string text = detail::Trim(reply_without_think);
    if (text.empty())
        return false;
    if (detail::CountCodePoints(text) > kMaxReplyChars)
        return false;
    if (detail::HasForbiddenMarker(text))
        return false;
    if (!detail::ShapeIsShortProse(text))
        return false;
    const size_t terminal = detail::TerminalLength(text);
    if (terminal == 0 || terminal >= text.size())
        return false;
    const std::string sentence =
        detail::NormalizeSentence(detail::LastSentence(text.substr(0, text.size() - terminal)));
    if (sentence.empty())
        return false;
    if (detail::HasNegativePhrase(sentence))
        return false;
    return detail::HasAnnouncePrefix(sentence);
}

inline bool ShouldRetry(const Gate &gate, const std::string &reply_without_think)
{
    if (!gate.enabled || !gate.request_has_tools || gate.tool_call_seen || gate.generation_cut_short
        || gate.retry_used)
        return false;
    return LooksLikeUnfulfilledIntent(reply_without_think);
}

inline std::string BuildCorrectionMessage()
{
    return "Your previous reply described a next step but did not include a tool call. "
           "If you still need to take that step, call the appropriate tool now. "
           "If the task is already finished, give your final answer instead of describing another step.";
}
}

#endif
