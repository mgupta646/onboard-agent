import sqlite3

import pytest

from onboard_agent import service
from onboard_agent.resolve import Record, normalize_company, resolve_accounts
from onboard_agent.spec import MappingSpec


def test_approval_is_blocked_while_fields_need_review(acme):
    service.propose(acme)
    with pytest.raises(ValueError, match="need review"):
        service.approve(acme, "mehul")


def test_unapproved_spec_cannot_run(acme):
    service.propose(acme)
    with pytest.raises(ValueError, match="only approved"):
        service.execute(acme)


def test_override_bumps_version_and_records_reviewer(acme):
    _, path, _ = service.propose(acme)
    new_path = service.override(acme, "erp_customers.xlsx", "industry", None, [], reviewer="mehul")
    new = MappingSpec.load(new_path)
    assert new.version == MappingSpec.load(path).version + 1
    f = new.source("erp_customers.xlsx").field("industry")
    assert f.proposed_by == "human" and f.status == "approved"


def test_end_to_end_quarantine_resolution_lineage(acme):
    service.propose(acme)
    service.approve(acme, "mehul", accept_needs_review=True)
    res = service.execute(acme)
    assert res.status == "succeeded"
    con = sqlite3.connect(res.db_path)
    reasons = " ".join(r[0] for r in con.execute("SELECT reasons FROM quarantine"))
    for planted in ("duplicate primary key", "required value missing", "invalid email", "below minimum",
                    "orphan foreign key"):
        assert planted in reasons
    # CRM and ERP overlap: duplicates must be merged into golden accounts
    assert res.golden_accounts < res.accounts_in
    multi = con.execute("SELECT COUNT(*) FROM accounts WHERE member_keys LIKE '%crm:%' AND member_keys LIKE '%erp:%'").fetchone()[0]
    assert multi >= 30
    # every invoice points at a golden account; lineage exists for every mapped field
    assert con.execute("SELECT COUNT(*) FROM invoices WHERE golden_account_id NOT IN (SELECT golden_id FROM accounts)").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM lineage WHERE run_id=?", (res.run_id,)).fetchone()[0] >= 29
    # revenue in thousands was scaled to dollars
    rev = con.execute("SELECT MIN(annual_revenue_usd) FROM accounts").fetchone()[0]
    assert rev >= 1_000_000


def test_schema_drift_blocks_the_run(acme):
    service.propose(acme)
    service.approve(acme, "mehul", accept_needs_review=True)
    drift = {d["file"]: d for d in service.drift(acme, acme / "raw_next_month")}
    assert drift["crm_accounts.csv"]["severity"] == "blocking"
    assert drift["crm_accounts.csv"]["rename_suggestions"] == {"Phone #": "Main Phone"}
    res = service.execute(acme, raw_dir=acme / "raw_next_month")
    assert res.status == "blocked_by_drift"


def test_drift_fixed_by_human_override(acme):
    service.propose(acme)
    service.approve(acme, "mehul", accept_needs_review=True)
    service.override(acme, "crm_accounts.csv", "phone", "Main Phone", [{"name": "normalize_phone"}], "mehul")
    service.approve(acme, "mehul", accept_needs_review=True)
    _, spec, _ = service.current_spec(acme)
    # fingerprint still lists the old column; drift on missing mapped columns is resolved
    res = service.execute(acme, raw_dir=acme / "raw_next_month", allow_drift=True)
    assert res.status == "succeeded"
    assert spec.source("crm_accounts.csv").field("phone").source == "Main Phone"


def test_normalize_company():
    assert normalize_company("Initech, L.L.C.") == normalize_company("INITECH LLC") == "initech"
    assert normalize_company("Stark Industries Inc.") == "stark industries"


def test_resolution_merges_variants_but_not_lookalikes():
    recs = [
        Record("crm:1", "crm", {"name": "Hooli Inc.", "domain": "hooli.com", "phone": "+14155550100"}),
        Record("erp:9", "erp", {"name": "HOOLI Incorporated", "domain": "hooli.com", "phone": None}),
        Record("crm:2", "crm", {"name": "Hooli Labs", "domain": "hoolilabs.ai", "phone": "+14155550999"}),
    ]
    res = resolve_accounts(recs, system_priority=["crm", "erp"])
    assert res.xref["crm:1"] == res.xref["erp:9"]
    assert res.xref["crm:2"] != res.xref["crm:1"]
    golden = next(g for g in res.golden if "crm:1" in g["member_keys"])
    assert golden["name"] == "Hooli Inc."  # survivorship prefers the CRM
