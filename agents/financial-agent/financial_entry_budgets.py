import os
import re
from datetime import datetime, timezone
from pathlib import Path

import monthly
from budgets import STATUSES, find_budget, prepare_budget, save_budget
from financial_entry_common import CANCEL_COMMANDS, CONFIRM_COMMANDS, command_text, decode_extraction
from financial_ids import uuid7
from journal_query import complete_question, local_date


FIELDS = {"name", "period_start", "period_end", "currency", "expected_income", "planned_savings", "status"}


def extract_budget(text, fields, editing):
    if editing:
        # Keep punctuation and month names inside quoted budget names verbatim.
        quoted = r"""(?:"[^"]+"|'[^']+'|«[^»]+»|“[^”]+”|‘[^’]+’)"""
        named_edit = re.fullmatch(
            r"(?:(?:vull|voldria) )?(?:revisar? i )?(?:modificar?|editar?) el pressupost"
            rf"(?: existent)?(?: que es diu)? ({quoted})"
            rf"(?: (?:perqu[èe] es digui|per dir-se|i anomenar-lo) ({quoted}))?[.!?]?",
            text.strip(), re.IGNORECASE,
        )
        if named_edit:
            reference, name = named_edit.groups()
            changes = {"reference": reference[1:-1].strip()}
            if name:
                changes["name"] = name[1:-1].strip()
            return changes
    if not editing and re.fullmatch(
        r"(?:(?:vull|voldria) )?(?:crear?|fer) (?:un )?(?:nou )?pressupost(?: nou)?",
        command_text(text),
    ):
        return {}
    rename = re.fullmatch(
        r"""(?:el (?:nou )?pressupost |el nom )?(?:s['’]ha de dir|es dirà|ha de ser|posa-li de nom) """
        r"""["«“]?([^"«»“”]+?)["»”]?[.!]?""", text.strip(), re.IGNORECASE,
    )
    if rename and (not editing or fields):
        return {"name": rename.group(1).strip()}
    dates = re.fullmatch(r"(?:del? )?(\d{4}-\d{2}-\d{2}) (?:al? |fins al? |- )?(\d{4}-\d{2}-\d{2})", command_text(text))
    if dates:
        return dict(zip(("period_start", "period_end"), dates.groups()))

    instructions = f"""Extract only explicit budget changes as a JSON object. Today: {local_date()}.
Editing: {editing}. Current values: {fields}. Allowed keys: {sorted(FIELDS)}.
When editing, use reference for the existing exact name or UUID and name only for a rename.
Use YYYY-MM-DD for both inclusive period boundaries, expanding named months or years.
Use decimal strings without grouping, currency codes and status from {STATUSES}.
Use null only to explicitly clear a field. Never infer a name from a generic request or use today as a default period.
Never invent amounts, identifiers or commands."""
    raw = complete_question(text, os.environ["LLAMA_BASE_URL"], instructions, max_tokens=400)
    changes = decode_extraction(raw.strip())
    if changes.keys() - FIELDS - ({"reference"} if editing else set()) or any(
        v is not None and type(v) not in (str, int, float) for v in changes.values()
    ):
        raise ValueError("Revisa les dades del pressupost.")
    return {k: str(v).strip() if v is not None else None for k, v in changes.items()}


def budget_turn(root: Path, text: str, draft: dict | None, editing: bool):
    command = command_text(text)
    update = {"format": "financial_draft", "kind": "edit_budget" if editing else "create_budget", "draft": None}
    if command in CANCEL_COMMANDS:
        return "He descartat els canvis.", update
    draft = dict(draft or {})
    fields = dict(draft.get("fields", {}))
    if command in CONFIRM_COMMANDS:
        if not draft.get("ready") or editing != bool(draft.get("version")):
            return "Primer cal revisar el pressupost.", {**update, "draft": draft}
        try:
            save_budget(root, fields, draft["budget_id"], draft.get("version"))
        except ValueError as exc:
            return str(exc), update
        return f"He desat el pressupost «{fields['name']}».", update

    draft.pop("ready", None)
    update["draft"] = draft
    changes = extract_budget(text, fields, editing)
    reference = changes.pop("reference", None)
    if editing and (reference or not draft.get("version")):
        try:
            current = find_budget(root, reference or text.strip())
        except ValueError as exc:
            if not draft.get("version"):
                draft["fields"] = {**fields, **changes}
            return str(exc), update
        if current["budget_id"] != draft.get("budget_id"):
            base = {k: str(current[k]) for k in FIELDS if current[k] is not None}
            fields = base if draft.get("version") else {**base, **fields}
            draft.update(budget_id=current["budget_id"], version=current["updated_at"].isoformat(),
                         original=base)
    fields.update(changes)
    draft["fields"] = fields
    if editing and fields == draft["original"]:
        period = fields["period_start"][:7]
        if (fields["status"] == "draft" and fields.get("currency", monthly.currency()) == monthly.currency()
                and tuple(d.isoformat() for d in monthly.bounds(period)) == (fields["period_start"], fields["period_end"])):
            summary, table = monthly.report(root, period, planning=True, budget_id=draft["budget_id"])
            # Release the pending chat edit so the router can register and submit the worksheet.
            table["draft"] = None
            return summary, table
        return f"Què vols modificar del pressupost «{fields['name']}»?", update
    try:
        budget = prepare_budget(fields)
    except ValueError as exc:
        return str(exc), update
    if not draft.get("budget_id"):
        draft["budget_id"] = uuid7(datetime.now(timezone.utc))
    draft["ready"] = True
    def display(key):
        return budget[key] if budget[key] is not None else "—"

    action = f"Editar {draft['original']['name']} ({draft['budget_id']})" if editing else "Crear pressupost"
    return (f"{action}\n«{budget['name']}» · {budget['period_start']} – {budget['period_end']} · {budget['status']}\n"
            f"Divisa: {display('currency')} · Ingressos previstos: {display('expected_income')} · "
            f"Estalvi previst: {display('planned_savings')}\n"
            "Digues «confirma» per desar-lo o «cancel·la» per descartar-lo."), update
