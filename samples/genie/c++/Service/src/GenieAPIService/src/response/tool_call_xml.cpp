//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "tool_call_xml.h"

#include <cctype>

using json = nlohmann::ordered_json;

namespace ToolCallXml
{
namespace
{
const std::string kToolCallOpen = "<tool_call>";
const std::string kToolCallClose = "</tool_call>";
const std::string kFunctionPrefix = "<function=";
const std::string kParameterClose = "</parameter>";

bool IsBlankRange(const std::string &s, size_t from, size_t to)
{
    for (size_t i = from; i < to; ++i)
    {
        if (!std::isspace(static_cast<unsigned char>(s[i]))) return false;
    }
    return true;
}

bool IsXmlToolName(const std::string &name)
{
    if (name.empty()) return false;
    for (unsigned char c : name)
    {
        if (!std::isalnum(c) && c != '_' && c != '-' && c != '.') return false;
    }
    return true;
}

bool ReadXmlTagName(const std::string &s, size_t pos, const std::string &eq_prefix,
                    const std::string &attr_prefix, std::string &name, size_t &after)
{
    if (s.compare(pos, eq_prefix.size(), eq_prefix) == 0)
    {
        const size_t gt = s.find('>', pos);
        if (gt == std::string::npos) return false;
        name = s.substr(pos + eq_prefix.size(), gt - pos - eq_prefix.size());
        after = gt + 1;
        return true;
    }
    if (s.compare(pos, attr_prefix.size(), attr_prefix) == 0)
    {
        const size_t quote = s.find('"', pos + attr_prefix.size());
        if (quote == std::string::npos || quote + 1 >= s.size() || s[quote + 1] != '>') return false;
        name = s.substr(pos + attr_prefix.size(), quote - pos - attr_prefix.size());
        after = quote + 2;
        return true;
    }
    return false;
}

using ParamTypes = std::unordered_map<std::string, std::string>;

std::string StripEdgeNewline(std::string raw)
{
    if (!raw.empty() && raw.front() == '\n') raw.erase(0, 1);
    if (!raw.empty() && raw.back() == '\n') raw.pop_back();
    return raw;
}

json HeuristicValue(const std::string &key, const std::string &raw)
{
    if (key == "content" || key == "command") return raw;
    json parsed = json::parse(raw, nullptr, false);
    return parsed.is_discarded() ? json(raw) : parsed;
}

json XmlParameterValue(const std::string &key, std::string raw)
{
    return HeuristicValue(key, StripEdgeNewline(std::move(raw)));
}

bool IsKnownType(const std::string &type)
{
    return type == "string" || type == "integer" || type == "number" || type == "boolean" || type == "array"
           || type == "object" || type == "null";
}

std::string SingleType(const json &type)
{
    if (type.is_string())
    {
        const std::string name = type.get<std::string>();
        return IsKnownType(name) ? name : std::string();
    }
    if (!type.is_array()) return {};
    std::string result;
    for (const auto &item : type)
    {
        if (!item.is_string()) return {};
        const std::string name = item.get<std::string>();
        if (name == "null") continue;
        if (!IsKnownType(name) || (!result.empty() && result != name)) return {};
        result = name;
    }
    return result;
}

std::string DeclaredType(const json &property)
{
    if (!property.is_object()) return {};
    const auto type_it = property.find("type");
    if (type_it != property.end()) return SingleType(*type_it);
    for (const char *key : {"anyOf", "oneOf"})
    {
        const auto it = property.find(key);
        if (it == property.end() || !it->is_array()) continue;
        std::string result;
        for (const auto &branch : *it)
        {
            if (!branch.is_object()) return {};
            const auto branch_type = branch.find("type");
            if (branch_type == branch.end()) return {};
            if (branch_type->is_string() && branch_type->get<std::string>() == "null") continue;
            const std::string name = SingleType(*branch_type);
            if (name.empty() || (!result.empty() && result != name)) return {};
            result = name;
        }
        return result;
    }
    return {};
}

bool TypeMatches(const std::string &type, const json &value)
{
    if (type == "string") return value.is_string();
    if (type == "integer") return value.is_number_integer();
    if (type == "number") return value.is_number();
    if (type == "boolean") return value.is_boolean();
    if (type == "array") return value.is_array();
    if (type == "object") return value.is_object();
    if (type == "null") return value.is_null();
    return true;
}

bool ConvertTyped(const std::string &type, const std::string &raw, json &out)
{
    if (type == "string")
    {
        out = raw;
        return true;
    }
    json parsed = json::parse(raw, nullptr, false);
    if (parsed.is_discarded())
    {
        if (type != "boolean") return false;
        std::string lowered;
        for (unsigned char c : raw)
        {
            if (!std::isspace(c)) lowered += static_cast<char>(std::tolower(c));
        }
        if (lowered != "true" && lowered != "false") return false;
        out = lowered == "true";
        return true;
    }
    if (!TypeMatches(type, parsed)) return false;
    out = std::move(parsed);
    return true;
}

json TypedParameter(const std::string &key, std::string raw, const ParamTypes &types)
{
    raw = StripEdgeNewline(std::move(raw));
    const auto declared = types.find(key);
    json value;
    if (declared != types.end() && !declared->second.empty() && ConvertTyped(declared->second, raw, value))
    {
        return value;
    }
    return HeuristicValue(key, raw);
}

size_t SkipSpace(const std::string &s, size_t pos)
{
    while (pos < s.size() && std::isspace(static_cast<unsigned char>(s[pos]))) ++pos;
    return pos;
}

bool ReadHeader(const std::string &text, std::string &name, size_t &cursor, std::string &close_tag)
{
    const size_t start = SkipSpace(text, 0);
    if (!ReadXmlTagName(text, start, kFunctionPrefix, "<invoke name=\"", name, cursor) || !IsXmlToolName(name))
    {
        return false;
    }
    close_tag = text.compare(start, kFunctionPrefix.size(), kFunctionPrefix) == 0 ? "</function>" : "</invoke>";
    return true;
}

const ParamTypes *FindTypes(const ToolSchemaIndex *schema, const std::string &name)
{
    if (!schema) return nullptr;
    const auto it = schema->param_types.find(name);
    return it == schema->param_types.end() ? nullptr : &it->second;
}

bool RequiresArguments(const ToolSchemaIndex &schema, const std::string &name)
{
    const auto it = schema.required.find(name);
    return it != schema.required.end() && !it->second.empty();
}

bool IsParamKey(const std::string &key)
{
    return !key.empty() && key.find_first_of("<\r\n") == std::string::npos;
}

bool MentionsDeclaredOpener(const std::string &value, const ParamTypes &types)
{
    if (types.empty()) return false;
    for (size_t pos = value.find("<parameter"); pos != std::string::npos; pos = value.find("<parameter", pos + 1))
    {
        std::string key;
        size_t after = 0;
        if (ReadXmlTagName(value, pos, "<parameter=", "<parameter name=\"", key, after) && types.count(key) > 0)
        {
            return true;
        }
    }
    return false;
}

class LenientWalker
{
public:
    LenientWalker(const std::string &text, const ParamTypes &types, const std::vector<std::string> &required,
                  const std::string &close_tag)
        : text_(text), types_(types), required_(required), close_tag_(close_tag), last_gt_(text.rfind('>'))
    {
    }

    void Walk(size_t cursor, const json &args, size_t depth)
    {
        if (Done()) return;
        if (++steps_ > kMaxSteps || depth > kMaxDepth)
        {
            aborted_ = true;
            return;
        }

        const size_t pos = SkipSpace(text_, cursor);
        if (pos == text_.size())
        {
            Accept(args);
            return;
        }
        if (text_.compare(pos, close_tag_.size(), close_tag_) == 0)
        {
            if (IsBlankRange(text_, pos + close_tag_.size(), text_.size())) Accept(args);
            return;
        }
        if (IsCloseTagPrefix(pos))
        {
            Accept(args);
            return;
        }

        std::string key;
        size_t value_start = 0;
        if (!ReadParameterOpen(pos, key, value_start))
        {
            if (IsCutOffTag(pos)) truncated_ = true;
            return;
        }
        if (args.contains(key)) return;

        const size_t opener = text_.find("<parameter", value_start);
        const size_t limit = opener == std::string::npos ? text_.size() : opener;
        bool any_close = false;
        size_t search = value_start;
        while (true)
        {
            const size_t close = text_.find(kParameterClose, search);
            if (close == std::string::npos || close >= limit) break;
            any_close = true;
            search = close + 1;
            const size_t after = close + kParameterClose.size();
            if (!IsStructuralFollow(SkipSpace(text_, after))) continue;
            Take(key, value_start, close, after, args, depth);
            if (Done()) return;
        }
        if (any_close) return;

        if (opener != std::string::npos)
        {
            std::string next_key;
            size_t next_start = 0;
            if (ReadParameterOpen(opener, next_key, next_start) && KeyAllowed(next_key))
            {
                Take(key, value_start, opener, opener, args, depth);
            }
            return;
        }

        size_t tail = text_.size();
        while (tail > value_start && std::isspace(static_cast<unsigned char>(text_[tail - 1]))) --tail;
        if (tail - value_start >= close_tag_.size()
            && text_.compare(tail - close_tag_.size(), close_tag_.size(), close_tag_) == 0)
        {
            const size_t value_end = tail - close_tag_.size();
            Take(key, value_start, value_end, value_end, args, depth);
            return;
        }
        truncated_ = true;
    }

    bool Succeeded() const { return !aborted_ && solutions_.size() == 1; }
    bool Truncated() const { return truncated_ && !aborted_ && solutions_.empty(); }
    const json &Solution() const { return solutions_.front(); }

private:
    static constexpr size_t kMaxSteps = 512;
    static constexpr size_t kMaxDepth = 256;

    bool Done() const { return aborted_ || solutions_.size() > 1; }

    bool KeyAllowed(const std::string &key) const { return types_.empty() || types_.count(key) > 0; }

    bool IsCutOffTag(size_t pos) const
    {
        return text_[pos] == '<' && (last_gt_ == std::string::npos || last_gt_ < pos);
    }

    bool IsCloseTagPrefix(size_t pos) const
    {
        const size_t remaining = text_.size() - pos;
        return remaining > 0 && remaining < close_tag_.size() && text_.compare(pos, remaining, close_tag_, 0, remaining) == 0;
    }

    bool ReadParameterOpen(size_t pos, std::string &key, size_t &value_start) const
    {
        return ReadXmlTagName(text_, pos, "<parameter=", "<parameter name=\"", key, value_start) && IsParamKey(key);
    }

    bool IsStructuralFollow(size_t pos) const
    {
        if (pos == text_.size()) return true;
        if (text_.compare(pos, close_tag_.size(), close_tag_) == 0 || IsCloseTagPrefix(pos)) return true;
        if (IsCutOffTag(pos)) return true;
        std::string key;
        size_t value_start = 0;
        return ReadParameterOpen(pos, key, value_start) && KeyAllowed(key);
    }

    void Accept(const json &args)
    {
        for (const auto &name : required_)
        {
            if (!args.contains(name)) return;
        }
        solutions_.push_back(args);
    }

    void Take(const std::string &key, size_t value_start, size_t value_end, size_t next_cursor, const json &args,
              size_t depth)
    {
        const std::string raw = StripEdgeNewline(text_.substr(value_start, value_end - value_start));
        const auto declared = types_.find(key);
        json value;
        if (declared != types_.end() && !declared->second.empty())
        {
            if (!ConvertTyped(declared->second, raw, value)) return;
        }
        else
        {
            value = HeuristicValue(key, raw);
        }
        json next = args;
        next[key] = std::move(value);
        Walk(next_cursor, next, depth + 1);
    }

    const std::string &text_;
    const ParamTypes &types_;
    const std::vector<std::string> &required_;
    const std::string &close_tag_;
    const size_t last_gt_;
    size_t steps_ = 0;
    bool aborted_ = false;
    bool truncated_ = false;
    std::vector<json> solutions_;
};

bool ParseJsonBody(const std::string &text, size_t begin, const std::string &close_tag, const ParamTypes &types,
                   const std::vector<std::string> &required, json &out_args)
{
    size_t end = text.size();
    while (end > begin && std::isspace(static_cast<unsigned char>(text[end - 1]))) --end;
    if (end - begin >= close_tag.size() && text.compare(end - close_tag.size(), close_tag.size(), close_tag) == 0)
    {
        end -= close_tag.size();
        while (end > begin && std::isspace(static_cast<unsigned char>(text[end - 1]))) --end;
    }
    json body = json::parse(text.substr(begin, end - begin), nullptr, false);
    if (!body.is_object()) return false;
    for (const auto &item : body.items())
    {
        const auto declared = types.find(item.key());
        if (declared != types.end() && !declared->second.empty() && !TypeMatches(declared->second, item.value()))
        {
            return false;
        }
    }
    for (const auto &name : required)
    {
        if (!body.contains(name)) return false;
    }
    out_args = std::move(body);
    return true;
}

bool ParseStrict(const std::string &text, const ToolSchemaIndex *schema, json &out_call)
{
    std::string name;
    size_t cursor = 0;
    std::string close_tag;
    if (!ReadHeader(text, name, cursor, close_tag)) return false;
    const ParamTypes *types = FindTypes(schema, name);

    json args = json::object();
    while (true)
    {
        const size_t next = text.find('<', cursor);
        if (next == std::string::npos)
        {
            if (!IsBlankRange(text, cursor, text.size())) return false;
            break;
        }
        if (!IsBlankRange(text, cursor, next)) return false;

        std::string key;
        size_t value_start = 0;
        if (ReadXmlTagName(text, next, "<parameter=", "<parameter name=\"", key, value_start))
        {
            const size_t value_end = text.find(kParameterClose, value_start);
            if (key.empty() || value_end == std::string::npos) return false;
            std::string raw = text.substr(value_start, value_end - value_start);
            if (types && MentionsDeclaredOpener(raw, *types)) return false;
            args[key] = types ? TypedParameter(key, std::move(raw), *types) : XmlParameterValue(key, std::move(raw));
            cursor = value_end + kParameterClose.size();
            continue;
        }
        if (text.compare(next, close_tag.size(), close_tag) != 0
            || !IsBlankRange(text, next + close_tag.size(), text.size()))
        {
            return false;
        }
        break;
    }

    if (types && args.empty() && RequiresArguments(*schema, name)) return false;

    out_call = json::object();
    out_call["name"] = name;
    out_call["arguments"] = args;
    return true;
}

bool ParseLenient(const std::string &text, const ToolSchemaIndex &schema, json &out_call, bool *out_truncated)
{
    std::string name;
    size_t cursor = 0;
    std::string close_tag;
    if (!ReadHeader(text, name, cursor, close_tag)) return false;
    const ParamTypes *types = FindTypes(&schema, name);
    if (!types) return false;
    static const std::vector<std::string> kNoRequired;
    const auto required_it = schema.required.find(name);
    const std::vector<std::string> &required = required_it == schema.required.end() ? kNoRequired : required_it->second;

    json args = json::object();
    const size_t body = SkipSpace(text, cursor);
    if (body < text.size() && text[body] == '{')
    {
        if (!ParseJsonBody(text, body, close_tag, *types, required, args)) return false;
    }
    else
    {
        LenientWalker walker(text, *types, required, close_tag);
        walker.Walk(cursor, json::object(), 0);
        if (!walker.Succeeded())
        {
            if (out_truncated) *out_truncated = walker.Truncated();
            return false;
        }
        args = walker.Solution();
    }

    out_call = json::object();
    out_call["name"] = name;
    out_call["arguments"] = args;
    return true;
}

std::string DumpScalar(const json &value)
{
    return value.dump(-1, ' ', false, json::error_handler_t::replace);
}

void AppendPythonJson(const json &value, std::string &out)
{
    if (value.is_object())
    {
        out += '{';
        bool first = true;
        for (const auto &item : value.items())
        {
            if (!first) out += ", ";
            first = false;
            out += DumpScalar(json(item.key()));
            out += ": ";
            AppendPythonJson(item.value(), out);
        }
        out += '}';
    }
    else if (value.is_array())
    {
        out += '[';
        bool first = true;
        for (const auto &item : value)
        {
            if (!first) out += ", ";
            first = false;
            AppendPythonJson(item, out);
        }
        out += ']';
    }
    else
    {
        out += DumpScalar(value);
    }
}
}

bool IsXmlFormat(const json &prompt_template)
{
    if (!prompt_template.is_object()) return false;
    const auto it = prompt_template.find("tool_call_format");
    return it != prompt_template.end() && it->is_string() && it->get<std::string>() == "xml";
}

std::string RenderCall(const json &call)
{
    if (!call.is_object()) return {};
    const auto name_it = call.find("name");
    if (name_it == call.end() || !name_it->is_string()) return {};
    const std::string name = name_it->get<std::string>();
    if (!IsXmlToolName(name)) return {};

    json args = json::object();
    const auto args_it = call.find("arguments");
    if (args_it != call.end())
    {
        args = *args_it;
        if (args.is_string()) args = json::parse(args.get<std::string>(), nullptr, false);
        if (!args.is_object()) return {};
    }

    std::string out = kToolCallOpen + "\n" + kFunctionPrefix + name + ">\n";
    for (const auto &item : args.items())
    {
        if (item.key().empty() || item.key().find('>') != std::string::npos) return {};
        out += "<parameter=" + item.key() + ">\n";
        if (item.value().is_string())
        {
            out += item.value().get<std::string>();
        }
        else
        {
            AppendPythonJson(item.value(), out);
        }
        out += "\n" + kParameterClose + "\n";
    }
    out += "</function>\n" + kToolCallClose;
    return out;
}

std::string RenderSpansAsXml(const std::string &text)
{
    std::string out;
    size_t pos = 0;
    while (true)
    {
        size_t open = text.find(kToolCallOpen, pos);
        if (open == std::string::npos) break;
        const size_t close = text.find(kToolCallClose, open + kToolCallOpen.size());
        if (close == std::string::npos) break;
        for (size_t inner = text.find(kToolCallOpen, open + kToolCallOpen.size());
             inner != std::string::npos && inner < close;
             inner = text.find(kToolCallOpen, open + kToolCallOpen.size()))
        {
            open = inner;
        }
        const size_t block_end = close + kToolCallClose.size();

        const size_t body_start = open + kToolCallOpen.size();
        const std::string rendered = RenderCall(json::parse(text.substr(body_start, close - body_start), nullptr, false));
        out.append(text, pos, open - pos);
        if (rendered.empty())
        {
            out.append(text, open, block_end - open);
        }
        else
        {
            out += rendered;
        }
        pos = block_end;
    }
    out.append(text, pos, std::string::npos);
    return out;
}

ToolSchemaIndex ToolSchemaIndex::FromTools(const json &tools)
{
    ToolSchemaIndex index;
    if (!tools.is_array()) return index;
    for (const auto &tool : tools)
    {
        if (!tool.is_object()) continue;
        const json *declaration = &tool;
        const auto function_it = tool.find("function");
        if (function_it != tool.end() && function_it->is_object()) declaration = &*function_it;

        const auto name_it = declaration->find("name");
        if (name_it == declaration->end() || !name_it->is_string()) continue;
        const std::string name = name_it->get<std::string>();
        if (name.empty()) continue;
        ParamTypes &types = index.param_types[name];

        const json *schema = nullptr;
        for (const char *key : {"parameters", "input_schema"})
        {
            const auto it = declaration->find(key);
            if (it != declaration->end() && it->is_object())
            {
                schema = &*it;
                break;
            }
        }
        if (!schema) continue;

        const auto properties_it = schema->find("properties");
        if (properties_it != schema->end() && properties_it->is_object())
        {
            for (const auto &property : properties_it->items())
            {
                types[property.key()] = DeclaredType(property.value());
            }
        }
        const auto required_it = schema->find("required");
        if (required_it != schema->end() && required_it->is_array())
        {
            for (const auto &entry : *required_it)
            {
                if (entry.is_string()) index.required[name].push_back(entry.get<std::string>());
            }
        }
    }
    return index;
}

bool ParseCall(const std::string &text, json &out_call, const ToolSchemaIndex *schema, ParseMode mode,
               bool *out_truncated)
{
    if (out_truncated) *out_truncated = false;
    if (ParseStrict(text, schema, out_call)) return true;
    if (mode != ParseMode::kLenient || !schema) return false;
    return ParseLenient(text, *schema, out_call, out_truncated);
}
}
