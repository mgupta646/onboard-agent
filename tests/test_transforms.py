from decimal import Decimal

import pytest

from onboard_agent.transforms import (
    TransformError,
    apply_chain,
    country_to_iso2,
    currency_code,
    extract_domain,
    map_values,
    normalize_phone,
    parse_date,
    parse_epoch,
    split_name,
    to_decimal,
    validate_chain,
)


@pytest.mark.parametrize("raw,expected", [
    ("$1,234.50", Decimal("1234.50")),
    ("(1,250.00)", Decimal("-1250.00")),
    ("2.5M", Decimal("2500000.0")),
    ("1.234.567,89", Decimal("1234567.89")),
    (42, Decimal("42")),
    ("  7k ", Decimal("7000")),
])
def test_to_decimal(raw, expected):
    assert to_decimal(raw) == expected


def test_to_decimal_rejects_text():
    with pytest.raises(TransformError):
        to_decimal("call me")


def test_parse_date_formats():
    assert parse_date("03/04/2026", "%d/%m/%Y") == "2026-04-03"
    assert parse_date("03/04/2026", "%m/%d/%Y") == "2026-03-04"
    assert parse_date("14.03.2026") == "2026-03-14"
    with pytest.raises(TransformError):
        parse_date("31/02/2026", "%d/%m/%Y")


def test_parse_epoch():
    assert parse_epoch("1700000000") == "2023-11-14"
    assert parse_epoch("1700000000000", unit="ms") == "2023-11-14"


@pytest.mark.parametrize("raw,expected", [
    ("(212) 555-0142", "+12125550142"),
    ("212.555.0142", "+12125550142"),
    ("1-212-555-0142", "+12125550142"),
    ("(212) 555-0142 x23", "+12125550142"),
    ("+49 30 1234567", "+49301234567"),
])
def test_normalize_phone(raw, expected):
    assert normalize_phone(raw) == expected


def test_normalize_phone_rejects_garbage():
    with pytest.raises(TransformError):
        normalize_phone("call reception")


def test_country_currency_domain():
    assert country_to_iso2("Deutschland") == "DE"
    assert country_to_iso2("U.S.A.") == "US"
    assert currency_code("€") == "EUR"
    assert extract_domain("https://www.Initech.com/about") == "initech.com"
    assert extract_domain("ava.kim@hooli.io") == "hooli.io"


def test_split_name():
    assert split_name("Kim, Ava", "first") == "Ava"
    assert split_name("Kim, Ava", "last") == "Kim"
    assert split_name("Mary Ann Lee", "first") == "Mary Ann"


def test_map_values_case_insensitive_and_strict():
    assert map_values("od", {"OD": "overdue"}) == "overdue"
    with pytest.raises(TransformError):
        map_values("zz", {"OD": "overdue"})


def test_apply_chain_blank_is_null_and_registry_is_enforced():
    assert apply_chain("  ", [{"name": "to_decimal"}]) is None
    assert apply_chain("N/A", [{"name": "to_decimal"}]) is None
    with pytest.raises(TransformError):
        apply_chain("x", [{"name": "os.system"}])
    assert validate_chain([{"name": "eval"}]) == ["unknown transform 'eval'"]
