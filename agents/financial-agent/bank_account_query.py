from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints


FilterText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]


class BankAccountFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: UUID | None = None
    record_id: UUID | None = None
    institution_id: UUID | None = None
    iban: FilterText | None = None
    account_holder: FilterText | None = None
    institution_short_name: FilterText | None = None
    bic: FilterText | None = None
    currency: FilterText | None = None
    account_type: FilterText | None = None
    bank_alias: FilterText | None = None
    alias: FilterText | None = None
    is_active: StrictBool | None = None

    def to_sql(self) -> str:
        clauses = []
        for column, value in self.model_dump(mode="json", exclude_none=True).items():
            if column == "is_active":
                clauses.append("b.is_active = TRUE" if value else "b.is_active = FALSE")
                continue
            if column == "iban":
                value = "".join(value.split())
            literal = "'" + value.replace("'", "''") + "'"
            if column == "bank_alias":
                field = "b.alias"
            elif column in {"alias", "institution_id", "institution_short_name"}:
                field = f"a.{column}"
            else:
                field = f"b.{column}"
            clauses.append(f"LOWER({field}) = LOWER({literal})")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return (
            "SELECT b.asset_id, a.alias, a.description, a.asset_type, a.status, a.institution_short_name, "
            "b.record_id, b.iban, b.account_holder, b.bic, b.currency, b.account_type, "
            "b.alias AS bank_alias, b.is_active, b.last_journal_entry_balance, a.institution_id, "
            "a.currency AS asset_currency, a.external_code, a.created_at, a.updated_at "
            "FROM bank_accounts b LEFT JOIN assets a ON b.asset_id = a.asset_id"
            + where + " ORDER BY a.institution_short_name, b.iban"
        )
