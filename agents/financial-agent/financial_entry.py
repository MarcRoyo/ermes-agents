import re

from financial_entry_bank_accounts import bank_account_turn, bank_account_update_turn
from financial_entry_common import CANCEL_COMMANDS, command_text, complete_entry
from financial_entry_institutions import institution_entry_turn, institution_update_turn
from financial_entry_managed_investment_accounts import (
    managed_investment_account_turn, managed_investment_update_turn,
)


FIELDS = {
    "brokerage": (
        "alias description status institution_name institution_id currency external_code account_code cash_account_asset_id "
        "brokerage_account_code settlement_account_asset_id current_market_value cash_balance "
        "unrealized_gain_loss realized_gain_loss valuation_at",
        ("description",),
    ),
    "asset": ("alias description asset_type institution_id currency external_code status", ("description", "asset_type")),
    "liability": (
        "name liability_type institution_id currency external_code related_asset_id status",
        ("name", "liability_type"),
    ),
}


ENTRY_KINDS = {*FIELDS, "bank", "managed", "institution", "unclassified"}
KIND_PATTERNS = {
    "managed": r"carter(?:a gestionada|es gestionades|a de inversion|a d'inversio)|(?:comptes?|conta|contes|compta|cuentas?) (?:de valors |d'inversio |de inversion )(?:gestionad[ao]s?|gestionats?)|managed (?:account|portfolio)",
    "brokerage": r"(?:compte|conta|compta|cuenta) de valor(?:s|es)|brokerage account",
    "bank": r"(?:comptes?|conta|contes|compta|cuentas?) (?:bancari(?:s|a|es|o|os)?|corrent(?:s)?)|bank accounts?",
    "institution": r"institucio(?:ns|n|nes)?|intitutions?|institutions?",
    "liability": r"passiu|pasivo|liability",
    "asset": r"actiu|activo|asset",
}

def detect_kind(text: str) -> str | None:
    normalized = command_text(text).replace("’", "'")
    return next((
        candidate for candidate, pattern in KIND_PATTERNS.items()
        if re.search(rf"\b(?:{pattern})\b", normalized)
    ), None)



def entry_turn(kind: str, text: str, draft: dict | None) -> tuple[str, dict]:
    normalized = command_text(text).replace("’", "'")
    if normalized in CANCEL_COMMANDS:
        return "He descartat l’esborrany.", {"format": "financial_draft", "draft": None}

    if kind == "unclassified":
        identified = detect_kind(text)
        original = (draft or {}).get("original_request", text)
        if identified is None:
            return (
                "Quin tipus de registre vols donar d’alta? Pots dir «cartera gestionada», "
                "«compte de valors», «compte bancari», «actiu», «passiu» o «institució».",
                {"format": "financial_draft", "kind": kind, "draft": {"original_request": original}},
            )
        kind = identified
        if original != text:
            text = f"{original}\n{text}"
        draft = None

    if kind == "managed":
        response, update = managed_investment_account_turn(text, draft)
    elif kind == "bank":
        response, update = bank_account_turn(text, draft)
    elif kind == "institution":
        response, update = institution_entry_turn(text, draft)
    else:
        response, update = complete_entry(kind, text, draft, *FIELDS[kind])
    return response, {**update, "kind": kind}

def edit_turn(text: str, draft: dict | None) -> tuple[str, dict]:
    draft = dict(draft or {})
    if command_text(text) in CANCEL_COMMANDS:
        return "He descartat els canvis.", {"format": "financial_edit_draft", "draft": None}
    kind = draft.get("kind") or detect_kind(text)
    if kind is None:
        draft.setdefault("original_request", text)
        return (
            "Quin tipus de registre vols modificar? Per exemple, una cartera gestionada o un compte bancari.",
            {"format": "financial_edit_draft", "draft": draft},
        )
    if kind not in {"managed", "brokerage", "bank", "institution"}:
        return (
            "L’edició des del xat està disponible per a carteres gestionades, institucions de comptes de valors, comptes bancaris i institucions.",
            {"format": "financial_edit_draft", "draft": None},
        )
    if original := draft.pop("original_request", None):
        text = f"{original}\n{text}"
    draft["kind"] = kind
    handler = {
        "bank": bank_account_update_turn,
        "managed": managed_investment_update_turn,
        "brokerage": managed_investment_update_turn,
        "institution": institution_update_turn,
    }[kind]
    response, update = handler(text, draft)
    return response, {"format": "financial_edit_draft", "draft": update}
