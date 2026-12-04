"""Exercise the public inventory command against an isolated Git repository."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class InventoryTest(unittest.TestCase):
    def test_inventory_uses_the_requested_tree(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "notebook"
            tools = root / "tools"
            tools.mkdir(parents=True)
            script = tools / "inventory.py"
            shutil.copyfile(Path(__file__).resolve().parents[1] / "tools" / script.name, script)

            def git(*args, data=None):
                return subprocess.check_output(["git", "-C", str(root), *args], input=data)

            git("init", "--quiet")
            names = ["case A.md", "case\tB.md"]
            (root / names[0]).write_bytes(b"one component\n")
            git("add", ".")
            # Keep the tab in the Git tree even on hosts that forbid it in filenames.
            tree = git("write-tree").decode().strip()
            entries = git("ls-tree", "-z", tree)
            blob = git("rev-parse", ":" + names[0]).strip()
            extra = b"100644 blob " + blob + b"\t" + names[1].encode() + b"\0"
            frozen = git("mktree", "-z", data=entries + extra).decode().strip()
            commit = git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                         "commit-tree", frozen, "-m", "freeze fixture").decode().strip()
            (root / names[0]).write_text("working copy edit")
            (root / "scratch.md").write_text("untracked")
            command = [sys.executable, str(script), commit]
            first = subprocess.check_output(command, cwd=temporary)
            self.assertEqual(first, subprocess.check_output(command, cwd=temporary))
            manifest = json.loads(first)
            self.assertEqual(manifest["commit"], commit)
            self.assertEqual(manifest["entry_count"], 3)
            paths = {entry["path"]: entry for entry in manifest["entries"]}
            self.assertEqual(set(paths), {*names, "tools/inventory.py"})
            for path, entry in paths.items():
                expected = git("rev-parse", f"{commit}:{path}").decode().strip()
                self.assertEqual(entry["object_id"], expected)
                self.assertEqual(entry["type"], "blob")
            self.assertEqual(paths[names[0]]["object_id"], paths[names[1]]["object_id"])
            bad = subprocess.run([sys.executable, str(script), "missing-revision"],
                                 cwd=temporary, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, b"")
