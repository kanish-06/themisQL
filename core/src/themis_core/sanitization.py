"""Deterministic error sanitization for model feedback, logs and the API.

The goal is to preserve the useful failure class and SQLSTATE while removing
connection details, filesystem paths and row values. This module has no database
or LLM dependencies so the executor and the repair loop can share it.
"""

from __future__ import annotations

import re

_DEFAULT_MAX_LENGTH = 500

_DSN = re.compile(r"postgres(?:ql)?://[^\s]+", re.IGNORECASE)
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b")
_HOST_ASSIGNMENT = re.compile(r"(?i)\b(host|hostaddr|server|hostname)\s*=\s*(\"[^\"]*\"|\S+)")
_HOST_PHRASE = re.compile(r"(?i)\b(host(?:\s+name)?|server)\s+\"[^\"]+\"")
_WINDOWS_PATH = re.compile(r"\b[A-Za-z]:\\[^\s\"]+")
_POSIX_PATH = re.compile(r"(?<![\w:/])(?:/[A-Za-z0-9_.-]+){2,}/?")
_KEY_VALUE = re.compile(r"(?i)(key\s*\([^)]*\)\s*=\s*\()[^)]*(\))")
_INVALID_INPUT_VALUE = re.compile(r"(?i)(invalid input syntax for type [^:]+:\s*)\"[^\"]*\"")
_DETAIL_SECTION = re.compile(r"(?i)\b(?:detail|context|statement)\s*:\s*.*")
_SQL_LINE_ECHO = re.compile(r"(?i)\bline\s+\d+\s*:\s*.*")


def sanitize_error(message: str, *, max_length: int = _DEFAULT_MAX_LENGTH) -> str:
    """Return a single-line, bounded, secret-free error string.

    Hosts, DSNs, absolute paths, duplicate-key row values, ``DETAIL``/``CONTEXT``
    payloads, invalid-input literals and SQL line echoes are redacted. Ordinary
    diagnostics such as ``column "x" does not exist`` remain readable.
    """

    if max_length < 1:
        raise ValueError("max_length must be at least 1")

    text = " ".join(str(message).split())
    if not text:
        return "unknown error"

    text = _DSN.sub("postgresql://<redacted>", text)
    text = _IPV4.sub("<host>", text)
    text = _HOST_ASSIGNMENT.sub(lambda match: f"{match.group(1)}=<redacted>", text)
    text = _HOST_PHRASE.sub(lambda match: f'{match.group(1)} "<redacted>"', text)
    text = _WINDOWS_PATH.sub("<path>", text)
    text = _POSIX_PATH.sub("<path>", text)
    text = _KEY_VALUE.sub(r"\1<redacted>\2", text)
    text = _INVALID_INPUT_VALUE.sub(r'\1"<redacted>"', text)
    text = _DETAIL_SECTION.sub("", text)
    text = _SQL_LINE_ECHO.sub("", text)
    text = " ".join(text.split())
    return text[:max_length] or "unknown error"
