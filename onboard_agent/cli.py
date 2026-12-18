"""Command line: the FDE's day-to-day interface during an onboarding.

  onboard propose data/customers/acme_corp --provider anthropic
  onboard review  data/customers/acme_corp
  onboard set     data/customers/acme_corp --file crm_accounts.csv --target phone --source "Phone #"
  onboard approve data/customers/acme_corp --reviewer mehul
  onboard run     data/customers/acme_corp
  onboard drift   data/customers/acme_corp --raw-dir data/customers/acme_corp/raw_next_month
  onboard demo
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import service
from .report import review_sheet


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="onboard", description="AI-assisted customer data onboarding")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("propose", help="profile exports and propose a mapping spec")
    p.add_argument("customer_dir")
    p.add_argument("--provider", default=None, help="offline | anthropic | openai (default: $ONBOARD_PROVIDER or offline)")

    p = sub.add_parser("review", help="print the review sheet for the latest spec")
    p.add_argument("customer_dir")

    p = sub.add_parser("set", help="human override of one field mapping (creates a new spec version)")
    p.add_argument("customer_dir")
    p.add_argument("--file", required=True)
    p.add_argument("--target", required=True)
    p.add_argument("--source", default=None)
    p.add_argument("--transforms", default="[]", help='JSON list, e.g. \'[{"name":"parse_date","args":{"format":"%%Y-%%m-%%d"}}]\'')
    p.add_argument("--reviewer", default="human")

    p = sub.add_parser("approve", help="approve the latest spec")
    p.add_argument("customer_dir")
    p.add_argument("--reviewer", required=True)
    p.add_argument("--accept-needs-review", action="store_true")

    p = sub.add_parser("run", help="run the approved spec into the warehouse")
    p.add_argument("customer_dir")
    p.add_argument("--raw-dir", default=None)
    p.add_argument("--allow-drift", action="store_true")

    p = sub.add_parser("drift", help="compare a new export against the approved spec")
    p.add_argument("customer_dir")
    p.add_argument("--raw-dir", required=True)

    p = sub.add_parser("demo", help="end-to-end demo on a scratch copy of the sample customer")
    p.add_argument("--provider", default=None)
    p.add_argument("--customer", default="acme_corp")

    args = ap.parse_args(argv)

    if args.cmd == "propose":
        spec, path, usage = service.propose(args.customer_dir, args.provider)
        q = spec.review_queue
        print(f"wrote {path} ({sum(len(s.fields) for s in spec.sources)} fields, "
              f"{sum(1 for _, f in q if f.status == 'needs_review')} need review)")
        print(f"review sheet: {Path(path).parent / 'REVIEW.md'}")
        if usage["calls"]:
            _print({"llm_usage": usage})
    elif args.cmd == "review":
        _, spec, _ = service.current_spec(args.customer_dir)
        print(review_sheet(spec))
    elif args.cmd == "set":
        path = service.override(args.customer_dir, args.file, args.target, args.source, json.loads(args.transforms),
                                args.reviewer)
        print(f"wrote {path}")
    elif args.cmd == "approve":
        try:
            path = service.approve(args.customer_dir, args.reviewer, args.accept_needs_review)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"approved {path}")
    elif args.cmd == "run":
        result = service.execute(args.customer_dir, args.raw_dir, args.allow_drift)
        _print(result.to_dict())
        return 0 if result.status == "succeeded" else 3
    elif args.cmd == "drift":
        _print(service.drift(args.customer_dir, args.raw_dir))
    elif args.cmd == "demo":
        return demo(args.customer, args.provider)
    return 0


def demo(customer: str, provider: str | None) -> int:
    src = Path(__file__).resolve().parent.parent / "data" / "customers" / customer
    work = Path("demo_workspace") / customer
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(src, work, ignore=shutil.ignore_patterns("specs", "out"))
    print(f"== 1. propose mapping for {customer} (provider={provider or 'offline'})")
    spec, path, usage = service.propose(work, provider)
    pending = [f"{file}:{f.target}" for file, f in spec.review_queue if f.status == "needs_review"]
    print(f"   {path.name}: {len(pending)} field(s) flagged for review")
    for item in pending:
        print(f"   - {item}")
    print("== 2. reviewer approves (demo accepts flagged fields; in real life a human checks REVIEW.md)")
    service.approve(work, reviewer="demo-reviewer", accept_needs_review=True)
    print("== 3. run pipeline")
    res = service.execute(work)
    d = res.to_dict()
    print(f"   status={d['status']} golden_accounts={d['golden_accounts']} merged={d['duplicates_merged']} "
          f"orphans={d['orphan_rows']}")
    for s in d["sources"]:
        print(f"   {s['file']:<24} in={s['rows_in']:<4} loaded={s['rows_loaded']:<4} quarantined={s['rows_quarantined']}")
    print(f"   report: {work / 'out' / 'quality_report.md'}")
    nxt = work / "raw_next_month"
    if nxt.exists():
        print("== 4. next month's export arrives: drift check")
        for rep in service.drift(work, nxt):
            if rep["severity"] != "none":
                print(f"   {rep['file']}: {rep['severity']} missing={rep['missing_mapped_columns']} "
                      f"new={rep['new_columns']} renames={rep['rename_suggestions']}")
        res2 = service.execute(work, raw_dir=nxt)
        print(f"   run on new export without fixing the spec: status={res2.status} (blocked instead of loading bad data)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
