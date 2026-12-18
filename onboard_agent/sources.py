"""Load customer exports (CSV, TSV, XLSX, JSON, JSONL) as raw string tables.

Real customer exports are messy: report titles above the header, trailing
summary rows, BOMs, odd delimiters, nested JSON. Everything is loaded as
strings so that no information is lost before profiling.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pandas as pd


def _detect_header_row(rows: list[list[str]], max_scan: int = 15) -> int:
    """Index of the first row that looks like a header (mostly non-empty, mostly non-numeric)."""
    width = max((len(r) for r in rows[:max_scan]), default=0)
    for i, row in enumerate(rows[:max_scan]):
        cells = [c for c in row if str(c).strip()]
        if width and len(cells) >= max(2, int(0.6 * width)):
            non_numeric = sum(1 for c in cells if not str(c).replace(".", "").replace(",", "").strip().isdigit())
            if non_numeric >= 0.8 * len(cells):
                return i
    return 0


def _drop_footer(df: pd.DataFrame) -> pd.DataFrame:
    """Drop trailing 'Total' / 'Grand total' summary rows that reports append."""
    while len(df):
        first = str(df.iloc[-1, 0]).strip().lower()
        filled = df.iloc[-1].astype(str).str.strip().replace({"nan": ""}).astype(bool).sum()
        if first.startswith(("total", "grand total", "sum", "count")) or filled <= 1:
            df = df.iloc[:-1]
        else:
            break
    return df


def _frame_from_rows(rows: list[list[str]]) -> pd.DataFrame:
    h = _detect_header_row(rows)
    header = [str(c).strip() or f"column_{i}" for i, c in enumerate(rows[h])]
    body = [r + [""] * (len(header) - len(r)) for r in rows[h + 1 :]]
    df = pd.DataFrame([r[: len(header)] for r in body], columns=header, dtype=str)
    df = df.replace({"nan": ""}).fillna("")
    return _drop_footer(df).reset_index(drop=True)


def _flatten(record: dict, parent: str = "") -> dict:
    out = {}
    for k, v in record.items():
        key = f"{parent}.{k}" if parent else str(k)
        if isinstance(v, dict):
            out.update(_flatten(v, key))
        elif isinstance(v, list):
            out[key] = json.dumps(v)
        else:
            out[key] = "" if v is None else str(v)
    return out


def load_table(path: str | Path, sheet: str | int | None = 0) -> pd.DataFrame:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv", ".txt"}:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
            delim = dialect.delimiter
        except csv.Error:
            delim = "\t" if suffix == ".tsv" else ","
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        return _frame_from_rows(rows)
    if suffix in {".xlsx", ".xlsm", ".xls"}:
        raw = pd.read_excel(path, sheet_name=sheet, header=None, dtype=str).fillna("")
        rows = raw.astype(str).values.tolist()
        return _frame_from_rows(rows)
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            # find the first list of records inside the envelope, e.g. {"data": {"results": [...]}}
            stack = [data]
            records = None
            while stack and records is None:
                node = stack.pop(0)
                for v in node.values():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        records = v
                        break
                    if isinstance(v, dict):
                        stack.append(v)
            data = records or [data]
        return pd.DataFrame([_flatten(r) for r in data], dtype=str).fillna("")
    if suffix == ".jsonl":
        recs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return pd.DataFrame([_flatten(r) for r in recs], dtype=str).fillna("")
    raise ValueError(f"unsupported file type: {path.name}")
