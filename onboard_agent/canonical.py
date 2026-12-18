"""Canonical data model that every customer's data is onboarded into.

The canonical model is the contract between the onboarding agent and the
downstream product. Each field carries a semantic type, constraints and
synonyms. Synonyms feed the heuristic matcher; descriptions feed the LLM.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SEMANTIC_TYPES = {
    "id",
    "string",
    "decimal",
    "date",
    "email",
    "phone",
    "country",
    "currency",
    "enum",
    "url",
}


@dataclass(frozen=True)
class CanonicalField:
    name: str
    type: str
    description: str
    required: bool = False
    unique: bool = False
    synonyms: tuple[str, ...] = ()
    enum_values: tuple[str, ...] = ()
    min_value: float | None = None

    def __post_init__(self) -> None:
        if self.type not in SEMANTIC_TYPES:
            raise ValueError(f"unknown semantic type {self.type!r} for {self.name}")


@dataclass(frozen=True)
class CanonicalEntity:
    name: str
    description: str
    primary_key: str
    fields: tuple[CanonicalField, ...] = field(default_factory=tuple)

    def field(self, name: str) -> CanonicalField:
        for f in self.fields:
            if f.name == name:
                return f
        raise KeyError(f"{self.name} has no field {name!r}")

    @property
    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    @property
    def required_fields(self) -> list[str]:
        return [f.name for f in self.fields if f.required]


ACCOUNT = CanonicalEntity(
    name="account",
    description="A business customer of our customer (a company they bill).",
    primary_key="account_id",
    fields=(
        CanonicalField("account_id", "id", "Stable identifier of the account in the source system.",
                       required=True, unique=True,
                       synonyms=("acct id", "account number", "customer id", "cust id", "internal id", "id", "customer no")),
        CanonicalField("name", "string", "Legal or trading name of the company.", required=True,
                       synonyms=("account name", "company", "company name", "customer name", "acct name", "organization", "org")),
        CanonicalField("domain", "url", "Primary web domain, lowercase, no scheme (example.com).",
                       synonyms=("website", "web", "url", "domain", "homepage", "site")),
        CanonicalField("phone", "phone", "Main phone number in E.164 format (+12125550100).",
                       synonyms=("phone", "phone number", "tel", "telephone", "main phone", "phone #")),
        CanonicalField("country", "country", "ISO 3166-1 alpha-2 country code.",
                       synonyms=("country", "billing country", "ctry", "nation", "country code")),
        CanonicalField("industry", "string", "Industry or vertical, free text.",
                       synonyms=("industry", "vertical", "sector", "segment")),
        CanonicalField("annual_revenue_usd", "decimal", "Annual revenue in whole US dollars (not thousands).",
                       min_value=0,
                       synonyms=("annual revenue", "revenue", "arr", "annual rev", "turnover", "sales")),
        CanonicalField("created_on", "date", "Date the account was created in the source system (ISO date).",
                       synonyms=("created", "created date", "create date", "date created", "onboarded", "since", "start date",
                                 "open date", "opened", "account opened", "customer since")),
    ),
)

CONTACT = CanonicalEntity(
    name="contact",
    description="A person who works at an account.",
    primary_key="contact_id",
    fields=(
        CanonicalField("contact_id", "id", "Identifier of the contact in the source system.", required=True, unique=True,
                       synonyms=("contact id", "person id", "id", "contact no")),
        CanonicalField("account_id", "id", "Identifier of the account this contact belongs to.", required=True,
                       synonyms=("account id", "acct id", "customer id", "company id", "account", "cust id")),
        CanonicalField("first_name", "string", "Given name.", synonyms=("first name", "first", "given name", "fname")),
        CanonicalField("last_name", "string", "Family name.", synonyms=("last name", "last", "surname", "family name", "lname")),
        CanonicalField("email", "email", "Work email address, lowercase.", required=True,
                       synonyms=("email", "e-mail", "email address", "mail", "work email")),
        CanonicalField("phone", "phone", "Direct phone in E.164 format.", synonyms=("phone", "direct", "mobile", "tel", "cell")),
        CanonicalField("title", "string", "Job title.", synonyms=("title", "job title", "role", "position", "designation")),
    ),
)

INVOICE = CanonicalEntity(
    name="invoice",
    description="An invoice issued to an account.",
    primary_key="invoice_id",
    fields=(
        CanonicalField("invoice_id", "id", "Invoice number.", required=True, unique=True,
                       synonyms=("invoice id", "invoice number", "inv no", "invoice no", "inv #", "document number", "doc no")),
        CanonicalField("account_id", "id", "Identifier of the billed account.", required=True,
                       synonyms=("account id", "customer id", "cust", "customer", "bill to", "acct")),
        CanonicalField("amount", "decimal", "Invoice total in the invoice currency.", required=True, min_value=0,
                       synonyms=("amount", "amt", "total", "invoice total", "gross", "value")),
        CanonicalField("currency", "currency", "ISO 4217 currency code.", synonyms=("currency", "ccy", "cur", "curr")),
        CanonicalField("issued_on", "date", "Invoice date (ISO date).", required=True,
                       synonyms=("invoice date", "issued", "inv dt", "date", "doc date", "bill date")),
        CanonicalField("due_on", "date", "Due date (ISO date).", synonyms=("due date", "due", "payment due", "due dt")),
        CanonicalField("status", "enum", "Payment status.", required=True,
                       enum_values=("paid", "open", "overdue", "void"),
                       synonyms=("status", "state", "payment status", "stat")),
    ),
)

ENTITIES: dict[str, CanonicalEntity] = {e.name: e for e in (ACCOUNT, CONTACT, INVOICE)}


def get_entity(name: str) -> CanonicalEntity:
    try:
        return ENTITIES[name]
    except KeyError as exc:
        raise KeyError(f"unknown canonical entity {name!r}; known: {sorted(ENTITIES)}") from exc


def schema_for_prompt(entity: CanonicalEntity) -> list[dict]:
    """Compact description of an entity for the LLM prompt."""
    out = []
    for f in entity.fields:
        item = {"field": f.name, "type": f.type, "required": f.required, "description": f.description}
        if f.enum_values:
            item["allowed_values"] = list(f.enum_values)
        out.append(item)
    return out
