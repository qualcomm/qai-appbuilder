#=============================================================================
#
# Copyright (c) 2025, Qualcomm Innovation Center, Inc. All rights reserved.
#
# SPDX-License-Identifier: BSD-3-Clause
#
#=============================================================================

import argparse
import json
import pathlib
import re
import sys

import jinja2

import fixtures

HERE = pathlib.Path(__file__).resolve().parent
SERVICE = HERE.parents[1]
CONFIG_HEADER = SERVICE / "src" / "GenieAPIService" / "src" / "model" / "model_instance_config.h"
VARIANTS = ("service", "service_ascii", "inline", "stringified")


def tojson(x, ensure_ascii=False, indent=None, separators=None, sort_keys=False):
    return json.dumps(x, ensure_ascii=ensure_ascii, indent=indent, separators=separators, sort_keys=sort_keys)


def raise_exception(message):
    raise jinja2.exceptions.TemplateError(message)


def load_template():
    env = jinja2.Environment(trim_blocks=True, lstrip_blocks=True, extensions=["jinja2.ext.loopcontrols"])
    env.filters["tojson"] = tojson
    env.globals["raise_exception"] = raise_exception
    return env.from_string((HERE / "ornith_gguf_chat_template.jinja").read_text(encoding="utf-8"))


def render_assistant(template, content, calls):
    assistant = {"role": "assistant", "content": content}
    tool_calls = []
    for name, args in calls:
        function = {"name": name}
        if args is not None:
            function["arguments"] = args
        tool_calls.append({"type": "function", "function": function})
    if tool_calls:
        assistant["tool_calls"] = tool_calls
    messages = [
        {"role": "user", "content": "q1"},
        assistant,
        {"role": "tool", "content": "r"},
        {"role": "user", "content": "q2"},
    ]
    text = template.render(messages=messages, add_generation_prompt=False)
    marker = "<|im_start|>assistant\n"
    start = text.index(marker) + len(marker)
    end = text.index("<|im_end|>\n", start)
    return text[start:end]


def internal_block(name, args, variant):
    name_text = json.dumps(name)
    if args is None:
        body = "{\"name\": " + name_text + "}"
    else:
        if variant == "service":
            args_text = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        elif variant == "service_ascii":
            args_text = json.dumps(args, ensure_ascii=True, separators=(",", ":"))
        elif variant == "inline":
            args_text = json.dumps(args, ensure_ascii=False)
        else:
            args_text = json.dumps(json.dumps(args, ensure_ascii=True))
        body = "{\"name\": " + name_text + ", \"arguments\": " + args_text + "}"
    if variant == "inline":
        return "<tool_call>" + body + "</tool_call>"
    return "<tool_call>\n" + body + "\n</tool_call>"


def build_cases(template):
    cases = []
    for spec in fixtures.RENDER_CASES:
        expected_core = render_assistant(template, spec["content"], spec["calls"])
        prefix = spec.get("prefix", "")
        suffix = spec.get("suffix", "")
        expected = prefix + expected_core + suffix
        normalized_calls = [
            {"name": name, "arguments": {} if args is None else args} for name, args in spec["calls"]
        ]
        for variant in VARIANTS:
            blocks = "\n".join(internal_block(name, args, variant) for name, args in spec["calls"])
            separator = "\n\n" if spec["content"] else ""
            cases.append(
                {
                    "name": spec["name"] + "/" + variant,
                    "input": prefix + spec["content"] + separator + blocks + suffix,
                    "expected": expected,
                    "calls": normalized_calls,
                    "blocks": spec.get("blocks", True),
                    "roundtrip": spec.get("roundtrip", True),
                }
            )
    return cases


def check_instruction_text(template):
    header = CONFIG_HEADER.read_text(encoding="utf-8-sig")
    match = re.search(r"std::string xml_tool_prompt_template_ = (.*?);", header, re.S)
    if not match:
        return "xml_tool_prompt_template_ not found in " + str(CONFIG_HEADER)
    pieces = re.findall(r'"((?:[^"\\]|\\.)*)"', match.group(1))
    literal = "".join(json.loads('"' + piece + '"') for piece in pieces)

    rendered = template.render(
        messages=[{"role": "user", "content": "q"}],
        tools=[{"a": 1}],
        add_generation_prompt=False,
    )
    marker = "<|im_start|>system\n"
    start = rendered.index(marker) + len(marker)
    core = rendered[start:rendered.index("<|im_end|>\n", start)]
    if core.count('{"a": 1}') != 1:
        return "official system block does not contain the tool line exactly once"
    expected = "\n" + core.replace('{"a": 1}', "{tool_descs}") + "\n"
    if literal != expected:
        for index, (a, b) in enumerate(zip(literal, expected)):
            if a != b:
                return "xml_tool_prompt_template_ differs at char %d: %r vs %r" % (index, literal[index:index + 40], expected[index:index + 40])
        return "xml_tool_prompt_template_ length differs: %d vs %d" % (len(literal), len(expected))
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    template = load_template()
    error = check_instruction_text(template)
    if error:
        print("INSTRUCTION TEXT MISMATCH: " + error)
        return 1
    print("INSTRUCTION TEXT OK")

    cases = build_cases(template)
    payload = {
        "cases": cases,
        "parse": fixtures.PARSE_CASES,
        "schema": fixtures.SCHEMA_CASES,
        "index": fixtures.INDEX_CASES,
        "preserve": fixtures.PRESERVE_CASES,
        "refuse": fixtures.REFUSE_CASES,
        "is_xml_format": fixtures.IS_XML_FORMAT_CASES,
    }
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=True, indent=1), encoding="utf-8")
    print("wrote %d golden cases to %s" % (len(cases), out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
