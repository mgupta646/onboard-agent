"""Generate realistic, messy synthetic customer exports plus ground truth.

Every quirk here is one that shows up in real onboarding work: report title
rows, footers, mixed phone formats, values in thousands, European number
formats, epoch timestamps, nested JSON, foreign-language status codes,
duplicate IDs, orphan foreign keys, and the same company spelled three ways.

Run:  python data/generate.py   (deterministic, seed=7)
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).parent
RNG = random.Random(7)

STEMS = ["Initech", "Globex", "Umbrella", "Stark", "Wayne", "Wonka", "Hooli", "Vandelay", "Cyberdyne", "Soylent",
         "Tyrell", "Massive Dynamic", "Pied Piper", "Aperture", "Black Mesa", "Gringotts", "Monarch", "Oscorp",
         "Prestige Worldwide", "Sterling Cooper", "Dunder Mifflin", "Bluth", "Nakatomi", "Weyland", "Zorg",
         "Acme Rockets", "Blue Sun", "Duff", "Kramerica", "Lacuna", "Virtucon", "Genco", "Krusty", "Paper Street",
         "Rekall", "Spacely", "Cogswell", "Gekko", "Strickland", "Benthic", "Northwind", "Contoso", "Fabrikam",
         "Tailspin", "Litware", "Adatum", "Proseware", "Wingtip", "Lucerne", "Woodgrove", "Fourth Coffee",
         "Alpine Ski", "Margie Travel", "Trey Research", "Coho Winery", "Humongous", "Graphic Design Inst",
         "Southridge", "Relecloud", "VanArsdel"]
SUFFIX_VARIANTS = [("Inc.", "Inc", "Incorporated"), ("LLC", "L.L.C.", "llc"), ("Corp", "Corporation", "Corp."),
                   ("Ltd", "Limited", "Ltd."), ("GmbH", "GmbH", "Gmbh"), ("Group", "Group", "Grp")]
INDUSTRIES = ["Manufacturing", "Software", "Retail", "Healthcare", "Logistics", "Energy", "Financial Services"]
FIRST = ["Ava", "Liam", "Noah", "Mia", "Priya", "Arjun", "Sofia", "Lucas", "Hana", "Kenji", "Zara", "Omar", "Elena",
         "Mateo", "Chloe", "Ravi", "Ines", "Felix", "Nora", "Diego"]
LAST = ["Patel", "Garcia", "Kim", "Nguyen", "Smith", "Muller", "Rossi", "Sato", "Okafor", "Silva", "Chen", "Brown",
        "Schmidt", "Kowalski", "Haddad", "Johansson", "Gupta", "Lopez", "Novak", "Dubois"]
TITLES = ["VP Finance", "Controller", "AP Manager", "CFO", "Procurement Lead", "Ops Director", "IT Manager"]


def company_pool(n: int) -> list[dict]:
    out = []
    for i, stem in enumerate(STEMS[:n]):
        suffixes = RNG.choice(SUFFIX_VARIANTS)
        slug = stem.lower().replace(" ", "")
        out.append({
            "true_id": f"T{i:03d}", "stem": stem, "suffixes": suffixes,
            "domain": f"{slug}.com" if RNG.random() > 0.15 else f"{slug}.io",
            "area": RNG.choice(["212", "415", "312", "646", "617", "206", "512"]),
            "line": f"{RNG.randint(200, 999)}-{RNG.randint(1000, 9999)}",
            "country": RNG.choice(["US"] * 6 + ["GB", "DE", "IN", "CA"]),
            "industry": RNG.choice(INDUSTRIES),
            "revenue": RNG.choice([2, 5, 8, 12, 25, 40, 75, 120, 300]) * 1_000_000 + RNG.randint(0, 99) * 10_000,
            "created": date(2018, 1, 1) + timedelta(days=RNG.randint(0, 2400)),
        })
    return out


def phone_variant(c: dict) -> str:
    a, line = c["area"], c["line"]
    return RNG.choice([f"({a}) {line}", f"{a}.{line.replace('-', '.')}", f"+1 {a} {line}", f"{a}-{line}",
                       f"1-{a}-{line}", f"{a}{line.replace('-', '')}", f"({a}) {line} x{RNG.randint(10, 99)}"])


COUNTRY_NAMES = {"US": ["United States", "USA", "US", "U.S.A."], "GB": ["United Kingdom", "UK", "GB"],
                 "DE": ["Germany", "Deutschland", "DE"], "IN": ["India", "IN"], "CA": ["Canada", "CA"]}


def write_csv(path: Path, header: list[str], rows: list[list], title: list[str] | None = None,
              footer: list[str] | None = None, delimiter: str = ",") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter=delimiter)
        if title:
            w.writerow(title)
            w.writerow([])
        w.writerow(header)
        w.writerows(rows)
        if footer:
            w.writerow(footer)


def acme(companies: list[dict]) -> dict:
    """US mid-market manufacturer: Salesforce CRM + legacy ERP."""
    base = ROOT / "customers" / "acme_corp"
    raw = base / "raw"
    truth: dict[str, str] = {}

    crm = companies[:48]
    rows = []
    for i, c in enumerate(crm):
        aid = f"001A{i:05d}"
        truth[f"crm:{aid}"] = c["true_id"]
        rows.append([aid, f"{c['stem']} {c['suffixes'][0]}", RNG.choice([f"https://www.{c['domain']}", c["domain"], f"http://{c['domain']}/"]),
                     phone_variant(c), RNG.choice(COUNTRY_NAMES[c["country"]]), c["industry"],
                     RNG.choice([f"${c['revenue']:,}", f"{c['revenue']:,}", f"{c['revenue'] / 1e6:.1f}M"]),
                     c["created"].strftime("%m/%d/%Y")])
    rows[5][1] = ""  # missing required name
    rows[11][0] = rows[10][0]  # duplicate primary key
    truth.pop(f"crm:001A{11:05d}", None)
    rows[17][3] = "call reception"  # unparseable phone
    write_csv(raw / "crm_accounts.csv",
              ["Account ID", "Account Name", "Website", "Phone #", "Billing Country", "Industry", "Annual Revenue", "Created Date"],
              rows, title=["Salesforce Report: All Accounts", "Generated 2026-11-30 by ops@acme"],
              footer=["Total", str(len(rows))])

    erp = companies[12:60]
    erows = []
    for i, c in enumerate(erp):
        cid = str(40000 + i * 7)
        truth[f"erp:{cid}"] = c["true_id"]
        erows.append({"CUSTNO": cid, "CUST_NAME": f"{c['stem'].upper()} {c['suffixes'][1]}",
                      "TEL": phone_variant(c), "CTRY": c["country"], "WEB": f"www.{c['domain']}",
                      "REV_K": round(c["revenue"] / 1000), "OPEN_DT": c["created"].strftime("%d.%m.%Y")})
    pd.DataFrame(erows).to_excel(raw / "erp_customers.xlsx", index=False)

    crows = []
    n = 0
    for i, c in enumerate(crm):
        for _ in range(RNG.randint(1, 3)):
            first, last = RNG.choice(FIRST), RNG.choice(LAST)
            name = RNG.choice([f"{first} {last}", f"{last}, {first}"])
            email = f"{first.lower()}.{last.lower()}@{c['domain']}"
            crows.append([f"003C{n:05d}", f"001A{i:05d}", name, RNG.choice([email, email.upper(), f" {email} "]),
                          phone_variant(c), RNG.choice(TITLES)])
            n += 1
    crows[3][3] = "not-an-email"
    crows[9][1] = "001A99999"  # orphan
    write_csv(raw / "crm_contacts.csv", ["Contact Id", "Account Id", "Full Name", "Email", "Direct Line", "Job Title"], crows)

    irows = []
    for k in range(220):
        c_idx = RNG.randrange(len(erp))
        issued = date(2026, 1, 1) + timedelta(days=RNG.randint(0, 330))
        amt = round(RNG.uniform(800, 95000), 2)
        irows.append({"Inv No": f"INV-{26000 + k}", "Cust": str(40000 + c_idx * 7),
                      "Inv Dt": issued.strftime("%d/%m/%Y"), "Due Dt": (issued + timedelta(days=30)).strftime("%d/%m/%Y"),
                      "Amt": RNG.choice([f"{amt:,.2f}", f"${amt:,.2f}", amt]), "Ccy": RNG.choice(["USD", "USD", "USD", "$"]),
                      "Stat": RNG.choice(["P", "P", "P", "U", "U", "OD", "V"])})
    irows[7]["Amt"] = "(1,250.00)"  # credit note, negative
    irows[19]["Cust"] = "49999"  # orphan
    irows[30]["Inv Dt"] = "31/02/2026"  # impossible date
    pd.DataFrame(irows).to_excel(raw / "erp_invoices.xlsx", index=False)

    # Next month's CRM export: renamed column and a new column (drift demo).
    nxt = [r[:] for r in rows]
    write_csv(base / "raw_next_month" / "crm_accounts.csv",
              ["Account ID", "Account Name", "Website", "Main Phone", "Billing Country", "Industry", "Annual Revenue", "Created Date", "Owner"],
              [r + [RNG.choice(["jdoe", "asmith"])] for r in nxt],
              title=["Salesforce Report: All Accounts", "Generated 2026-12-31 by ops@acme"], footer=["Total", str(len(nxt))])

    for name in ("erp_customers.xlsx", "crm_contacts.csv", "erp_invoices.xlsx"):
        (base / "raw_next_month" / name).write_bytes((raw / name).read_bytes())

    (base / "customer.yaml").write_text("""customer: acme_corp
display_name: Acme Corp
default_country: US
context: >-
  US mid-market manufacturer. Accounts and contacts live in Salesforce (system: crm).
  Billing runs on a legacy ERP (system: erp) whose revenue column is in thousands of USD.
system_priority: [crm, erp]
match_threshold: 0.8
sources:
  - {file: crm_accounts.csv, entity: account, system: crm}
  - {file: erp_customers.xlsx, entity: account, system: erp}
  - {file: crm_contacts.csv, entity: contact, system: crm}
  - {file: erp_invoices.xlsx, entity: invoice, system: erp}
""")
    return truth


def globex(companies: list[dict]) -> dict:
    """German distributor: billing platform JSON API dump, semicolon CSV, JSONL contacts."""
    base = ROOT / "customers" / "globex_gmbh"
    raw = base / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    truth: dict[str, str] = {}
    pool = companies[20:55]
    custs = []
    for i, c in enumerate(pool):
        cid = f"K-{1000 + i}"
        truth[f"billing:{cid}"] = c["true_id"]
        rev = f"{c['revenue']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        since = int(datetime.combine(c["created"], datetime.min.time(), tzinfo=timezone.utc).timestamp())
        custs.append({"id": cid, "company": {"name": f"{c['stem']} {c['suffixes'][2]}", "website": c["domain"]},
                      "contact": {"tel": f"+49 30 {RNG.randint(1000000, 9999999)}"},
                      "country": RNG.choice(["Deutschland", "DE", "Germany"]), "revenue_eur": rev, "since": since,
                      "segment": c["industry"]})
    (raw / "billing_customers.json").write_text(json.dumps({"meta": {"exported": "2026-12-01", "page": 1},
                                                            "data": {"customers": custs}}, indent=1, ensure_ascii=False))
    rows = []
    for k in range(160):
        c_idx = RNG.randrange(len(pool))
        issued = date(2026, 1, 1) + timedelta(days=RNG.randint(0, 330))
        amt = RNG.uniform(500, 60000)
        rows.append([f"RE-2026-{k:04d}", f"K-{1000 + c_idx}", issued.isoformat(), (issued + timedelta(days=14)).isoformat(),
                     f"{amt:,.2f}".replace(",", "X").replace(".", ",").replace("X", "."), "EUR",
                     RNG.choice(["bezahlt", "bezahlt", "offen", "überfällig", "storniert"])])
    write_csv(raw / "rechnungen.csv", ["Rechnungsnr", "Kundennr", "Rechnungsdatum", "Faellig", "Betrag", "Waehrung", "Status"],
              rows, delimiter=";")
    lines = []
    for i in range(len(pool)):
        first, last = RNG.choice(FIRST), RNG.choice(LAST)
        lines.append(json.dumps({"personId": f"P{i:04d}", "customerRef": f"K-{1000 + i}", "firstName": first,
                                 "lastName": last, "mail": f"{first[0].lower()}{last.lower()}@{pool[i]['domain']}",
                                 "position": RNG.choice(TITLES)}))
    (raw / "contacts.jsonl").write_text("\n".join(lines) + "\n")
    (base / "customer.yaml").write_text("""customer: globex_gmbh
display_name: Globex GmbH
default_country: DE
context: >-
  German distributor. Exports come from a German-language billing platform (system: billing).
  Amounts use European number formatting. Status values are German.
system_priority: [billing]
sources:
  - {file: billing_customers.json, entity: account, system: billing}
  - {file: rechnungen.csv, entity: invoice, system: billing}
  - {file: contacts.jsonl, entity: contact, system: billing}
""")
    return truth


GOLDEN = {
    "acme_corp": {
        "crm_accounts.csv": {"account_id": "Account ID", "name": "Account Name", "domain": "Website", "phone": "Phone #",
                             "country": "Billing Country", "industry": "Industry", "annual_revenue_usd": "Annual Revenue",
                             "created_on": "Created Date"},
        "erp_customers.xlsx": {"account_id": "CUSTNO", "name": "CUST_NAME", "domain": "WEB", "phone": "TEL", "country": "CTRY",
                               "industry": None, "annual_revenue_usd": "REV_K", "created_on": "OPEN_DT"},
        "crm_contacts.csv": {"contact_id": "Contact Id", "account_id": "Account Id", "first_name": "Full Name",
                             "last_name": "Full Name", "email": "Email", "phone": "Direct Line", "title": "Job Title"},
        "erp_invoices.xlsx": {"invoice_id": "Inv No", "account_id": "Cust", "amount": "Amt", "currency": "Ccy",
                              "issued_on": "Inv Dt", "due_on": "Due Dt", "status": "Stat"},
    },
    "globex_gmbh": {
        "billing_customers.json": {"account_id": "id", "name": "company.name", "domain": "company.website",
                                   "phone": "contact.tel", "country": "country", "industry": "segment",
                                   "annual_revenue_usd": None, "created_on": "since"},
        "rechnungen.csv": {"invoice_id": "Rechnungsnr", "account_id": "Kundennr", "amount": "Betrag", "currency": "Waehrung",
                           "issued_on": "Rechnungsdatum", "due_on": "Faellig", "status": "Status"},
        "contacts.jsonl": {"contact_id": "personId", "account_id": "customerRef", "first_name": "firstName",
                           "last_name": "lastName", "email": "mail", "phone": None, "title": "position"},
    },
}


VALUE_MAPS = {
    "acme_corp": {"erp_invoices.xlsx": {"status": {"P": "paid", "U": "open", "OD": "overdue", "V": "void"}}},
    "globex_gmbh": {"rechnungen.csv": {"status": {"bezahlt": "paid", "offen": "open", "überfällig": "overdue",
                                                  "storniert": "void"}}},
}


def main() -> None:
    companies = company_pool(60)
    truth = {"acme_corp": acme(companies), "globex_gmbh": globex(companies)}
    gold = ROOT / "golden"
    gold.mkdir(exist_ok=True)
    for cust, mapping in GOLDEN.items():
        (gold / f"{cust}.mapping.json").write_text(json.dumps(mapping, indent=2))
        (gold / f"{cust}.value_maps.json").write_text(json.dumps(VALUE_MAPS[cust], indent=2, ensure_ascii=False))
        (gold / f"{cust}.entities.json").write_text(json.dumps(truth[cust], indent=1, sort_keys=True))
    print("generated:", ", ".join(GOLDEN))


if __name__ == "__main__":
    main()
