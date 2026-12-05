//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef INKLING_STREAM_H
#define INKLING_STREAM_H

#include <array>
#include <cctype>
#include <nlohmann/json.hpp>
#include <string>

class InklingStreamNormalizer
{
public:
    std::string Feed(const std::string &chunk)
    {
        pending_ += chunk;
        std::string out;
        size_t pos = 0;
        while (pos < pending_.size())
        {
            const size_t lt = pending_.find("<|", pos);
            if (lt == std::string::npos)
            {
                const size_t keep = pending_.back() == '<' ? 1 : 0;
                Emit(pending_.substr(pos, pending_.size() - pos - keep), out);
                pos = pending_.size() - keep;
                break;
            }
            Emit(pending_.substr(pos, lt - pos), out);
            pos = lt;
            const size_t rest = pending_.size() - pos;
            int matched = -1;
            bool partial = false;
            for (size_t i = 0; i < kMarkers.size(); ++i)
            {
                const std::string &marker = kMarkers[i];
                if (rest >= marker.size())
                {
                    if (pending_.compare(pos, marker.size(), marker) == 0)
                    {
                        matched = static_cast<int>(i);
                        break;
                    }
                }
                else if (marker.compare(0, rest, pending_, pos, rest) == 0)
                {
                    partial = true;
                }
            }
            if (matched >= 0)
            {
                pos += kMarkers[matched].size();
                OnMarker(static_cast<Marker>(matched), out);
                continue;
            }
            if (partial)
            {
                break;
            }
            Emit("<", out);
            pos += 1;
        }
        pending_.erase(0, pos);
        return out;
    }

    std::string Flush()
    {
        std::string out;
        Emit(pending_, out);
        pending_.clear();
        if (mode_ == Mode::kToolJson)
        {
            out += "<tool_call>\n" + tool_json_;
        }
        else if (mode_ == Mode::kHeader)
        {
            out += header_;
        }
        Reset();
        return out;
    }

    void Reset()
    {
        pending_.clear();
        header_.clear();
        header_name_.clear();
        tool_json_.clear();
        mode_ = Mode::kNone;
    }

private:
    enum class Marker
    {
        kMessageModel,
        kContentThinking,
        kContentText,
        kContentInvokeToolJson,
        kEndMessage,
        kEndSampling
    };

    enum class Mode
    {
        kNone,
        kHeader,
        kThinking,
        kText,
        kToolJson
    };

    static inline const std::array<std::string, 6> kMarkers = {
        "<|message_model|>",
        "<|content_thinking|>",
        "<|content_text|>",
        "<|content_invoke_tool_json|>",
        "<|end_message|>",
        "<|content_model_end_sampling|>"};

    static constexpr size_t kMaxHeaderChars = 96;

    std::string pending_;
    std::string header_;
    std::string header_name_;
    std::string tool_json_;
    Mode mode_{Mode::kNone};

    static std::string Trim(const std::string &text)
    {
        size_t begin = 0;
        size_t end = text.size();
        while (begin < end && std::isspace(static_cast<unsigned char>(text[begin]))) ++begin;
        while (end > begin && std::isspace(static_cast<unsigned char>(text[end - 1]))) --end;
        return text.substr(begin, end - begin);
    }

    void Emit(const std::string &text, std::string &out)
    {
        if (text.empty())
        {
            return;
        }
        switch (mode_)
        {
            case Mode::kHeader:
                header_ += text;
                if (header_.size() > kMaxHeaderChars)
                {
                    out += header_;
                    header_.clear();
                    mode_ = Mode::kText;
                }
                break;
            case Mode::kToolJson:
                tool_json_ += text;
                break;
            default:
                out += text;
                break;
        }
    }

    std::string BuildToolCall() const
    {
        using json = nlohmann::ordered_json;
        const json call = json::parse(tool_json_, nullptr, false);
        if (!call.is_object())
        {
            return "<tool_call>\n" + tool_json_ + "\n</tool_call>";
        }
        json normalized = json::object();
        const auto name_it = call.find("name");
        if (name_it != call.end())
        {
            normalized["name"] = *name_it;
        }
        else if (!header_name_.empty())
        {
            normalized["name"] = header_name_;
        }
        auto args_it = call.find("args");
        if (args_it == call.end())
        {
            args_it = call.find("arguments");
        }
        normalized["arguments"] = args_it != call.end() ? *args_it : json::object();
        return "<tool_call>\n" + normalized.dump(-1, ' ', false, json::error_handler_t::replace) + "\n</tool_call>";
    }

    void FinishBlock(std::string &out)
    {
        switch (mode_)
        {
            case Mode::kThinking:
                out += "</think>\n\n";
                break;
            case Mode::kToolJson:
                out += BuildToolCall();
                tool_json_.clear();
                break;
            case Mode::kHeader:
                out += header_;
                header_.clear();
                break;
            default:
                break;
        }
        mode_ = Mode::kNone;
    }

    void BeginContent(Mode next, std::string &out)
    {
        if (mode_ == Mode::kHeader)
        {
            header_name_ = Trim(header_);
            header_.clear();
        }
        else
        {
            FinishBlock(out);
        }
        mode_ = next;
        if (next == Mode::kToolJson)
        {
            tool_json_.clear();
        }
        else if (next == Mode::kThinking)
        {
            out += "<think>\n";
        }
    }

    void OnMarker(Marker marker, std::string &out)
    {
        switch (marker)
        {
            case Marker::kMessageModel:
                FinishBlock(out);
                header_.clear();
                header_name_.clear();
                mode_ = Mode::kHeader;
                break;
            case Marker::kContentThinking:
                BeginContent(Mode::kThinking, out);
                break;
            case Marker::kContentText:
                BeginContent(Mode::kText, out);
                break;
            case Marker::kContentInvokeToolJson:
                BeginContent(Mode::kToolJson, out);
                break;
            case Marker::kEndMessage:
            case Marker::kEndSampling:
                FinishBlock(out);
                break;
        }
    }
};

#endif
