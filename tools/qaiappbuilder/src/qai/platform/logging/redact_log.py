# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Mask credentials in log text before it leaves the machine.

Used by the "copy / export backend log" support feature: the user pastes the
result into an e-mail or a ticket, so anything that could act as a credential
is replaced with ``***`` first. Deliberately over-eager (a false positive only
hides a harmless value); ordinary log text is left untouched.
"""

from __future__ import annotations

import re

__all__ = ["MASK", "redact_log_text"]

MASK = "***"

# ``Authorization: Bearer <tok>`` / ``Bearer <tok>`` anywhere in a line.
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")

# key=value / key: value / "key": "value" for credential-like key names.
_KEYS = (
    r"api[_-]?key|apikey|access[_-]?key|secret[_-]?key|client[_-]?secret|secret|"
    r"password|passwd|pwd|token|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"session[_-]?token|auth[_-]?token|authorization|cookie|set-cookie|x-api-key|"
    r"private[_-]?key|credential|credentials|jwt|"
    # signed download URLs (S3 / Azure SAS / GitHub release assets)
    r"sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token"
)
_KEY_VALUE = re.compile(
    rf"""(?ix)
    (?P<key>["']?\b(?:{_KEYS})\b\\?["']?)      # the key, optionally quoted
    (?P<sep>\s*[:=]\s*)                     # = or :
    (?P<value>\\"[^"\\]*\\"|"[^"]*"|'[^']*'|[^\s,;&"}}\]]+)  # quoted value or a bare token
    """
)

# A prefixed variable / field name ENDING in a secret word: ``HF_TOKEN=``, ``DB_PASSWORD=``,
# ``AWS_SECRET_ACCESS_KEY=``, ``$env:QAI_API_KEY = "..."``. ``_KEYS`` above needs a word
# boundary before the secret word, and ``_`` is a word character, so it never sees these.
# Only the LAST segment counts and it is singular: ``max_tokens=`` / ``prompt_tokens=`` (token
# COUNTS, all over this log) and ``token_backend=`` stay readable.
_SECRET_SUFFIX = (
    r"token|secret|secret[_-]?key|secret[_-]?access[_-]?key|access[_-]?key|api[_-]?key|apikey|"
    r"password|passwd|pwd|private[_-]?key|credential|credentials|auth"
)
# ``PGPASSWORD`` / ``MYSQLPASSWORD``: these two words end a name with no separator before them.
_FUSED_SUFFIX = r"password|passwd"
# ``GITLAB_PAT=`` / ``GH_PAT=``: a personal access token. A bare ``_pat`` suffix is NOT enough
# (``glob_pat=**/*.py``, ``search_pat=``, ``ignore_pat=`` are patterns), so ``pat`` only counts
# after a vendor word.
_PAT_VENDOR = r"gh|github|gitlab|azure|ado|bitbucket|npm|pypi|hf|docker|sonar|jira|linear"
# ``OPENAI_KEY=`` / ``STRIPE_KEY=``: a bare ``_key`` is NOT a secret suffix (``checkpoint_key``,
# ``dedup_key``, ``month_key`` are all over the log), but ``_key`` after a provider or
# credential word is.
_PROVIDER_KEY_NAME = (
    r"openai|anthropic|azure|aws|gcp|google|gemini|cohere|mistral|groq|deepseek|dashscope|"
    r"qwen|moonshot|zhipu|hf|huggingface|github|gitlab|stripe|twilio|sendgrid|slack|discord|"
    r"telegram|openrouter|replicate|pinecone|ssh|gpg|pgp|license|secret|auth|private|access"
)
_PREFIXED_KEY_VALUE = re.compile(
    rf"""(?ix)
    (?P<key>["']?(?<![A-Za-z0-9_-])[A-Za-z0-9_-]*
      (?:[_-](?:{_SECRET_SUFFIX})|{_FUSED_SUFFIX}
        |(?<![A-Za-z0-9])(?:{_PROVIDER_KEY_NAME})[_-]?key
        |(?<![A-Za-z0-9])(?:{_PAT_VENDOR})[_-]?pat)
      (?![A-Za-z0-9_-])\\?["']?)              # optionally quoted (a JSON key, maybe escaped)
    (?P<sep>\s*[:=]\s*)
    (?P<value>\\"[^"\\]*\\"|"[^"]*"|'[^']*'|[^\s,;&"}}\]]+)
    """
)
#: Values that are a flag's state, not a secret (``has_api_key=True``, ``use_auth=1``).
_NOT_SECRET = frozenset({"true", "false", "none", "null", "0", "1", ""})

# Provider-style secret keys (OpenAI / Anthropic / DashScope "sk-...", GitHub, Slack, AWS).
_PROVIDER_KEYS = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"
)

# JSON Web Tokens: three base64url segments, the first starting with "eyJ".
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")

# Credentials embedded in a URL: scheme://user:password@host
# The scheme is anchored with a look-behind, not ``\b``: with ``\b`` a long run such as
# ``a-a-a-...`` (no ``://`` in it) is retried from every ``-`` - quadratic (40 KB = 4 s on the
# event loop). The look-behind lets only the START of a token begin a match: linear.
_URL_CREDENTIALS = re.compile(
    r"(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@"
)

# ``Authorization: Basic dXNlcjpwYXNz`` (also Digest / NTLM / Negotiate): the credential is the
# word AFTER the scheme. ``_KEY_VALUE`` alone masks the scheme word and leaves the base64
# ``user:password`` readable. Anchored on the header name, so prose ("Basic configuration
# loaded") is untouched.
_AUTH_SCHEME = re.compile(
    r"""(?ix)
    (?P<head>authorization["']?\s*[:=]\s*["']?)
    (?P<scheme>basic|digest|negotiate|ntlm)\s+
    (?P<cred>[^\s"',;]+)
    """
)


def _mask_value(match: re.Match[str]) -> str:
    value = match.group("value")
    if value.strip("\"'").lower() in _NOT_SECRET or value.strip("\"'") == MASK:
        return match.group(0)
    masked = value[0] + MASK + value[0] if value[:1] in "\"'" else MASK
    return f"{match.group('key')}{match.group('sep')}{masked}"


def redact_log_text(text: str) -> str:
    """Return ``text`` with credentials masked.

    Covers bearer tokens, keyed secrets, provider keys, JWTs and URL credentials.
    """
    text = _URL_CREDENTIALS.sub(rf"\1{MASK}:{MASK}@", text)
    text = _JWT.sub(MASK, text)
    text = _PROVIDER_KEYS.sub(MASK, text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MASK}", text)
    text = _AUTH_SCHEME.sub(lambda m: f"{m.group('head')}{m.group('scheme')} {MASK}", text)
    text = _PREFIXED_KEY_VALUE.sub(_mask_value, text)
    return _KEY_VALUE.sub(_mask_value, text)
