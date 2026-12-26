import hmac
import json
import os
import time
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from enum import Enum
from fcntl import LOCK_EX, flock
from pathlib import Path
from typing import Annotated
from unicodedata import normalize
from uuid import UUID

import pyarrow as pa
import pyarrow.fs as fs
from deltalake import DeltaTable, write_deltalake
from pydantic import BaseModel, Field, StringConstraints

from financial_ids import uuid7


class CategoryType(str, Enum):
    INCOME = "INCOME"
    EXPENSE = "EXPENSE"
    TRANSFER = "TRANSFER"


class CategoryRequest(BaseModel):
    parent_id: UUID | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    type: CategoryType
    description: str = ""
    is_active: bool = True
    sort_order: int = Field(default=0, ge=-(2**31), le=2**31 - 1)


# Delta stores UUIDs and enum values as strings. The request model validates both.
CATEGORY_SCHEMA = pa.schema(
    [
        pa.field("id", pa.string(), nullable=False),
        pa.field("parent_id", pa.string()),
        pa.field("name", pa.string(), nullable=False),
        pa.field("type", pa.string(), nullable=False),
        pa.field("description", pa.string(), nullable=False),
        pa.field("is_active", pa.bool_(), nullable=False),
        pa.field("sort_order", pa.int32(), nullable=False),
        pa.field("category_type", pa.string()),
        pa.field("created_at", pa.timestamp("us", tz="UTC")),
        pa.field("updated_at", pa.timestamp("us", tz="UTC")),
        pa.field("invert_sign", pa.bool_()),
    ]
)


class ParentCategoryNotFound(ValueError):
    pass


ROOTS = {"income": "Ingressos", "expense": "Despeses", "transfer": "Transferències"}
TABLES = ("journal_entries", "categories", "category_rules", "budgets")


@contextmanager
def locked(root):
    with ExitStack() as stack:
        for name in TABLES:
            lock = stack.enter_context((root / f".{name}.lock").open("a"))
            flock(lock, LOCK_EX)
        yield


def local_rows(table, path, columns=None):
    # The shared volume is local. Native Arrow I/O avoids Python filesystem
    # callbacks still running at interpreter shutdown in short-lived CLI jobs.
    filesystem = fs.SubTreeFileSystem(str(path.resolve()), fs.LocalFileSystem())
    return table.to_pyarrow_table(columns=columns, filesystem=filesystem).to_pylist()


def read(root, name, columns=None):
    path = root / name
    if not path.exists() or (path.is_dir() and not any(path.iterdir())):
        return [], -1
    table = DeltaTable(str(path))
    return local_rows(table, path, columns), table.version()


def snapshot(root):
    records, revision = read(root, "categories")
    if records and set(records[0]) - set(CATEGORY_SCHEMA.names):
        raise ValueError("El catàleg té camps desconeguts. Revisa l’esquema abans de migrar.")
    catalog = {r["id"]: r for r in records}
    if len(catalog) != len(records):
        raise ValueError("Identificadors duplicats.")
    return catalog, revision


def reporting_inversion(root):
    """Only income and expense roots define the sign convention for reports."""
    kind = root.get("category_type") if root else None
    if kind not in ("income", "expense"):
        return None
    setting = root.get("invert_sign")
    return kind == "expense" if setting is None else setting


def resolve(catalog, key):
    path = []
    seen = set()
    while key is not None:
        if key in seen:
            raise ValueError("La jerarquia conté un cicle.")
        if key not in catalog:
            raise ParentCategoryNotFound("No existeix la categoria.")
        seen.add(key)
        item = catalog[key]
        path.append(item)
        key = item["parent_id"]
    path.reverse()
    kind = path[0].get("category_type") if path else None
    return dict(
        direct=path[-1] if path else None,
        parent=path[-2] if len(path) > 1 else None,
        path=path,
        root=path[0] if kind else None,
        classification=kind,
        invert_sign=reporting_inversion(path[0] if path else None),
    )


def aggregate(catalog, entries):
    """One signed amount per ancestor per entry. Never sum across levels or currencies."""
    totals = Counter()
    for entry in entries:
        path = resolve(catalog, entry["category_id"])["path"]
        for key in [c["id"] for c in path] or [None]:
            totals[entry["currency"], key] += entry["amount"]
    return totals


def validate(catalog):
    siblings, roots = set(), set()
    for key, row in catalog.items():
        UUID(key)
        name = " ".join(normalize("NFKC", row["name"]).casefold().split())
        pair = row["parent_id"], name
        if not name or pair in siblings:
            raise ValueError("Nom buit o duplicat dins del mateix grup.")
        siblings.add(pair)
        info = resolve(catalog, key)
        kind = row.get("category_type")
        if row.get("invert_sign") is not None and (
            kind not in ("income", "expense") or type(row["invert_sign"]) is not bool
        ):
            raise ValueError("Només les arrels d’ingressos i despeses poden definir el signe.")
        if kind is not None:
            if row["parent_id"] or kind not in ROOTS or kind in roots or not row["is_active"]:
                raise ValueError("Arrel econòmica no vàlida.")
            roots.add(kind)
        if row["is_active"] and any(not p["is_active"] for p in info["path"]):
            raise ValueError("Hi ha una categoria superior arxivada.")
    if roots != ROOTS.keys():
        raise ValueError("Cal inicialitzar les arrels amb la migració.")


def dependencies(root, catalog):
    counts = defaultdict(Counter)
    for row in catalog.values():
        if row["parent_id"]:
            counts[row["parent_id"]]["fills"] += 1
    journal = root / "journal_entries"
    entries = []
    if journal.exists():
        table = DeltaTable(str(journal))
        if "category_id" in [field.name for field in table.schema().fields]:
            entries = local_rows(table, journal, ["category_id"])
    for row in entries:
        if row["category_id"]:
            counts[row["category_id"]]["assentaments"] += 1
    revisions = read(root, "category_rules")[0]
    latest = max((r["revision"] for r in revisions), default=None)
    for record in revisions:
        for rule in json.loads(record["rules_json"])["rules"]:
            key = str(UUID(rule["then"]["category_id"]))
            active = record["revision"] == latest and rule.get("enabled", True)
            counts[key]["regles actives" if active else "regles històriques"] += 1
    for budget in read(root, "budgets")[0]:
        for line in budget.get("lines") or []:
            counts[line["category_id"]]["línies de pressupost"] += 1
    return counts


def new_row(name, parent=None, kind=None):
    now = datetime.now(timezone.utc)
    return dict(
        id=uuid7(now),
        name=name,
        parent_id=parent,
        category_type=kind,
        description="",
        is_active=True,
        sort_order=0,
        type=(kind or "UNRESOLVED").upper(),
        created_at=now,
        updated_at=now,
    )


def commit(root, catalog, revision):
    validate(catalog)
    for key, row in catalog.items():
        kind = resolve(catalog, key)["classification"]
        if kind:
            row["type"] = kind.upper()  # compatibility projection for older readers
    path = str(root / "categories")
    if snapshot(root)[1] != revision:
        raise ValueError("Revisió caducada.")
    write_deltalake(
        path,
        pa.Table.from_pylist(list(catalog.values()), schema=CATEGORY_SCHEMA),
        mode="overwrite",
        schema_mode="overwrite",
    )


def migrate(root, mapping, apply_revision=None):
    """Map existing IDs to economic codes or parent IDs. Default is strictly read-only."""
    from contextlib import nullcontext

    if not isinstance(mapping, dict) or not root.is_dir():
        raise ValueError("Revisa el directori i el mapa de categories.")
    with locked(root) if apply_revision is not None else nullcontext():
        catalog, revision = snapshot(root)
        refs = dependencies(root, catalog)
        existing = set(catalog)
        roots = {r["category_type"]: k for k, r in catalog.items() if r.get("category_type")}
        added = []
        for kind, name in ROOTS.items():
            if kind not in roots:
                item = new_row(name, kind=kind)
                catalog[item["id"]] = item
                roots[kind] = item["id"]
                added.append(kind)
        report = dict(
            revision=revision,
            add=added,
            assignments=mapping,
            issues=[],
            dangling={k: v for k, v in refs.items() if k not in existing},
            unresolved=[],
        )
        report["affected"] = []
        try:
            eligible = {k for k in existing if not resolve(catalog, k)["classification"]}
            for key, target in mapping.items():
                if key not in eligible or not isinstance(target, str):
                    raise ValueError("Assignació no permesa.")
                catalog[key].update(
                    parent_id=roots.get(target, target), updated_at=datetime.now(timezone.utc)
                )
            validate(catalog)
            report["unresolved"] = [
                dict(id=k, name=catalog[k]["name"], hint=catalog[k]["type"], refs=refs[k])
                for k in sorted(existing)
                if not resolve(catalog, k)["classification"]
            ]
            report["affected"] = [
                dict(
                    id=k,
                    name=catalog[k]["name"],
                    refs=refs[k],
                    classification=resolve(catalog, k)["classification"],
                )
                for k in sorted(eligible)
                if resolve(catalog, k)["classification"]
            ]
            if any(not resolve(catalog, k)["classification"] for k in mapping):
                raise ValueError("Destinació sense arrel econòmica.")
        except ValueError as exc:
            report["issues"].append(str(exc))
        if apply_revision is not None:
            if report["issues"] or report["dangling"] or revision != apply_revision:
                raise ValueError("Revisa les incidències i la versió de la migració.")
            if added or mapping:
                commit(root, catalog, revision)
        return report


def add_category(root: Path, request: CategoryRequest) -> UUID:
    root.mkdir(exist_ok=True, parents=True)
    with locked(root):
        catalog, revision = snapshot(root)
        parent = (
            str(request.parent_id)
            if request.parent_id
            else next(
                (k for k, c in catalog.items() if c.get("category_type") == request.type.value.lower()), None
            )
        )
        if not parent or resolve(catalog, parent)["classification"] != request.type.value.lower():
            raise ValueError("Cal un pare de la mateixa classificació.")
        if not catalog[parent]["is_active"]:
            raise ValueError("Categoria superior arxivada.")
        item = new_row(request.name, parent)
        item.update(
            description=request.description, is_active=request.is_active, sort_order=request.sort_order
        )
        catalog[item["id"]] = item
        commit(root, catalog, revision)
        return UUID(item["id"])


def impact(counts):
    return ", ".join(f"{n} {label}" for label, n in counts.items()) or "Sense dependències"


def version_token(root, revision):
    # A backup restore can replace the directory with a different snapshot at the same Delta version.
    directory = (root / "categories").stat().st_ino if revision >= 0 else 0
    return f"{directory}-{revision}"


def mutate(root, revision, op, key, values, additional=()):
    with locked(root):
        catalog, current = snapshot(root)
        if revision != version_token(root, current):
            raise ValueError("Revisió caducada. Torna a obrir les categories.")
        validate(catalog)
        row = catalog.get(key)
        if not row or (row.get("category_type") and op not in ("create", "toggle")):
            raise ValueError("Categoria protegida o inexistent.")
        kind = resolve(catalog, key)["classification"]
        expected = {
            "create": {"name", "description"},
            "edit": {"name", "description"},
            "move": {"parent"},
            "assign": {"parent"},
            "toggle": set(),
            "archive": set(),
            "restore": set(),
            "delete": set(),
        }
        if (
            op not in expected
            or set(values) != expected[op]
            or not all(isinstance(v, str) for v in values.values())
        ):
            raise ValueError("Paràmetres no vàlids.")
        if additional and (op != "assign" or len(additional) > 200 or key in additional
                           or len(set(additional)) != len(additional)):
            raise ValueError("Selecció no vàlida.")
        counts = dependencies(root, catalog)[key]
        if op == "toggle":
            inverted = reporting_inversion(row)
            if inverted is None:
                raise ValueError("El signe només es configura a l’arrel d’ingressos o despeses.")
            row["invert_sign"] = not inverted
        elif op in ("create", "edit"):
            if op == "create":
                if not kind or not row["is_active"]:
                    raise ValueError("Cal una categoria superior activa i classificada.")
                row = new_row("", key)
                catalog[row["id"]] = row
            name = values["name"].strip()
            if not name or len(name) > 120 or len(values["description"]) > 500 or not name.isprintable():
                raise ValueError("Revisa el nom i la descripció.")
            row.update(name=name, description=values["description"])
        elif op in ("assign", "move"):
            target = values["parent"]
            destination = resolve(catalog, target)
            if not destination["classification"] or not catalog[target]["is_active"]:
                raise ValueError("Cal una categoria superior activa i classificada.")
            if op == "assign":
                if kind:
                    raise ValueError("La categoria ja està classificada.")
            elif not kind or destination["classification"] != kind:
                raise ValueError("Cal un pare actiu de la mateixa classificació.")
            for other in additional:
                if (resolve(catalog, other)["classification"]
                        or catalog[other]["parent_id"] != row["parent_id"]):
                    raise ValueError("Selecciona categories pendents del mateix grup.")
                catalog[other].update(parent_id=target, updated_at=datetime.now(timezone.utc))
            row["parent_id"] = target
        elif op == "delete":
            if counts:
                raise ValueError(f"No es pot eliminar {row['name']} · {impact(counts)}.")
            del catalog[key]
        else:
            if op == "archive" and (
                counts["regles actives"]
                or counts["línies de pressupost"]
                or any(c["parent_id"] == key and c["is_active"] for c in catalog.values())
            ):
                raise ValueError(f"No es pot arxivar {row['name']} · {impact(counts)}.")
            row["is_active"] = op == "restore"
        row["updated_at"] = datetime.now(timezone.utc)
        commit(root, catalog, current)
        if op == "toggle":
            mode = "invertit" if row["invert_sign"] else "original"
            return f"{row['name']} i subcategories · signe {mode} als informes mensuals."
        if additional:
            return f"{1 + len(additional)} categories classificades sota {catalog[target]['name']}."
        verb = dict(
            create="creada",
            edit="actualitzada",
            move="moguda",
            assign="classificada",
            archive="arxivada",
            restore="restaurada",
            delete="eliminada",
        )[op]
        return f"Categoria {row['name']} {verb} correctament."


def execute(root, envelope):
    raw = envelope["body"]
    secret = Path(os.environ["ERMES_FORM_TOKEN_FILE"]).read_bytes()
    if len(secret) < 32 or not hmac.compare_digest(
        hmac.digest(secret, raw.encode(), "sha256").hex(), envelope["signature"]
    ):
        raise ValueError("Acció no autoritzada.")
    body = json.loads(raw)
    if (
        body.get("period") != "tree"
        or body["skill"] != "manage_categories"
        or body["scope"] != "categories"
        or not body["owner"].startswith("authenticated:")
        or not body["session"]
        or not 0 <= time.time() - body["issued"] <= 90
    ):
        raise ValueError("Acció caducada o no autoritzada.")
    return mutate(root, body["revision"], body["operation"], body["key"], body["values"], body.get("additional", ()))


def hierarchy(root):
    catalog, revision = snapshot(root)
    refs = dependencies(root, catalog)
    paths = {k: resolve(catalog, k) for k in catalog}
    items = []
    for key, info in paths.items():
        row = info["direct"]
        items.append(
            dict(
                key=key,
                parent=row["parent_id"],
                label=row["name"],
                path=" / ".join(r["name"] for r in info["path"]),
                description=row["description"],
                classification=info["classification"],
                invert_sign=info["invert_sign"],
                active=row["is_active"],
                dependencies=dict(refs[key]),
                ancestors=[r["id"] for r in info["path"][:-1]],
                order=row["sort_order"],
            )
        )
    return dict(revision=version_token(root, revision), items=sorted(items, key=lambda r: (r["order"], r["path"])))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--apply-revision", type=int)
    args = parser.parse_args()
    print(
        json.dumps(
            migrate(
                args.root, json.loads(args.mapping.read_text()) if args.mapping else {}, args.apply_revision
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
