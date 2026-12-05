from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints


FilterText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]


class BankAccountFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_id: UUID | None = None
    iban: FilterText | None = None
    account_holder: FilterText | None = None
    bank_name: FilterText | None = None
    bic: FilterText | None = None
    currency: FilterText | None = None
    account_type: FilterText | None = None
    alias: FilterText | None = None
    is_active: StrictBool | None = None

    def to_sql(self) -> str:
        clauses = []
        for column, value in self.model_dump(mode="json", exclude_none=True).items():
            if column == "is_active":
                clauses.append("is_active = TRUE" if value else "is_active = FALSE")
                continue
            if column == "iban":
                value = "".join(value.split())
            literal = "'" + value.replace("'", "''") + "'"
            clauses.append(f"LOWER({column}) = LOWER({literal})")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return "SELECT * FROM bank_accounts" + where + " ORDER BY bank_name, iban"
