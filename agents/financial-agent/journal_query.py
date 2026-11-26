import json
import os
import re
from contextlib import closing
from datetime import datetime
from threading import Timer
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import duckdb
import pyarrow as pa
import sqlglot
from sqlglot import exp

from journal_entries import JOURNAL_SCHEMA
from xls_markdown import table_row

MAX_RESULTS = 200
SQL_TIMEOUT = 5
ALLOWED_FUNCTIONS = {
    "ABS", "AND", "AVG", "CASE", "CAST", "COALESCE", "CONTAINS", "COUNT", "DATE_TRUNC", "EXTRACT",
    "GREATEST", "IF", "LEAST", "LENGTH", "LOWER", "MAX", "MIN", "NULLIF",
    "OR", "ROUND", "STRFTIME", "SUM", "TIMESTAMP_TRUNC", "TRIM", "UPPER",
}


def generate_sql(question: str, base_url: str) -> str:
    today = datetime.now(ZoneInfo(os.getenv("ERMES_TIMEZONE", "Europe/Madrid"))).date()
    schema = ", ".join(f"{field.name} {field.type}" for field in JOURNAL_SCHEMA)
    instructions = f"""Translate the user's accounting question to one DuckDB SELECT statement.
Return SQL only. Query only journal_entries. Use these columns: {schema}.
operation_date and value_date are DATE. amount and balance are decimal currency amounts.
imported_at is a UTC timestamp. Today's local date is {today}.
Use operation_date for transaction periods unless the user names another date.
For a month without an explicit year, use the year of today's date. Express month
filters as an inclusive start and exclusive end date. For example, November 2026:
operation_date >= DATE '2026-11-01' AND operation_date < DATE '2026-12-01'.
For text containment, use a case-insensitive literal substring match:
contains(lower(description), lower('EL CORTE')).
Use the column the user names. A Catalan "descripció" or Spanish "concepto"
means description. Use the same containment expression for other text columns
such as reference_1, reference_2, account_number, currency, or account_holder.
If explicitly asked to search a non-text column for a substring, cast that column
to VARCHAR first. Preserve the search term verbatim, doubling apostrophes inside
the SQL string literal. Combine text filters with any requested date or amount filters.
Use SELECT * for questions asking to list matching entries. Use the original
currency and group totals by currency unless the question filters to one currency.
Do not add a LIMIT unless the user asks for a specific number of results."""
    payload = json.dumps({
        "model": os.getenv("ERMES_FINANCIAL_QUERY_MODEL", "gemma-3-4b-it-GGUF"),
        "messages": [{"role": "user", "content": f"{instructions}\n\nQuestion: {json.dumps(question, ensure_ascii=False)}"}],
        "temperature": 0,
        "max_tokens": 512,
    }).encode()
    request = Request(
        f"{base_url.rstrip('/')}/v1/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=25) as response:
        result = json.load(response)
    return result["choices"][0]["message"]["content"]


def validated_query(sql: str) -> exp.Select:
    sql = sql.strip()
    fenced = re.fullmatch(r"```(?:sql)?\s*(.*?)\s*```", sql, flags=re.DOTALL | re.IGNORECASE)
    statements = sqlglot.parse(fenced[1] if fenced else sql, read="duckdb")
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        raise ValueError("Expected one SELECT statement")

    query = statements[0]
    tables = list(query.find_all(exp.Table))
    if (
        not tables
        or any(
            not isinstance(table.this, exp.Identifier)
            or table.name.casefold() != "journal_entries"
            or table.db
            or table.catalog
            for table in tables
        )
        or query.find(exp.With, exp.Join, exp.Subquery, exp.Into, exp.SetOperation)
    ):
        raise ValueError("Only a SELECT from journal_entries is supported")

    for function in query.find_all(exp.Func):
        name = function.name.upper() if isinstance(function, exp.Anonymous) else function.sql_name()
        if name not in ALLOWED_FUNCTIONS:
            raise ValueError("Unsupported SQL function")
    return query


def query_markdown(table: pa.Table, sql: str) -> str:
    query = validated_query(sql)
    limit = query.args.get("limit")
    if limit is not None and (
        not isinstance(limit.expression, exp.Literal) or not limit.expression.is_int
    ):
        raise ValueError("Expected a numeric LIMIT")
    if limit is None or int(limit.expression.this) > MAX_RESULTS:
        query = query.limit(MAX_RESULTS + 1)

    with closing(duckdb.connect(config={
        "enable_external_access": "false",
        "threads": "2",
        "memory_limit": "256MB",
    })) as connection:
        connection.register("journal_entries", table)
        timer = Timer(SQL_TIMEOUT, connection.interrupt)
        timer.start()
        try:
            result = connection.execute(query.sql(dialect="duckdb"))
            output = result.fetch_arrow_table()
            columns = output.column_names
            rows = list(zip(*(column.to_pylist() for column in output.columns)))
        finally:
            timer.cancel()
            timer.join()

    if not rows:
        return "No matching journal entries."

    width = len(columns)
    lines = [
        table_row(columns, width),
        table_row(["---"] * width, width),
        *(table_row(["" if value is None else str(value) for value in row], width)
          for row in rows[:MAX_RESULTS]),
    ]
    if len(rows) > MAX_RESULTS:
        lines.extend(["", f"Showing the first {MAX_RESULTS} rows. Narrow the query to see more."])
    return "\n".join(lines)
