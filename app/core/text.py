"""Clean-ups for text people type, used as Pydantic BeforeValidators."""


def collapse_spaces(value: object) -> object:
    return " ".join(value.split()) if isinstance(value, str) else value


def strip_or_none(value: object) -> object:
    return value.strip() or None if isinstance(value, str) else value
