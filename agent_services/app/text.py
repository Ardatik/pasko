from typing import TypeGuard
from unicodedata import category


def is_visible_text(value: object) -> TypeGuard[str]:
    """Require some printable content and reject invalid Unicode and control bytes."""
    return (
        isinstance(value, str)
        and any(c.isprintable() and not c.isspace() for c in value)
        and all(c in "\r\n\t" or category(c) not in {"Cc", "Cs"} for c in value)
    )
