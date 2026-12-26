import tempfile
import unittest
from pathlib import Path
from uuid import UUID, uuid4

import pyarrow as pa
from deltalake import write_deltalake

from categories import (
    CATEGORY_SCHEMA,
    CategoryRequest,
    add_category,
    aggregate,
    dependencies,
    hierarchy,
    migrate,
    mutate,
    new_row,
    resolve,
    snapshot,
    version_token,
)
from category_rules_admin import publish_rules


class CategoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        migrate(self.root, {}, -1)
        self.roots = {r["classification"]: r["key"] for r in hierarchy(self.root)["items"]}
        self.food = self.add("Food")

    def add(self, name, parent=None):
        return str(add_category(self.root, CategoryRequest(name=name, parent_id=parent, type="EXPENSE")))

    def change(self, operation, key, **values):
        mutate(self.root, version_token(self.root, snapshot(self.root)[1]), operation, key, values)

    def test_paths_and_rollup(self):
        self.assertEqual(set(self.roots), {"expense", "transfer", "income"})
        child = self.add("Market", self.food)
        self.assertEqual(UUID(child).version, 7)
        catalog, rev = snapshot(self.root)
        info = resolve(catalog, child)
        self.assertEqual(info["parent"]["id"], self.food)
        self.assertEqual(info["classification"], "expense")
        self.assertEqual(len(info["path"]), 3)
        totals = aggregate(
            catalog, [dict(currency="EUR", category_id=k, amount=-1) for k in (child, self.food, None)]
        )
        self.assertEqual(totals["EUR", self.roots["expense"]], -2)
        self.assertEqual(totals["EUR", child], -1)
        self.assertEqual(totals["EUR", None], -1)
        self.change("edit", child, name="Fresh", description="Test")
        self.assertEqual(snapshot(self.root)[0][child]["name"], "Fresh")
        with self.assertRaises(ValueError):
            mutate(self.root, version_token(self.root, rev), "delete", child, {})
        self.change("move", child, parent=self.roots["expense"])
        self.assertEqual(snapshot(self.root)[0][child]["parent_id"], self.roots["expense"])

    def test_validation(self):
        child = self.add("Market", self.food)
        for parent in (child, self.food, self.roots["transfer"], str(uuid4())):
            with self.assertRaises(ValueError):
                self.change("move", self.food, parent=parent)
        for op in ("archive", "delete", "edit", "move"):
            with self.assertRaises(ValueError):
                self.change(op, self.roots["expense"])
        with self.assertRaises(ValueError):
            self.add(" ＦOOd ")
        with self.assertRaises(ValueError):
            self.change("delete", self.food)
        with self.assertRaises(ValueError):
            self.change("archive", self.food)
        self.change("archive", child)
        self.change("archive", self.food)
        with self.assertRaises(ValueError):
            self.add("Other", self.food)
        with self.assertRaises(ValueError):
            self.change("restore", child)
        self.change("restore", self.food)
        self.change("restore", child)
        self.change("delete", child)
        self.assertNotIn(child, snapshot(self.root)[0])

    def test_dependencies_after_preview(self):
        catalog, rev = snapshot(self.root)
        self.assertFalse(dependencies(self.root, catalog)[self.food])
        write_deltalake(str(self.root / "journal_entries"), pa.table({"category_id": [self.food]}))
        with self.assertRaisesRegex(ValueError, "assentaments"):
            mutate(self.root, version_token(self.root, rev), "delete", self.food, {})
        self.change("archive", self.food)
        self.change("restore", self.food)
        for name in ("rules", "budget"):
            key = self.add(name)
            if name == "rules":
                publish_rules(
                    self.root,
                    {"schema_version": 1, "rules": [{"enabled": True, "then": {"category_id": key}}]},
                )
            else:
                write_deltalake(str(self.root / "budgets"), pa.table({"lines": [[{"category_id": key}]]}))
            for op in ("delete", "archive"):
                with self.assertRaises(ValueError):
                    self.change(op, key)

    def test_legacy(self):
        root = self.root / "legacy"
        row = new_row("Legacy")
        key = str(uuid4())
        row.update(id=key, type="INCOME")
        for field in ("category_type", "created_at", "updated_at"):
            del row[field]
        write_deltalake(
            str(root / "categories"), pa.Table.from_pylist([row], schema=pa.schema(list(CATEGORY_SCHEMA)[:7]))
        )
        report = migrate(root, {})
        self.assertEqual(report["unresolved"][0]["id"], key)
        self.assertEqual(len(snapshot(root)[0]), 1)
        migrate(root, {}, report["revision"])
        self.assertIsNone(resolve(snapshot(root)[0], key)["classification"])
        migrate(root, {key: "transfer"}, snapshot(root)[1])
        self.assertEqual(resolve(snapshot(root)[0], key)["classification"], "transfer")

    def test_two_writers_one_revision(self):
        from concurrent.futures import ThreadPoolExecutor

        revision = hierarchy(self.root)["revision"]

        def writer(name):
            try:
                mutate(self.root, revision, "edit", self.food, dict(name=name,description=""))
            except ValueError as exc:
                self.assertIn("caducada", str(exc))
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(writer, ["A","B"])),1)

    def test_assignment_is_atomic_and_cannot_reclassify(self):
        root = self.root / "pending"
        legacy = [new_row(name) for name in ("Gas", "Aigua")]
        write_deltalake(str(root / "categories"), pa.Table.from_pylist(legacy, schema=CATEGORY_SCHEMA))
        migrate(root, {}, 0)
        parent = str(add_category(root, CategoryRequest(name="Habitatge", type="EXPENSE")))
        duplicate = str(add_category(root, CategoryRequest(name="Aigua", type="EXPENSE", parent_id=parent)))
        revision = hierarchy(root)["revision"]
        gas, water = [r["id"] for r in legacy]
        values = {"parent": parent}
        for extra in ([water], [duplicate], [gas], [water, water]):
            with self.assertRaises(ValueError):
                mutate(root, revision, "assign", gas, values, extra)
            self.assertEqual(hierarchy(root)["revision"], revision)
            self.assertIsNone(snapshot(root)[0][gas]["parent_id"])
        with self.assertRaises(ValueError):
            mutate(root, revision, "move", gas, values)
        mutate(root, revision, "assign", gas, values)
        with self.assertRaises(ValueError):
            mutate(root, hierarchy(root)["revision"], "assign", gas, values)

    def test_only_economic_reporting_roots_can_change_sign(self):
        for key in (self.food, self.roots["transfer"]):
            with self.assertRaises(ValueError):
                self.change("toggle", key)
        expense = self.roots["expense"]
        self.change("toggle", expense)
        catalog, _ = snapshot(self.root)
        self.assertFalse(resolve(catalog, self.food)["invert_sign"])
        self.assertIsNone(catalog[self.food]["invert_sign"])
        self.assertEqual(catalog[expense]["category_type"], "expense")
