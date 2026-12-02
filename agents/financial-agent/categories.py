from enum import Enum
from fcntl import LOCK_EX, flock
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from pydantic import BaseModel, Field, StringConstraints


class CategoryType(str, Enum):
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"


class CategoryRequest(BaseModel):
    parent_id: UUID | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    type: CategoryType
    description: str = ""
    is_active: bool = True
    sort_order: int = Field(default=0, ge=-(2**31), le=2**31 - 1)


# Delta stores UUIDs and enum values as strings. The request model validates both.
CATEGORY_SCHEMA = pa.schema([
    pa.field("id", pa.string(), nullable=False),
    pa.field("parent_id", pa.string()),
    pa.field("name", pa.string(), nullable=False),
    pa.field("type", pa.string(), nullable=False),
    pa.field("description", pa.string(), nullable=False),
    pa.field("is_active", pa.bool_(), nullable=False),
    pa.field("sort_order", pa.int32(), nullable=False),
])


class ParentCategoryNotFound(ValueError):
    pass


def add_category(root: Path, request: CategoryRequest) -> UUID:
    root.mkdir(parents=True, exist_ok=True)
    path = str(root / "categories")
    category_id = uuid4()
    row = {"id": str(category_id), **request.model_dump(mode="json")}

    # Serialize writes across processes sharing the financial data volume.
    with (root / ".categories.lock").open("a") as lock:
        flock(lock, LOCK_EX)
        if request.parent_id is not None:
            parent_exists = DeltaTable.is_deltatable(path) and DeltaTable(path).to_pyarrow_table(
                columns=["id"], filters=[("id", "=", str(request.parent_id))]
            ).num_rows
            if not parent_exists:
                raise ParentCategoryNotFound
        write_deltalake(path, pa.Table.from_pylist([row], schema=CATEGORY_SCHEMA), mode="append")
    return category_id
