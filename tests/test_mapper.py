"""The LLM path is tested with a scripted provider: no network, fully deterministic."""

from onboard_agent.config import CustomerConfig
from onboard_agent.llm import LLMError, ScriptedProvider
from onboard_agent.mapper import propose_source
from onboard_agent.sources import load_table


def _invoices(globex):
    cfg = CustomerConfig.load(globex)
    return load_table(cfg.raw_dir / "rechnungen.csv")


def _good_invoice_mapping(date_format="%Y-%m-%d"):
    return {"mappings": [
        {"target": "invoice_id", "source": "Rechnungsnr", "transforms": [{"name": "to_string"}], "confidence": 0.95, "rationale": "Rechnungsnummer = invoice number"},
        {"target": "account_id", "source": "Kundennr", "transforms": [{"name": "to_string"}], "confidence": 0.93, "rationale": "Kundennummer = customer number"},
        {"target": "amount", "source": "Betrag", "transforms": [{"name": "to_decimal"}], "confidence": 0.92, "rationale": "Betrag = amount"},
        {"target": "currency", "source": "Waehrung", "transforms": [{"name": "currency_code"}], "confidence": 0.95, "rationale": "Waehrung = currency"},
        {"target": "issued_on", "source": "Rechnungsdatum", "transforms": [{"name": "parse_date", "args": {"format": date_format}}], "confidence": 0.9, "rationale": "invoice date"},
        {"target": "due_on", "source": "Faellig", "transforms": [{"name": "parse_date", "args": {"format": "%Y-%m-%d"}}], "confidence": 0.9, "rationale": "faellig = due"},
        {"target": "status", "source": "Status", "transforms": [{"name": "map_values", "args": {"mapping": {"bezahlt": "paid", "offen": "open", "überfällig": "overdue", "storniert": "void"}}}], "confidence": 0.9, "rationale": "German status words"},
    ], "unmapped_columns": []}


def test_heuristic_maps_english_exports(acme):
    df = load_table(acme / "raw" / "erp_invoices.xlsx")
    sm, _, _ = propose_source(df, "erp_invoices.xlsx", "invoice")
    got = {f.target: f.source for f in sm.fields}
    assert got["invoice_id"] == "Inv No" and got["amount"] == "Amt" and got["status"] == "Stat"
    status = sm.field("status")
    assert status.transforms[0].args["mapping"] == {"P": "paid", "U": "open", "OD": "overdue", "V": "void"}


def test_llm_maps_german_export_that_heuristic_misses(globex):
    df = _invoices(globex)
    heur, _, _ = propose_source(df, "rechnungen.csv", "invoice")
    assert heur.field("account_id").source is None  # baseline cannot read German headers

    sm, report, _ = propose_source(df, "rechnungen.csv", "invoice", provider=ScriptedProvider([_good_invoice_mapping()]))
    assert sm.field("account_id").source == "Kundennr"
    assert sm.field("issued_on").source == "Rechnungsdatum"
    assert sm.field("status").sample_success_rate == 1.0
    assert report.llm_rounds == 1


def test_hallucinated_columns_and_transforms_are_rejected(globex):
    bad = _good_invoice_mapping()
    bad["mappings"][0]["source"] = "InvoiceNumber"  # does not exist
    bad["mappings"][2]["transforms"] = [{"name": "python_eval", "args": {"code": "x*2"}}]
    sm, report, _ = propose_source(_invoices(globex), "rechnungen.csv", "invoice", provider=ScriptedProvider([bad]))
    assert any("invented column" in h for h in report.hallucinations)
    assert any("unknown transform" in h for h in report.hallucinations)
    assert all(t.name != "python_eval" for f in sm.fields for t in f.transforms)


def test_dry_run_failure_triggers_self_repair(globex):
    first = _good_invoice_mapping(date_format="%d/%m/%Y")  # wrong for ISO dates: dry run fails
    fix = {"mappings": [first["mappings"][4] | {"transforms": [{"name": "parse_date", "args": {"format": "%Y-%m-%d"}}]}]}
    provider = ScriptedProvider([first, fix])
    sm, report, _ = propose_source(_invoices(globex), "rechnungen.csv", "invoice", provider=provider)
    assert report.repaired_fields == ["issued_on"]
    assert report.llm_rounds == 2
    assert sm.field("issued_on").sample_success_rate == 1.0
    assert "failed a dry run" in provider.prompts[1][1]


def test_llm_never_sees_raw_pii(acme):
    df = load_table(acme / "raw" / "crm_contacts.csv")
    provider = ScriptedProvider([{"mappings": []}])
    propose_source(df, "crm_contacts.csv", "contact", provider=provider)
    prompt = provider.prompts[0][1]
    real_emails = [e.strip().lower() for e in df["Email"].tolist() if "@" in e]
    assert not any(e in prompt.lower() for e in real_emails)


def test_llm_outage_falls_back_to_heuristic(acme):
    class Down:
        name = "down"

        def complete_json(self, system, user):
            raise LLMError("503 overloaded")

    df = load_table(acme / "raw" / "crm_accounts.csv")
    sm, report, _ = propose_source(df, "crm_accounts.csv", "account", provider=Down())
    assert sm.field("name").source == "Account Name"
    assert any("llm_error" in h for h in report.hallucinations)


def test_disagreement_goes_to_review(acme):
    df = load_table(acme / "raw" / "crm_accounts.csv")
    resp = {"mappings": [{"target": "industry", "source": "Website", "transforms": [{"name": "strip"}], "confidence": 0.9, "rationale": "x"}]}
    sm, report, _ = propose_source(df, "crm_accounts.csv", "account", provider=ScriptedProvider([resp]))
    assert sm.field("industry").status == "needs_review"
    assert report.disagreements
