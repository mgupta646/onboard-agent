"""Entity resolution: the same company appears in the CRM and the ERP with
different IDs and slightly different names. Merge them into golden records.

Blocking keeps it near-linear; scoring is explainable (every merge records
which signals fired), because a customer will ask why two accounts merged.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher

LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "l l c", "ltd", "limited", "corp", "corporation", "co", "company", "gmbh", "plc",
    "pvt", "private", "sa", "bv", "ag", "llp", "lp", "pte", "group", "holdings", "the",
}


def normalize_company(name: str | None) -> str:
    if not name:
        return ""
    s = name.lower().replace("&", " and ").replace(".", "")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    tokens = [t for t in s.split() if t not in LEGAL_SUFFIXES]
    return " ".join(tokens)


@dataclass
class Record:
    key: str  # namespaced "system:id"
    system: str
    data: dict


@dataclass
class MatchDecision:
    a: str
    b: str
    score: float
    signals: dict[str, float]


@dataclass
class Resolution:
    golden: list[dict] = field(default_factory=list)
    xref: dict[str, str] = field(default_factory=dict)  # member key -> golden id
    matches: list[MatchDecision] = field(default_factory=list)


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def score_pair(a: dict, b: dict) -> tuple[float, dict[str, float]]:
    na, nb = normalize_company(a.get("name")), normalize_company(b.get("name"))
    ta, tb = set(na.split()), set(nb.split())
    name_ratio = SequenceMatcher(None, na, nb).ratio() if na and nb else 0.0
    jacc = len(ta & tb) / len(ta | tb) if ta | tb else 0.0
    name_sim = max(name_ratio, jacc)
    signals = {"name": round(name_sim, 3)}
    score = 0.6 * name_sim
    for fld, w in (("domain", 0.25), ("phone", 0.15)):
        va, vb = a.get(fld), b.get(fld)
        if va and vb:
            if va == vb:
                signals[fld] = 1.0
                score += w
            else:
                signals[fld] = 0.0
                score -= w / 2
        else:
            score += w * name_sim * 0.6  # missing evidence: partial credit scaled by name similarity
    return round(score, 4), signals


def resolve_accounts(records: list[Record], *, threshold: float = 0.8,
                     system_priority: list[str] | None = None) -> Resolution:
    priority = {s: i for i, s in enumerate(system_priority or [])}
    blocks: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        norm = normalize_company(r.data.get("name"))
        if norm:
            blocks["n:" + norm[:4]].append(r)
            blocks["t:" + norm.split()[0]].append(r)
        if r.data.get("domain"):
            blocks["d:" + r.data["domain"]].append(r)
        if r.data.get("phone"):
            blocks["p:" + r.data["phone"]].append(r)

    uf = _UnionFind()
    for r in records:
        uf.find(r.key)
    seen: set[tuple[str, str]] = set()
    res = Resolution()
    for members in blocks.values():
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                pair = tuple(sorted((a.key, b.key)))
                if a.key == b.key or pair in seen:
                    continue
                seen.add(pair)
                s, sig = score_pair(a.data, b.data)
                strong_id = sig.get("domain") == 1.0 and sig["name"] >= 0.6
                if s >= threshold or strong_id:
                    uf.union(a.key, b.key)
                    res.matches.append(MatchDecision(pair[0], pair[1], s, sig))

    clusters: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        clusters[uf.find(r.key)].append(r)

    for n, root in enumerate(sorted(clusters), start=1):
        members = sorted(clusters[root], key=lambda r: (priority.get(r.system, 99), r.key))
        gid = f"ACC-{n:06d}"
        golden: dict = {"golden_id": gid, "member_keys": [m.key for m in members]}
        fields = {k for m in members for k in m.data}
        for fld in sorted(fields):
            vals = [m.data.get(fld) for m in members if m.data.get(fld) not in (None, "")]
            if not vals:
                golden[fld] = None
                continue
            counts = Counter(str(v) for v in vals)
            top = counts.most_common(1)[0][1]
            # survivorship: most frequent value, ties broken by system priority
            golden[fld] = next(v for v in vals if counts[str(v)] == top)
        res.golden.append(golden)
        for m in members:
            res.xref[m.key] = gid
    return res
