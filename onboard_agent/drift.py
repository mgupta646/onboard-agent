"""Schema drift detection.

Customers change their exports without telling anyone: a column gets
renamed, a date format flips, a field starts arriving empty. The approved
spec stores a fingerprint of every source column; each run compares the new
file against it and decides whether it is safe to load.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from .profiler import profile_table
from .spec import SourceMapping


@dataclass
class DriftReport:
    file: str
    missing_mapped_columns: list[str] = field(default_factory=list)
    new_columns: list[str] = field(default_factory=list)
    type_changes: dict[str, tuple[str, str]] = field(default_factory=dict)
    rename_suggestions: dict[str, str] = field(default_factory=dict)

    @property
    def blocking(self) -> bool:
        """Blocking drift means loading would silently drop or corrupt mapped data."""
        return bool(self.missing_mapped_columns or self.type_changes)

    @property
    def severity(self) -> str:
        if self.blocking:
            return "blocking"
        if self.new_columns:
            return "info"
        return "none"

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "severity": self.severity,
            "missing_mapped_columns": self.missing_mapped_columns,
            "new_columns": self.new_columns,
            "type_changes": {k: {"was": a, "now": b} for k, (a, b) in self.type_changes.items()},
            "rename_suggestions": self.rename_suggestions,
        }


COMPATIBLE = {frozenset({"integer_id", "number"}), frozenset({"string_id", "integer_id"}),
              frozenset({"text", "categorical"}), frozenset({"string_id", "text"})}


def detect_drift(df: pd.DataFrame, sm: SourceMapping) -> DriftReport:
    rep = DriftReport(file=sm.file)
    now = {p.name: p.inferred for p in profile_table(df)}
    was = sm.source_fingerprint
    mapped = {f.source for f in sm.fields if f.source}
    rep.missing_mapped_columns = sorted(c for c in mapped if c not in now)
    rep.new_columns = sorted(c for c in now if c not in was)
    for col in mapped & set(now):
        before, after = was.get(col), now[col]
        if before and after != before and frozenset({before, after}) not in COMPATIBLE and after != "empty":
            rep.type_changes[col] = (before, after)
    # A missing column plus a new column of the same type is probably a rename.
    for missing in rep.missing_mapped_columns:
        for new in rep.new_columns:
            if was.get(missing) == now.get(new):
                rep.rename_suggestions[missing] = new
                break
    return rep
