"""Clean-ups for text people type, used as Pydantic BeforeValidators."""

import re

# Postgres can't store the first, and the others are halves of characters that can't be sent on.
# Nobody can type either.
_UNUSABLE = re.compile("[\x00\ud800-\udfff]")


def check_text(value: object) -> object:
    if isinstance(value, str) and _UNUSABLE.search(value):
        raise ValueError("This text has characters that can't be used")
    return value


def collapse_spaces(value: object) -> object:
    return " ".join(check_text(value).split()) if isinstance(value, str) else value


def strip_or_none(value: object) -> object:
    return check_text(value).strip() or None if isinstance(value, str) else value
