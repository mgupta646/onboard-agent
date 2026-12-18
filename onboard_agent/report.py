"""Human-readable artifacts: the review sheet (before approval) and the data
quality report (after a run). These are what you put in front of the
customer's data owner on the onboarding call.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .mapper import ProposalReport
from .pipeline import RunResult
from .spec import MappingSpec


def review_sheet(spec: MappingSpec, reports: list[ProposalReport] | None = None) -> str:
    lines = [f"# Mapping review: {spec.customer} (spec v{spec.version}, {spec.status})", "",
             f"Proposed by: `{spec.provider}`. Fields marked **REVIEW** must be confirmed before approval.", ""]
    for sm in spec.sources:
        lines += [f"## `{sm.file}` -> `{sm.entity}` (system `{sm.system}`)", "",
                  "| Status | Canonical field | Source column | Transforms | Confidence | Dry run | Why |",
                  "|---|---|---|---|---|---|---|"]
        for f in sm.fields:
            status = "**REVIEW**" if f.status == "needs_review" else f.status
            chain = " > ".join(t.name + (f"({json.dumps(t.args)})" if t.args and t.name != "map_values" else "")
                               for t in f.transforms) or "-"
            if any(t.name == "map_values" for t in f.transforms):
                mv = next(t for t in f.transforms if t.name == "map_values")
                chain += "<br>" + ", ".join(f"`{k}`->`{v}`" for k, v in mv.args.get("mapping", {}).items())
            dry = f"{f.sample_success_rate:.0%}" if f.sample_success_rate is not None else "-"
            why = f.rationale.replace("|", "/")[:160]
            lines.append(f"| {status} | `{f.target}` | `{f.source}` | {chain} | {f.confidence:.2f} | {dry} | {why} |")
        if sm.unmapped_columns:
            lines += ["", f"Unmapped source columns: {', '.join(f'`{c}`' for c in sm.unmapped_columns)}"]
        lines.append("")
    if reports:
        notes = [r for r in reports if r.hallucinations or r.repaired_fields or r.disagreements]
        if notes:
            lines += ["## Agent notes", ""]
            for r in notes:
                if r.repaired_fields:
                    lines.append(f"- `{r.file}`: self-repaired after dry run: {', '.join(r.repaired_fields)}")
                if r.disagreements:
                    lines.append(f"- `{r.file}`: LLM and heuristic disagree: {'; '.join(r.disagreements)}")
                if r.hallucinations:
                    lines.append(f"- `{r.file}`: rejected model output: {'; '.join(r.hallucinations)}")
    return "\n".join(lines) + "\n"


def quality_report(result: RunResult) -> str:
    r = result
    total_in = sum(s.rows_in for s in r.sources)
    total_ok = sum(s.rows_ok for s in r.sources)
    lines = [
        f"# Data quality report: {r.customer}", "",
        f"Run `{r.run_id}` with spec v{r.spec_version}: **{r.status}**", "",
        "| Metric | Value |", "|---|---|",
        f"| Rows received | {total_in:,} |",
        f"| Rows loaded | {total_ok:,} ({total_ok / total_in:.1%}) |" if total_in else "| Rows loaded | 0 |",
        f"| Rows quarantined | {sum(s.quarantined for s in r.sources):,} |",
        f"| Account records in | {r.accounts_in} |",
        f"| Golden accounts out | {r.golden_accounts} ({r.merges} duplicates merged across systems) |",
        f"| Orphan child rows (unknown account) | {r.orphans} |", "",
        "## By source", "",
        "| File | Entity | Rows in | Loaded | Quarantined | Top issues |", "|---|---|---|---|---|---|",
    ]
    for s in r.sources:
        issues = "<br>".join(f"{k} ({v})" for k, v in s.reasons.most_common(3)) or "-"
        lines.append(f"| `{s.file}` | {s.entity} | {s.rows_in} | {s.rows_ok} | {s.quarantined} | {issues} |")
    lines += ["", "## Field fill rates", ""]
    for s in r.sources:
        low = {k: v for k, v in s.fill_rate.items() if v < 0.9}
        if low:
            lines.append(f"- `{s.file}`: " + ", ".join(f"`{k}` {v:.0%}" for k, v in low.items()))
    drifted = [s for s in r.sources if s.drift]
    if drifted:
        lines += ["", "## Schema drift", ""]
        for s in drifted:
            d = s.drift
            lines.append(f"- `{s.file}` **{d['severity']}**: missing {d['missing_mapped_columns']}, "
                         f"new {d['new_columns']}, likely renames {d['rename_suggestions']}")
    return "\n".join(lines) + "\n"


def sample_merges(db_path: str | Path, run_id: str, n: int = 8) -> list[dict]:
    con = sqlite3.connect(db_path)
    rows = con.execute("SELECT key_a, key_b, score, signals FROM match_log WHERE run_id=? ORDER BY score LIMIT ?",
                       (run_id, n)).fetchall()
    out = []
    for a, b, score, sig in rows:
        names = {k: con.execute("SELECT name FROM accounts WHERE member_keys LIKE ?", (f'%"{k}"%',)).fetchone() for k in (a, b)}
        out.append({"a": a, "b": b, "score": score, "signals": json.loads(sig),
                    "golden_name": (names[a] or [None])[0]})
    con.close()
    return out
