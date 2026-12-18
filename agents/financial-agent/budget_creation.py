"""Private, revisioned creation draft. Only an explicit confirmation writes Delta."""
import os
import re
from datetime import date, datetime, timezone
from functools import lru_cache
from typing import Literal
from uuid import uuid4

from deltalake.exceptions import DeltaError
from opentelemetry import trace
from pydantic import BaseModel, Field

from budgets import STATUSES, find_budget, missing_budget_fields, prepare_budget, save_budget
from financial_entry_common import CANCEL_COMMANDS, CONFIRM_COMMANDS, command_text
from financial_goals import amount
from financial_ids import uuid7


@lru_cache
def tracer():
    if not os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return trace.get_tracer(__name__)
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": "ermes-financial-agent"}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(timeout=2)))
    return provider.get_tracer(__name__)


def span(name):
    return tracer().start_as_current_span("workflow." + name, record_exception=False, set_status_on_exception=False)


def now():
    return datetime.now(timezone.utc)


class Draft(BaseModel):
    workflow_id: str = Field(default_factory=lambda: uuid7(now()))
    task_id: str
    context_id: str
    language: str
    status: Literal["collecting_information", "awaiting_confirmation", "completed",
                    "cancelled", "failed"] = "collecting_information"
    fields: dict[str, str] = Field(default_factory=dict)
    revision: int = 0
    confirmation_id: str | None = None
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)

    @property
    def missing(self):
        return missing_budget_fields(self.fields)

    def say(self, ca, es, en):
        return {"ca": ca, "es": es, "en": en}[self.language]

    def prompt(self):
        if "name" in self.missing:
            return self.say("Quin nom vols donar al pressupost?", "¿Qué nombre tendrá el presupuesto?",
                            "What should the budget be called?")
        if self.missing:
            return self.say("Indica les dates d’inici i fi.", "Indica las fechas de inicio y fin.",
                            "Enter the start and end dates.") + " (YYYY-MM-DD)"
        b = prepare_budget(self.fields)
        labels = self.say(("Divisa", "Ingressos previstos", "Estalvi previst"),
                          ("Divisa", "Ingresos previstos", "Ahorro previsto"),
                          ("Currency", "Expected income", "Planned savings"))
        details = " · ".join(f"{label}: {b[k] if b[k] is not None else '—'}"
                             for label, k in zip(labels, ("currency", "expected_income", "planned_savings")))
        question = self.say("Digues «confirma» per desar-lo o «cancel·la» per descartar-lo.",
                            "Di «confirma» para guardar o «cancela» para descartar.",
                            "Say “confirm” to save or “cancel” to discard.")
        return (f"«{b['name']}» · {b['period_start']} – {b['period_end']} · {b['status']}\n"
                f"{details}\n{question}")

    def interaction(self):
        kind = "text" if "name" in self.missing else "date" if self.missing else "confirmation"
        return {"kind": kind, "id": self.confirmation_id or f"{self.workflow_id}:{self.revision}",
                "revision": self.revision, "confirmation_id": self.confirmation_id,
                "actions": ["modify", "cancel", "confirm" if self.confirmation_id else "answer"]}


def language(text):
    if re.search(r"\bpresupuesto\b", text, re.I):
        return "es"
    return "en" if re.search(r"\bbudget\b", text, re.I) else "ca"


DATE = r"\b\d{4}-\d{2}-\d{2}\b"
NAME = (r"(?:s['’]ha de dir|es dirà|es digui|anomenat|amb el nom(?: de)?|"
        r"(?:canvia|cambia|change) (?:el |the )?(?:nom|nombre|name) (?:a|to)|"
        r"nom(?:bre)?\s*[:=]|se llamará|se llame|llamado|con el nombre(?: de)?|"
        r"named|called|rename(?: it)? to|name\s*[:=])")
CURRENCY = {"euros": "EUR", "euro": "EUR", "dollars": "USD", "dòlars": "USD", "dólares": "USD"}


def extract(text, draft, initial):
    """Parse only supported explicit fields, keeping quoted names out of date extraction."""
    text = text.strip().rstrip(".!").strip()
    changes = {}
    quoted = re.search(r'''["«“]([^"»”]+)["»”]|(?<!\w)'([^']+)' ''', text + " ")
    if quoted and (initial or re.search(NAME, text[:quoted.start()], re.I) or text.startswith(('"', '«', '“', "'"))):
        changes["name"] = (quoted[1] or quoted[2]).strip()
        text = text[:quoted.start()] + " " + text[quoted.end():]
    elif match := re.search(r"\b" + NAME + r"\s+(.+)", text, re.I):
        name = re.split(r"\s+(?:del?|from)\s+(?=\d{4}-)|[,;]", match[1], maxsplit=1, flags=re.I)[0]
        changes["name"] = name.strip()
        text = text[:match.start()] + " " + match[1][len(name):]

    dates = re.findall(DATE, text)
    if len(dates) == 2:
        changes.update(period_start=dates[0], period_end=dates[1])
    elif len(dates) == 1:
        if re.search(r"\b(inici|inicio|start)\b", text, re.I):
            changes["period_start"] = dates[0]
        elif re.search(r"\b(fi|fin|end)\b", text, re.I):
            changes["period_end"] = dates[0]
        elif len([key for key in draft.missing if key.startswith("period_")]) == 1:
            changes[next(key for key in draft.missing if key.startswith("period_"))] = dates[0]
        else:
            raise ValueError
    elif dates:
        raise ValueError

    if match := re.search(r"\b(?:divisa|moneda|currency)\s+(?:(?:en|a|to|is)\s+)?(\w+)", text, re.I):
        token = match[1].casefold()
        code = CURRENCY.get(token, token.upper())
        if not re.fullmatch("[A-Z]{3}", code):
            raise ValueError
        changes["currency"] = code
    for key, pattern in (("expected_income", "ingressos(?: previstos)?|ingresos(?: previstos)?|expected income"),
                         ("planned_savings", "estalvi(?: previst)?|ahorro(?: previsto)?|planned savings")):
        if match := re.search(rf"\b(?:{pattern})\b\s*(?:(?:de|to|a|:|=)\s*)?([^\s;]+)", text, re.I):
            changes[key] = str(amount(match[1].rstrip(",").replace(",", ".")))
    if match := re.search(r"\b(?:status|estat|estado)\s+(\w+)", text, re.I):
        if match[1].lower() not in STATUSES:
            raise ValueError
        changes["status"] = match[1].lower()
    if not initial and not changes and "name" in draft.missing and re.fullmatch(
        r"[\wÀ-ÿ]+(?:[ -][\wÀ-ÿ]+){0,3}", text
    ) and not re.search(r"\d{4}-|^(?:no|maybe|help|hola|hello|potser|quizás|quizas|ok)\b", text, re.I):
        changes["name"] = text
    return changes


def advance(root, draft, text, interaction_id, initial=False, cancel=False):
    command = command_text(text)
    if draft.confirmation_id:
        # A previous save may have succeeded before its acknowledgement was lost.
        try:
            saved = find_budget(root, draft.workflow_id)
            if saved["budget_id"] != draft.workflow_id:
                raise ValueError
        except ValueError:
            pass
        else:
            draft.status = "completed"
            draft.confirmation_id = None
            return draft.say("Pressupost desat.", "Presupuesto guardado.", "Budget saved.")
    if cancel or command in CANCEL_COMMANDS | {"cancela"}:
        draft.status = "cancelled"
        draft.confirmation_id = None
        return draft.say("Pressupost descartat.", "Presupuesto descartado.", "Budget discarded.")
    if command in CONFIRM_COMMANDS | {"confirmar", "acepto", "accept", "accepta"}:
        with span("confirm"):
            if not draft.confirmation_id or interaction_id != draft.confirmation_id:
                return draft.say("Confirmació no vigent.", "Confirmación no vigente.",
                                 "Confirmation is no longer valid.") + "\n" + draft.prompt()
            try:
                with span("commit") as event:
                    event.set_attribute("success", False)
                    save_budget(root, draft.fields, draft.workflow_id)
                    event.set_attribute("success", True)
            except (OSError, DeltaError, ValueError):
                draft.status = "failed"
                return draft.say("No he pogut verificar el desament.", "No se pudo verificar el guardado.",
                                 "Could not verify the save.") + "\n" + draft.prompt()
            draft.status = "completed"
            draft.confirmation_id = None
            return draft.say("Pressupost desat", "Presupuesto guardado", "Budget saved") + f" «{draft.fields['name']}»."

    if not initial and (text.rstrip().endswith("?") or re.match(
        r"^(?:show|list|play|what|tell|can you|i want|vull|mostra|llista|posa música|quina?|digues|"
        r"quiero|dime|muestra|reproduce|pon musica|indexa|index|weather|help me|send|open|delete|list|puedes|em pots|who|when|how)\b", command, re.I
    )):
        return draft.say("Per a una altra petició, escriu /new.", "Para otra petición, usa /new.",
                         "Use /new for another request.")
    try:
        with span("extract_fields"):
            changes = extract(text, draft, initial)
        with span("validate"):
            fields = {**draft.fields, **changes}
            for key in ("period_start", "period_end"):
                if key in fields:
                    date.fromisoformat(fields[key])
            if fields.get("period_start", "") > fields.get("period_end", "9999-12-31"):
                raise ValueError
            if not missing_budget_fields(fields):
                prepare_budget(fields)
    except ValueError:
        return draft.say("Revisa les dades.", "Revisa los datos.", "Check the supplied values.") + "\n" + draft.prompt()
    if not changes and not initial:
        return draft.say("Pots aclarir el canvi?", "¿Puedes aclarar el cambio?",
                         "Could you clarify the change?") + "\n" + draft.prompt()
    if fields != draft.fields:
        draft.fields = fields
        draft.revision += 1
        draft.confirmation_id = None
        draft.status = "collecting_information"
        if not draft.missing:
            draft.status = "awaiting_confirmation"
            draft.confirmation_id = uuid4().hex
    return draft.prompt()
