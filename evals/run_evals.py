"""Offline evaluation harness with a CI gate.

Measures what a customer actually cares about:
  - mapping accuracy against hand-labelled golden mappings
  - silent error rate: wrong mappings that were NOT flagged for review
    (the metric that matters most: a flagged error costs a reviewer a minute,
    a silent error corrupts production data)
  - entity resolution precision/recall against ground-truth company IDs
  - end-to-end load rate

  python evals/run_evals.py --provider offline --gate
  python evals/run_evals.py --provider anthropic
"""

from __future__ import annotations

import argparse
import itertools
import json
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from onboard_agent import service  # noqa: E402
from onboard_agent.spec import MappingSpec, latest_spec_path  # noqa: E402

CUSTOMERS = ["acme_corp", "globex_gmbh"]


def _value_map(f) -> dict | None:
    step = next((t for t in f.transforms if t.name == "map_values"), None)
    return step.args.get("mapping", {}) if step else None


def mapping_metrics(spec: MappingSpec, gold: dict, gold_values: dict) -> dict:
    """A field counts as correct only if the source column is right AND, for enums, every code maps correctly."""
    tp = fp = fn = correct = total = silent = flagged_wrong = 0
    errors = []
    for sm in spec.sources:
        g = gold[sm.file]
        for f in sm.fields:
            want, got = g.get(f.target), f.source
            total += 1
            ok = want == got
            want_vm = gold_values.get(sm.file, {}).get(f.target)
            if ok and want_vm is not None and _value_map(f) != want_vm:
                ok = False
                got = f"{got} (wrong value map: {_value_map(f)})"
            correct += ok
            if got is not None and ok:
                tp += 1
            if got is not None and not ok:
                fp += 1
            if want is not None and got != want:
                fn += 1
            if not ok:
                flagged = f.status == "needs_review"
                flagged_wrong += flagged
                silent += not flagged
                errors.append({"file": sm.file, "target": f.target, "expected": want, "got": got, "flagged": flagged})
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    return {"fields": total, "accuracy": correct / total, "precision": precision, "recall": recall,
            "wrong": total - correct, "wrong_but_flagged": flagged_wrong, "silent_errors": silent,
            "silent_error_rate": silent / total, "errors": errors}


def er_metrics(db_path: Path, truth: dict[str, str]) -> dict:
    con = sqlite3.connect(db_path)
    xref = dict(con.execute("SELECT source_key, golden_id FROM account_xref").fetchall())
    con.close()
    keys = sorted(k for k in xref if k in truth)
    tp = fp = fn = 0
    for a, b in itertools.combinations(keys, 2):
        same_pred = xref[a] == xref[b]
        same_true = truth[a] == truth[b]
        tp += same_pred and same_true
        fp += same_pred and not same_true
        fn += same_true and not same_pred
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return {"pairs_true": tp + fn, "precision": p, "recall": r, "f1": 2 * p * r / (p + r) if p + r else 0.0}


def evaluate(provider: str | None) -> dict:
    results = {}
    for cust in CUSTOMERS:
        gold = json.loads((ROOT / "data" / "golden" / f"{cust}.mapping.json").read_text())
        truth = json.loads((ROOT / "data" / "golden" / f"{cust}.entities.json").read_text())
        gold_values = json.loads((ROOT / "data" / "golden" / f"{cust}.value_maps.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / cust
            shutil.copytree(ROOT / "data" / "customers" / cust, work, ignore=shutil.ignore_patterns("specs", "out"))
            spec, _, usage = service.propose(work, provider)
            m = mapping_metrics(spec, gold, gold_values)
            # End-to-end uses the golden mapping (simulating reviewer corrections) so ER and load
            # metrics measure the pipeline, independent of mapping mistakes.
            for sm in spec.sources:
                for f in sm.fields:
                    want = gold[sm.file].get(f.target)
                    want_vm = gold_values.get(sm.file, {}).get(f.target)
                    if f.source != want:
                        chain = _default_chain(spec, sm.file, f.target, want, work)
                    elif want_vm is not None and _value_map(f) != want_vm:
                        chain = [{"name": "map_values", "args": {"mapping": want_vm}}]
                    else:
                        continue
                    if want_vm is not None:
                        chain = [{"name": "map_values", "args": {"mapping": want_vm}}]
                    service.override(work, sm.file, f.target, want, chain, reviewer="eval")
                    spec = MappingSpec.load(latest_spec_path(work / "specs", cust))
            service.approve(work, "eval", accept_needs_review=True)
            res = service.execute(work)
            d = res.to_dict()
            rows_in = sum(s["rows_in"] for s in d["sources"])
            rows_ok = sum(s["rows_loaded"] for s in d["sources"])
            results[cust] = {"mapping": m, "entity_resolution": er_metrics(Path(res.db_path), truth),
                             "load_rate": rows_ok / rows_in, "llm_usage": usage}
    return results


def _default_chain(spec: MappingSpec, file: str, target: str, source: str | None, work: Path) -> list[dict]:
    """Transforms a reviewer would pick for a corrected field: reuse the heuristic suggestion for that column."""
    if source is None:
        return []
    from onboard_agent.canonical import get_entity
    from onboard_agent.config import CustomerConfig
    from onboard_agent.heuristics import suggest_transforms
    from onboard_agent.profiler import profile_column
    from onboard_agent.sources import load_table

    cfg = CustomerConfig.load(work)
    sm = spec.source(file)
    df = load_table(cfg.raw_dir / file)
    chain, _ = suggest_transforms(get_entity(sm.entity).field(target), profile_column(source, df[source]),
                                  cfg.default_country)
    return [t.model_dump() for t in chain]


def to_markdown(results: dict, provider: str) -> str:
    lines = [f"## Eval results (provider: `{provider}`)", "",
             "| Customer | Mapping accuracy | Precision | Recall | Wrong | Caught by review | Silent errors | ER precision | ER recall | Load rate |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for cust, r in results.items():
        m, e = r["mapping"], r["entity_resolution"]
        lines.append(f"| {cust} | {m['accuracy']:.1%} | {m['precision']:.1%} | {m['recall']:.1%} | {m['wrong']} | "
                     f"{m['wrong_but_flagged']} | {m['silent_errors']} | {e['precision']:.1%} | {e['recall']:.1%} | "
                     f"{r['load_rate']:.1%} |")
    lines += ["", "Mapping errors:", ""]
    for cust, r in results.items():
        for err in r["mapping"]["errors"]:
            flag = "flagged" if err["flagged"] else "SILENT"
            lines.append(f"- {cust} `{err['file']}` `{err['target']}`: expected `{err['expected']}`, got `{err['got']}` ({flag})")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="offline")
    ap.add_argument("--gate", action="store_true", help="exit non-zero if thresholds are not met")
    ap.add_argument("--baseline", default=None, help="baseline JSON; fail on regression beyond --tolerance")
    ap.add_argument("--tolerance", type=float, default=0.02)
    ap.add_argument("--max-silent-error-rate", type=float, default=0.0,
                    help="hard floor: wrong mappings that skip the review queue")
    ap.add_argument("--min-er-f1", type=float, default=0.9)
    args = ap.parse_args()

    results = evaluate(None if args.provider == "offline" else args.provider)
    out = ROOT / "evals" / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    (out / f"{args.provider}.json").write_text(json.dumps({"date": stamp, "results": results}, indent=2))
    md = to_markdown(results, args.provider)
    (out / f"{args.provider}.md").write_text(md)
    print(md)

    if args.gate:
        failures = []
        baseline = json.loads(Path(args.baseline).read_text())["results"] if args.baseline else {}
        for cust, r in results.items():
            base = baseline.get(cust)
            if base:
                checks = [("mapping accuracy", r["mapping"]["accuracy"], base["mapping"]["accuracy"]),
                          ("ER F1", r["entity_resolution"]["f1"], base["entity_resolution"]["f1"]),
                          ("load rate", r["load_rate"], base["load_rate"])]
                for name, now, was in checks:
                    if now < was - args.tolerance:
                        failures.append(f"{cust}: {name} regressed {was:.1%} -> {now:.1%}")
            if r["mapping"]["silent_error_rate"] > args.max_silent_error_rate:
                failures.append(f"{cust}: silent error rate {r['mapping']['silent_error_rate']:.1%} > {args.max_silent_error_rate:.0%}")
            if r["entity_resolution"]["f1"] < args.min_er_f1:
                failures.append(f"{cust}: ER F1 {r['entity_resolution']['f1']:.1%} < {args.min_er_f1:.0%}")
        if failures:
            print("EVAL GATE FAILED:\n  " + "\n  ".join(failures))
            return 1
        print("EVAL GATE PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
