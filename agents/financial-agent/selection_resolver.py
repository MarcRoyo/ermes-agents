"""Resolve a journal operation against server-supplied, newest-first references."""
import re
from uuid import UUID

from pydantic import BaseModel, StrictBool, ValidationError

from agent_skills import (
    ASSIGN_JOURNAL_CATEGORY_BY_SELECTION, AUTO_CATEGORIZE_JOURNAL_ENTRIES,
    JOURNAL_CATEGORY_DISTRIBUTION, LIST_ACCOUNTING_ENTRIES, QUERY_JOURNAL_ENTRIES,
)
from budget_creation import tracer
from journal_query import CATALAN_MONTHS


BULK = {ASSIGN_JOURNAL_CATEGORY_BY_SELECTION, AUTO_CATEGORIZE_JOURNAL_ENTRIES}
JOURNAL_SOURCES = {LIST_ACCOUNTING_ENTRIES, QUERY_JOURNAL_ENTRIES}
CONSUMERS = BULK | JOURNAL_SOURCES | {JOURNAL_CATEGORY_DISTRIBUTION}

# Only redirect towards a read. Never turn a query into a write.
GROUP = re.compile(
    r"\b(?:agrupa(?:ts?|des?|dos?|das?|['’]ls|los)?|grups?|totals?|recompte|distribuci[óo]|group(?:ed)?|counts?)"
    r"\b.*?\b(?:per|by|por)\s+categor(?:ia|ía|y|ies|ias|ías)\b", re.I,
)
SELECTION = re.compile(r"\b(?:selecci[óo]n?|selection|selected|selecciona[dt]s?)\b")
JOURNAL = re.compile(r"\b(?:assentaments|moviments|asientos|movimientos|entries|transactions)\b")
PRIOR = re.compile(
    r"\b(?:anteriors?|anteriores|previos?|pr[eè]vi[ae]s?|previous|aquests|aquestes|estos|those|them|"
    r"nom[eé]s els|solo los|only those)\b|['’]ls\b"
)
RESULT = re.compile(r"\b(?:taula|tabla|table|resultat|resultado|result)s?\b")
LATEST = re.compile(r"\b(?:[uú]ltim[ao]|last|latest|aquesta|esta|this)\s+(?:taula|tabla|table|resultat|resultado|result)\b")
HISTORICAL = re.compile(
    r"\b(?:primer[ao]?|segon[ao]?|segund[ao]|pen[uú]ltim[ao]|first|second|earlier|named|anomenada|"
    r"ambdues|ambas|both|dues|dos)\b|\b(?:selecci[óo]n?|selection|taula|tabla|table)\s+#?\d+\b"
)
PERIOD = re.compile(
    rf"\b(?:{'|'.join(CATALAN_MONTHS)}|\d{{4}}-\d\d-\d\d|\d{{1,2}}/\d{{1,2}}/\d{{4}}|"
    r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)\b"
)
MISSING = "Torna a seleccionar els assentaments comptables abans de continuar."


class Reference(BaseModel):
    handle: UUID
    skill: str
    result_kind: str | None = None
    truncated: StrictBool


class SelectionError(ValueError):
    pass


def _strategy(skill: str, text: str) -> str:
    explicit = SELECTION.search(text) or LATEST.search(text)
    prior = PRIOR.search(text)
    if not explicit and skill not in BULK and re.search(
        r"\b(?:previous (?:month|year|week)|(?:mes|any|año|setmana|semana) anterior)\b", text,
    ):
        return "new"
    if HISTORICAL.search(text) and (explicit or prior or skill in BULK or RESULT.search(text)):
        raise SelectionError(MISSING)
    if PERIOD.search(text):
        if explicit or prior or skill in BULK:
            raise SelectionError("Vols consultar aquest període o la selecció anterior?")
        return "new"
    if (explicit or prior) and re.search(r"\b(?:comptes bancaris|cuentas bancarias|bank accounts)\b", text):
        raise SelectionError(MISSING)
    if not explicit and not prior and skill not in BULK:
        return "new"
    # Pronouns, explicit tables and writes must not silently skip a newer result.
    if prior and JOURNAL.search(text) and not explicit and skill not in BULK:
        return "journal"
    return "latest"


def _validate(raw: list, strategy: str, bulk: bool) -> Reference:
    with tracer().start_as_current_span("selection.validate", record_exception=False,
                                        set_status_on_exception=False) as event:
        event.set_attribute("selection.outcome", "incompatible")
        for item in raw:
            try:
                ref = Reference.model_validate(item)
            except ValidationError:
                raise SelectionError(MISSING) from None
            if ref.skill in JOURNAL_SOURCES and ref.result_kind == "journal_rows":
                if ref.truncated and bulk:
                    event.set_attribute("selection.outcome", "truncated")
                    raise SelectionError("La selecció és parcial. Acota la consulta abans de modificar els assentaments.")
                event.set_attribute("selection.outcome", "compatible")
                return ref
            if strategy != "journal":
                break
        raise SelectionError("La selecció no conté assentaments individuals. " + MISSING)


def resolve(skill: str, message: str, data: dict) -> Reference | None:
    """Return None only for a fresh query. Never retry a rejected handle."""
    raw = data.get("recent_results")
    with tracer().start_as_current_span("selection.resolve", record_exception=False,
                                        set_status_on_exception=False) as event:
        event.set_attribute("selection.additional_mcp_calls", 0)
        event.set_attribute("selection.candidates", len(raw) if isinstance(raw, list) else 0)
        event.set_attribute("selection.outcome", "clarify")
        event.set_attribute("selection.strategy", "ambiguous")
        strategy = _strategy(skill, message.casefold())
        if strategy != "new" and "recent_results" not in data and data.get("selection_id"):
            # Older routers already bound one ID. MCP still checks the snapshot and version.
            raw = [dict(handle=data["selection_id"], skill=QUERY_JOURNAL_ENTRIES,
                        result_kind="journal_rows", truncated=False)]
            strategy = "legacy"
            event.set_attribute("selection.candidates", 1)
        event.set_attribute("selection.strategy", strategy)
        if strategy == "new":
            event.set_attribute("selection.outcome", "new")
            return None
        if not isinstance(raw, list) or not raw:
            raise SelectionError(MISSING)
        ref = _validate(raw, strategy, skill in BULK)
        event.set_attribute("selection.outcome", "resolved")
        return ref
