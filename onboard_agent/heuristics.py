"""Deterministic baseline mapper.

Scores every (source column, canonical field) pair on header similarity and
type compatibility, then solves a one-to-one assignment. It runs with no
network access, so the system degrades gracefully when the LLM is down or
not allowed in a customer's environment, and it gives the LLM a strong
candidate list to reason over.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher, get_close_matches

import numpy as np
from scipy.optimize import linear_sum_assignment

from .canonical import CanonicalEntity, CanonicalField
from .profiler import ColumnProfile
from .spec import FieldMapping, TransformStep

ABBREVIATIONS = {
    "amt": "amount", "dt": "date", "no": "number", "num": "number", "nbr": "number", "acct": "account",
    "cust": "customer", "inv": "invoice", "rev": "revenue", "addr": "address", "tel": "phone", "ph": "phone",
    "ccy": "currency", "cur": "currency", "curr": "currency", "desc": "description", "qty": "quantity",
    "org": "organization", "fname": "first name", "lname": "last name", "dob": "birth date",
    "stat": "status", "emp": "employees", "yr": "year", "ctry": "country", "co": "company", "id#": "id",
    "e": "e", "mail": "mail", "doc": "document",
}

TYPE_COMPAT: dict[str, dict[str, float]] = {
    "id": {"integer_id": 1.0, "string_id": 1.0, "number": 0.6, "text": 0.5, "categorical": 0.3},
    "string": {"text": 1.0, "categorical": 0.7, "string_id": 0.4},
    "decimal": {"number": 1.0, "integer_id": 0.4},
    "date": {"date": 1.0, "epoch": 0.95},
    "email": {"email": 1.0},
    "phone": {"phone": 1.0, "number": 0.2},
    "country": {"country": 1.0, "categorical": 0.4},
    "currency": {"currency": 1.0, "categorical": 0.4},
    "enum": {"categorical": 1.0, "text": 0.3, "string_id": 0.2},
    "url": {"url": 1.0, "email": 0.5},
}

ENUM_SYNONYMS = {
    "paid": ("p", "pd", "paid", "closed", "settled", "complete", "completed", "cleared"),
    "open": ("o", "u", "unpaid", "open", "outstanding", "pending", "due", "issued", "sent"),
    "overdue": ("od", "overdue", "late", "past due", "pastdue", "delinquent", "in collections"),
    "void": ("v", "x", "void", "voided", "cancelled", "canceled", "written off", "credit"),
}

CURRENCY_TOKEN = re.compile(r"(?:^|[^a-z])(usd|eur|gbp|inr|jpy|cad|aud|chf)(?:[^a-z]|$)", re.I)
CURRENCY_SYMBOL = re.compile(r"[€£₹¥]")
SYMBOL_TO_CCY = {"€": "eur", "£": "gbp", "₹": "inr", "¥": "jpy"}

SCALE_HINTS = [
    (re.compile(r"(\(|\b|_)(k|000s|thousands?)(\)|\b|$)", re.I), 1_000),
    (re.compile(r"(\(|\b|_)(mm|m|millions?)(\)|\b|$)", re.I), 1_000_000),
]


def normalize_header(h: str) -> str:
    h = re.sub(r"([a-z])([A-Z])", r"\1 \2", h)  # camelCase
    h = h.lower().replace("#", " number ").replace("&", " and ")
    tokens = re.split(r"[^a-z0-9]+", h)
    out = [ABBREVIATIONS.get(t, t) for t in tokens if t]
    return " ".join(out)


def name_score(header: str, f: CanonicalField) -> float:
    h = normalize_header(header)
    h_tokens = set(h.split())
    best = 0.0
    for cand in (f.name.replace("_", " "), *f.synonyms):
        c = normalize_header(cand)
        c_tokens = set(c.split())
        ratio = SequenceMatcher(None, h, c).ratio()
        jacc = len(h_tokens & c_tokens) / len(h_tokens | c_tokens) if h_tokens | c_tokens else 0
        exact = 1.0 if h == c else 0.0
        best = max(best, 0.45 * ratio + 0.45 * jacc + 0.10 * exact + (0.1 if exact else 0))
    return min(best, 1.0)


def type_score(f: CanonicalField, p: ColumnProfile) -> float:
    base = TYPE_COMPAT.get(f.type, {}).get(p.inferred, 0.0)
    if f.unique and p.unique_rate < 0.9:
        base *= 0.6
    if f.required and p.null_rate > 0.5:
        base *= 0.7
    return base


def enum_value_map(values: list[str], allowed: tuple[str, ...]) -> tuple[dict[str, str], list[str]]:
    mapping, unknown = {}, []
    for v in values:
        key = v.strip().lower()
        hit = next((canon for canon, syns in ENUM_SYNONYMS.items() if canon in allowed and key in syns), None)
        if hit is None and key in allowed:
            hit = key
        if hit is None:
            close = get_close_matches(key, list(allowed), n=1, cutoff=0.75)
            hit = close[0] if close else None
        if hit is None:
            unknown.append(v)
        else:
            mapping[v] = hit
    return mapping, unknown


def suggest_transforms(f: CanonicalField, p: ColumnProfile, default_country: str = "US") -> tuple[list[TransformStep], list[str]]:
    """Return (transform chain, warnings)."""
    t: list[TransformStep] = []
    warnings: list[str] = []
    if f.type == "id":
        t = [TransformStep(name="to_string")]
    elif f.type == "string":
        t = [TransformStep(name="strip")]
    elif f.type == "decimal":
        factor = None
        for pat, mult in SCALE_HINTS:
            if pat.search(p.name):
                factor = mult
                break
        t = [TransformStep(name="scale", args={"factor": factor})] if factor else [TransformStep(name="to_decimal")]
        if factor:
            warnings.append(f"header suggests values are in units of {factor:,}")
        target_ccy = f.name.rsplit("_", 1)[-1] if f.name.endswith(("_usd", "_eur", "_gbp")) else None
        if target_ccy:
            header_ccy = CURRENCY_TOKEN.search(p.name)
            value_ccy = CURRENCY_SYMBOL.search(" ".join(p.samples))
            found = (header_ccy.group(1).lower() if header_ccy else None) or (
                SYMBOL_TO_CCY.get(value_ccy.group(0)) if value_ccy else None)
            if found and found != target_ccy:
                warnings.append(f"currency mismatch: target is {target_ccy.upper()} but source looks like {found.upper()}")
    elif f.type == "date":
        if p.inferred == "epoch":
            unit = "ms" if any(len(s) == 13 for s in p.samples) else "s"
            t = [TransformStep(name="parse_epoch", args={"unit": unit})]
        elif p.date_format:
            t = [TransformStep(name="parse_date", args={"format": p.date_format})]
            if p.date_ambiguous:
                warnings.append(f"ambiguous day/month order, inferred {p.date_format}")
        else:
            t = [TransformStep(name="parse_date")]
    elif f.type == "email":
        t = [TransformStep(name="strip"), TransformStep(name="lower")]
    elif f.type == "phone":
        t = [TransformStep(name="normalize_phone", args={"default_country": default_country})]
    elif f.type == "country":
        t = [TransformStep(name="country_to_iso2")]
    elif f.type == "currency":
        t = [TransformStep(name="currency_code")]
    elif f.type == "url":
        t = [TransformStep(name="extract_domain")]
    elif f.type == "enum":
        mapping, unknown = enum_value_map(p.top_values, f.enum_values)
        t = [TransformStep(name="map_values", args={"mapping": mapping})]
        if unknown:
            warnings.append(f"unmapped source values: {unknown}")
    return t, warnings


def _looks_like_full_name(p: ColumnProfile) -> bool:
    n = normalize_header(p.name)
    if "name" not in n.split() or any(w in n for w in ("company", "account", "organization", "customer")):
        return False
    return p.inferred == "text" and sum(1 for s in p.samples if len(s.split()) >= 2 or "," in s) >= max(1, len(p.samples) // 2)


def propose(entity: CanonicalEntity, profiles: list[ColumnProfile], *, default_country: str = "US",
            threshold: float = 0.42, review_below: float = 0.72) -> tuple[list[FieldMapping], list[str]]:
    """One-to-one assignment of columns to canonical fields."""
    fields = list(entity.fields)
    usable = [p for p in profiles if p.inferred != "empty"]
    if not usable:
        return [FieldMapping(target=f.name, status="needs_review" if f.required else "proposed") for f in fields], []
    scores = np.zeros((len(fields), len(usable)))
    for i, f in enumerate(fields):
        for j, p in enumerate(usable):
            scores[i, j] = 0.6 * name_score(p.name, f) + 0.4 * type_score(f, p)
    rows, cols = linear_sum_assignment(-scores)
    assigned: dict[str, tuple[ColumnProfile, float]] = {}
    for i, j in zip(rows, cols):
        if scores[i, j] >= threshold:
            assigned[fields[i].name] = (usable[j], float(scores[i, j]))

    used = {p.name for p, _ in assigned.values()}
    # Full-name columns feed both first_name and last_name (many-to-one is fine here).
    if "first_name" in entity.field_names and ("first_name" not in assigned or "last_name" not in assigned):
        full = next((p for p in usable if _looks_like_full_name(p)), None)
        if full is not None:
            for part in ("first_name", "last_name"):
                if part not in assigned:
                    assigned[part] = (full, 0.66)
            used.add(full.name)

    out: list[FieldMapping] = []
    for f in fields:
        if f.name not in assigned:
            out.append(FieldMapping(target=f.name, source=None, confidence=0.0,
                                    rationale="no source column scored above threshold",
                                    status="needs_review" if f.required else "proposed"))
            continue
        p, score = assigned[f.name]
        chain, warnings = suggest_transforms(f, p, default_country)
        if f.name in {"first_name", "last_name"} and _looks_like_full_name(p) and normalize_header(p.name) not in {
            "first name", "last name"}:
            chain = [TransformStep(name="split_name", args={"part": f.name.split("_")[0]})]
            warnings.append("derived from a full-name column")
        rationale = f"header '{p.name}' ~ {f.name} (score {score:.2f}); column looks like {p.inferred}"
        if warnings:
            rationale += "; " + "; ".join(warnings)
        status = "needs_review" if score < review_below or warnings else "proposed"
        out.append(FieldMapping(target=f.name, source=p.name, transforms=chain, confidence=round(score, 3),
                                rationale=rationale, proposed_by="heuristic", status=status))
    unmapped = [p.name for p in profiles if p.name not in used and p.name not in {m.source for m in out}]
    return out, unmapped
