import json
import os
import re
from datetime import date, datetime
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from journal_entries import JOURNAL_SCHEMA


CATALAN_MONTHS = (
    "gener", "febrer", "març", "abril", "maig", "juny",
    "juliol", "agost", "setembre", "octubre", "novembre", "desembre",
)
JOURNAL_LIST = (
    r"(?:digues|mostra(?:['’]m)?|llista|em (?:pots|podries) (?:dir|mostrar|llistar)) "
    r"(?:tots )?els (?:meus )?assentaments(?: comptables| contables)?"
)
MONTHLY_JOURNAL_LIST = re.compile(
    JOURNAL_LIST + r" "
    r"(?:de |del |que hagin passat durant (?:el )?|d['’])"
    rf"({'|'.join(CATALAN_MONTHS)})(?: (?:de |del )?([0-9]{{4}}))?( sense categoritzar)?[.!?]?",
    re.IGNORECASE,
)


def local_date() -> date:
    return datetime.now(ZoneInfo(os.getenv("ERMES_TIMEZONE", "Europe/Madrid"))).date()


def monthly_journal_sql(question: str) -> str | None:
    match = MONTHLY_JOURNAL_LIST.fullmatch(" ".join(question.split()))
    if match is None:
        return None
    month_name, year_text, uncategorized = match.groups()
    month = CATALAN_MONTHS.index(month_name.lower()) + 1
    year = int(year_text) if year_text else local_date().year
    if not 1 <= year <= 9999:
        return None
    start = date(year, month, 1)
    if month == 12 and year == 9999:
        return None
    if month == 12:
        end = date(year + 1, 1, 1)
    else:
        end = date(year, month + 1, 1)
    return (
        "SELECT * FROM journal_entries "
        f"WHERE operation_date >= DATE '{start}' AND operation_date < DATE '{end}'"
        + (" AND category_id IS NULL" if uncategorized else "")
    )


def journal_list_sql(question: str) -> str | None:
    # Full matches only: never drop a user-supplied filter or record identifier.
    if re.fullmatch(JOURNAL_LIST + r"[.!?]?", " ".join(question.split()), re.IGNORECASE):
        return "SELECT * FROM journal_entries"
    return monthly_journal_sql(question)


def generate_sql(question: str, base_url: str) -> str:
    list_sql = journal_list_sql(question)
    if list_sql is not None:
        return list_sql

    today = local_date()
    schema = ", ".join(f"{field.name} {field.type}" for field in JOURNAL_SCHEMA)
    instructions = f"""Translate the user's accounting question to one DuckDB SELECT statement.
Return SQL only. Query only journal_entries. Use these columns: {schema}.
operation_date and value_date are DATE. amount and balance are decimal currency amounts.
imported_at is a UTC timestamp. category_id is a nullable category UUID stored as
text. Use category_name to filter or group by category name. Use category_id IS
NULL for uncategorized entries.
Today's local date is {today}.
Use operation_date for transaction periods unless the user names another date.
For a month without an explicit year, use the year of today's date. Express month
filters as an inclusive start and exclusive end date. For example, November 2026:
operation_date >= DATE '2026-11-01' AND operation_date < DATE '2026-12-01'.
For text containment, use a case-insensitive literal substring match:
contains(lower(description), lower('EL CORTE')).
For a journal entry ID or UUID, use exact equality on record_id and copy the
complete UUID into the SQL literal. Use import_id or category_id only when the
user explicitly refers to an import or category ID.
Use the column the user names. A Catalan "descripció" or Spanish "concepto"
means description. Use the same containment expression for other text columns
such as reference_1, reference_2, account_number, currency, or account_holder.
If explicitly asked to search a non-text column for a substring, cast that column
to VARCHAR first. Preserve the search term verbatim, doubling apostrophes inside
the SQL string literal. Combine text filters with any requested date or amount filters.
Use SELECT * for questions asking to list matching entries. Use the original
currency and group totals by currency unless the question filters to one currency.
Do not add a LIMIT unless the user asks for a specific number of results."""
    return complete_question(question, base_url, instructions, max_tokens=512)


def category_distribution_sql(question: str, base_url: str) -> str:
    instructions = f"""Extract the operation date range from the accounting question.
Today's local date is {local_date()}. Understand Catalan, Spanish and English.
Return only a JSON object with keys "start" and "end", each an inclusive date
in YYYY-MM-DD format or null if that bound is absent. If no period is requested,
return both as null. Resolve months without a year using the current year.
For a whole month, use its first and last days. For "des del 16 al 23 de
novembre", use November 16 and November 23 of the same year."""
    raw = complete_question(question, base_url, instructions, max_tokens=128)
    if not isinstance(raw, str):
        raise ValueError("Expected date range text")
    raw = raw.strip()
    if raw.startswith("```") and raw.endswith("```"):
        raw = raw.partition("\n")[2][:-3].strip()
    bounds = json.loads(raw)
    if not isinstance(bounds, dict) or bounds.keys() != {"start", "end"}:
        raise ValueError("Expected start and end dates")
    start, end = (
        date.fromisoformat(bounds[key]) if bounds[key] is not None else None
        for key in ("start", "end")
    )
    if start is not None and end is not None and start > end:
        raise ValueError("Start date follows end date")
    conditions = []
    if start is not None:
        conditions.append(f"operation_date >= DATE '{start.isoformat()}'")
    if end is not None:
        conditions.append(f"operation_date <= DATE '{end.isoformat()}'")
    filters = " WHERE " + " AND ".join(conditions) if conditions else ""
    return category_totals_sql(filters)


def category_totals_sql(filters: str = "") -> str:
    return (
        "SELECT category_id, COALESCE(MAX(category_name), 'Uncategorized') AS category_name, "
        "COUNT(*) AS entry_count, SUM(amount) AS total_amount, currency "
        f"FROM journal_entries{filters} "
        "GROUP BY journal_entries.category_id, currency "
        "ORDER BY category_name, currency"
    )


def complete_question(question: str, base_url: str, instructions: str, *, max_tokens: int) -> str:
    payload = json.dumps({
        "model": os.getenv("ERMES_FINANCIAL_QUERY_MODEL", "gemma-3-4b-it-GGUF"),
        "messages": [{"role": "user", "content": f"{instructions}\n\nQuestion: {json.dumps(question, ensure_ascii=False)}"}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }).encode()
    request = Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=25) as response:
        result = json.load(response)
    return result["choices"][0]["message"]["content"]
