import pandas as pd

from onboard_agent.profiler import mask_value, profile_column
from onboard_agent.sources import load_table


def test_mask_value_hides_pii_but_keeps_shape():
    assert mask_value("ava.kim@hooli.io") == "a***@hooli.io"
    masked = mask_value("(212) 555-0142")
    assert masked.startswith("(21") and masked.endswith("42") and "555" not in masked
    assert mask_value("123-45-6789") == "***-**-****"


def test_profile_infers_types():
    assert profile_column("e", pd.Series(["a@b.com", "c@d.org", "x@y.io"])).inferred == "email"
    assert profile_column("d", pd.Series(["13/01/2026", "02/02/2026", "28/03/2026"])).date_format == "%d/%m/%Y"
    assert profile_column("t", pd.Series(["1700000000", "1700100000", "1700200000"])).inferred == "epoch"
    cat = profile_column("s", pd.Series(["P", "U", "P", "OD", "V", "P", "U", "P"]))
    assert cat.inferred == "categorical" and set(cat.top_values) == {"P", "U", "OD", "V"}


def test_ambiguous_dates_are_flagged():
    p = profile_column("d", pd.Series(["01/02/2026", "03/04/2026", "05/06/2026"]))
    assert p.date_ambiguous


def test_prompt_view_contains_only_masked_samples():
    p = profile_column("Email", pd.Series(["ava.kim@hooli.io", "liam.patel@globex.io"]))
    view = p.for_prompt()
    assert "ava.kim@hooli.io" not in str(view)
    assert "samples" in view


def test_load_csv_skips_report_title_and_footer(acme):
    df = load_table(acme / "raw" / "crm_accounts.csv")
    assert list(df.columns)[0] == "Account ID"
    assert not df.iloc[:, 0].str.lower().str.startswith("total").any()
    assert len(df) == 48


def test_load_nested_json_and_semicolon_csv(globex):
    df = load_table(globex / "raw" / "billing_customers.json")
    assert "company.name" in df.columns and "contact.tel" in df.columns
    inv = load_table(globex / "raw" / "rechnungen.csv")
    assert "Rechnungsnr" in inv.columns and len(inv) == 160
