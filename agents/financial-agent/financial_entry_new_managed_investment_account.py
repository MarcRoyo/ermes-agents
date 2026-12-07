from financial_entry_common import complete_entry


FIELDS = (
    "alias description status institution_id currency external_code account_code cash_account_asset_id "
    "risk_profile management_model benchmark current_value total_contributions total_withdrawals "
    "total_withholdings time_weighted_return money_weighted_return annualized_volatility valuation_at"
)


def managed_investment_account_turn(text: str, draft: dict | None) -> tuple[str, dict]:
    return complete_entry("managed", text, draft, FIELDS, ("description",))
