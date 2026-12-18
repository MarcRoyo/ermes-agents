import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from domain_registry import domains_endpoint, load_domains


class DomainRegistryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, name, extra=""):
        (self.root / f"{name}.yaml").write_text(
            f"id: {name}\nname: Example\nversion: 1.0.0\ndescription: Test\nintents: [finances]\n{extra}"
        )

    def test_yaml_only_and_reloads(self):
        self.write("financial")
        (self.root / "finances.json").write_text("{}")
        with patch.dict(os.environ, ERMES_DOMAINS_DIR=str(self.root)):
            self.assertIn(b'"enabled":true', domains_endpoint(None).body)
            self.write("financial", "enabled: false")
            self.assertIn(b'"enabled":false', domains_endpoint(None).body)

    def test_same_intent_in_multiple_domains(self):
        self.write("financial")
        self.write("other")
        self.assertEqual(len(load_domains(self.root)), 2)

    def test_reject_duplicate_in_one_domain(self):
        self.write("financial", "intents: [finances, FINANCES]")
        with self.assertRaises(ValueError):
            load_domains(self.root)

    def test_reject_bad_yaml_contract(self):
        for extra in ("enabled: 3", "unexpected: true", "intents: wrong"):
            self.write("financial", extra)
            with self.assertRaises(ValueError):
                load_domains(self.root)
