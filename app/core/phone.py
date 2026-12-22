import re

_INDIAN_MOBILE = re.compile(r"^\+91[6-9]\d{9}$")


def normalize_e164(raw: str) -> str:
    """Return the phone in E.164 form with a leading '+'.

    Supabase stores and sends phones without the '+' (e.g. '919812345678').
    """
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        raise ValueError("Phone number is empty")
    return f"+{digits}"


def is_allowed_number(phone_e164: str, allowed_country_codes: list[str]) -> bool:
    if not any(phone_e164.startswith(code) for code in allowed_country_codes):
        return False
    if phone_e164.startswith("+91"):
        return bool(_INDIAN_MOBILE.match(phone_e164))
    return True


def to_wa_id(phone_e164: str) -> str:
    """WhatsApp Cloud API expects digits only."""
    return phone_e164.lstrip("+")
