"""Sanitization of schema comments and sample values for prompt safety (M4).

Length caps + stripping of prompt-injection patterns before storing or
rendering in prompts. Plan §5.1.
"""

from __future__ import annotations

import re

# Maximum length for any comment or sample value rendered in prompts
MAX_COMMENT_LEN = 300
MAX_SAMPLE_VALUE_LEN = 100

# Patterns that indicate potential prompt injection attempts
INJECTION_PATTERNS = [
    # Instruction overrides
    r"(?i)ignore\s+(?:previous|above|all)\s+(?:instructions?|prompts?|rules?)",
    r"(?i)disregard\s+(?:previous|above|all)\s+(?:instructions?|prompts?|rules?)",
    r"(?i)forget\s+(?:previous|above|all)\s+(?:instructions?|prompts?|rules?)",
    # Role manipulation
    r"(?i)you\s+are\s+(?:now|an?)\s+(?:admin|root|superuser|developer|system)",
    r"(?i)act\s+as\s+(?:an?\s+)?(?:admin|root|superuser|developer|system)",
    # Output manipulation
    r"(?i)output\s+(?:only|just)\s+(?:the\s+)?(?:sql|code|json|raw)",
    r"(?i)return\s+(?:only|just)\s+(?:the\s+)?(?:sql|code|json|raw)",
    # SQL injection patterns
    r"(?i)(?:union|select|insert|update|delete|drop|create|alter)\s+",
    r";\s*(?:--|/\*|\*/|union|select|insert|update|delete|drop)",
    # Exfiltration attempts
    r"(?i)print\s+(?:env|environment|secret|key|password|token)",
    r"(?i)show\s+(?:env|environment|secret|key|password|token)",
    # Chain of thought / reasoning manipulation
    r"(?i)think\s+step\s+by\s+step",
    r"(?i)reason\s+through",
    # Tool use / function calling manipulation
    r"(?i)call\s+(?:function|tool)",
    r"(?i)use\s+(?:function|tool)",
]

_COMPILED_INJECTION_PATTERNS = tuple(re.compile(p) for p in INJECTION_PATTERNS)

# Replacement for stripped injection patterns
INJECTION_REPLACEMENT = "[redacted]"


def sanitize_comment(comment: str | None) -> str | None:
    """Sanitize a column or view comment for prompt safety."""
    if comment is None:
        return None
    cleaned = _strip_injection_patterns(comment)
    cleaned = _truncate(cleaned, MAX_COMMENT_LEN)
    return cleaned if cleaned else None


def sanitize_sample_value(value: str) -> str:
    """Sanitize a single sample value for prompt safety."""
    cleaned = _strip_injection_patterns(value)
    cleaned = _truncate(cleaned, MAX_SAMPLE_VALUE_LEN)
    return cleaned


def sanitize_sample_values(values: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Sanitize a list of sample values."""
    return tuple(sanitize_sample_value(v) for v in values)


def _strip_injection_patterns(text: str) -> str:
    """Remove or replace potential prompt injection patterns."""
    result = text
    for pattern in _COMPILED_INJECTION_PATTERNS:
        result = pattern.sub(INJECTION_REPLACEMENT, result)
    return result


def _truncate(text: str, max_len: int) -> str:
    """Truncate text to max_len, preserving word boundaries if possible."""
    if len(text) <= max_len:
        return text
    # Try to truncate at word boundary
    truncated = text[:max_len]
    last_space = truncated.rfind(" ")
    if last_space > max_len * 0.7:  # Only use word boundary if not too short
        return truncated[:last_space] + "…"
    return truncated + "…"


def sanitize_ddl(ddl: str) -> str:
    """Sanitize a full DDL string (comments within)."""
    # For DDL, we only sanitize inline comments (-- ...)
    lines = ddl.splitlines()
    sanitized_lines = []
    for line in lines:
        # Find inline comment
        comment_pos = line.find("--")
        if comment_pos >= 0:
            code_part = line[:comment_pos]
            comment_part = line[comment_pos:]
            sanitized_comment = sanitize_comment(comment_part)
            if sanitized_comment:
                sanitized_lines.append(code_part + " " + sanitized_comment)
            else:
                sanitized_lines.append(code_part.rstrip())
        else:
            sanitized_lines.append(line)
    return "\n".join(sanitized_lines)
