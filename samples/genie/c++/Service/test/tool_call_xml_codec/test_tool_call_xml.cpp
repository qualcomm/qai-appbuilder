//==============================================================================
//
// Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
//
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#include "tool_call_xml.h"

#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

using json = nlohmann::ordered_json;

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

json LoadJson(const std::string &path)
{
    std::ifstream file(path, std::ios::binary);
    if (!file)
    {
        std::cerr << "cannot open " << path << "\n";
        std::exit(2);
    }
    return json::parse(file);
}

std::string TypeNameOf(const json &value)
{
    if (value.is_string()) return "string";
    if (value.is_number_integer()) return "integer";
    if (value.is_number()) return "number";
    if (value.is_boolean()) return "boolean";
    if (value.is_array()) return "array";
    if (value.is_object()) return "object";
    return "null";
}

ToolCallXml::ToolSchemaIndex SchemaFromCall(const json &call)
{
    json properties = json::object();
    for (const auto &item : call.at("arguments").items())
    {
        properties[item.key()] = json{{"type", TypeNameOf(item.value())}};
    }
    json tools = json::array();
    tools.push_back(json{{"type", "function"},
                         {"function",
                          json{{"name", call.at("name")},
                               {"parameters", json{{"type", "object"}, {"properties", properties}}}}}});
    return ToolCallXml::ToolSchemaIndex::FromTools(tools);
}

std::vector<std::string> ExtractBlockBodies(const std::string &text)
{
    const std::string open_tag = "<tool_call>";
    const std::string close_tag = "</tool_call>";
    std::vector<std::string> bodies;
    size_t pos = 0;
    while (true)
    {
        const size_t open = text.find(open_tag, pos);
        if (open == std::string::npos) break;
        const size_t close = text.find(close_tag, open);
        if (close == std::string::npos) break;
        bodies.push_back(text.substr(open + open_tag.size(), close - open - open_tag.size()));
        pos = close + close_tag.size();
    }
    return bodies;
}

void RunGolden(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = c.at("name").get<std::string>();
        const std::string input = c.at("input").get<std::string>();
        const std::string expected = c.at("expected").get<std::string>();

        const std::string actual = ToolCallXml::RenderSpansAsXml(input);
        Check(actual == expected, "golden " + name, "expected:\n" + expected + "\nactual:\n" + actual);
        Check(ToolCallXml::RenderSpansAsXml(expected) == expected, "idempotent " + name);

        if (!c.at("blocks").get<bool>()) continue;

        const auto bodies = ExtractBlockBodies(expected);
        const auto &calls = c.at("calls");
        Check(bodies.size() == calls.size(), "block count " + name);
        if (bodies.size() != calls.size()) continue;

        for (size_t i = 0; i < calls.size(); ++i)
        {
            const std::string label = name + " #" + std::to_string(i);
            const std::string rendered = ToolCallXml::RenderCall(calls[i]);
            Check(rendered == "<tool_call>" + bodies[i] + "</tool_call>", "RenderCall " + label, rendered);

            const json &roundtrip = c.at("roundtrip");
            if (roundtrip.is_boolean() && roundtrip.get<bool>())
            {
                json parsed;
                const bool ok = ToolCallXml::ParseCall(bodies[i], parsed);
                Check(ok && parsed.dump() == calls[i].dump(), "round trip " + label,
                      ok ? parsed.dump() + "\nvs\n" + calls[i].dump() : "ParseCall returned false");
            }
            if (roundtrip.is_string() || (roundtrip.is_boolean() && roundtrip.get<bool>()))
            {
                const auto schema = SchemaFromCall(calls[i]);
                json parsed;
                const bool ok =
                    ToolCallXml::ParseCall(bodies[i], parsed, &schema, ToolCallXml::ParseMode::kLenient);
                Check(ok && parsed.dump() == calls[i].dump(), "schema round trip " + label,
                      ok ? parsed.dump() + "\nvs\n" + calls[i].dump() : "ParseCall returned false");
            }
        }
    }
}

void RunParse(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = "parse " + c.at("name").get<std::string>();
        json parsed;
        const bool ok = ToolCallXml::ParseCall(c.at("input").get<std::string>(), parsed);
        const auto &expect = c.at("expect");
        if (expect.is_null())
        {
            Check(!ok, name, ok ? parsed.dump() : "");
        }
        else
        {
            Check(ok && parsed.dump() == expect.dump(), name, ok ? parsed.dump() : "ParseCall returned false");
        }
    }
}

void RunSchema(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = "schema " + c.at("name").get<std::string>();
        const std::string input = c.at("input").get<std::string>();
        const auto schema = ToolCallXml::ToolSchemaIndex::FromTools(c.at("tools"));
        const auto mode = c.value("mode", std::string("lenient")) == "strict" ? ToolCallXml::ParseMode::kStrict
                                                                                : ToolCallXml::ParseMode::kLenient;
        json parsed;
        bool truncated = true;
        const bool ok = ToolCallXml::ParseCall(input, parsed, &schema, mode, &truncated);
        const auto &expect = c.at("expect");
        if (expect.is_null())
        {
            Check(!ok, name, ok ? parsed.dump() : "");
        }
        else
        {
            Check(ok && parsed.dump() == expect.dump(), name, ok ? parsed.dump() : "ParseCall returned false");
        }
        if (c.contains("truncated"))
        {
            Check(truncated == c.at("truncated").get<bool>(), name + " truncated flag",
                  truncated ? "truncated=true" : "truncated=false");
        }
        if (c.value("needs_schema", false))
        {
            json plain;
            Check(!ToolCallXml::ParseCall(input, plain), name + " fails without schema");
            Check(!ToolCallXml::ParseCall(input, plain, nullptr, ToolCallXml::ParseMode::kLenient),
                  name + " fails in lenient mode without schema");
        }
    }
}

void RunIndex(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = "index " + c.at("name").get<std::string>();
        const auto schema = ToolCallXml::ToolSchemaIndex::FromTools(c.at("tools"));

        json types = json::object();
        for (const auto &tool : schema.param_types)
        {
            json params = json::object();
            for (const auto &param : tool.second) params[param.first] = param.second;
            types[tool.first] = params;
        }
        json required = json::object();
        for (const auto &tool : schema.required) required[tool.first] = tool.second;

        const auto canonical = [](const json &value) { return nlohmann::json::parse(value.dump()); };
        Check(canonical(types) == canonical(c.at("types")), name + " types", types.dump());
        Check(canonical(required) == canonical(c.at("required")), name + " required", required.dump());
    }
}

void RunPreserve(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = "preserve " + c.at("name").get<std::string>();
        const std::string input = c.at("input").get<std::string>();
        const std::string actual = ToolCallXml::RenderSpansAsXml(input);
        Check(actual == input, name, actual);
    }
}

void RunRefuse(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = "refuse " + c.at("name").get<std::string>();
        const std::string rendered = ToolCallXml::RenderCall(c.at("call"));
        Check(rendered.empty(), name, rendered);
    }
}

void RunIsXmlFormat(const json &cases)
{
    for (const auto &c : cases)
    {
        const std::string name = "IsXmlFormat " + c.at("name").get<std::string>();
        Check(ToolCallXml::IsXmlFormat(c.at("prompt")) == c.at("expect").get<bool>(), name);
    }
}

void RunBinarySafety()
{
    const std::string block = "<tool_call>\n{\"name\": \"read\", \"arguments\": {\"path\": \"a\"}}\n</tool_call>";
    const std::string rendered =
        "<tool_call>\n<function=read>\n<parameter=path>\na\n</parameter>\n</function>\n</tool_call>";

    const std::string prose = "\xff\xfe note ";
    Check(ToolCallXml::RenderSpansAsXml(prose + block + "\xc3") == prose + rendered + "\xc3",
          "invalid utf-8 around a block is preserved");

    const std::string bad_body = "<tool_call>\n{\"name\": \"read\", \"arguments\": {\"path\": \"\xff\"}}\n</tool_call>";
    Check(ToolCallXml::RenderSpansAsXml(bad_body) == bad_body, "invalid utf-8 inside a body keeps the block verbatim");

    json call = json::object();
    call["name"] = "write";
    call["arguments"] = json::object();
    call["arguments"]["path"] = "big.txt";
    call["arguments"]["content"] = std::string(4 * 1024 * 1024, 'x');
    const std::string big_input = "<tool_call>\n" + call.dump() + "\n</tool_call>";
    const auto big_start = std::chrono::steady_clock::now();
    const std::string big_output = ToolCallXml::RenderSpansAsXml(big_input);
    const auto big_ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - big_start).count();
    Check(big_output.find("<parameter=content>\n" + std::string(4 * 1024 * 1024, 'x') + "\n</parameter>") !=
              std::string::npos,
          "4 MiB value is rendered intact");
    Check(big_ms < 5000, "4 MiB value renders in linear time", std::to_string(big_ms) + " ms");

    std::string stray;
    for (int i = 0; i < 50000; ++i) stray += "</tool_call>\n";
    const auto stray_start = std::chrono::steady_clock::now();
    const std::string stray_output = ToolCallXml::RenderSpansAsXml(stray);
    const auto stray_ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - stray_start).count();
    Check(stray_output == stray, "stray close tags are preserved");
    Check(stray_ms < 5000, "stray close tags scan in linear time", std::to_string(stray_ms) + " ms");

    const auto write_schema = ToolCallXml::ToolSchemaIndex::FromTools(json::parse(
        R"([{"type":"function","function":{"name":"write","parameters":{"type":"object","properties":{"content":{"type":"string"}},"required":["content"]}}}])"));

    std::string repeated = "<function=write>\n<parameter=content>\n";
    for (int i = 0; i < 50000; ++i) repeated += "x</parameter>\n</function>\n";
    json repeated_call;
    const auto repeated_start = std::chrono::steady_clock::now();
    const bool repeated_ok =
        ToolCallXml::ParseCall(repeated, repeated_call, &write_schema, ToolCallXml::ParseMode::kLenient);
    const auto repeated_ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - repeated_start)
            .count();
    Check(!repeated_ok, "50000 structural-looking closers are rejected");
    Check(repeated_ms < 5000, "50000 structural-looking closers are bounded", std::to_string(repeated_ms) + " ms");

    const std::string huge_value = std::string(4 * 1024 * 1024, 'y') + "</parameter> tail";
    const std::string huge_text = "<function=write>\n<parameter=content>\n" + huge_value + "\n</parameter>\n</function>";
    json huge_call;
    const auto huge_start = std::chrono::steady_clock::now();
    const bool huge_ok =
        ToolCallXml::ParseCall(huge_text, huge_call, &write_schema, ToolCallXml::ParseMode::kLenient);
    const auto huge_ms =
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - huge_start).count();
    Check(huge_ok && huge_call["arguments"]["content"] == huge_value, "4 MiB value with a literal close tag is parsed");
    Check(huge_ms < 5000, "4 MiB lenient parse is linear", std::to_string(huge_ms) + " ms");

    const std::string bulk_name = "bulk";
    const auto bulk_schema = ToolCallXml::ToolSchemaIndex::FromTools(json::parse(
        R"([{"type":"function","function":{"name":"bulk","parameters":{"type":"object"}}}])"));
    std::string many_params = "<function=" + bulk_name + ">\n";
    for (int i = 0; i < 2000; ++i) many_params += "<parameter=p" + std::to_string(i) + ">\nv\n</parameter>\n";
    many_params += "<parameter=content>\nabc\n</parameter>\n</func";
    json many_call;
    Check(!ToolCallXml::ParseCall(many_params, many_call, &bulk_schema, ToolCallXml::ParseMode::kLenient),
          "2000 parameters exceed the lenient walk budget and fail instead of recursing");
}
}

int main(int argc, char **argv)
{
    if (argc < 2)
    {
        std::cerr << "usage: " << argv[0] << " cases.json\n";
        return 2;
    }
    const json payload = LoadJson(argv[1]);
    RunGolden(payload.at("cases"));
    RunParse(payload.at("parse"));
    RunSchema(payload.at("schema"));
    RunIndex(payload.at("index"));
    RunPreserve(payload.at("preserve"));
    RunRefuse(payload.at("refuse"));
    RunIsXmlFormat(payload.at("is_xml_format"));
    RunBinarySafety();

    std::cout << (g_failures == 0 ? "ALL PASS" : "FAILURES") << " (" << (g_total - g_failures) << "/" << g_total
              << ")\n";
    return g_failures == 0 ? 0 : 1;
}
