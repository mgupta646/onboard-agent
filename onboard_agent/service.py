"""Use-case layer shared by the CLI and the HTTP API."""

from __future__ import annotations

import json
from pathlib import Path

from .config import CustomerConfig
from .drift import detect_drift
from .llm import UsageLog, get_provider
from .mapper import propose_spec
from .pipeline import RunResult, run
from .report import quality_report, review_sheet
from .sources import load_table
from .spec import MappingSpec, latest_spec_path, spec_path


def load_tables(cfg: CustomerConfig, raw_dir: Path | None = None) -> dict:
    raw_dir = raw_dir or cfg.raw_dir
    return {s.file: (load_table(raw_dir / s.file, sheet=s.sheet), s.entity, s.system) for s in cfg.sources}


def propose(customer_dir: str | Path, provider_name: str | None = None) -> tuple[MappingSpec, Path, dict]:
    cfg = CustomerConfig.load(customer_dir)
    provider = get_provider(provider_name)
    usage = UsageLog()
    prev = latest_spec_path(cfg.spec_dir, cfg.customer)
    version = MappingSpec.load(prev).version + 1 if prev else 1
    spec, reports = propose_spec(cfg.customer, load_tables(cfg), provider=provider, default_country=cfg.default_country,
                                 customer_context=cfg.context, version=version, usage=usage)
    path = spec.save(spec_path(cfg.spec_dir, cfg.customer, version))
    (cfg.spec_dir / "REVIEW.md").write_text(review_sheet(spec, reports))
    return spec, path, usage.summary()


def current_spec(customer_dir: str | Path) -> tuple[CustomerConfig, MappingSpec, Path]:
    cfg = CustomerConfig.load(customer_dir)
    path = latest_spec_path(cfg.spec_dir, cfg.customer)
    if path is None:
        raise FileNotFoundError(f"no spec for {cfg.customer}; run propose first")
    return cfg, MappingSpec.load(path), path


def override(customer_dir: str | Path, file: str, target: str, source: str | None, transforms: list[dict] | None,
             reviewer: str) -> Path:
    cfg, spec, _ = current_spec(customer_dir)
    new = spec.override(file, target, source=source, transforms=transforms, reviewer=reviewer)
    path = new.save(spec_path(cfg.spec_dir, cfg.customer, new.version))
    (cfg.spec_dir / "REVIEW.md").write_text(review_sheet(new))
    return path


def approve(customer_dir: str | Path, reviewer: str, accept_needs_review: bool = False) -> Path:
    cfg, spec, path = current_spec(customer_dir)
    approved = spec.approve(reviewer, accept_needs_review=accept_needs_review)
    return approved.save(path)


def execute(customer_dir: str | Path, raw_dir: str | Path | None = None, allow_drift: bool = False) -> RunResult:
    cfg, spec, _ = current_spec(customer_dir)
    result = run(cfg, spec, allow_drift=allow_drift, raw_dir=raw_dir)
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    (cfg.out_dir / "quality_report.md").write_text(quality_report(result))
    (cfg.out_dir / "last_run.json").write_text(json.dumps(result.to_dict(), indent=2, default=str))
    return result


def drift(customer_dir: str | Path, raw_dir: str | Path) -> list[dict]:
    cfg, spec, _ = current_spec(customer_dir)
    out = []
    for sm in spec.sources:
        path = Path(raw_dir) / sm.file
        if not path.exists():
            continue
        sc = next(s for s in cfg.sources if s.file == sm.file)
        out.append(detect_drift(load_table(path, sheet=sc.sheet), sm).to_dict())
    return out
