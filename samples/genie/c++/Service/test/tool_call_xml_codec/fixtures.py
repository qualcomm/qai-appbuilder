#=============================================================================
#
# Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
#
# SPDX-License-Identifier: BSD-3-Clause
#
#=============================================================================

PARSE_CASES = [
    {
        "name": "native_xml",
        "input": "\n<function=read>\n<parameter=path>\nC:\\Users\\a\\SKILL.md\n</parameter>\n<parameter=offset>\n22\n</parameter>\n</function>\n",
        "expect": {"name": "read", "arguments": {"path": "C:\\Users\\a\\SKILL.md", "offset": 22}},
    },
    {
        "name": "invoke_form",
        "input": "\n<invoke name=\"read\">\n<parameter name=\"path\">C:\\x\\SKILL.md</parameter>\n</invoke>\n",
        "expect": {"name": "read", "arguments": {"path": "C:\\x\\SKILL.md"}},
    },
    {
        "name": "hybrid_function_list_with_json_tail",
        "input": "\n<function=list> \"\": {\"path\": \".\"}}\n",
        "expect": None,
    },
    {
        "name": "hybrid_function_quoted_name",
        "input": "\n<function=\"read\", \"arguments\": {\"path\": \"C:\\\\a\"}}\n",
        "expect": None,
    },
    {
        "name": "plain_json_not_xml",
        "input": "\n{\"name\": \"read\", \"arguments\": {\"path\": \"x\"}}\n",
        "expect": None,
    },
    {
        "name": "multiline_content_with_angle_bracket",
        "input": "\n<function=write>\n<parameter=path>\nC:\\w\\a.py\n</parameter>\n<parameter=content>\nimport os\nif a < b:\n    print(\"<x>\")\n\n\n</parameter>\n</function>\n",
        "expect": {"name": "write", "arguments": {"path": "C:\\w\\a.py", "content": "import os\nif a < b:\n    print(\"<x>\")\n\n"}},
    },
    {
        "name": "truncated_parameter",
        "input": "\n<function=exec>\n<parameter=command>\ndir C:\\\n</parameter>\n<parameter=timeout>\n600\n</parameter>\n<parameter=content>\n123\n",
        "expect": None,
    },
    {
        "name": "command_stays_string_without_close_tag",
        "input": "\n<function=exec>\n<parameter=command>\n123\n</parameter>\n",
        "expect": {"name": "exec", "arguments": {"command": "123"}},
    },
    {
        "name": "edits_array",
        "input": "\n<function=edit>\n<parameter=path>\na.txt\n</parameter>\n<parameter=edits>\n[{\"oldText\": \"a\", \"newText\": \"b\"}]\n</parameter>\n</function>\n",
        "expect": {"name": "edit", "arguments": {"path": "a.txt", "edits": [{"oldText": "a", "newText": "b"}]}},
    },
    {
        "name": "prose_before_function_rejected",
        "input": "I will read it\n<function=read>\n<parameter=path>\na\n</parameter>\n</function>\n",
        "expect": None,
    },
    {
        "name": "prose_after_function_rejected",
        "input": "\n<function=read>\n<parameter=path>\na\n</parameter>\n</function>\ntrailing words\n",
        "expect": None,
    },
    {
        "name": "empty_parameter_key_rejected",
        "input": "\n<function=read>\n<parameter=>\na\n</parameter>\n</function>\n",
        "expect": None,
    },
    {
        "name": "tool_name_with_space_rejected",
        "input": "\n<function=bad name>\n</function>\n",
        "expect": None,
    },
    {
        "name": "no_parameters",
        "input": "<function=list>\n</function>",
        "expect": {"name": "list", "arguments": {}},
    },
]

PRESERVE_CASES = [
    {"name": "empty_text", "input": ""},
    {"name": "no_tags", "input": "plain text without any tags"},
    {"name": "invalid_json_body", "input": "<tool_call>\nnot json\n</tool_call>"},
    {
        "name": "already_xml_block",
        "input": "<tool_call>\n<function=read>\n<parameter=path>\na\n</parameter>\n</function>\n</tool_call>",
    },
    {"name": "unclosed_open_tag", "input": "mention <tool_call> without close"},
    {"name": "stray_close_tag", "input": "stray </tool_call> here"},
    {"name": "close_before_open", "input": "</tool_call> then <tool_call> later"},
    {"name": "empty_pair_in_prose", "input": "nested within <tool_call></tool_call> XML tags"},
    {"name": "name_missing", "input": "<tool_call>\n{\"arguments\": {\"a\": 1}}\n</tool_call>"},
    {"name": "name_not_string", "input": "<tool_call>\n{\"name\": 5, \"arguments\": {}}\n</tool_call>"},
    {"name": "arguments_array", "input": "<tool_call>\n{\"name\": \"x\", \"arguments\": [1, 2]}\n</tool_call>"},
    {"name": "arguments_null", "input": "<tool_call>\n{\"name\": \"x\", \"arguments\": null}\n</tool_call>"},
    {"name": "arguments_non_json_string", "input": "<tool_call>\n{\"name\": \"x\", \"arguments\": \"not json\"}\n</tool_call>"},
    {"name": "tool_name_with_space", "input": "<tool_call>\n{\"name\": \"bad name\", \"arguments\": {}}\n</tool_call>"},
    {"name": "empty_parameter_key", "input": "<tool_call>\n{\"name\": \"x\", \"arguments\": {\"\": 1}}\n</tool_call>"},
    {"name": "parameter_key_with_gt", "input": "<tool_call>\n{\"name\": \"x\", \"arguments\": {\"a>b\": 1}}\n</tool_call>"},
    {"name": "json_array_body", "input": "<tool_call>\n[1, 2]\n</tool_call>"},
    {
        "name": "json_template_placeholder",
        "input": "return a json object within <tool_call></tool_call> XML tags:\n<tool_call>\n{\"name\": <function-name>, \"arguments\": <args-json-object>}\n</tool_call>\n",
    },
]

REFUSE_CASES = [
    {"name": "tool_name_with_space", "call": {"name": "bad name", "arguments": {}}},
    {"name": "name_missing", "call": {"arguments": {"a": 1}}},
    {"name": "name_not_string", "call": {"name": 5}},
    {"name": "empty_key", "call": {"name": "x", "arguments": {"": 1}}},
    {"name": "key_with_gt", "call": {"name": "x", "arguments": {"a>b": 1}}},
    {"name": "arguments_array", "call": {"name": "x", "arguments": [1]}},
    {"name": "arguments_null", "call": {"name": "x", "arguments": None}},
    {"name": "arguments_non_json_string", "call": {"name": "x", "arguments": "nope"}},
    {"name": "call_is_array", "call": [1, 2]},
    {"name": "call_is_string", "call": "text"},
]

IS_XML_FORMAT_CASES = [
    {"name": "xml", "prompt": {"tool_call_format": "xml"}, "expect": True},
    {"name": "xml_with_other_keys", "prompt": {"system": "s", "tool_call_format": "xml"}, "expect": True},
    {"name": "absent", "prompt": {"system": "s"}, "expect": False},
    {"name": "empty_object", "prompt": {}, "expect": False},
    {"name": "json_value", "prompt": {"tool_call_format": "json"}, "expect": False},
    {"name": "upper_case_value", "prompt": {"tool_call_format": "XML"}, "expect": False},
    {"name": "number_value", "prompt": {"tool_call_format": 1}, "expect": False},
    {"name": "null_value", "prompt": {"tool_call_format": None}, "expect": False},
    {"name": "prompt_is_array", "prompt": [], "expect": False},
    {"name": "prompt_is_null", "prompt": None, "expect": False},
]

RENDER_CASES = [
    {
        "name": "single_call",
        "content": "",
        "calls": [("read", {"path": "C:\\Users\\a\\SKILL.md", "offset": 22})],
    },
    {
        "name": "content_then_call",
        "content": "I will read the file first.",
        "calls": [("read", {"path": "a.txt"})],
    },
    {
        "name": "two_calls",
        "content": "",
        "calls": [("read", {"path": "a.txt"}), ("exec", {"command": "dir C:\\", "timeout": 30})],
    },
    {
        "name": "content_and_three_calls",
        "content": "Running three steps.\nSecond line of reasoning.",
        "calls": [
            ("read", {"path": "a.txt"}),
            ("write", {"path": "b.txt", "content": "hello"}),
            ("exec", {"command": "type b.txt"}),
        ],
    },
    {"name": "empty_arguments", "content": "", "calls": [("list", {})]},
    {"name": "missing_arguments", "content": "", "calls": [("ping", None)]},
    {
        "name": "multiline_value",
        "content": "",
        "calls": [("write", {"path": "w.py", "content": "import os\nif a < b:\n    print(\"<x>\")\n\n  trailing  \n"})],
    },
    {
        "name": "markup_characters_in_value",
        "content": "",
        "calls": [("note", {"text": "x < y && z > w <b>bold</b> &amp; 'q' \"dq\""})],
    },
    {
        "name": "literal_close_parameter_in_value",
        "content": "",
        "calls": [("note", {"text": "before </parameter> after"})],
        "roundtrip": "schema",
    },
    {
        "name": "scalar_types",
        "content": "",
        "calls": [
            (
                "scalars",
                {
                    "i": 22,
                    "neg": -3,
                    "f": 1.5,
                    "f2": 2.0,
                    "tiny": 1e-07,
                    "big": 12345678901234567890,
                    "yes": True,
                    "no": False,
                    "nothing": None,
                },
            )
        ],
    },
    {
        "name": "containers",
        "content": "",
        "calls": [
            (
                "edit",
                {
                    "edits": [{"oldText": "a", "newText": "b"}],
                    "tags": ["x", "y"],
                    "empty_list": [],
                    "empty_obj": {},
                    "nested": {"a": [1, 2, {"b": None}], "c": "\u4e2d\u6587 \u00e9"},
                },
            )
        ],
    },
    {
        "name": "json_escapes_in_container",
        "content": "",
        "calls": [
            (
                "escapes",
                {
                    "obj": {"s": "quote\" back\\ nl\n tab\t ctl\u0001 del\x7f line\u2028sep slash/ \u4e2d\u6587"},
                    "list": ["a\"b", 1.5],
                },
            )
        ],
    },
    {
        "name": "strings_that_look_like_json",
        "content": "",
        "calls": [("note", {"num": "123", "flag": "true", "nothing": "null", "arr": "[1, 2]"})],
        "roundtrip": "schema",
    },
    {"name": "key_order", "content": "", "calls": [("order", {"z": 1, "a": 2, "m": 3})]},
    {
        "name": "tool_names",
        "content": "",
        "calls": [("web_search", {"query": "q"}), ("a-b.c", {}), ("Tool9", {"x": 1})],
    },
    {
        "name": "unicode_value",
        "content": "",
        "calls": [("say", {"text": "\u4e2d\u6587\u503c \u00e9moji \U0001F600"})],
    },
    {
        "name": "float_formats",
        "content": "",
        "calls": [("floats", {"a": 0.1, "b": 100000.0, "c": 1e16, "d": 1.5e300, "e": -0.0, "f": 1e-05})],
    },
    {
        "name": "whitespace_edges",
        "content": "",
        "calls": [("ws", {"a": "", "b": "\n", "c": " lead", "d": "trail\n", "e": "  both  "})],
    },
    {
        "name": "system_prompt_example",
        "content": "",
        "calls": [("read", {"path": "C:\\a\\b"})],
        "prefix": "Tool(correct skill call): ",
        "suffix": "\n```\n",
    },
    {
        "name": "prose_mentions_open_tag",
        "content": "",
        "calls": [("read", {"path": "a"})],
        "prefix": "see <tool_call> syntax:\n",
        "blocks": False,
        "roundtrip": False,
    },
    {
        "name": "invalid_block_before_valid",
        "content": "",
        "calls": [("read", {"path": "a"})],
        "prefix": "<tool_call>\nbroken\n</tool_call>\n",
        "blocks": False,
        "roundtrip": False,
    },
]



def _tool(name, properties, required):
    parameters = {"type": "object", "properties": properties}
    if required:
        parameters["required"] = required
    return {"type": "function", "function": {"name": name, "description": "d", "parameters": parameters}}


def _string():
    return {"type": "string"}


SCHEMA_TOOLS = [
    _tool("read", {"path": _string(), "offset": {"type": "integer"}}, ["path"]),
    _tool("write", {"path": _string(), "content": _string()}, ["path", "content"]),
    _tool(
        "exec",
        {"command": _string(), "timeout": {"type": "integer"}, "background": {"type": "boolean"}},
        ["command"],
    ),
    _tool(
        "note",
        {"text": _string(), "num": _string(), "flag": _string(), "nothing": _string(), "arr": _string()},
        [],
    ),
    _tool("edit", {"path": _string(), "edits": {"type": "array"}}, ["path", "edits"]),
    _tool(
        "cfg",
        {"opts": {"type": "object"}, "ratio": {"type": "number"}, "force": {"type": ["boolean", "null"]}},
        [],
    ),
    _tool("list", {"path": _string()}, []),
]


def _schema_case(name, text, expect, mode="lenient", needs_schema=False, truncated=None):
    case = {"name": name, "tools": SCHEMA_TOOLS, "input": text, "expect": expect, "mode": mode}
    if needs_schema:
        case["needs_schema"] = True
    if truncated is not None:
        case["truncated"] = truncated
    return case


SCHEMA_CASES = [
    _schema_case(
        "strict_string_stays_string",
        "\n<function=read>\n<parameter=path>\n123\n</parameter>\n<parameter=offset>\n22\n</parameter>\n</function>\n",
        {"name": "read", "arguments": {"path": "123", "offset": 22}},
        mode="strict",
    ),
    _schema_case(
        "strict_json_looking_strings_stay_strings",
        "<function=note>\n<parameter=num>\n123\n</parameter>\n<parameter=flag>\ntrue\n</parameter>\n"
        "<parameter=nothing>\nnull\n</parameter>\n<parameter=arr>\n[1, 2]\n</parameter>\n</function>",
        {"name": "note", "arguments": {"num": "123", "flag": "true", "nothing": "null", "arr": "[1, 2]"}},
        mode="strict",
    ),
    _schema_case(
        "strict_integer_and_boolean",
        "<function=exec>\n<parameter=command>\nls\n</parameter>\n<parameter=timeout>\n600\n</parameter>\n"
        "<parameter=background>\nTrue\n</parameter>\n</function>",
        {"name": "exec", "arguments": {"command": "ls", "timeout": 600, "background": True}},
        mode="strict",
    ),
    _schema_case(
        "strict_unconvertible_value_kept_as_text",
        "<function=exec>\n<parameter=command>\nls\n</parameter>\n<parameter=timeout>\nsoon\n</parameter>\n</function>",
        {"name": "exec", "arguments": {"command": "ls", "timeout": "soon"}},
        mode="strict",
    ),
    _schema_case(
        "strict_object_number_union_boolean",
        "<function=cfg>\n<parameter=opts>\n{\"a\": 1}\n</parameter>\n<parameter=ratio>\n0.5\n</parameter>\n"
        "<parameter=force>\nfalse\n</parameter>\n</function>",
        {"name": "cfg", "arguments": {"opts": {"a": 1}, "ratio": 0.5, "force": False}},
        mode="strict",
    ),
    _schema_case(
        "strict_unknown_tool_uses_heuristic",
        "<function=other>\n<parameter=x>\n123\n</parameter>\n<parameter=y>\nabc\n</parameter>\n</function>",
        {"name": "other", "arguments": {"x": 123, "y": "abc"}},
        mode="strict",
    ),
    _schema_case("strict_no_arguments_for_required_tool", "<function=read>\n</function>", None, mode="strict"),
    _schema_case(
        "strict_no_arguments_for_optional_tool",
        "<function=list>\n</function>",
        {"name": "list", "arguments": {}},
        mode="strict",
    ),
    _schema_case(
        "strict_missing_required_with_other_arguments_is_not_validated",
        "<function=write>\n<parameter=path>\na\n</parameter>\n</function>",
        {"name": "write", "arguments": {"path": "a"}},
    ),
    _schema_case(
        "literal_close_parameter_in_value",
        "\n<function=write>\n<parameter=path>\na.txt\n</parameter>\n<parameter=content>\nbefore </parameter> after\n"
        "</parameter>\n</function>\n",
        {"name": "write", "arguments": {"path": "a.txt", "content": "before </parameter> after"}},
        needs_schema=True,
    ),
    _schema_case(
        "literal_close_parameter_and_function_in_value",
        "<function=write>\n<parameter=path>\na\n</parameter>\n<parameter=content>\nx</parameter>\n</function>\ny\n"
        "</parameter>\n</function>",
        {"name": "write", "arguments": {"path": "a", "content": "x</parameter>\n</function>\ny"}},
        needs_schema=True,
    ),
    _schema_case(
        "value_mentions_declared_parameter_opener_is_ambiguous",
        "<function=write>\n<parameter=path>\na\n</parameter>\n<parameter=content>\nsee <parameter=path> docs\n"
        "</parameter>\n</function>",
        None,
    ),
    _schema_case(
        "value_mentions_undeclared_parameter_opener",
        "<function=write>\n<parameter=path>\na\n</parameter>\n<parameter=content>\nsee <parameter=other> docs\n"
        "</parameter>\n</function>",
        {"name": "write", "arguments": {"path": "a", "content": "see <parameter=other> docs"}},
        mode="strict",
    ),
    _schema_case(
        "missing_parameter_close_before_function_close",
        "<function=read>\n<parameter=path>\na.txt\n</function>",
        {"name": "read", "arguments": {"path": "a.txt"}},
        needs_schema=True,
    ),
    _schema_case(
        "missing_parameter_close_between_parameters",
        "<function=read>\n<parameter=path>\na.txt\n<parameter=offset>\n5\n</parameter>\n</function>",
        {"name": "read", "arguments": {"path": "a.txt", "offset": 5}},
    ),
    _schema_case(
        "value_flush_against_function_close",
        "<function=read>\n<parameter=path>\na.txt</function>",
        {"name": "read", "arguments": {"path": "a.txt"}},
        needs_schema=True,
    ),
    _schema_case(
        "truncated_function_close",
        "<function=read>\n<parameter=path>\na.txt\n</parameter>\n</func",
        {"name": "read", "arguments": {"path": "a.txt"}},
        needs_schema=True,
    ),
    _schema_case(
        "truncated_invoke_close",
        "<invoke name=\"read\">\n<parameter name=\"path\">a.txt</parameter>\n</invo",
        {"name": "read", "arguments": {"path": "a.txt"}},
        needs_schema=True,
    ),
    _schema_case(
        "truncated_inside_value",
        "<function=write>\n<parameter=path>\na.txt\n</parameter>\n<parameter=content>\nhello wor",
        None,
        truncated=True,
    ),
    _schema_case(
        "truncated_inside_next_opener",
        "<function=write>\n<parameter=path>\na.txt\n</parameter>\n<parameter=con",
        None,
        truncated=True,
    ),
    _schema_case(
        "truncated_inside_parameter_close",
        "<function=write>\n<parameter=path>\na.txt\n</parameter>\n<parameter=content>\nabc\n</param",
        None,
        truncated=True,
    ),
    _schema_case(
        "json_body",
        "<function=read>\n{\"path\": \"a.txt\", \"offset\": 3}\n</function>",
        {"name": "read", "arguments": {"path": "a.txt", "offset": 3}},
        needs_schema=True,
    ),
    _schema_case("json_body_wrong_type", "<function=read>\n{\"path\": 5}\n</function>", None, truncated=False),
    _schema_case("json_body_missing_required", "<function=read>\n{}\n</function>", None),
    _schema_case("hybrid_list_rejected", "\n<function=list> \"\": {\"path\": \".\"}}\n", None, truncated=False),
    _schema_case("hybrid_read_rejected", "\n<function=read> \"\": {\"path\": \".\"}}\n", None, truncated=False),
    _schema_case(
        "lenient_candidate_missing_required",
        "<function=write>\n<parameter=path>\na\n</parameter>\n</func",
        None,
        truncated=False,
    ),
    _schema_case(
        "lenient_candidate_unknown_tool",
        "<function=nope>\n<parameter=x>\n1\n</parameter>\n</func",
        None,
    ),
    _schema_case(
        "lenient_candidate_unconvertible_value",
        "<function=exec>\n<parameter=command>\nls\n</parameter>\n<parameter=timeout>\nsoon\n</parameter>\n</func",
        None,
    ),
    _schema_case(
        "lenient_candidate_duplicate_key",
        "<function=read>\n<parameter=path>\na\n</parameter>\n<parameter=path>\nb\n</parameter>\n</func",
        None,
    ),
]

INDEX_CASES = [
    {
        "name": "declaration_shapes",
        "tools": [
            _tool(
                "u",
                {
                    "s": {"type": ["string", "null"]},
                    "i": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "mixed": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
                    "e": {"enum": ["a", "b"]},
                    "multi": {"type": ["integer", "string"]},
                    "odd": {"type": "text"},
                },
                ["s"],
            ),
            {"name": "flat", "parameters": {"properties": {"x": {"type": "boolean"}}}},
            {"name": "anth", "input_schema": {"properties": {"a": {"type": "number"}}, "required": ["a"]}},
            {"type": "function", "function": {"name": "bare"}},
            "not a tool",
            {"type": "function", "function": {"description": "no name"}},
        ],
        "types": {
            "u": {"s": "string", "i": "integer", "mixed": "", "e": "", "multi": "", "odd": ""},
            "flat": {"x": "boolean"},
            "anth": {"a": "number"},
            "bare": {},
        },
        "required": {"u": ["s"], "anth": ["a"]},
    },
    {"name": "not_an_array", "tools": {"a": 1}, "types": {}, "required": {}},
]
