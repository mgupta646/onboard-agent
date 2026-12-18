"""Per-customer deployment config (customer.yaml).

One folder per customer: raw exports, a customer.yaml, versioned specs and
the output warehouse. Onboarding customer #12 is a new folder, not a fork.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class SourceConfig(BaseModel):
    file: str
    entity: str
    system: str
    sheet: str | int | None = 0


class CustomerConfig(BaseModel):
    customer: str
    display_name: str = ""
    default_country: str = "US"
    context: str = ""
    system_priority: list[str] = Field(default_factory=list)
    match_threshold: float = 0.8
    sources: list[SourceConfig]
    root: Path = Path(".")

    @property
    def raw_dir(self) -> Path:
        return self.root / "raw"

    @property
    def spec_dir(self) -> Path:
        return self.root / "specs"

    @property
    def out_dir(self) -> Path:
        return self.root / "out"

    @classmethod
    def load(cls, customer_dir: str | Path) -> CustomerConfig:
        customer_dir = Path(customer_dir)
        data = yaml.safe_load((customer_dir / "customer.yaml").read_text())
        data["root"] = customer_dir
        return cls.model_validate(data)
