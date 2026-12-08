import os
import re

from financial_entry_common import complete_entry, decode_extraction, extract_fields, update_entry
from journal_query import complete_question


FIELDS = ("short_name", "official_name")
EXPLICIT_ENTRY = re.compile(
    r'(?:afegeix|crea|registra) (?:una )?institució amb (?:el )?nom curt "(?P<short>[^"]+)" '
    r'i (?:el )?nom oficial "(?P<official>[^"]+)"[.!?]?',
    re.IGNORECASE,
)
EXPLICIT_EDIT = re.compile(
    r'(?:canvia|modifica|edita|actualitza) (?:el )?(?P<field>nom curt|nom oficial) '
    r'de la institució "(?P<target>[^"]+)" a "(?P<value>[^"]+)"[.!?]?',
    re.IGNORECASE,
)


def extract_institution_entry(kind, text, draft, allowed, required):
    if match := EXPLICIT_ENTRY.fullmatch(text.strip()):
        return {"short_name": match["short"], "official_name": match["official"]}
    return extract_fields(kind, text, draft, allowed, required)


def institution_entry_turn(text: str, draft: dict | None) -> tuple[str, dict]:
    return complete_entry(
        "institution", text, draft, " ".join(FIELDS), FIELDS, extract=extract_institution_entry,
    )


def extract_institution_update(text: str, *, selected: bool) -> tuple[list[str], dict]:
    if match := EXPLICIT_EDIT.fullmatch(text.strip()):
        field = "short_name" if match["field"].casefold() == "nom curt" else "official_name"
        return [match["target"]], {field: match["value"]}
    raw = complete_question(
        text, os.environ["LLAMA_BASE_URL"],
        f"""Extract an institution edit in Catalan or Spanish as a JSON object with targets and changes.
Targets contains the explicitly named current ID, short name or official name. If already selected
({selected}), omit targets unless the message names an institution to edit.
Changes contains only explicitly supplied short_name or official_name. Preserve the exact text.
Never infer names and never use replacement values as targets.""",
        max_tokens=300,
    ).strip()
    parsed = decode_extraction(raw)
    targets = parsed.get("targets", [])
    changes = parsed.get("changes", {})
    if not isinstance(targets, list) or not all(
        isinstance(target, str) and target.strip() and target.casefold() in text.casefold() for target in targets
    ):
        raise ValueError("Invalid targets")
    if not isinstance(changes, dict) or any(
        field not in FIELDS or not isinstance(value, str) or value.casefold() not in text.casefold()
        for field, value in changes.items()
    ):
        raise ValueError("Invalid changes")
    return targets, changes


def institution_update_turn(text: str, draft: dict) -> tuple[str, dict | None]:
    return update_entry(
        text, draft, extract_institution_update, id_field="intitution_id", identifiers_fields=FIELDS,
        lookup_tool="find_institutions", check_tool="check_institution_update", save_tool="update_institution",
        target_prompt="Quina institució vols modificar? Indica l’intitution_id, el nom curt o el nom oficial.",
    )
