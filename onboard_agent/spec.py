"""Mapping specs: the versioned, human-reviewable artifact of onboarding.

A spec is plain YAML that lives in git next to the customer's config. The
agent proposes it, a human reviews and approves it, and the pipeline only
ever runs approved specs. Every change produces a new version, so every
loaded row can be traced back to the exact spec that produced it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

FieldStatus = Literal["proposed", "needs_review", "approved", "rejected"]


class TransformStep(BaseModel):
    name: str
    args: dict = Field(default_factory=dict)


class FieldMapping(BaseModel):
    target: str
    source: str | None = None
    transforms: list[TransformStep] = Field(default_factory=list)
    confidence: float = 0.0
    rationale: str = ""
    proposed_by: Literal["heuristic", "llm", "llm+heuristic", "human"] = "heuristic"
    status: FieldStatus = "proposed"
    sample_success_rate: float | None = None

    def chain(self) -> list[dict]:
        return [t.model_dump() for t in self.transforms]


class SourceMapping(BaseModel):
    file: str
    entity: str
    system: str = ""
    sheet: str | int | None = None
    fields: list[FieldMapping] = Field(default_factory=list)
    unmapped_columns: list[str] = Field(default_factory=list)
    source_fingerprint: dict[str, str] = Field(default_factory=dict)

    def field(self, target: str) -> FieldMapping | None:
        return next((f for f in self.fields if f.target == target), None)


class MappingSpec(BaseModel):
    customer: str
    version: int = 1
    status: Literal["draft", "approved"] = "draft"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    approved_by: str | None = None
    approved_at: str | None = None
    provider: str = "offline"
    sources: list[SourceMapping] = Field(default_factory=list)

    def source(self, file: str) -> SourceMapping:
        for s in self.sources:
            if s.file == file:
                return s
        raise KeyError(file)

    @property
    def review_queue(self) -> list[tuple[str, FieldMapping]]:
        return [(s.file, f) for s in self.sources for f in s.fields if f.status in {"needs_review", "proposed"}]

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False, allow_unicode=True))
        return path

    @classmethod
    def load(cls, path: str | Path) -> MappingSpec:
        return cls.model_validate(yaml.safe_load(Path(path).read_text()))

    def approve(self, reviewer: str, *, accept_needs_review: bool = False) -> MappingSpec:
        """Approve the spec. Fields still needing review block approval unless explicitly accepted."""
        pending = [f"{file}:{f.target}" for file, f in self.review_queue if f.status == "needs_review"]
        if pending and not accept_needs_review:
            raise ValueError(f"cannot approve: {len(pending)} field(s) need review: {', '.join(pending)}")
        new = self.model_copy(deep=True)
        for s in new.sources:
            for f in s.fields:
                if f.status in {"proposed", "needs_review"}:
                    f.status = "approved"
        new.status = "approved"
        new.approved_by = reviewer
        new.approved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return new

    def override(self, file: str, target: str, *, source: str | None, transforms: list[dict] | None = None,
                 reviewer: str = "human") -> MappingSpec:
        """A human correction. Bumps the version and records who made it."""
        new = self.model_copy(deep=True)
        sm = new.source(file)
        fm = sm.field(target)
        step_models = [TransformStep(**t) for t in (transforms or [])]
        if fm is None:
            fm = FieldMapping(target=target)
            sm.fields.append(fm)
        fm.source = source
        fm.transforms = step_models
        fm.proposed_by = "human"
        fm.status = "approved"
        fm.confidence = 1.0
        fm.rationale = f"set by {reviewer}"
        new.version += 1
        new.status = "draft"
        return new


def latest_spec_path(spec_dir: str | Path, customer: str) -> Path | None:
    spec_dir = Path(spec_dir)
    candidates = sorted(spec_dir.glob(f"{customer}.v*.yaml"), key=lambda p: int(p.stem.rsplit(".v", 1)[1]))
    return candidates[-1] if candidates else None


def spec_path(spec_dir: str | Path, customer: str, version: int) -> Path:
    return Path(spec_dir) / f"{customer}.v{version}.yaml"
