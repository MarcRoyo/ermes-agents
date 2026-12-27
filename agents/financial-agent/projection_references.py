"""Read-only, on-demand observations for a single authorized simulation."""

from datetime import datetime
from decimal import Decimal
from statistics import median
from zoneinfo import ZoneInfo
import os

from deltalake import DeltaTable

import monthly
from financial_goals import rows

WARNING = "Referència informativa. No acredita liquiditat, titularitat exclusiva ni capacitat d’aportació."


def result(notes, amount=None, *, signed_surplus=False, **source):
    evidence = None
    if amount is not None and (signed_surplus or amount >= 0):
        evidence = dict(original=str(amount), **source)
    return dict(notes=[*notes, WARNING], evidence=evidence)


def budget(root, period, categories, *, signed_surplus=False):
    if not monthly.PERIOD.fullmatch(period):
        return result(["Indica un mes AAAA-MM."])
    record, conflict = monthly.existing(rows(root, "budgets"), period)
    if not record:
        return result([conflict or "Sense pressupost mensual aplicable."])
    policy = monthly.reporting_policy(categories)
    lines = monthly.lines_of(record)
    if len(lines) != len(record.get("lines") or []) or any(
        policy.get(k, ("unresolved",))[0] == "unresolved" or v is None for k, v in lines.items()
    ):
        return result(["Línies incompletes o sense classificar."])
    income, expense, _ = monthly.planned_totals(record, lines, lambda k: policy[k][0])
    label = f"{record['name']} · {period} · {record['status']} · {monthly.currency()}"
    if income is None or expense is None or not lines:
        return result([label, "Sense ingressos o detall mensual suficient."])
    surplus = income - expense
    return result(
        [label, f"Ingressos {income} · Despeses {expense} · Diferència {surplus}"],
        surplus,
        signed_surplus=signed_surplus,
        source="budget_reference",
        identifier=record["budget_id"],
        revision=record["updated_at"].isoformat(),
        period=period,
        method="monthly.planned_totals",
        warnings=label + " · Cobertura no garantida.",
    )


def history(root, count, categories, today, *, signed_surplus=False):
    if count not in ("3", "6", "12"):
        raise ValueError("Invalid period")
    current = today.isoformat()[:7]
    data = monthly.ledger(root, current, categories, today)
    months = [monthly.prior(current, i) for i in range(int(count), 0, -1)]
    notes, observed = [], []
    for month in months:
        issues = data["issues"].get(month)
        entries = data["history"].get(month)
        if issues or month not in data["complete"] or not entries:
            reason = (
                ", ".join(sorted(issues))
                if issues
                else ("sense registres" if entries is None else "cobertura insuficient")
            )
            notes.append(f"{month} · exclòs · {reason}")
            continue

        def total(kind):
            return sum((v for k, v in entries.items() if data["policies"][k][0] == kind), monthly.ZERO)

        income, expense = total("income"), total("expense")
        observed.append(income - expense)
        notes.append(f"{month} · {income} − {expense} = {income - expense}")
    cutoff = monthly.bounds(months[-1])[1].isoformat()
    warning = (
        f"{len(observed)}/{count} mesos fins a {cutoff}. Cobertura no garantida. "
        "Transferències, deute i liquidacions mal classificades poden distorsionar el resultat."
    )
    notes.insert(0, f"Ingressos − despeses ({monthly.currency()}). " + warning)
    if not observed:
        return result(notes)
    mean = (sum(observed) / len(observed)).quantize(Decimal(".01"))
    notes.append(f"Mitjana {mean} · Mediana {median(observed)}. No garanteix fluxos futurs.")
    return result(
        notes,
        mean,
        signed_surplus=signed_surplus,
        source="historical_surplus_reference",
        identifier="journal_entries",
        revision=str(data["version"]),
        effective=cutoff,
        period=f"{months[0]} – {months[-1]}",
        method="monthly.ledger/mean",
        warnings=warning + " " + " ".join(n for n in notes if "exclòs" in n),
    )


def observe(root, body, *, signed_surplus=False):
    from simulation_contract import utc

    today = datetime.now(ZoneInfo(os.getenv("ERMES_TIMEZONE", "Europe/Madrid"))).date()
    code, op = body["currency"], body["operation"]
    if op in ("history", "budget"):
        if code != monthly.currency():
            return result(["Divisa incompatible. No es fan conversions."])
        categories = {c["id"]: c for c in rows(root, "categories")}
        response = (
            budget(root, body["period"], categories, signed_surplus=signed_surplus)
            if op == "budget"
            else history(root, body["period"], categories, today, signed_surplus=signed_surplus)
        )
    else:
        if op == "valuation":
            response = valuation(root, body["goal"], code, today)
        else:
            raise ValueError("Unsupported reference")
    if response["evidence"]:
        response["evidence"].update(currency=code, retrieved=utc())
    return response


def valuation(root, goal, code, today, *, catalogue=None):
    def records(name):
        return catalogue[name] if catalogue is not None and name in catalogue else rows(root, name)

    asset = goal["scope_id"]
    unavailable = result(
        ["Font no identificada, composició ambigua o divisa incompatible. Introdueix el capital manualment."]
    )
    if goal["scope_type"] != "asset" or not asset:
        return unavailable
    assets = [a for a in records("assets") if a["asset_id"] == asset]
    if len(assets) != 1 or assets[0]["status"] != "active" or assets[0]["currency"] != code:
        return unavailable
    bank = [a for a in records("bank_accounts") if a["asset_id"] == asset]
    investments = records("investment_accounts")
    accounts = [a for a in investments if a["asset_id"] == asset]
    brokerages = records("brokerage_investment_accounts")
    if len(bank) + len(accounts) != 1:
        return unavailable
    if bank:
        if (
            assets[0]["asset_type"] not in ("bank_account", "cash_account")
            or goal["goal_type"] == "investment_value"
            or any(i.get("cash_account_asset_id") == asset for i in investments)
            or any(i.get("settlement_account_asset_id") == asset for i in brokerages)
        ):
            return unavailable
        account = bank[0]
        if account["currency"] != code or not account["iban"]:
            return unavailable
        identifier = account["bank_account_id"]
        path = str(root / "journal_entries")
        if not DeltaTable.is_deltatable(path):
            return result(["Sense saldo datat."])
        delta = DeltaTable(path)
        fields = [
            "operation_date",
            "value_date",
            "record_id",
            "imported_at",
            "import_id",
            "currency",
            "balance",
        ]
        if not set(fields).issubset(delta.schema().to_arrow().names):
            return unavailable
        import pyarrow.dataset as ds

        dataset = delta.to_pyarrow_dataset()
        latest = None
        for batch in dataset.to_batches(columns=fields, filter=ds.field("account_number") == account["iban"]):
            for row in batch.to_pylist():
                if not all(row[k] for k in ("operation_date", "imported_at", "record_id")):
                    return unavailable
                order = (
                    row["operation_date"],
                    row["value_date"] or today.min,
                    row["imported_at"],
                    row["record_id"],
                )
                if latest is None or order > latest[0]:
                    latest = order, row
        if not latest:
            return result(["Sense saldo datat."])
        row = latest[1]
        value, effective = row["balance"], row["operation_date"]
        if (
            row["currency"] != code
            or account.get("last_journal_entry_balance") != value
            or not any(
                r["import_id"] == row["import_id"]
                and r["status"] == "completed"
                and not r.get("rejected_records")
                and not r.get("conflicting_records")
                for r in records("data_imports")
            )
        ):
            return unavailable
        revision, method = str(delta.version()) + "@" + row["record_id"], "journal_entries.balance"
    else:
        account = accounts[0]
        identifier = account["investment_account_id"]
        if (
            assets[0]["asset_type"] != "investment_account"
            or goal["goal_type"] == "cash_value"
            or account.get("cash_account_asset_id")
            or account["investment_account_type"] != "managed"
            or any(b["investment_account_id"] == identifier for b in brokerages)
        ):
            return unavailable
        matches = [
            r for r in records("managed_investment_accounts") if r["investment_account_id"] == identifier
        ]
        if len(matches) != 1:
            return unavailable
        record = matches[0]
        value, stamp = record["current_value"], record["valuation_at"]
        effective = stamp.date() if stamp else None
        revision, method = str(stamp), "managed_investment_accounts.current_value"
    if not effective or value is None:
        return result(["Valoració o data absent."])
    if catalogue is None and not 0 <= (today - effective).days <= 7:
        return result([f"Valoració antiga o futura ({effective}). Cal capital manual."])
    warning = "Valor total comunicat. No s’hi suma efectiu ni es verifica la part disponible."
    return result(
        [f"{assets[0]['alias']} · {value} {code} · {effective}", warning],
        value,
        source="financial_valuation",
        identifier=identifier,
        asset=asset,
        revision=revision,
        effective=str(effective),
        method=method,
        warnings=warning,
    )
