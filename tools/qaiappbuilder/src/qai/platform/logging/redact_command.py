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
the SPACE-separated flag form: ``--token abc``, ``--password abc``, ``-p abc`` is NOT
handled on purpose (``-p`` means a port or a path far more often than a password).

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
_FLAG_VALUE = re.compile(
    rf"""(?ix)
    (?P<flag>(?<![\w-])--?(?:[a-z0-9]+[_-])*(?:{_FLAG_NAMES}))   # --token  --db-password  -token
    (?P<sep>\s+|=)
    (?P<value>"[^"]*"|'[^']*'|[^\s"'][^\s]*)
    """
)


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
        text = " ".join(text.split())  # a multi-line script becomes one log line
        if len(text) > max_chars:
            return f"{text[:max_chars]}…(+{len(text) - max_chars})"
        return text
    except Exception:  # noqa: BLE001 - a diagnostic must never fail the thing it observes
        return "<command not logged>"
