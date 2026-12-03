# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Make a shell command safe and short enough to write to the service log.

The ``exec`` tool runs whatever command the model wrote, and credentials end up in
command lines in ways the argument-name check in ``_tool_call_log`` cannot see:
``pip install --token abc``, ``set API_KEY=...``, ``curl -H "Authorization: Bearer ..."``,
``git clone https://user:pw@host``. The log is pasted into e-mails and tickets, so such a
value must not reach it.

:func:`redact_log_text` (the "copy log" masker) already covers ``key=value``, bearer
tokens, provider keys, JWTs and URL credentials. What it misses, and this module adds, is
the SPACE-separated flag form: ``--token abc``, ``--password abc``, and the short flags
that are a password only for one command: ``curl -u user:pw``, ``mysql -pS3cret``,
``docker login -p x``, ``sshpass -p x``. A bare ``-p abc`` elsewhere is NOT masked on
purpose (``-p`` means a port or a path far more often than a password).

Over-eager on purpose: a false positive hides a harmless value; a miss leaks a secret.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from qai.platform.logging.redact_log import MASK, redact_log_text

__all__ = ["MAX_COMMAND_CHARS", "SCAN_LIMIT_CHARS", "redact_command"]

#: A command line identifies a call; it does not need to reproduce a script body.
MAX_COMMAND_CHARS = 300

#: How much of a command is looked at for secrets at all. Everything past it is dropped BEFORE
#: the masking rules run, so no rule - present or added later - can cost more than this many
#: characters of work, whatever the model wrote (a 100 KB one-line URL list, say). A real
#: command is a few hundred characters; the log only ever shows ``MAX_COMMAND_CHARS`` of it.
SCAN_LIMIT_CHARS = 4096

# ``--token abc`` / ``--api-key abc`` / ``--password=abc`` (the ``=`` form is also handled by
# redact_log_text, repeated here so the two stay correct when used alone).
_FLAG_NAMES = (
    r"api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret|secret|"
    r"password|passwd|pwd|pass|token|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"session[_-]?token|private[_-]?key|credential|credentials|authorization|cookie"
)
# ``--max-token 512`` / ``--num-tokens`` / ``--total-token``: a token COUNT, not a credential.
_COUNT_WORDS = r"max|min|num|total|prompt|completion|cache|reasoning"
_FLAG_VALUE = re.compile(
    rf"""(?ix)
    (?P<flag>(?<![\w-])--?(?!(?:{_COUNT_WORDS})[_-])
        (?:[a-z0-9]+[_-])*(?:{_FLAG_NAMES}))   # --token  --db-password  -token
    (?P<sep>\s+|=)
    (?P<value>"[^"]*"|'[^']*'|[^\s"'][^\s]*)
    """
)


# Short flags that ARE a password, but only for the command that defines them (``-p`` is a port
# or a path everywhere else). Each rule is a COMMAND word, the flag, and the flag's value.
#
# Scoped to one command of a pipeline / ``&&`` chain, and scanned ONCE per segment (see
# ``_scoped_sub``): the earlier "command ... lazily ... flag" regexes restarted from every
# command word and ran to the end of the segment each time, so a line with many ``http``
# (every URL has one) and no ``-u`` took quadratic time - 59 KB of URLs, 5 s on the event loop.
_SEGMENT_END = re.compile(r"[;&|\n]")

#: ``curl -u user:pw`` / ``curl --user user:pw`` (also wget): the part after ``:``.
_USER_PASS_CMD = re.compile(r"(?i)\b(?:curl|wget)")
_USER_PASS_FLAG = re.compile(r"(?<![\w-])(?:-u|--user|--proxy-user)")  # case-sensitive
_USER_PASS_VALUE = re.compile(
    r"""(?P<sep>\s*=?\s*)(?P<q>["']?)(?P<user>[^\s:"']+):(?P<pw>[^\s"']+)(?P=q)"""
)
#: curl only: ``-U user:pw`` is the PROXY credential there, but ``wget -U`` is the user agent.
_CURL_CMD = re.compile(r"(?i)\bcurl")
_CURL_U_FLAG = re.compile(r"(?<![\w-])-U")
#: HTTPie: ``http -a user:pw`` / ``https --auth user:pw``. The command word must be followed by
#: whitespace and not be part of a URL: ``https://host`` has an ``http`` in every URL.
_HTTPIE_CMD = re.compile(r"(?i)(?<![\w:/.-])https?(?=\s)")
_HTTPIE_FLAG = re.compile(r"(?<![\w-])(?:-a|--auth)")

_PW_VALUE_ATTACHED = re.compile(r"""(?P<pw>"[^"]*"|'[^']*'|[^\s"']+)""")
#: ``mysql -pS3cret`` (attached: ``-p secret`` would be the database name, mysql prompts).
#: Only the lower-case ``-p``: ``-P3306`` is the PORT.
_MYSQL_CMD = re.compile(r"(?i)\b(?:mysql|mysqldump|mysqladmin|mariadb|mariadb-dump)")
_MYSQL_FLAG = re.compile(r"(?<![\w-])-p")
#: ``docker login -p x`` / ``sshpass -p x`` (also podman / nerdctl / helm registry login).
#: ``sshpass -P`` is the prompt text, so the flag is case-sensitive here too.
_LOGIN_CMD = re.compile(
    r"(?i)\b(?:(?:docker|podman|nerdctl|buildah)\s+login|helm\s+registry\s+login|sshpass)"
)
_LOGIN_FLAG = re.compile(r"(?<![\w-])-p(?:\s+|=)")


def _scoped_sub(
    text: str,
    command: re.Pattern[str],
    flag: re.Pattern[str],
    value: re.Pattern[str],
    repl: Callable[[re.Match[str]], str],
) -> str:
    """Mask ``value`` after ``flag`` where ``flag`` follows ``command`` in the same segment.

    Linear: after the FIRST command word of a segment the whole rest of the segment is
    scanned once for the flag (any later command word of that segment would scan the same
    text), then the search resumes at the next segment. A value may run past the segment
    end (``-u 'user:pa&ss'``): only the flag is limited to the segment, not what it masks.
    """
    out: list[str] = []
    pos = 0  # text[:pos] is already in ``out``
    scan = 0  # where to look for the next command word
    n = len(text)
    while True:
        cm = command.search(text, scan)
        if cm is None:
            break
        end = _SEGMENT_END.search(text, cm.end())
        seg_end = end.start() if end else n
        i = cm.end()
        while i < seg_end:
            fm = flag.search(text, i, seg_end)
            if fm is None:
                break
            vm = value.match(text, fm.end())
            if vm is None:
                i = fm.end()
                continue
            out.append(text[pos : vm.start()])
            out.append(repl(vm))
            pos = i = vm.end()
        scan = max(seg_end, i)  # strictly beyond this command word: terminates
    out.append(text[pos:])
    return "".join(out)


def _mask_user_pass(m: re.Match[str]) -> str:
    return f"{m.group('sep')}{m.group('q')}{m.group('user')}:{MASK}{m.group('q')}"


def _mask_pw(m: re.Match[str]) -> str:
    pw = m.group("pw")
    return pw[0] + MASK + pw[0] if pw[:1] in "\"'" else MASK


def _mask_short_flags(text: str) -> str:
    """Mask the command-scoped short flags (``curl -u``, ``mysql -p``, ``docker login -p`` ...)."""
    text = _scoped_sub(text, _USER_PASS_CMD, _USER_PASS_FLAG, _USER_PASS_VALUE, _mask_user_pass)
    text = _scoped_sub(text, _CURL_CMD, _CURL_U_FLAG, _USER_PASS_VALUE, _mask_user_pass)
    text = _scoped_sub(text, _HTTPIE_CMD, _HTTPIE_FLAG, _USER_PASS_VALUE, _mask_user_pass)
    text = _scoped_sub(text, _MYSQL_CMD, _MYSQL_FLAG, _PW_VALUE_ATTACHED, _mask_pw)
    return _scoped_sub(text, _LOGIN_CMD, _LOGIN_FLAG, _PW_VALUE_ATTACHED, _mask_pw)


def _mask_flag(match: re.Match[str]) -> str:
    value = match.group("value")
    # keep a leading flag-looking word (``--token --verbose``): it is not the value
    if value.startswith("-") and match.group("sep").strip() == "":
        return match.group(0)
    masked = value[0] + MASK + value[0] if value[:1] in "\"'" else MASK
    return f"{match.group('flag')}{match.group('sep')}{masked}"


def redact_command(command: str, *, max_chars: int = MAX_COMMAND_CHARS) -> str:
    """Return ``command`` with credentials masked and cut to ``max_chars``.

    Never raises: a command that cannot be processed comes back as a placeholder.
    """
    try:
        raw = str(command)
        head = raw[:SCAN_LIMIT_CHARS]
        cut_mid_word = (
            len(raw) > SCAN_LIMIT_CHARS
            and not head[-1:].isspace()
            and not raw[SCAN_LIMIT_CHARS].isspace()
        )
        if cut_mid_word:
            # the cut fell inside a word: drop that word, so half a secret never reaches the log
            words = head.rsplit(None, 1)
            head = words[0] if len(words) > 1 else ""
        unscanned = len(raw) - len(head)  # everything not looked at, the dropped word included
        text = redact_log_text(head)
        text = _FLAG_VALUE.sub(_mask_flag, text)
        text = _mask_short_flags(text)
        text = " ".join(text.split())  # a multi-line script becomes one log line
        dropped = max(0, len(text) - max_chars) + unscanned
        if dropped:
            return f"{text[:max_chars]}…(+{dropped})"
        return text
    except Exception:  # noqa: BLE001 - a diagnostic must never fail the thing it observes
        return "<command not logged>"
