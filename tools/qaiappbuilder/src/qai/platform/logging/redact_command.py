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

from qai.platform.logging.redact_log import MASK, redact_log_text

__all__ = ["MAX_COMMAND_CHARS", "redact_command"]

#: A command line identifies a call; it does not need to reproduce a script body.
MAX_COMMAND_CHARS = 300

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
# or a path everywhere else). Scoped to one command of a pipeline / ``&&`` chain.
_SAME_COMMAND = r"[^;&|\n]*?"
#: ``curl -u user:pw`` / ``curl --user user:pw`` (also wget / http): the part after ``:``.
_USER_PASS = re.compile(
    rf"""(?ix)
    (?P<head>\b(?:curl|wget|http|https){_SAME_COMMAND}(?<![\w-])(?:-u|--user|--proxy-user)(?:\s*=?\s*))
    (?P<q>["']?)(?P<user>[^\s:"']+):(?P<pw>[^\s"']+)(?P=q)
    """
)
#: ``mysql -pS3cret`` (attached: ``-p secret`` would be the database name, mysql prompts).
#: Only the lower-case ``-p``: ``-P3306`` is the PORT.
_MYSQL_P = re.compile(
    rf"(?i)(\b(?:mysql|mysqldump|mysqladmin|mariadb|mariadb-dump){_SAME_COMMAND}(?<![\w-])(?-i:-p))"
    r"(?P<pw>\"[^\"]*\"|'[^']*'|[^\s\"']+)"
)
#: ``docker login -p x`` / ``sshpass -p x`` (also podman / nerdctl / helm registry login).
_LOGIN_P = re.compile(
    rf"(?i)(\b(?:(?:docker|podman|nerdctl|buildah)\s+login|helm\s+registry\s+login|sshpass)"
    rf"{_SAME_COMMAND}(?<![\w-])-p(?:\s+|=))"
    r"(?P<pw>\"[^\"]*\"|'[^']*'|[^\s\"']+)"
)


def _mask_pw(match: re.Match[str]) -> str:
    pw = match.group("pw")
    masked = pw[0] + MASK + pw[0] if pw[:1] in "\"'" else MASK
    return f"{match.group(1)}{masked}"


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
        text = redact_log_text(str(command))
        text = _FLAG_VALUE.sub(_mask_flag, text)
        text = _USER_PASS.sub(
            lambda m: f"{m.group('head')}{m.group('q')}{m.group('user')}:{MASK}{m.group('q')}",
            text,
        )
        text = _MYSQL_P.sub(_mask_pw, text)
        text = _LOGIN_P.sub(_mask_pw, text)
        text = " ".join(text.split())  # a multi-line script becomes one log line
        if len(text) > max_chars:
            return f"{text[:max_chars]}…(+{len(text) - max_chars})"
        return text
    except Exception:  # noqa: BLE001 - a diagnostic must never fail the thing it observes
        return "<command not logged>"
