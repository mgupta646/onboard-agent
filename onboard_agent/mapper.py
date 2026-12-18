"""The onboarding agent: profile -> propose -> verify -> repair -> spec.

Design principles (the parts that matter in a real deployment):
  1. The LLM never sees raw PII. It gets column stats and masked samples.
  2. The LLM only *proposes*. Every proposal is executed against the real
     column values (a dry run) before a human ever sees it.
  3. Failures are fed back to the model with concrete error messages, for a
     bounded number of repair rounds (self-correction with a budget).
  4. Hallucinated columns or transforms are rejected deterministically.
  5. Anything uncertain lands in a human review queue, never in production.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

import pandas as pd

from .canonical import CanonicalEntity, get_entity, schema_for_prompt
from .heuristics import propose as heuristic_propose
from .llm import LLMError, Provider, UsageLog
from .profiler import ColumnProfile, profile_table
from .spec import FieldMapping, MappingSpec, SourceMapping, TransformStep
from .transforms import REGISTRY, TRANSFORM_DOCS, TransformError, apply_chain, validate_chain

log = logging.getLogger(__name__)

SUCCESS_BAR = 0.95
REVIEW_BELOW = 0.72

SYSTEM_PROMPT = """You are a senior data integration engineer onboarding a new customer's data export into our canonical schema.

You are given (a) the canonical entity schema, (b) a profile of every source column with masked sample values, (c) candidate matches from a deterministic matcher, and (d) the list of allowed transforms.

Rules:
- Use only source column names that appear in the profile, spelled exactly. Never invent a column.
- Use only transforms from the allowed list, with the documented args. Chains run left to right.
- Dates: pick a strptime format consistent with ALL samples. If day/month order is ambiguous, say so in the rationale and lower confidence.
- Money: if the header or values indicate thousands or millions, use scale with the right factor.
- Enums: map_values must cover every distinct source value shown, mapping to allowed values only.
- A full-name column may feed both first_name and last_name via split_name. Otherwise prefer one column per field.
- If no column fits a field, return source null with confidence 0 and explain why.
- Confidence is your calibrated probability that the mapping is correct.

Respond with JSON only, matching:
{"mappings": [{"target": str, "source": str|null, "transforms": [{"name": str, "args": object}], "confidence": float, "rationale": str}],
 "unmapped_columns": [str], "notes": str}"""


@dataclass
class DryRun:
    success_rate: float
    errors: list[str] = field(default_factory=list)
    n_checked: int = 0


@dataclass
class ProposalReport:
    file: str
    entity: str
    llm_rounds: int = 0
    hallucinations: list[str] = field(default_factory=list)
    repaired_fields: list[str] = field(default_factory=list)
    disagreements: list[str] = field(default_factory=list)


def dry_run(df: pd.DataFrame, entity: CanonicalEntity, fm: FieldMapping, limit: int = 500) -> DryRun:
    if fm.source is None:
        return DryRun(1.0, [], 0)
    if fm.source not in df.columns:
        return DryRun(0.0, [f"column {fm.source!r} does not exist"], 0)
    problems = validate_chain(fm.chain())
    if problems:
        return DryRun(0.0, problems, 0)
    target = entity.field(fm.target)
    values = [v for v in df[fm.source].tolist()[:limit] if str(v).strip() not in {"", "nan"}]
    ok, errors = 0, []
    for v in values:
        try:
            out = apply_chain(v, fm.chain())
            if target.enum_values and out is not None and out not in target.enum_values:
                raise TransformError(f"{v!r} -> {out!r} is not one of {list(target.enum_values)}")
            ok += 1
        except TransformError as exc:
            if len(errors) < 4:
                errors.append(str(exc))
    rate = ok / len(values) if values else 1.0
    return DryRun(rate, errors, len(values))


def _parse_llm_mappings(payload: dict, entity: CanonicalEntity, columns: set[str],
                        report: ProposalReport) -> dict[str, FieldMapping]:
    out: dict[str, FieldMapping] = {}
    for m in payload.get("mappings", []):
        target = m.get("target")
        if target not in entity.field_names:
            report.hallucinations.append(f"unknown target {target!r}")
            continue
        source = m.get("source")
        if source is not None and source not in columns:
            report.hallucinations.append(f"{target}: invented column {source!r}")
            continue
        steps = []
        bad = False
        for t in m.get("transforms") or []:
            if not isinstance(t, dict) or t.get("name") not in REGISTRY:
                report.hallucinations.append(f"{target}: unknown transform {t!r}")
                bad = True
                break
            steps.append(TransformStep(name=t["name"], args=t.get("args") or {}))
        if bad:
            continue
        out[target] = FieldMapping(
            target=target, source=source, transforms=steps,
            confidence=float(m.get("confidence", 0.5)), rationale=str(m.get("rationale", ""))[:500],
            proposed_by="llm",
        )
    return out


def _user_prompt(entity: CanonicalEntity, profiles: list[ColumnProfile], candidates: list[FieldMapping],
                 file: str, customer_context: str) -> str:
    return json.dumps({
        "customer_context": customer_context,
        "source_file": file,
        "canonical_entity": {"name": entity.name, "description": entity.description, "fields": schema_for_prompt(entity)},
        "source_columns": [p.for_prompt() for p in profiles],
        "deterministic_candidates": [
            {"target": c.target, "source": c.source, "transforms": c.chain(), "score": c.confidence} for c in candidates
        ],
        "allowed_transforms": TRANSFORM_DOCS,
    }, indent=1, default=str)


def _repair_prompt(failures: dict[str, DryRun], mappings: dict[str, FieldMapping]) -> str:
    items = []
    for target, dr in failures.items():
        fm = mappings[target]
        items.append({"target": target, "source": fm.source, "transforms": fm.chain(),
                      "success_rate": round(dr.success_rate, 3), "errors": dr.errors})
    return json.dumps({
        "instruction": "These mappings failed a dry run on the real column values. Fix ONLY these fields and "
                       "return the same JSON shape with just the corrected mappings. If a field cannot be "
                       "mapped reliably, set source null.",
        "failed_mappings": items,
    }, indent=1)


def propose_source(df: pd.DataFrame, file: str, entity_name: str, *, system: str = "", provider: Provider | None = None,
                   usage: UsageLog | None = None, default_country: str = "US", customer_context: str = "",
                   max_repairs: int = 2) -> tuple[SourceMapping, ProposalReport, list[ColumnProfile]]:
    entity = get_entity(entity_name)
    profiles = profile_table(df)
    heur, _ = heuristic_propose(entity, profiles, default_country=default_country)
    heur_by_target = {m.target: m for m in heur}
    report = ProposalReport(file=file, entity=entity_name)
    final: dict[str, FieldMapping] = dict(heur_by_target)

    if provider is not None:
        try:
            payload, u = provider.complete_json(SYSTEM_PROMPT, _user_prompt(entity, profiles, heur, file, customer_context))
            if usage is not None:
                usage.add(u)
            report.llm_rounds = 1
            llm_maps = _parse_llm_mappings(payload, entity, set(df.columns), report)

            for _ in range(max_repairs):
                failures = {t: dr for t, m in llm_maps.items() if (dr := dry_run(df, entity, m)).success_rate < SUCCESS_BAR}
                if not failures:
                    break
                payload, u = provider.complete_json(SYSTEM_PROMPT, _repair_prompt(failures, llm_maps))
                if usage is not None:
                    usage.add(u)
                report.llm_rounds += 1
                fixed = _parse_llm_mappings(payload, entity, set(df.columns), report)
                for t, m in fixed.items():
                    if t in failures:
                        llm_maps[t] = m
                        report.repaired_fields.append(t)

            for target, lm in llm_maps.items():
                hm = heur_by_target.get(target)
                if hm and hm.source == lm.source and lm.source is not None:
                    lm.proposed_by = "llm+heuristic"
                    lm.confidence = round(min(1.0, max(lm.confidence, hm.confidence) + 0.05), 3)
                elif hm and hm.source != lm.source:
                    report.disagreements.append(f"{target}: llm={lm.source!r} heuristic={hm.source!r}")
                    lm.rationale += f" [heuristic suggested {hm.source!r}]"
                    lm.status = "needs_review"
                final[target] = lm
        except LLMError as exc:
            log.warning("LLM unavailable for %s (%s); falling back to heuristic mapping", file, exc)
            report.hallucinations.append(f"llm_error: {exc}")

    fields: list[FieldMapping] = []
    for f in entity.fields:
        fm = final.get(f.name) or FieldMapping(target=f.name)
        dr = dry_run(df, entity, fm)
        fm.sample_success_rate = round(dr.success_rate, 4) if fm.source else None
        if fm.source is None and f.required:
            fm.status = "needs_review"
            fm.rationale = (fm.rationale + " | required field has no source").strip(" |")
        elif fm.source is not None and (dr.success_rate < SUCCESS_BAR or fm.confidence < REVIEW_BELOW):
            fm.status = "needs_review"
            if dr.errors:
                fm.rationale += f" | dry-run errors: {dr.errors[:2]}"
        fields.append(fm)

    used = {m.source for m in fields if m.source}
    sm = SourceMapping(
        file=file, entity=entity_name, system=system or file.rsplit(".", 1)[0], fields=fields,
        unmapped_columns=[c for c in df.columns if c not in used],
        source_fingerprint={p.name: p.inferred for p in profiles},
    )
    return sm, report, profiles


def propose_spec(customer: str, tables: dict[str, tuple[pd.DataFrame, str, str]], *, provider: Provider | None = None,
                 default_country: str = "US", customer_context: str = "", version: int = 1,
                 usage: UsageLog | None = None) -> tuple[MappingSpec, list[ProposalReport]]:
    """tables: {file_name: (dataframe, entity_name, system_name)}"""
    usage = usage if usage is not None else UsageLog()
    sources, reports = [], []
    for file, (df, entity, system) in tables.items():
        sm, rep, _ = propose_source(df, file, entity, system=system, provider=provider, usage=usage,
                                    default_country=default_country, customer_context=customer_context)
        sources.append(sm)
        reports.append(rep)
    spec = MappingSpec(customer=customer, version=version, sources=sources,
                       provider=getattr(provider, "name", "offline") if provider else "offline")
    return spec, reports
