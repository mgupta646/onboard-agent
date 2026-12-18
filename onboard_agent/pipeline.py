"""Run an approved spec: load, transform, validate, resolve, and publish.

Bad rows are never dropped silently. They go to a quarantine table with a
reason, so the customer can fix data at the source and we can show exactly
what did and did not load.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .canonical import get_entity
from .config import CustomerConfig
from .drift import DriftReport, detect_drift
from .resolve import Record, Resolution, resolve_accounts
from .sources import load_table
from .spec import MappingSpec
from .transforms import TransformError, apply_chain

EMAIL_RE = re.compile(r"^[\w.+'-]+@[\w-]+(\.[\w-]+)+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, customer TEXT, spec_version INT, started_at TEXT, finished_at TEXT, status TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS accounts (golden_id TEXT PRIMARY KEY, name TEXT, domain TEXT, phone TEXT, country TEXT, industry TEXT, annual_revenue_usd REAL, created_on TEXT, member_keys TEXT, run_id TEXT);
CREATE TABLE IF NOT EXISTS account_xref (source_key TEXT PRIMARY KEY, golden_id TEXT, system TEXT, run_id TEXT);
CREATE TABLE IF NOT EXISTS contacts (contact_key TEXT PRIMARY KEY, golden_account_id TEXT, first_name TEXT, last_name TEXT, email TEXT, phone TEXT, title TEXT, run_id TEXT);
CREATE TABLE IF NOT EXISTS invoices (invoice_key TEXT PRIMARY KEY, golden_account_id TEXT, amount REAL, currency TEXT, issued_on TEXT, due_on TEXT, status TEXT, run_id TEXT);
CREATE TABLE IF NOT EXISTS quarantine (run_id TEXT, file TEXT, row_number INT, entity TEXT, reasons TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS lineage (run_id TEXT, entity TEXT, target_field TEXT, file TEXT, source_column TEXT, transforms TEXT, spec_version INT, proposed_by TEXT);
CREATE TABLE IF NOT EXISTS match_log (run_id TEXT, key_a TEXT, key_b TEXT, score REAL, signals TEXT);
"""


@dataclass
class SourceResult:
    file: str
    entity: str
    system: str
    rows_in: int = 0
    rows_ok: int = 0
    quarantined: int = 0
    reasons: Counter = field(default_factory=Counter)
    fill_rate: dict[str, float] = field(default_factory=dict)
    drift: dict | None = None


@dataclass
class RunResult:
    run_id: str
    customer: str
    spec_version: int
    status: str
    sources: list[SourceResult] = field(default_factory=list)
    accounts_in: int = 0
    golden_accounts: int = 0
    merges: int = 0
    orphans: int = 0
    db_path: str = ""

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id, "customer": self.customer, "spec_version": self.spec_version,
            "status": self.status, "db_path": self.db_path,
            "accounts_in": self.accounts_in, "golden_accounts": self.golden_accounts,
            "duplicates_merged": self.merges, "orphan_rows": self.orphans,
            "sources": [{
                "file": s.file, "entity": s.entity, "system": s.system, "rows_in": s.rows_in,
                "rows_loaded": s.rows_ok, "rows_quarantined": s.quarantined,
                "top_reasons": s.reasons.most_common(5), "fill_rate": s.fill_rate, "drift": s.drift,
            } for s in self.sources],
        }


def _jsonable(v):
    if isinstance(v, Decimal):
        return float(v)
    return v


def transform_rows(df, sm, entity_name: str) -> tuple[list[dict], list[tuple[int, list[str], dict]]]:
    entity = get_entity(entity_name)
    good, bad = [], []
    seen_pk: set = set()
    for idx, raw in enumerate(df.to_dict(orient="records"), start=1):
        row, reasons = {}, []
        for fm in sm.fields:
            if fm.status == "rejected" or fm.source is None:
                row[fm.target] = None
                continue
            try:
                row[fm.target] = _jsonable(apply_chain(raw.get(fm.source), fm.chain()))
            except TransformError as exc:
                row[fm.target] = None
                reasons.append(f"{fm.target}: {exc}")
        for f in entity.fields:
            v = row.get(f.name)
            if f.required and v in (None, ""):
                reasons.append(f"{f.name}: required value missing")
            if v is not None and f.min_value is not None and isinstance(v, (int, float)) and v < f.min_value:
                reasons.append(f"{f.name}: {v} below minimum {f.min_value}")
            if v is not None and f.type == "email" and not EMAIL_RE.match(str(v)):
                reasons.append(f"{f.name}: invalid email {v!r}")
            if v is not None and f.enum_values and v not in f.enum_values:
                reasons.append(f"{f.name}: {v!r} not in {list(f.enum_values)}")
        pk = row.get(entity.primary_key)
        if pk is not None:
            if pk in seen_pk:
                reasons.append(f"{entity.primary_key}: duplicate primary key {pk!r}")
            seen_pk.add(pk)
        if reasons:
            bad.append((idx, reasons, raw))
        else:
            good.append(row)
    return good, bad


def run(cfg: CustomerConfig, spec: MappingSpec, *, db_path: str | Path | None = None,
        allow_drift: bool = False, raw_dir: str | Path | None = None) -> RunResult:
    if spec.status != "approved":
        raise ValueError(f"spec v{spec.version} is {spec.status}; only approved specs can run")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    db_path = Path(db_path or cfg.out_dir / f"{cfg.customer}.db")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result = RunResult(run_id=run_id, customer=cfg.customer, spec_version=spec.version, status="running",
                       db_path=str(db_path))
    src_cfg = {s.file: s for s in cfg.sources}
    raw_root = Path(raw_dir) if raw_dir else cfg.raw_dir

    staged: dict[str, list[tuple[str, dict]]] = defaultdict(list)  # entity -> [(system, row)]
    for sm in spec.sources:
        sc = src_cfg.get(sm.file)
        df = load_table(raw_root / sm.file, sheet=sc.sheet if sc else 0)
        sr = SourceResult(file=sm.file, entity=sm.entity, system=sm.system, rows_in=len(df))
        drift: DriftReport = detect_drift(df, sm)
        sr.drift = drift.to_dict() if drift.severity != "none" else None
        if drift.blocking and not allow_drift:
            sr.reasons["blocked by schema drift"] = len(df)
            sr.quarantined = len(df)
            result.sources.append(sr)
            continue
        good, bad = transform_rows(df, sm, sm.entity)
        for idx, reasons, raw in bad:
            con.execute("INSERT INTO quarantine VALUES (?,?,?,?,?,?)",
                        (run_id, sm.file, idx, sm.entity, json.dumps(reasons), json.dumps(raw)))
            for r in reasons:
                sr.reasons[r.split(":", 1)[0] + ": " + _reason_kind(r)] += 1
        sr.rows_ok, sr.quarantined = len(good), len(bad)
        for f in sm.fields:
            vals = [r.get(f.target) for r in good]
            sr.fill_rate[f.target] = round(sum(v is not None for v in vals) / len(vals), 3) if vals else 0.0
            con.execute("INSERT INTO lineage VALUES (?,?,?,?,?,?,?,?)",
                        (run_id, sm.entity, f.target, sm.file, f.source, json.dumps(f.chain()), spec.version,
                         f.proposed_by))
        staged[sm.entity].extend((sm.system, r) for r in good)
        result.sources.append(sr)

    # Entity resolution across every account source.
    records = [Record(key=f"{sys}:{r['account_id']}", system=sys, data={k: v for k, v in r.items() if k != "account_id"})
               for sys, r in staged.get("account", [])]
    res: Resolution = resolve_accounts(records, threshold=cfg.match_threshold, system_priority=cfg.system_priority)
    result.accounts_in, result.golden_accounts = len(records), len(res.golden)
    result.merges = len(records) - len(res.golden)
    for g in res.golden:
        con.execute("INSERT OR REPLACE INTO accounts VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (g["golden_id"], g.get("name"), g.get("domain"), g.get("phone"), g.get("country"),
                     g.get("industry"), g.get("annual_revenue_usd"), g.get("created_on"),
                     json.dumps(g["member_keys"]), run_id))
    for key, gid in res.xref.items():
        con.execute("INSERT OR REPLACE INTO account_xref VALUES (?,?,?,?)", (key, gid, key.split(":", 1)[0], run_id))
    for m in res.matches:
        con.execute("INSERT INTO match_log VALUES (?,?,?,?,?)", (run_id, m.a, m.b, m.score, json.dumps(m.signals)))

    # Child entities: remap foreign keys onto golden accounts; orphans go to quarantine.
    def golden_for(system: str, account_id) -> str | None:
        return res.xref.get(f"{system}:{account_id}")

    for system, r in staged.get("contact", []):
        gid = golden_for(system, r["account_id"])
        if gid is None:
            result.orphans += 1
            con.execute("INSERT INTO quarantine VALUES (?,?,?,?,?,?)", (run_id, f"[{system}]", -1, "contact",
                        json.dumps([f"account_id: orphan foreign key {r['account_id']!r}"]), json.dumps(r)))
            continue
        con.execute("INSERT OR REPLACE INTO contacts VALUES (?,?,?,?,?,?,?,?)",
                    (f"{system}:{r['contact_id']}", gid, r.get("first_name"), r.get("last_name"), r.get("email"),
                     r.get("phone"), r.get("title"), run_id))
    for system, r in staged.get("invoice", []):
        gid = golden_for(system, r["account_id"])
        if gid is None:
            result.orphans += 1
            con.execute("INSERT INTO quarantine VALUES (?,?,?,?,?,?)", (run_id, f"[{system}]", -1, "invoice",
                        json.dumps([f"account_id: orphan foreign key {r['account_id']!r}"]), json.dumps(r)))
            continue
        con.execute("INSERT OR REPLACE INTO invoices VALUES (?,?,?,?,?,?,?,?)",
                    (f"{system}:{r['invoice_id']}", gid, r.get("amount"), r.get("currency") or "USD",
                     r.get("issued_on"), r.get("due_on"), r.get("status"), run_id))

    blocked = any(s.drift and s.drift["severity"] == "blocking" for s in result.sources) and not allow_drift
    result.status = "blocked_by_drift" if blocked else "succeeded"
    con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?)",
                (run_id, cfg.customer, spec.version, started, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 result.status, json.dumps(result.to_dict(), default=str)))
    con.commit()
    con.close()
    return result


def _reason_kind(reason: str) -> str:
    text = reason.split(":", 1)[1].strip() if ":" in reason else reason
    for key in ("required value missing", "duplicate primary key", "invalid email", "below minimum", "not in",
                "unrecognised date", "does not match format", "not a number", "bad", "unknown country",
                "not in value map", "orphan"):
        if key in text:
            return key
    return text[:40]
