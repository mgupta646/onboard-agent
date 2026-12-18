"""HTTP API + a lightweight review UI.

Deployed inside the customer's network (Docker), it lets their data owner
review proposed mappings in a browser and lets their scheduler trigger runs.

  uvicorn onboard_agent.api:app --reload
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from . import service
from .report import review_sheet

CUSTOMERS_ROOT = Path(os.getenv("ONBOARD_CUSTOMERS_DIR", Path(__file__).resolve().parent.parent / "data" / "customers"))
UI = Path(__file__).parent / "ui.html"

app = FastAPI(title="onboard-agent", version="0.1.0",
              description="AI-assisted customer data onboarding: propose, review, approve, run, monitor drift.")


def _dir(customer: str) -> Path:
    d = (CUSTOMERS_ROOT / customer).resolve()
    if CUSTOMERS_ROOT.resolve() not in d.parents or not (d / "customer.yaml").exists():
        raise HTTPException(404, f"unknown customer {customer!r}")
    return d


class OverrideIn(BaseModel):
    file: str
    target: str
    source: str | None = None
    transforms: list[dict] = []
    reviewer: str


class ApproveIn(BaseModel):
    reviewer: str
    accept_needs_review: bool = False


class ProposeIn(BaseModel):
    provider: str | None = None


@app.get("/", response_class=HTMLResponse)
def ui() -> str:
    return UI.read_text()


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "provider": os.getenv("ONBOARD_PROVIDER", "offline")}


@app.get("/customers")
def customers() -> list[str]:
    return sorted(p.parent.name for p in CUSTOMERS_ROOT.glob("*/customer.yaml"))


@app.post("/customers/{customer}/propose")
def propose(customer: str, body: ProposeIn | None = None) -> dict:
    spec, path, usage = service.propose(_dir(customer), (body or ProposeIn()).provider)
    return {"spec_version": spec.version, "path": str(path), "llm_usage": usage,
            "needs_review": [f"{file}:{f.target}" for file, f in spec.review_queue if f.status == "needs_review"]}


@app.get("/customers/{customer}/spec")
def get_spec(customer: str) -> dict:
    try:
        _, spec, _ = service.current_spec(_dir(customer))
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return spec.model_dump(mode="json")


@app.get("/customers/{customer}/review", response_class=HTMLResponse)
def review(customer: str) -> str:
    _, spec, _ = service.current_spec(_dir(customer))
    return review_sheet(spec)


@app.post("/customers/{customer}/override")
def override(customer: str, body: OverrideIn) -> dict:
    path = service.override(_dir(customer), body.file, body.target, body.source, body.transforms, body.reviewer)
    return {"path": str(path)}


@app.post("/customers/{customer}/approve")
def approve(customer: str, body: ApproveIn) -> dict:
    try:
        path = service.approve(_dir(customer), body.reviewer, body.accept_needs_review)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"approved": str(path)}


@app.post("/customers/{customer}/run")
def run(customer: str, allow_drift: bool = False) -> dict:
    try:
        res = service.execute(_dir(customer), allow_drift=allow_drift)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return res.to_dict()


@app.get("/customers/{customer}/report")
def report(customer: str) -> dict:
    out = _dir(customer) / "out" / "last_run.json"
    if not out.exists():
        raise HTTPException(404, "no runs yet")
    return json.loads(out.read_text())
