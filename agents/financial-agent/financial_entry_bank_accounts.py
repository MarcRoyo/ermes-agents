import os
import re

from financial_entry_common import complete_entry, decode_extraction, extract_fields, update_entry
from journal_query import complete_question


BANK_FIELDS = (
    "iban account_holder institution_name bic currency account_type alias is_active "
    "institution_id description asset_alias status external_code"
)
REQUIRED_FIELDS = ("iban", "account_holder")
EDIT_BY_ID = re.compile(
    r'(?:vull )?(?:modifica(?:r)?|canvia(?:r)?|edita(?:r)?|actualitza(?:r)?) '
    r'(?:el |un )?compte bancari amb (?:asset_id|record_id|id) (?P<target>[0-9a-f-]{36}) '
    r'(?:per tal que tingui|perquè tingui|per posar) '
    rf"(?P<field>{'|'.join(BANK_FIELDS.split())}) "
    r'(?P<value>.+)',
    re.IGNORECASE,
)

EXPLICIT_BANK_ENTRY = re.compile(
    r"(?:afegeix|registra|crea|dona d[’']alta) (?:un )?(?:nou )?compte bancari "
    r"amb (?:l[’'])?IBAN (?P<iban>[a-z]{2}[a-z0-9 ]+?) i (?:el |la )?titular (?P<holder>.+)",
    re.IGNORECASE,
)


def extract_bank_entry(kind, text, draft, allowed, required):
    match = EXPLICIT_BANK_ENTRY.fullmatch(text.strip().rstrip(".!?"))
    if match and not re.search(
        r"[,;:]|\b(?:amb|institució|entitat|descripció|àlies|moneda|estat|"
        r"institution_name|institution_id|description|asset_alias|status|external_code)\b",
        match["holder"], re.IGNORECASE,
    ):
        return {"iban": match["iban"], "account_holder": match["holder"].strip(' «»"')}
    return extract_fields(kind, text, draft, allowed, required)


def bank_account_turn(text: str, draft: dict | None) -> tuple[str, dict]:
    return complete_entry(
        "bank", text, draft, BANK_FIELDS, REQUIRED_FIELDS,
        extract=extract_bank_entry,
    )


def extract_bank_update(text: str, *, selected: bool) -> tuple[list[str], dict]:
    if match := EDIT_BY_ID.fullmatch(text.strip().rstrip(".!?")):
        key = match["field"].lower()
        value = match["value"].strip(' «»"')
        if key == "is_active":
            status = value.casefold()
            if status not in {"sí", "si", "no", "true", "false"}:
                raise ValueError("Invalid account status")
            value = status in {"sí", "si", "true"}
        return [match["target"]], {key: value}

    raw = complete_question(
        text, os.environ["LLAMA_BASE_URL"],
        f"""Extract a bank-account edit in Catalan. Return a JSON object with targets and changes.
Targets is an array containing the explicitly stated existing asset_id, record_id, IBAN, alias or account holder.
If already selected ({selected}), only name a target if the user identifies it explicitly.
Changes is an object containing only explicitly requested new values for: {BANK_FIELDS}.
Never confuse an existing IBAN with a replacement IBAN. Keep the account holder's name intact.
Use asset_alias for the asset's alias and alias for the bank account's alias.
Use institution_name for a supplied institution name and institution_id only for an explicitly supplied institution UUID.
Use booleans for is_active and null only to clear a field explicitly. Never infer values.""",
        max_tokens=450,
    ).strip()
    parsed = decode_extraction(raw)
    targets = parsed.get("targets", [])
    changes = parsed.get("changes", {})
    literal = " ".join(text.casefold().split())
    if not isinstance(targets, list) or not all(
        isinstance(target, str) and target.strip()
        and (" ".join(target.casefold().split()) in literal
             or "".join(target.casefold().split()) in "".join(literal.split()))
        for target in targets
    ):
        raise ValueError("Invalid targets")
    if not isinstance(changes, dict) or any(
        field not in BANK_FIELDS.split() or value is not None
        and (type(value) is not (bool if field == "is_active" else str))
        for field, value in changes.items()
    ):
        raise ValueError("Invalid changes")
    return targets, changes


def bank_account_update_turn(text: str, draft: dict) -> tuple[str, dict | None]:
    if EDIT_BY_ID.fullmatch(text.strip().rstrip(".!?")):
        draft = {"kind": "bank"}
    return update_entry(
        text, draft, extract_bank_update, id_field="record_id",
        identifiers_fields=("asset_id", "asset_alias", "iban", "alias", "account_holder"),
        lookup_tool="find_bank_accounts", check_tool="check_bank_account_update",
        save_tool="update_bank_account",
        target_prompt="Quin compte bancari vols modificar? Indica l’asset_id, el record_id, l’IBAN, l’àlies o el titular exacte.",
    )
