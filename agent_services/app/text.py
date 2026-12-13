import re
from typing import TypeGuard
from unicodedata import category

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
AGENT_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"


def is_agent_code(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and re.fullmatch(AGENT_PATTERN, value) is not None


def is_visible_text(value: object) -> TypeGuard[str]:
    """Require some printable content and reject invalid Unicode and control bytes."""
    return (
        isinstance(value, str)
        and any(c.isprintable() and not c.isspace() for c in value)
        and all(c in "\r\n\t" or category(c) not in {"Cc", "Cs"} for c in value)
    )
