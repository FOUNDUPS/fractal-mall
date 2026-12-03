"""Test inventory invariants without an upstream clone or network access."""

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import source_atlas as atlas


class AtlasTest(unittest.TestCase):
    def setUp(self):
        self.root = "public/member/discovery/catalog.json"
        self.next = "/member/discovery/g/catalog/0001.json"
        self.pages = {
            self.root: dict(generation="g", page=0, total=3, items=["a", "b"], next=self.next),
            "public" + self.next: dict(generation="g", page=1, total=3, items=["c"], next=None),
        }

    def test_pages_are_one_sequence(self):
        self.assertEqual(atlas.catalog(self.pages.__getitem__), (["a", "b", "c"], [2, 1]))

    def test_reject_partial_repeated_or_mixed_catalog(self):
        for key, value in (("next", None), ("next", self.next.replace("0001", "0000")),
                           ("total", 4), ("generation", "different")):
            pages = copy.deepcopy(self.pages)
            pages[self.root][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                atlas.catalog(pages.__getitem__)

    def test_same_path_can_change_and_absence_is_distinct(self):
        before = {"a": "one", "b": "two", "c": "three"}
        after = {"a": "one", "b": "four", "d": "three"}
        self.assertEqual(atlas.changes(["a", "a", "b", "c"], before, after),
                         {"changed_in_place": 1, "missing_now": 1})
        with self.assertRaises(ValueError):
            atlas.changes(["missing"], before, after)

    def test_exact_filename(self):
        for p in ("SKILL.md", "deeper/skillz.md", "a/b/SKILLz.md"):
            self.assertTrue(atlas.is_skill(p))
        for p in ("SKILLS.md", "other-SKILL.md", "SKILL.md.old", "skills/tool.py"):
            self.assertFalse(atlas.is_skill(p))
