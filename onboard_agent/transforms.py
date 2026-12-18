"""Declarative, sandboxed field transforms.

Mapping specs can only reference transforms registered here. There is no
`eval`, no arbitrary code: an LLM can propose a transform chain, but it can
only pick from this vetted registry. That is what makes LLM-proposed
mappings safe to run against production data.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

COUNTRY_ALIASES = {
    "united states": "US", "usa": "US", "us": "US", "u.s.": "US", "u.s.a.": "US", "america": "US",
    "united kingdom": "GB", "uk": "GB", "great britain": "GB", "england": "GB", "gb": "GB",
    "germany": "DE", "deutschland": "DE", "de": "DE",
    "france": "FR", "fr": "FR",
    "india": "IN", "in": "IN", "bharat": "IN",
    "canada": "CA", "ca": "CA",
    "japan": "JP", "jp": "JP",
    "singapore": "SG", "sg": "SG",
    "netherlands": "NL", "holland": "NL", "nl": "NL",
    "brazil": "BR", "brasil": "BR", "br": "BR",
    "australia": "AU", "au": "AU",
    "mexico": "MX", "mx": "MX",
    "spain": "ES", "es": "ES",
}

COUNTRY_DIAL = {"US": "1", "CA": "1", "GB": "44", "DE": "49", "FR": "33", "IN": "91", "JP": "81",
                "SG": "65", "NL": "31", "BR": "55", "AU": "61", "MX": "52", "ES": "34"}

CURRENCY_ALIASES = {"$": "USD", "usd": "USD", "us$": "USD", "dollar": "USD", "€": "EUR", "eur": "EUR",
                    "euro": "EUR", "£": "GBP", "gbp": "GBP", "inr": "INR", "₹": "INR", "rs": "INR",
                    "cad": "CAD", "jpy": "JPY", "¥": "JPY", "sgd": "SGD", "aud": "AUD"}


class TransformError(ValueError):
    """Raised when a value cannot be transformed. Becomes a quarantine reason."""


def _is_blank(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and v != v:  # NaN
        return True
    return isinstance(v, str) and v.strip() in {"", "-", "n/a", "N/A", "null", "NULL", "None", "#N/A"}


def strip(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


def lower(v: Any) -> Any:
    return v.lower() if isinstance(v, str) else v


def upper(v: Any) -> Any:
    return v.upper() if isinstance(v, str) else v


def title(v: Any) -> Any:
    return v.title() if isinstance(v, str) else v


def to_string(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


_NUM_CLEAN = re.compile(r"[^\d.\-]")


def to_decimal(v: Any) -> Decimal:
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        return Decimal(str(v))
    s = str(v).strip()
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    # European style 1.234,56
    if re.fullmatch(r"[^\d]*\d{1,3}(\.\d{3})+,\d{1,2}[^\d]*", s):
        s = s.replace(".", "").replace(",", ".")
    s = s.replace(",", "")
    multiplier = Decimal(1)
    m = re.search(r"([kKmMbB])\s*$", s)
    if m:
        multiplier = {"k": Decimal(1_000), "m": Decimal(1_000_000), "b": Decimal(1_000_000_000)}[m.group(1).lower()]
        s = s[: m.start()]
    s = _NUM_CLEAN.sub("", s)
    if s in {"", "-", "."}:
        raise TransformError(f"not a number: {v!r}")
    try:
        d = Decimal(s) * multiplier
    except InvalidOperation as exc:
        raise TransformError(f"not a number: {v!r}") from exc
    return -d if negative else d


def scale(v: Any, factor: float) -> Decimal:
    return to_decimal(v) * Decimal(str(factor))


DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%b %d, %Y", "%d.%m.%Y",
                "%Y%m%d", "%m-%d-%Y", "%d %B %Y", "%B %d, %Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")


def parse_date(v: Any, format: str | None = None) -> str:  # noqa: A002 - mirrors strptime naming
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v).strip()
    if format:
        try:
            return datetime.strptime(s, format).date().isoformat()
        except ValueError as exc:
            raise TransformError(f"date {s!r} does not match format {format}") from exc
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise TransformError(f"unrecognised date: {s!r}")


def parse_epoch(v: Any, unit: str = "s") -> str:
    try:
        n = float(v)
    except (TypeError, ValueError) as exc:
        raise TransformError(f"not an epoch timestamp: {v!r}") from exc
    if unit == "ms":
        n /= 1000
    return datetime.fromtimestamp(n, tz=timezone.utc).date().isoformat()


def normalize_phone(v: Any, default_country: str = "US") -> str:
    s = str(v).strip()
    if isinstance(v, float) and v.is_integer():
        s = str(int(v))
    s = re.split(r"(?i)\s*(?:x|ext\.?|extension)\s*\d+$", s)[0]
    has_plus = s.startswith("+") or s.startswith("00")
    digits = re.sub(r"\D", "", s)
    if s.startswith("00"):
        digits = digits[2:]
    if has_plus:
        if not 8 <= len(digits) <= 15:
            raise TransformError(f"bad international phone: {v!r}")
        return "+" + digits
    dial = COUNTRY_DIAL.get(default_country.upper())
    if dial is None:
        raise TransformError(f"no dial code for {default_country}")
    if dial == "1" and len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    digits = digits.lstrip("0")
    if dial == "1" and len(digits) != 10:
        raise TransformError(f"bad NANP phone: {v!r}")
    if not 6 <= len(digits) <= 12:
        raise TransformError(f"bad phone: {v!r}")
    return f"+{dial}{digits}"


def country_to_iso2(v: Any) -> str:
    key = str(v).strip().lower()
    if key in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[key]
    if re.fullmatch(r"[a-z]{2}", key):
        return key.upper()
    raise TransformError(f"unknown country: {v!r}")


def currency_code(v: Any) -> str:
    key = str(v).strip().lower()
    if key in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[key]
    if re.fullmatch(r"[a-z]{3}", key):
        return key.upper()
    raise TransformError(f"unknown currency: {v!r}")


def extract_domain(v: Any) -> str:
    s = str(v).strip().lower()
    if "@" in s:
        s = s.split("@", 1)[1]
    s = re.sub(r"^[a-z]+://", "", s)
    s = s.split("/", 1)[0]
    s = re.sub(r"^www\.", "", s)
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", s):
        raise TransformError(f"not a domain: {v!r}")
    return s


def split_name(v: Any, part: str = "first") -> str:
    s = str(v).strip()
    if "," in s:  # "Last, First"
        last, first = [p.strip() for p in s.split(",", 1)]
    else:
        tokens = s.split()
        if len(tokens) == 1:
            first, last = tokens[0], ""
        else:
            first, last = " ".join(tokens[:-1]), tokens[-1]
    if part == "first":
        return first
    if part == "last":
        return last
    raise TransformError(f"split_name part must be first|last, got {part!r}")


def map_values(v: Any, mapping: dict[str, str], default: str | None = None) -> str:
    key = str(v).strip()
    lowered = {str(k).strip().lower(): val for k, val in mapping.items()}
    if key.lower() in lowered:
        return lowered[key.lower()]
    if default is not None:
        return default
    raise TransformError(f"value {v!r} not in value map {sorted(mapping)}")


def prefix(v: Any, value: str) -> str:
    return f"{value}{to_string(v)}"


REGISTRY: dict[str, Callable[..., Any]] = {
    "strip": strip,
    "lower": lower,
    "upper": upper,
    "title": title,
    "to_string": to_string,
    "to_decimal": to_decimal,
    "scale": scale,
    "parse_date": parse_date,
    "parse_epoch": parse_epoch,
    "normalize_phone": normalize_phone,
    "country_to_iso2": country_to_iso2,
    "currency_code": currency_code,
    "extract_domain": extract_domain,
    "split_name": split_name,
    "map_values": map_values,
    "prefix": prefix,
}

TRANSFORM_DOCS = {
    "strip": "trim whitespace",
    "lower": "lowercase",
    "upper": "uppercase",
    "title": "Title Case",
    "to_string": "cast to string (1.0 -> '1')",
    "to_decimal": "parse money/number strings like '$1,234.50', '(100)', '2.5M'",
    "scale": "to_decimal then multiply; args: {factor: 1000} for values in thousands",
    "parse_date": "parse a date to ISO; args: {format: strptime format} optional",
    "parse_epoch": "unix timestamp to ISO date; args: {unit: 's'|'ms'}",
    "normalize_phone": "to E.164; args: {default_country: 'US'}",
    "country_to_iso2": "country name or code to ISO alpha-2",
    "currency_code": "currency symbol or name to ISO 4217",
    "extract_domain": "domain from URL or email address",
    "split_name": "split full name; args: {part: 'first'|'last'}",
    "map_values": "map source codes to canonical values; args: {mapping: {src: dst}, default: optional}",
    "prefix": "prepend a constant; args: {value: 'ACME-'}",
}


def apply_chain(value: Any, chain: list[dict]) -> Any:
    """Apply a transform chain. Each step is {"name": str, "args": dict}."""
    if _is_blank(value):
        return None
    out = value
    for step in chain:
        name = step["name"]
        fn = REGISTRY.get(name)
        if fn is None:
            raise TransformError(f"transform {name!r} is not in the registry")
        try:
            out = fn(out, **(step.get("args") or {}))
        except TransformError:
            raise
        except (TypeError, ValueError) as exc:
            raise TransformError(f"{name} failed on {value!r}: {exc}") from exc
        if _is_blank(out):
            return None
    return out


def validate_chain(chain: list[dict]) -> list[str]:
    """Static check of a chain, returns problems (empty list means OK)."""
    problems = []
    for step in chain:
        if not isinstance(step, dict) or "name" not in step:
            problems.append(f"malformed step {step!r}")
            continue
        if step["name"] not in REGISTRY:
            problems.append(f"unknown transform {step['name']!r}")
    return problems
