"""Column profiling: what is actually in each source column?

The profile is the evidence the mapper reasons over. It is also what gets
sent to the LLM, so sample values are PII-masked first: the model sees the
*shape* of an email or phone number, never the real one.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field

import pandas as pd

from .transforms import COUNTRY_ALIASES, CURRENCY_ALIASES, DATE_FORMATS, TransformError, parse_date

PATTERNS: dict[str, re.Pattern] = {
    "email": re.compile(r"^[\w.+'-]+@[\w-]+(\.[\w-]+)+$"),
    "url": re.compile(r"^(https?://)?(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(/\S*)?$", re.I),
    "phone": re.compile(r"^(\+|00)?[\d\s().-]{7,20}(\s*(x|ext\.?)\s*\d+)?$", re.I),
    "money": re.compile(r"^\(?[$€£₹¥]?\s?-?[\d.,]+\s?[kKmMbB]?\)?$|^-?[\d.,]+\s?(USD|EUR|GBP|INR)$"),
    "integer": re.compile(r"^-?\d+$"),
    "decimal": re.compile(r"^-?\d+\.\d+$"),
    "epoch": re.compile(r"^1[0-9]{9}(\d{3})?$"),
    "iso2": re.compile(r"^[A-Za-z]{2}$"),
}


@dataclass
class ColumnProfile:
    name: str
    n_rows: int
    null_rate: float
    unique_rate: float
    inferred: str
    pattern_hits: dict[str, float] = field(default_factory=dict)
    date_format: str | None = None
    date_ambiguous: bool = False
    top_values: list[str] = field(default_factory=list)
    samples: list[str] = field(default_factory=list)
    masked_samples: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def for_prompt(self) -> dict:
        """What the LLM is allowed to see: stats and masked samples only."""
        d = {
            "column": self.name,
            "inferred_type": self.inferred,
            "null_rate": round(self.null_rate, 3),
            "unique_rate": round(self.unique_rate, 3),
            "samples": self.masked_samples,
        }
        if self.date_format:
            d["date_format"] = self.date_format
            d["date_order_ambiguous"] = self.date_ambiguous
        if self.top_values and self.inferred == "categorical":
            d["distinct_values"] = self.top_values
        return d


def mask_value(v: str) -> str:
    """Mask PII while keeping the format visible to the model."""
    s = str(v)
    if PATTERNS["email"].match(s):
        local, domain = s.split("@", 1)
        return f"{local[:1]}***@{domain}"
    if re.search(r"\b\d{3}-\d{2}-\d{4}\b", s):
        return "***-**-****"
    if PATTERNS["phone"].match(s) and sum(c.isdigit() for c in s) >= 7:
        digits = [i for i, c in enumerate(s) if c.isdigit()]
        keep = set(digits[:2] + digits[-2:])
        return "".join(c if (not c.isdigit() or i in keep) else "9" for i, c in enumerate(s))
    return s


def _detect_date_format(values: list[str]) -> tuple[str | None, float, bool]:
    """Return (best format, share of values it parses, whether day/month order is ambiguous)."""
    if not values:
        return None, 0.0, False
    best, best_rate = None, 0.0
    for fmt in DATE_FORMATS:
        ok = 0
        for v in values:
            try:
                parse_date(v, fmt)
                ok += 1
            except TransformError:
                pass
        rate = ok / len(values)
        if rate > best_rate:
            best, best_rate = fmt, rate
    # Ambiguity: if both %m/%d/%Y and %d/%m/%Y parse everything, prefer the one that
    # is the only fully valid parse; values with a day > 12 disambiguate.
    ambiguous = False
    swaps = {"%m/%d/%Y": "%d/%m/%Y", "%d/%m/%Y": "%m/%d/%Y", "%d.%m.%Y": None, "%m-%d-%Y": None}
    if swaps.get(best):
        other = swaps[best]
        other_ok = 0
        for v in values:
            try:
                parse_date(v, other)
                other_ok += 1
            except TransformError:
                pass
        other_rate = other_ok / len(values)
        if other_rate > best_rate:
            best, best_rate = other, other_rate
        ambiguous = abs(other_rate - best_rate) < 1e-9
    return best, best_rate, ambiguous


def profile_column(name: str, series: pd.Series, sample_size: int = 6) -> ColumnProfile:
    raw = series.astype(str).str.strip()
    non_null = raw[~raw.isin(["", "nan", "None", "null", "NULL", "N/A", "n/a", "-"])]
    n = len(raw)
    nn = len(non_null)
    values = non_null.tolist()
    hits = {}
    for pname, pat in PATTERNS.items():
        hits[pname] = sum(1 for v in values if pat.match(v)) / nn if nn else 0.0

    date_fmt, date_rate, date_amb = _detect_date_format(values[:200])
    lowered = [v.lower() for v in values]
    country_rate = sum(1 for v in lowered if v in COUNTRY_ALIASES) / nn if nn else 0.0
    currency_rate = sum(1 for v in lowered if v in CURRENCY_ALIASES) / nn if nn else 0.0
    unique_rate = non_null.nunique() / nn if nn else 0.0
    n_distinct = non_null.nunique()

    if nn == 0:
        inferred = "empty"
    elif hits["email"] > 0.8:
        inferred = "email"
    elif hits["url"] > 0.8 and hits["email"] < 0.2 and hits["decimal"] < 0.5:
        inferred = "url"
    elif hits["epoch"] > 0.9:
        inferred = "epoch"
    elif date_rate > 0.8 and hits["integer"] < 0.5:
        inferred = "date"
    elif currency_rate > 0.8:
        inferred = "currency"
    elif country_rate > 0.8:
        inferred = "country"
    elif hits["phone"] > 0.8 and hits["integer"] < 0.5 and hits["money"] < 0.5:
        inferred = "phone"
    elif hits["integer"] > 0.9 and unique_rate > 0.9:
        inferred = "integer_id"
    elif hits["money"] > 0.8 or hits["decimal"] > 0.8 or hits["integer"] > 0.9:
        inferred = "number"
    elif n_distinct <= 12 and unique_rate <= 0.5:
        inferred = "categorical"
    elif unique_rate > 0.95 and all(len(v) <= 20 and " " not in v for v in values[:50]):
        inferred = "string_id"
    else:
        inferred = "text"

    top = [v for v, _ in Counter(values).most_common(12)]
    samples = values[:sample_size]
    return ColumnProfile(
        name=name,
        n_rows=n,
        null_rate=1 - nn / n if n else 1.0,
        unique_rate=unique_rate,
        inferred=inferred,
        pattern_hits={k: round(v, 3) for k, v in hits.items() if v > 0},
        date_format=date_fmt if inferred == "date" else None,
        date_ambiguous=date_amb and inferred == "date",
        top_values=top,
        samples=samples,
        masked_samples=[mask_value(s) for s in samples],
    )


def profile_table(df: pd.DataFrame) -> list[ColumnProfile]:
    return [profile_column(c, df[c]) for c in df.columns]
