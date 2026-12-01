//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifndef TOOL_CALL_XML_H
#define TOOL_CALL_XML_H

#include <nlohmann/json.hpp>
#include <string>
#include <unordered_map>
#include <vector>

namespace ToolCallXml
{
struct ToolSchemaIndex
{
    std::unordered_map<std::string, std::unordered_map<std::string, std::string>> param_types;
    std::unordered_map<std::string, std::vector<std::string>> required;

    static ToolSchemaIndex FromTools(const nlohmann::ordered_json &tools);

    bool Empty() const { return param_types.empty(); }
};

enum class ParseMode
{
    kStrict,
    kLenient
};

bool IsXmlFormat(const nlohmann::ordered_json &prompt_template);

std::string RenderCall(const nlohmann::ordered_json &call);

std::string RenderSpansAsXml(const std::string &text);

bool ParseCall(const std::string &text, nlohmann::ordered_json &out_call, const ToolSchemaIndex *schema = nullptr,
               ParseMode mode = ParseMode::kStrict, bool *out_truncated = nullptr);
}

#endif
