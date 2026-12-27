"""Versioned configuration payload shared by the financial agent and MCP."""

import hashlib
import hmac
import json
import os
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from projection_engine import ENGINE, POLICY, Allocation, Goal, Pool, Projection, project


def utc():
    return datetime.now(timezone.utc).isoformat()


def signed(owner, operation, **args):
    raw = json.dumps(
        dict(owner=owner, operation=operation, issued=int(time.time()), **args),
        sort_keys=True,
        allow_nan=False,
    )
    return dict(body=raw, signature=signature(raw))


def signature(raw):
    secret = Path(os.environ["ERMES_FORM_TOKEN_FILE"]).read_bytes()
    if len(secret) < 32 or len(raw.encode()) > 65536:
        raise ValueError("Invalid simulation request")
    return hmac.digest(secret, b"simulation/1\0" + raw.encode(), "sha256").hex()


def verify(envelope):
    raw = envelope["body"]
    if not hmac.compare_digest(signature(raw), envelope["signature"]):
        raise ValueError("Invalid signature")
    body = json.loads(raw)
    if not 0 <= time.time() - body["issued"] <= 90 or body["owner"] != "authenticated:" + os.getenv(
        "ERMES_LOGIN_USER", "ermes"
    ):
        raise ValueError("Expired or unauthorized request")
    return body


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_max_length=1024)


class Snapshot(Strict):
    financial_goal_id: str
    name: str
    goal_type: str
    target_value: str
    target_currency: str | None
    target_date: str | None
    comparison_operator: str
    status: str
    updated_at: str
    scope_type: str | None = None
    scope_id: str | None = None


class Evidence(Strict):
    source: Literal[
        "manual", "financial_goal", "budget_reference", "historical_surplus_reference", "financial_valuation"
    ]
    identifier: str | None = None
    revision: str | None = None
    effective: str | None = None
    period: str | None = None
    retrieved: str
    original: str
    amount: str
    currency: str
    method: str
    warnings: str = ""
    confirmed_at: str
    overridden: bool
    asset: str | None = None


class Inputs(Strict):
    start: str
    deadline: str
    target: str
    currency: str
    opening: str
    monthly: str
    rate: str
    basis: str
    inflation: str
    months: str
    confirmed: Literal["yes"]
    reference: str = ""

    def projection(self, uid):
        if UUID(uid).version != 7:
            raise ValueError("Invalid goal identifier")
        ref = date.fromisoformat(self.reference) if self.reference else None
        return Projection(
            date.fromisoformat(self.start),
            self.currency,
            int(self.months),
            (Goal(uid, Decimal(self.target), date.fromisoformat(self.deadline), self.basis),),
            (Pool(Decimal(self.opening), True),),
            (Allocation(uid, Decimal(self.monthly)),),
            Decimal(self.rate).scaleb(-2),
            Decimal(self.inflation).scaleb(-2) if self.inflation else None,
            policy="calendar-eom/2" if ref else POLICY,
            inflation_reference=ref,
        )


def summary(r):
    return dict(
        capital=str(r.deadline.capital),
        adjusted=str(r.deadline.target),
        shortfall=str(r.shortfall),
        surplus=str(r.surplus),
        coverage=str(r.coverage),
        first=str(r.first) if r.first else None,
        required=str(r.required) if r.required is not None else None,
    )


class Summary(Strict):
    capital: str
    adjusted: str
    shortfall: str
    surplus: str
    coverage: str
    first: str | None
    required: str | None


class Configuration(Strict):
    schema_version: Literal[1]
    goal: Snapshot
    inputs: Inputs
    provenance: dict[Literal["opening", "monthly", "target"], Evidence] = Field(min_length=3, max_length=3)
    policy: str
    engine: str
    fingerprint: str
    result: Summary

    def reproduce(self):
        p = self.inputs.projection(self.goal.financial_goal_id)
        if self.engine != ENGINE or self.policy != p.policy:
            raise ValueError("Versió històrica no disponible.")
        result = project(p)
        if self.fingerprint != result.fingerprint or self.result.model_dump() != summary(result):
            raise ValueError("El resultat no correspon a les dades.")
        for key, evidence in self.provenance.items():
            value = Decimal(getattr(self.inputs, key))
            if (
                evidence.currency != p.currency
                or Decimal(evidence.amount) != value
                or evidence.overridden != (Decimal(evidence.original) != value)
                or not evidence.confirmed_at
            ):
                raise ValueError("Procedència inconsistent.")
        return result
