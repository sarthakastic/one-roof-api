import pytest

from app.core.phone import is_allowed_number, normalize_e164, to_wa_id


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("919812345678", "+919812345678"),
        ("+91 98123 45678", "+919812345678"),
        ("+91-9812-345-678", "+919812345678"),
    ],
)
def test_normalize_e164(raw, expected):
    assert normalize_e164(raw) == expected


def test_normalize_rejects_empty():
    with pytest.raises(ValueError):
        normalize_e164("")


@pytest.mark.parametrize(
    "phone, allowed",
    [
        ("+919812345678", True),
        ("+916012345678", True),
        ("+915812345678", False),  # Indian mobiles start with 6-9
        ("+91981234567", False),  # too short
        ("+14155550100", False),  # not +91
    ],
)
def test_is_allowed_number(phone, allowed):
    assert is_allowed_number(phone, ["+91"]) is allowed


def test_to_wa_id():
    assert to_wa_id("+919812345678") == "919812345678"
