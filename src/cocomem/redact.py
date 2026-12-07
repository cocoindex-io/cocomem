"""Secret patterns. Every text that is stored goes through ``redact`` first.

Redaction runs on the full text, before any cap, so a cap cannot cut a secret in a way
that hides it from the patterns.
"""

from __future__ import annotations

import re

REDACTED = "[redacted]"

# A private-key block. One with no end marker is redacted to the end of the text.
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
    r".*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)

# Each token pattern starts with its literal prefix, so the regex engine can skip to it.
# The look-behind after the prefix rejects a match that starts inside a word ("task-...").
# A key holds a digit; a hyphenated name that starts with "sk-" need not.
_SK_TOKEN = re.compile(r"sk-(?<![A-Za-z0-9]sk-)(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}")
_GITHUB_TOKEN = re.compile(
    r"gh(?<![A-Za-z0-9_]gh)[pousr]_[A-Za-z0-9]{30,}"
    r"|github_pat_(?<![A-Za-z0-9_]github_pat_)[A-Za-z0-9_]{30,}"
)
_GITHUB_PREFIXES = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_")
_AWS_KEY = re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])")

# "Bearer <token>". The token must hold a digit, so prose such as "Bearer authentication"
# is left alone.
_BEARER = re.compile(r"\b([Bb]earer[ \t]+)(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{16,}")

# NAME_KEY=value, TOKEN=value, SECRET=value, PASSWORD=value: upper-case names, as in a
# shell or an env file. The name is kept; the value is replaced.
_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"((?:[A-Z0-9_]*_KEY|[A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD))[ \t]*=(?!=)[ \t]*)"
    r"(?:"
    r'\\"(?:(?!\\").)+\\"'  # a quoted value inside a JSON string
    r'|"[^"\n]+"'
    r"|'[^'\n]+'"
    r"|[^\s\"'`]+"
    r")"
)
_ASSIGNMENT_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def redact(text: str) -> str:
    """Replace known secret formats in ``text`` with ``[redacted]``.

    Each pattern is tried only when a cheap substring check says it can match, because
    most texts hold no secret and this runs on every stored text.
    """
    if "PRIVATE KEY" in text:
        text = _PRIVATE_KEY.sub(REDACTED, text)
    if "sk-" in text:
        text = _SK_TOKEN.sub(REDACTED, text)
    if any(prefix in text for prefix in _GITHUB_PREFIXES):
        text = _GITHUB_TOKEN.sub(REDACTED, text)
    if "AKIA" in text or "ASIA" in text:
        text = _AWS_KEY.sub(REDACTED, text)
    if "earer" in text:
        text = _BEARER.sub(rf"\g<1>{REDACTED}", text)
    if "=" in text and any(word in text for word in _ASSIGNMENT_WORDS):
        text = _ASSIGNMENT.sub(rf"\g<1>{REDACTED}", text)
    return text
