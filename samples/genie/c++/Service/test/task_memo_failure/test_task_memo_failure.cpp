#include <cstdio>
#include <string>

#include "task_memo_builder.h"

static int g_fail = 0;
static int g_total = 0;

#define CHECK(cond)                                                                   \
    do {                                                                              \
        ++g_total;                                                                    \
        if (!(cond)) {                                                                \
            ++g_fail;                                                                 \
            std::printf("FAIL line %d: %s\n", __LINE__, #cond);                       \
        }                                                                             \
    } while (0)

static bool Fails(const std::string &s) { return TaskMemoBuilder::LooksLikeToolFailure(s); }

int main()
{
    const std::string tool_error = "[tool_error] glob: directory not found: C:/Qualcomm/AIStack/QAIRT/2.48.40.260702/qtgen";
    CHECK(Fails(tool_error));
    CHECK(TaskMemoBuilder::FirstFailureLine(tool_error) == tool_error);
    CHECK(Fails("[guardrail_blocked] exec: command rejected by policy"));
    CHECK(Fails("[tool_disabled] web_fetch is disabled"));
    CHECK(Fails("\n  \t[tool_error] read: file not found"));
    CHECK(Fails("<tool_response>\n[tool_error] read: file not found\n</tool_response>"));
    CHECK(Fails("<tool_response>\n<tool_response>\n[tool_error] x\n</tool_response>\n</tool_response>"));
    CHECK(TaskMemoBuilder::FirstFailureLine("<tool_response>\n[tool_error] read: file not found\n</tool_response>") ==
          "[tool_error] read: file not found");
    CHECK(TaskMemoBuilder::FirstFailureLine("[tool_error]\nsecond line detail") == "[tool_error]");

    const std::string long_line = "[tool_error] " + std::string(300, 'x');
    const std::string clipped = TaskMemoBuilder::FirstFailureLine(long_line);
    CHECK(!clipped.empty() && clipped.size() <= 110 && clipped.rfind("[tool_error]", 0) == 0);

    CHECK(!Fails("(no files matched pattern: **/*.py. glob lists FILES only -- empty or directory-only subtrees yield no matches; use an exec listing such as `dir`/`ls` to see directories.)"));
    CHECK(!Fails("hello world\nall good"));
    CHECK(!Fails(""));
    CHECK(!Fails("   \n"));
    CHECK(!Fails("<tool_response>\n</tool_response>"));
    CHECK(!Fails("The docs say a [tool_error] prefix marks failures.\nnothing else"));
    CHECK(!Fails("line one\n[tool_error] appears only on the second line"));
    CHECK(!Fails("[tool_errors] plural is not the marker"));
    CHECK(!Fails("[tool_error without closing bracket"));

    CHECK(Fails("Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad"));
    CHECK(Fails("output\n[exit code: 1]"));
    CHECK(!Fails("output\n[exit code: 0]"));
    CHECK(TaskMemoBuilder::FirstFailureLine("Traceback (most recent call last):\n  File \"x.py\", line 1\nValueError: bad") ==
          "ValueError: bad");
    CHECK(TaskMemoBuilder::FirstFailureLine("hello") == "");

    std::printf("%s (%d/%d)\n", g_fail == 0 ? "ALL PASS" : "FAILED", g_total - g_fail, g_total);
    return g_fail == 0 ? 0 : 1;
}
