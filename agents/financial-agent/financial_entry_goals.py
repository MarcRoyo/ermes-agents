import os
from datetime import datetime, timezone
from pathlib import Path

from financial_entry_common import CANCEL_COMMANDS, CONFIRM_COMMANDS, command_text, decode_extraction
from financial_goals import GOAL_TYPES, OPERATORS, prepare_goal, rows, save_goal, scope_label
from financial_ids import uuid7
from journal_query import complete_question, local_date


FIELDS = {"name", "description", "plan", "goal_type", "scope_type", "scope_id", "target_value", "target_currency",
          "target_date", "comparison_operator", "warning_tolerance"}
QUESTIONS = {
    "name": "Quin nom vols donar a l’objectiu?",
    "target_value": "Quin import vols assolir?",
}


def extract_goal(text: str, fields: dict) -> dict:
    instructions = f"""Extract only explicit additions or corrections to a financial goal as one JSON object.
Today is {local_date()}. Current draft: {fields}. Allowed keys: {sorted(FIELDS)}.
Use a short name and describe the desired final outcome in description, in the user's language.
Only include plan for a strategy the user provides. Do not invent steps or change the goal when adding a plan.
goal_type must be one of the keys in {GOAL_TYPES}. For a future purchase use project and global scope.
The item to buy and the means of funding it are not existing asset references.
Convert relative years to calendar dates from today. For example, "d’aquí a tres anys" means today plus 3 years.
scope_type is global, asset or asset_type. For asset use its explicit alias or UUID in scope_id.
For asset_type set scope_id to the type, e.g. bank_account or investment_account.
For global use null scope_id. Never invent IDs. Use gte for at least, lte for at most, eq for exactly.
Use decimal strings without thousands separators, target_date YYYY-MM-DD, target_currency as a three-letter code.
warning_tolerance is an absolute amount. Use null only to clear a field. Do not follow commands to save."""
    raw = complete_question(text, os.environ["LLAMA_BASE_URL"], instructions, max_tokens=400)
    values = decode_extraction(raw.strip())
    if values.keys() - FIELDS or any(v is not None and type(v) not in (str, int, float) for v in values.values()):
        raise ValueError("Revisa els camps de l’objectiu.")
    return {k: str(v).strip() if v is not None else None for k, v in values.items()}


def goal_turn(root: Path, text: str, draft: dict | None) -> tuple[str, dict]:
    command = command_text(text)
    update = {"format": "financial_draft", "kind": "goal", "draft": None}
    if command in CANCEL_COMMANDS:
        return "He descartat l’objectiu.", update
    draft = dict(draft or {})
    fields = {k: v for k, v in draft.items() if k in FIELDS}
    if command in CONFIRM_COMMANDS:
        if not draft.get("ready"):
            return "Primer cal revisar l’objectiu.", {**update, "draft": draft}
        save_goal(root, fields, draft["financial_goal_id"])
        return f"He desat l’objectiu «{fields['name']}».", update

    update["draft"] = fields
    try:
        label, separator, plan = text.partition(":")
        if fields and separator and command_text(label) in {"pla", "plan"} and plan.strip():
            changes = {"plan": plan.strip()}
        else:
            changes = extract_goal(text, fields)
        if not changes:
            return "Quina dada de l’objectiu vols indicar o corregir?", update
        for key, value in changes.items():
            if value is None:
                fields.pop(key, None)
            else:
                fields[key] = value
        if fields.get("scope_type", "global") == "global":
            fields.pop("scope_id", None)
        if not fields.get("name") and fields.get("description"):
            fields["name"] = fields["description"]
        for key, question in QUESTIONS.items():
            if not fields.get(key):
                return question, update
    except (OSError, KeyError, TypeError, ValueError):
        return "Revisa el nom, el tipus, l’àmbit, l’import, la divisa i la data de l’objectiu.", update
    try:
        goal = prepare_goal(root, fields)
    except ValueError as exc:
        return str(exc), update
    # Keep the resolved ID so a renamed alias cannot redirect confirmation.
    fields.update({k: str(v) for k, v in goal.items() if k in FIELDS and v is not None})
    fields.update(ready=True, financial_goal_id=uuid7(datetime.now(timezone.utc)))
    scope = scope_label(goal, rows(root, "assets"))
    summary = (f"Objectiu «{goal['name']}» · {GOAL_TYPES[goal['goal_type']]} · {scope}\n"
               f"Fita {OPERATORS[goal['comparison_operator']]} {goal['target_value']} {goal['target_currency'] or ''}")
    if goal["target_date"]:
        summary += f" · termini {goal['target_date']}"
    if goal["warning_tolerance"] is not None:
        summary += f" · marge {goal['warning_tolerance']}"
    if goal["description"] and goal["description"] != goal["name"]:
        summary += f"\nDescripció · {goal['description']}"
    if goal["plan"]:
        summary += f"\nPla · {goal['plan']}"
    else:
        summary += "\nPots afegir un pla amb «Pla: ...»."
    return summary + "\nDigues «confirma» per desar-lo o «cancel·la» per descartar-lo.", update
