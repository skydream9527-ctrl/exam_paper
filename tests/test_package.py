"""Building and installing the skill from one source of truth."""

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "skills" / "exam-paper"
TOOL = [sys.executable, "-B", str(ROOT / "tools" / "package_skill.py")]


def source_files():
    return sorted(
        path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc" and path.name != ".DS_Store"
    )


class PackageSkill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.target = self.tmp / "skills" / "exam-paper"

    def run_tool(self, *args):
        return subprocess.run([*TOOL, *args], capture_output=True, encoding="utf-8", check=False, timeout=30)

    def test_build_is_reproducible_and_clean(self):
        first, second = self.tmp / "a.zip", self.tmp / "b.zip"
        for out in (first, second):
            built = self.run_tool("build", "--out", str(out))
            self.assertEqual(built.returncode, 0, built.stderr)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as archive:
            names = archive.namelist()
        self.assertEqual(names, ["exam-paper/" + name for name in source_files()])
        self.assertIn("exam-paper/SKILL.md", names)
        self.assertFalse(any("__pycache__" in name or name.endswith(".pyc") for name in names))

    def test_install_then_check(self):
        installed = self.run_tool("install", str(self.target))
        self.assertEqual(installed.returncode, 0, installed.stderr)
        manifest = json.loads((self.target / ".install-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(manifest["files"]), source_files())
        self.assertEqual(self.run_tool("check", str(self.target)).returncode, 0)
        self.assertEqual((self.target / "SKILL.md").read_bytes(), (SOURCE / "SKILL.md").read_bytes())

    def test_install_refuses_to_overwrite_unsynced_runtime_changes(self):
        self.assertEqual(self.run_tool("install", str(self.target)).returncode, 0)
        edited = self.target / "scripts" / "model.py"
        edited.write_text(edited.read_text(encoding="utf-8") + "\n# hotfix\n", encoding="utf-8")
        (self.target / "scripts" / "extra.py").write_text("", encoding="utf-8")
        check = self.run_tool("check", str(self.target))
        self.assertEqual(check.returncode, 1)
        self.assertIn("scripts/model.py", check.stdout)

        refused = self.run_tool("install", str(self.target))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("scripts/model.py", refused.stderr)
        self.assertIn("scripts/extra.py", refused.stderr)
        self.assertIn("# hotfix", edited.read_text(encoding="utf-8"))

        forced = self.run_tool("install", str(self.target), "--force")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertFalse((self.target / "scripts" / "extra.py").exists())
        self.assertEqual(self.run_tool("check", str(self.target)).returncode, 0)

    def test_install_refuses_an_unmanaged_copy_that_differs(self):
        self.target.mkdir(parents=True)
        (self.target / "SKILL.md").write_text("old copy", encoding="utf-8")
        refused = self.run_tool("install", str(self.target))
        self.assertEqual(refused.returncode, 1)
        self.assertIn("--force", refused.stderr)
        self.assertEqual((self.target / "SKILL.md").read_text(encoding="utf-8"), "old copy")


if __name__ == "__main__":
    unittest.main()
